# Phase 5–8 独立复核修复交接单（Gemini → 实现方）

2026-12-10 归档说明。本交接单保留原始缺陷及验收要求，修复收尾和本地门禁结果见 [实现与验收记录](IMPLEMENTATION_PROGRESS.md)。真实环境 Gate B 仍待执行。

日期：2026-12-09。基线：`v2.3`（`61deb83`），对象为当前工作区全部未提交改动（54 个已跟踪修改文件 + 162 个未跟踪源文件）。

本交接单基于独立代码审查、全量 Gate A 复跑与针对性最小复现结果整理。Gate A 自动化套件虽全部退出 0，但独立复现确认存在 **3 项 P0、9 项 P1、4 项 P2 缺陷**，且 **Gate B（真实 GPU / 真实云端 / 实机）完全未验**。在修复全部 P0/P1 阻断项并补齐回归测试前，不得宣称完成或合并发布 v3.0。

---

## 可以直接发给实现方（Codex / 下一轮代理）的合一提示词（修复 + 复核 + 上传 Git / GitHub）

```text
请阅读 D:/杂活文件/moss-kaggle/docs/GEMINI_REVIEW_HANDOVER.md、docs/HANDOVER_AND_ROADMAP.md 和 docs/GEMINI_REVIEW_CHECKLIST.md，完成独立复核发现的全部缺陷修复、逐项复核验证，并在全部门禁通过后整理提交上传至本地 Git 与 GitHub。

一、修复与测试要求
1. 严格按优先级修复：先全部 P0（P0-1 ~ P0-3），再全部 P1（P1-1 ~ P1-9），最后 P2（P2-1 ~ P2-4）及文档范围澄清（RunPod/Vast.ai/AutoDL 注明仅支持外部 API 节点纳管，无自动拉起/销毁）。
2. 每修复一项，必须先编写可稳定复现原缺陷的最小自动化回归测试（确认修复前失败、修复后通过），覆盖 Python / Cloudflare / 前端对应契约；严禁放宽断言、跳过测试或仅用脱离真实节点 schema 的 mock 绕过。
3. 将跨端迁移回归（Python 真实 _cache_media_results 视频+封面产物 → ZIP 导出 → Cloudflare 真实 Worker 导入并验证视频流与封面缩略图 200，以及反向回迁）改为默认自动执行，不得继续 skip。

二、同步产物与全量复核（Gate A + 自检）
4. 涉及前端改动后必须串行执行 `npm --prefix web run build` → `npm --prefix cloudflare run check`（切勿并行）；涉及根 Python 模块（如 koma_api.py、media_runtime.py、model_cache.py、workflow_forms.py、llm_runtime.py 等）、Colab 清单或 Cloudflare schema 的改动，必须同步更新 batch/koma_batch.ipynb、colab/source-files.json 及 schema.sql/schema.js，并实测验证 0 差异。
5. 清代理并设 KOMA_DISABLE_QUEUE_WORKER=1，完整运行 Gate A（pytest、root node test、web test、web build、cloudflare check、build:demo、test:visual、test:visual:guard、git diff --check；严禁使用 --update 覆盖视觉基线）。
6. 逐条对照 docs/GEMINI_REVIEW_HANDOVER.md 复核 P0-1~P0-3、P1-1~P1-9、P2-1~P2-4 是否全部从根因修复、无新回归，并更新 docs/IMPLEMENTATION_PROGRESS.md（如实记录已验证范围与仍未执行的真实环境 Gate B，不得宣称 v3.0 生产验收通过）。

三、安全边界与上传 Git / GitHub（Gate C）
7. 全程不申请真实 GPU、不发送真实渠道通知、不读取或输出 .env / output / server-data / docker-data / credentials 等私密目录内容。
8. 提交前完成 Gate C 清洁与安全检查：检查 `git status --short`，确保无临时文件、无构建残留、无私密/凭据文件进入暂存区；如环境已安装 gitleaks 则执行密钥扫描（未安装则执行正则扫描并如实说明），确保 .gitleaks.toml 仅放行精确无害 fixture；确认临时复核交接文件（如 docs/GEMINI_REVIEW_CHECKLIST.md、docs/GEMINI_REVIEW_HANDOVER.md）按项目需要决定保留归档或清理。
9. 确认当前 Git 分支与远程仓库（`git branch --show-current`、`git remote -v`），在全部 Gate A 与自检全绿后按清晰逻辑提交到本地 Git 并 `git push` 上传至 GitHub（不要 force-push，不要在未过 Gate B 时打正式生产 release tag）。
10. 最后输出：① 逐项修复与复核清单（改动文件行号 + 新增回归测试名）；② Gate A 与产物同步实测结果；③ Git 提交哈希、分支名与 GitHub 推送结果；④ 后续进入真实环境 Gate B 仍需人工验证的清单。
```

---

## 一、待修复缺陷明细与验收标准

### P0（阻断级：必须最先修复）

| 编号 | 缺陷摘要 | 精确位置 | 已复现现象 | 修复要求 | 必补回归测试 |
| --- | --- | --- | --- | --- | --- |
| **P0-1** | CF `auto_queue` 在 `POST /tun/m/assign` 后遇 502/503/504 清空 `pending_allocation` 与 `allocation_started`，导致重复 POST 申请双卡扣费 | `cloudflare/src/standalone/runtime-core.js:366-384`, `:523-535` | `POST /tun/m/assign` 返回 504 后，状态被写回 `pending_allocation: ''`, `allocation_started: false`，下次 `advance()` 生成全新 `nbh` 发出第 2 次 POST 并拿到第二个 endpoint | `state.allocation_started === true` 时遇到 502/503/504/网络异常绝不清空 `pending_allocation` 和 `allocation_started`，必须继续用原 UUID 走 `colab.reconcile()`；仅在 `!state.allocation_started`（握手 GET 阶段）或经 `reconcile` 确认为无分配的明确拒绝（如 402/403/412/429）时才允许重置排队重试 | `cloudflare/tests/` 新增单测：模拟 `allocation_started=true` 且 POST 返回 504/502/503，断言 `pending_allocation` 保留、后续只 `reconcile` 不发第 2 次不同 `nbh` 的 POST |
| **P0-2** | CF 托管 Colab 节点 `sampleUsage` 在未开机或换绑账号后误用主账号/旧账号 OAuth 凭据并把 CU 错记到当前 `node.account_id` | `cloudflare/src/standalone/runtime-core.js:127-146`, `:176-181`, `:342-345` | 托管节点绑定 `acc_b`（尚未 boot，`start_config` 为空），`sampleUsage` 实际发送主账号 `PRIMARY_ACCOUNT_A_RT` 到 Google 却返回 `account_id: 'acc_b'`；且 `finishOff()` 未清 `start_config` | `sampleUsage()` 遇到 `state.node_id` 时必须按 `state.account_id` 通过 `getColabAccountCredentials(this.env, state.account_id)` 取凭据（严禁回退 `configLoader()`）；`finishOff()` 与 `bindManagedNode()` 换绑时清理 `start_config` 和 `boot_at` | `cloudflare/tests/` 新增单测：未开机托管节点 + 换绑账号后调用 `sampleUsage`，断言请求 Google 使用的是目标账号 refresh token，绝不使用主账号/旧账号 token |
| **P0-3** | 前端全量附加 `workflow_values` 且 GPU 端晚于 `_sub`/`autopatch`/`apply_lora_overrides` 执行，覆盖绘图台参数且令占位符工作流必然 409 | `web/src/App.jsx:463-467`, `:555`；`web/src/studioUtils.js:33`；`koma_api.py:728-765`；`workflow_forms.py:12-73` | ① 含 `"seed": "%seed%"` 的占位符工作流：`describe_form` 输出 `'7.seed': '%seed%'`，`apply_workflow_values` 抛 `WorkflowError('节点数值类型无效')`；② 自动 patch 工作流：用户 prompt/seed 被 `workflow_values` 覆写回静态默认值 | ① 前端/后端 `workflow_values` 仅保存和发送用户在表单中显式修改过的键（不要把未改动默认值全部塞入快照）；② `describe_form` 跳过 `%...%` 占位符输入；③ `koma_api.py` 在 `_sub`/`autopatch`/`apply_lora_overrides` **之前**应用非锁定 `workflow_values`（仅显式锁定字段允许之后保护） | ① Python 单测覆盖占位符工作流 + 自动 patch 工作流 + LoRA 覆写与 `workflow_values` 组合，断言不 409 且绘图参数不被默认值覆盖；② `web` 单测断言未编辑表单不发送全量默认键 |

### P1（高危级：发布前必须全部修复）

| 编号 | 缺陷摘要 | 精确位置 | 已复现现象 | 修复要求 | 必补回归测试 |
| --- | --- | --- | --- | --- | --- |
| **P1-1** | 启用任意 `llm`-only 节点即劫持并阻断主 GPU 的图像/视频队列派发 | `panel/panel.py:1348-1353`, `:1614`；`cloudflare/src/standalone/queue.js:14`, `:253-259` | 主 GPU `ready`，仅启用 1 个 `capabilities:['llm']` 节点：Python 端生图任务直接 `failed`；CF 端 `primarySubmitted=0`，任务永久滞留 `queued` 且阻止主 GPU `auto_start` | 仅当 `route_requirements` 显式指定或存在满足当前任务能力（`image`/`video`）的已启用节点时才走节点池路由；否则走主 GPU（含正常 `auto_start`） | Python + CF 双端单测：主 GPU 就绪 + 启用 `llm`-only 节点，提交 `image`/`video` 任务均成功派发到主 GPU |
| **P1-2** | 独占 LLM 模式下 `/health` 误报 `comfy_ready: true` 与 `image/video`；`/activity` 缺 `llm` 致 CF 错归类 `idle` 且 `KOMA_LLM_ONLY=1` 无法空闲关机；Python 健康检查忽略 `vram_total_gb` | `koma_api.py:510`, `:1378-1398`, `:1496-1505`, `:1548-1561`；`cloudflare/src/standalone/runtime-core.js:492`；`panel/studio.py:676` | 独占 LLM 运行时 `/health` 仍报 `comfy_ready: True, capabilities: ['image','video','llm']`；`/activity` 无 `llm` 键；`KOMA_LLM_ONLY=1` 时 `/activity.ready=False` 且 `/shutdown-if-idle` 恒返回 409；`panel/studio.py:676` 对 `vram_total_gb=22.5` 解析为 `0` | ① `/health` 按 `LLM_MANAGER.image_allowed()` 输出 `comfy_ready` 与 `capabilities`；② `/activity` 附带 `llm`（含 `active_chats`、`phase`、`mode`）；③ `KOMA_LLM_ONLY=1` 时 `/activity` 与 `/shutdown-if-idle` 不要求 ComfyUI 在线，仅要求无活跃对话且满足空闲时长；④ `panel/studio.py:676` 优先读 `vram_total_gb` | Python 单测覆盖独占 LLM `/health`、`/activity.llm.active_chats`、`KOMA_LLM_ONLY=1` 空闲关机成功、及 `health_node` 解析 `vram_total_gb`；CF 单测验证活跃对话时 CU 模式记为 `llm` |
| **P1-3** | 真实 SeedVR2 / 原生视频工作流契约不兼容（强校验 4 个硬编码键、倍率缩放未填 `target_short_edge`、色彩枚举过窄、连线 `IMAGE` 未推断、`overlap_frames` 默认 0 压掉 `tail_frames`） | `media_runtime.py:63-84`, `:425-445`, `:496`；`panel/video_constraints.py:227-246`；`panel/queue_store.py:143-146`, `:229-230`；`cloudflare/src/standalone/media-jobs.js:31-46` | 后端回填 `denoise/color_correction/tile_size/batch_size` 导致真实 `SeedVR2VideoUpscaler` 被 `media_runtime.py:434` 拒绝；选 `scale=2` 时仅绑定 `target_short_edge` 的 `resolution` 未更新；`lab/wavelet_adaptive/hsv/none` 被拒；续写 `overlap_frames` 总是 0 | ① 可选 SeedVR2 参数仅在用户显式指定或工作流绑定存在时下发/校验（不在校验层强行回填所有 4 项）；② 当仅绑定 `target_short_edge` 且传 `scale` 时自动换算 `round(min(w,h)*scale)`；③ 扩展 `color_correction` 枚举及真实 SeedVR2/Wan/LTX 输入名与 `IMAGE` socket 推断；④ 续写未传 `overlap_frames` 时保留 `None` 让运行时回落 `tail_frames` | 用真实 `ComfyUI-SeedVR2_VideoUpscaler`、`WanFirstLastFrameToVideo`、`LTXVAddGuide` 的真实节点 `object_info` 与工作流 JSON 编写 Python + CF 回归测试 |
| **P1-4** | `VideoPage` 挂载含 LoRA 角色卡后，前端持久化 `form.loras` 致视频/SeedVR2 提交永久 400 | `web/src/pages/VideoPage.jsx:32-33`；`web/src/mediaJobs.js:45`；`panel/queue_store.py:132-140`；`cloudflare/src/standalone/media-jobs.js:5-18` | 应用带 LoRA 的角色卡后 `localStorage['koma.media.draft.v1']` 永久携带 `loras`（无 UI 清除按钮），Python 与 CF 均返回 `400 媒体任务包含未支持的字段` | 在 Python `queue_store.py`、CF `media-jobs.js` 和 `media_runtime.py` 完整支持并校验 `loras`（调用 `apply_lora_overrides`），同时在 `VideoPage` 提供 LoRA 展示与清除能力（若不希望支持则前端绝不写入且清理草稿中旧字段） | `web` + Python + CF 三端回归测试：含 LoRA 角色卡提交视频/SeedVR2 任务通过校验并正确生效 |
| **P1-5** | 模型缓存 `size` 契约冲突，界面“下载并校验”默认必败 | `web/src/components/StudioEngine.jsx:33`；`model_cache.py:118`, `:211`；`panel/studio.py:194`；`cloudflare/src/standalone/studio.js:50` | 前端受控下载不传 `size`，`model_cache.py:118` 默认按 `50 GiB` 处理，超过默认 `max_gb`（30/40 GiB）直接报 `模型声明大小超过缓存容量上限` | 前端补齐可选大小上限输入；`model_cache.py` 在未显式传 `size` 时使用 `min(50 GiB, self.config['max_bytes'])` 并在下载过程中同时以响应头/实际读取字节数兜底不超 `max_bytes` | `tests/test_model_cache.py` 新增不传 `size` 且默认 `max_gb=30` 的受控下载回归测试 |
| **P1-6** | CF `/api/video/extract-frames` 与 `/api/video/stitch` 契约断链（前端抽末帧 400、光流转场 400、时间戳失效、缺少血缘 `parent_id`） | `cloudflare/src/standalone/video.js:75-101`；`web/src/App.jsx:565`；`web/src/pages/VideoPage.jsx:120`；`media_runtime.py:534-558` | CF 侧 `timestamps_sec` → 400；`timestamps` 被加塞 `tail_frames: 1` 且未转 `timestamps_sec`；`transition: 'optical-flow'` → 400；持久化未传 `parent_id` | CF `video.js` 接受并透传 `timestamps_sec`（兼容 `timestamps` 转 `timestamps_sec`，传时间戳时不注入 `tail_frames`），放行 `optical-flow`/`optical_flow`，并在 `persistGatewayResult` 写入 `parent_id` | `cloudflare/tests/` 新增 `/api/video/extract-frames`（`timestamps_sec` 与 `tail_frames` 两种路径）和 `/api/video/stitch`（`optical-flow` + `parent_id` 血缘校验）回归测试 |
| **P1-7** | Python `StudioService.chat()` 建流前断连/取消泄漏 `llm_active`、`active_modes`、`node_jobs`、`response`、`client` | `panel/studio.py:998-1050` | ASGI `http.response.start` 抛出 `CancelledError` 后 `llm_active=1`、`active_modes` 残留、`response`/`client` 均未关闭 | 参考 `llm_runtime.py` 的 `ChatStreamResponse` 在 ASGI `__call__` 外层 `try/finally` 释放全部计数、节点租约和 HTTP 客户端；`client.send`/`store.upsert` 用 `BaseException` 清理；`finally` 中分开屏蔽关闭 `response` 与 `client` | `tests/test_studio_backend.py` 新增首包前断连、首块后断连、`send` 取消、`store.upsert` 异常及 `response.aclose()` 抛错 5 种清理回归测试 |
| **P1-8** | 跨平台 ZIP 备份/恢复三项缺陷：Python→CF 视频封面 404；Python 跨平台同名冲突静默丢文件；Python 恢复未清旧密钥/未停用通知/未拦运行中托管节点 | `panel/panel.py:1546-1556`；`panel/studio.py:468-473`, `:524-530`, `:1182-1236`, `:1306`；`cloudflare/src/standalone/media-storage.js:78-92` | ① Python 导出视频+封面导入 CF 后 `videoThumbStatus=404`；② ZIP 同时含 `colab/x.png`(SHA-A) 与 `kaggle/x.png`(SHA-B) 返回 `ok: True` 但丢弃 B；③ 恢复后 `.secrets.json` 仍保留旧 `api_key`/webhook，且导出未停用通知、未校验活跃托管节点 | ① CF `videoPosterResponse` 在视频存在且 `poster_name` 合法未删时直接从 R2 读取封面（或导入/缓存阶段统一封面索引策略，且不污染图库列表）；② Python `restore_archive` 检测归档内同目标路径不同 SHA256 直接报 409；③ Python `export()` 禁用 `notifications`，`restore()` 先调用 `nodes.check_change()` 并在成功后清理被覆盖 `nodes`/`notifications` 的 `.secrets.json` 条目 | ① 取消 skip，编写自动化跨端测试：Python 真实 `_cache_media_results` 生成视频+封面 → ZIP → 真实 Miniflare Worker 导入 → 验证视频流、视频缩略图 200 与反向回迁；② Python 跨平台同名异 SHA 必 409；③ Python 恢复清旧密钥 & 阻断运行中托管节点覆盖 |
| **P1-9** | 预算调低/无关变更立即清空熔断保护；关机未清 `boot_at` 致单次会话预算跨会话污染，托管节点 worker 永不退出 | `panel/studio.py:855-866`, `:1458-1463`；`cloudflare/src/standalone/studio.js:226`；`cloudflare/src/standalone/runtime-core.js:342-345`；`panel/colab_control.py:65-68`；`panel/studio_nodes.py:196-205` | 预算已触发（耗 12 CU/限 10 CU），把 `daily_cu` 降到 5 后双端立即清空熔断保护；`finishOff()`/`ColabControl` 未清 `boot_at` | 修改预算设置后按最新账本实时重算是否仍超限（仅当禁用预算或新阈值满足恢复条件时解除熔断）；确认关机释放后清零 `boot_at`；仅对活跃/非 `off` 托管节点纳入会话起点与后台 5s 轮询 | Python + CF 双端单测：熔断后调低预算仍保持熔断，仅调高至超当前消耗或关闭开关才解除；关机后 `boot_at == 0` 且新会话不计入旧会话 CU |

### P2（中低危 / 双端对齐）

| 编号 | 缺陷摘要 | 精确位置 | 修复要求 |
| --- | --- | --- | --- |
| **P2-1** | `NodePool` 发送 `model_dataset`，CF 端 400 拒绝 | `web/src/components/NodePool.jsx:14`；`cloudflare/src/standalone/studio.js:60`；`runtime-core.js:180` | CF 节点白名单支持并校验 `model_dataset`，开机时映射至 `KOMA_MODEL_DATASET` |
| **P2-2** | CF `/api/queue` 未合并 `workflow-form` 与校验锁定字段；双端图像队列未拦截客户端任意 `workflow_bundle` | `cloudflare/src/standalone/queue.js:341-358`；`panel/queue_store.py:406-413` | CF 入队合并已保存表单并执行锁定字段校验；双端对已命名工作流统一由服务端冻结，拒绝客户端直接伪造 `workflow_bundle` |
| **P2-3** | CF 节点 `submitGeneration` 失败后未回滚 `assigned_node_id`，永久占槽 | `cloudflare/src/standalone/queue.js:18-27`, `:268-287` | 确认未提交到上游而失败时清除 `assigned_node_id` / `do_job_id`（或对不可重试 4xx 直接标 `failed`） |
| **P2-4** | Python 联邦节点池调度并发被硬截断为 2 | `panel/panel.py:1626`；`panel/queue_store.py:435` | 节点池模式下允许 `claim_next` 与调度循环按在线节点总并发槽位调度（单主节点仍维持上限 2） |
| **文档范围澄清** | Roadmap 8.1 提及 RunPod / Vast.ai / AutoDL | `docs/IMPLEMENTATION_PROGRESS.md`、`docs/DEPLOYMENT.md` | 明确注明当前三平台通过“外部 API 节点”纳管/路由，**不包含**平台 API 自动拉起/销毁实例（属未实现扩展） |

---

## 二、修复完成后的验收流程

### 1. Gate A 顺序复跑（PowerShell，仓库根目录）

```powershell
Remove-Item Env:HTTP_PROXY,Env:HTTPS_PROXY,Env:ALL_PROXY,Env:GRPC_PROXY,Env:http_proxy,Env:https_proxy,Env:all_proxy -ErrorAction SilentlyContinue
$env:KOMA_DISABLE_QUEUE_WORKER='1'
python -m pytest -rs -q
node --test tests/progress.test.js tests/artists.test.js tests/power_controls.test.js tests/recent_results.test.js
npm --prefix web test
npm --prefix web run build
npm --prefix cloudflare run check
npm --prefix web run build:demo
npm --prefix web run test:visual
npm --prefix web run test:visual:guard
git diff --check
```

补充硬校验（改动涉及根 Python 模块、Colab 清单或 CF schema 时必跑）：
- 验证 `batch/koma_batch.ipynb` 内嵌源码与 14 个根/面板源文件 0 字节差异（若改动了 `koma_api.py`、`media_runtime.py`、`model_cache.py`、`workflow_forms.py`、`llm_runtime.py` 等，务必先重新生成 notebook）；
- 验证 `colab/source-files.json` 与 `colab.build_bundle.source_files()` 0 差异；
- 验证 `cloudflare/src/standalone/schema.sql` 与 `schema.js` 完全一致；
- 确认跨端 ZIP 回归测试**不再 skip**（pytest 与 cloudflare 测试均真实运行通过）。

### 2. 发布前仍需单独执行的 Gate B（真实环境）与 Gate C（收敛）

以下项目在无真实环境/凭据前不得勾选完成：
- **Gate B**：真实 Colab（T4/L4/A100）跑 Wan2.2 / LTX-Video / `ComfyUI-SeedVR2_VideoUpscaler` / 真实 GGUF `llama-server`（独占与共存切换、`KOMA_LLM_ONLY=1` 空闲关机）、多账号并行与断网 UUID 对账、真实 `ccu-info` 采样与预算熔断停机；真实 Kaggle 配额与关机；真实 Cloudflare Workers + D1 + R2 + KV + DO 部署与 Range 播放；真实通知渠道端到端推送；Docker / macOS / Termux / Android APK 真机与 GitHub Pages / Actions 实跑。
- **Gate C**：安装并运行 `gitleaks`（分 Git 历史与交付源码集扫描，保持 `.gitleaks.toml` 仅放行精确无害 fixture）、确认工作区无残留临时文件、按模块整理清晰提交后再进入发布流程。
