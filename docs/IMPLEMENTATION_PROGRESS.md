# Phase 5–8 实现与验收记录

更新日期：2026-12-10。本文逐项对应 HANDOVER_AND_ROADMAP.md 第五节。当前状态以“修复收尾与最终本地验收”一节为准。代码实现、可重复的自动测试和真实 GPU / 平台验收分别记录。真实环境 Gate B 保持待验收，v3.0 生产验收尚未通过。

## 2026-12-10 修复收尾与最终本地验收

本轮补齐源码复核发现的剩余路径，完成本地 Gate A。下表给出逐项入口与自动化证据，文件行号以本轮提交版本为准。早先的失败结果保留在后文作为历史记录。

| 项目 | 修复入口 | 回归测试及复核结果 |
|---|---|---|
| P0-1 | cloudflare/src/standalone/runtime-core.js:379、:538 | `P0-1 auto queue preserves allocation UUID after POST` 的 502 / 503 / 504 / disconnect 四项通过，原 UUID 与 allocation_started 保留 |
| P0-2 | cloudflare/src/standalone/runtime-core.js:127、:136、:345 | `P0-2 managed sampling uses bound account before boot and after rebind` 通过。同账号聚合测试使用真实账号库创建的记录后通过 |
| P0-3 | workflow_forms.py:35、koma_api.py:726、web/src/studioUtils.js:33、panel/studio.py:1413 | `test_p0_3_placeholder_fields_are_not_form_defaults`、`test_p0_3_generation_overrides_precede_prompt_seed_and_lora`、`P0-3 untouched workflow forms submit only explicit overrides` 通过 |
| P1-1 | panel/studio.py:1485、cloudflare/src/standalone/queue.js:6 | `test_p1_1_llm_only_node_does_not_intercept_primary`、`P1-1 LLM-only pool falls back to primary image and video and auto start` 通过 |
| P1-2 | koma_api.py:1386、:1506、:1568、panel/studio.py:680、CF runtime-core.js:505 | `test_p1_2_exclusive_health_and_llm_only_idle_shutdown`、`test_p1_2_health_node_reads_actual_vram`、新增 `P1-2 ready exclusive LLM activity is sampled as llm` 通过 |
| P1-3 | media_runtime.py:63、:441、:510，双端 video constraints 与共享 fixture | `test_p1_3_native_image_sockets`、`test_p1_3_native_seedvr2_route_converts_scale`、`test_p1_3_optional_seed_controls_and_tail_default` 通过。共享向量增加六种颜色的显式参数完整相等断言，三端全量通过 |
| P1-4 | media_runtime.py:419、panel/queue_store.py:134、CF media-jobs.js、VideoPage.jsx:153 | `test_p1_4_media_loras_are_validated`、`test_p1_4_runtime_applies_loras`、Web / CF `P1-4` 回归通过。界面可移除及清空 LoRA |
| P1-5 | model_cache.py:118、:248、StudioEngine.jsx 下载表单 | `test_p1_5_download_without_size_uses_capacity`、`test_p1_5_download_capacity_bounds_headers_and_stream` 通过 |
| P1-6 | cloudflare/src/standalone/video.js:80、:93、:101 | `real DO media queue stages R2 input, submits once, caches generated video and WebP poster, and proxies extract/stitch` 通过，验证两种时间戳名称、尾帧、光流与 parent_id |
| P1-7 | panel/studio.py:1007、llm_runtime.py 的 ChatStreamResponse | `test_p1_7_chat_cleans_all_resources` 五类清理回归通过 |
| P1-8 | panel/studio.py:465、:1181、:1311、CF media-storage.js 的 videoPosterResponse | 默认 `Python exported ZIP restores media and usage in a real Worker` 通过，视频与封面 200，双向回迁且视频解码为 5 帧。`test_p1_8_cross_provider_name_collision_is_atomic`、`test_p1_8_restore_conflict_and_secret_lifecycle` 通过。新增通知 configured 契约与仅清除被覆盖密钥两项先失败后通过 |
| P1-9 | panel/studio.py:899、panel/colab_control.py:52、panel/studio_nodes.py:196、colab/manager.py:337、CF studio.js:227 | 双端预算修改重算、关机清零回归通过。新增 `test_p1_9_managed_supervisor_exits_after_confirmed_release`、`test_p1_9_confirmed_off_snapshot_stays_off_and_reaps_worker`、`test_p1_9_off_node_leaves_polling_until_new_durable_intent` 先复现后通过。兼容 power=None 的原生命周期测试通过 |
| P2-1 | cloudflare/src/standalone/studio.js:60、:75、runtime-core.js 启动配置 | `P2-1 managed node model_dataset is validated, persisted, and frozen into startup config` 通过 |
| P2-2 | panel/queue_store.py:415、CF queue.js 入队冻结 | `test_p2_2_named_image_workflows_freeze_server_bundle_and_reject_client_bundle`、CF `P2-2 queue merges saved workflow values, enforces locks, and rejects forged named bundles` 通过 |
| P2-3 | cloudflare/src/standalone/queue.js 的原子 running 占有及收据对账、studio-pool.js 的响应状态处理 | 明确 422 拒绝释放预留并标失败。502 / 503 / 504 / 断网 / 无效 JSON 五项保留所有权；404 收据只允许原节点原 ID 重试。新增七项与原并发回归均通过，修复前观察到重复 POST 及两单槽节点运行 3 个任务 |
| P2-4 | panel/panel.py:1628、panel/queue_store.py:440 | `test_p2_4_federation_claim_uses_all_declared_node_slots` 通过，多节点并发领取超过 2 项，单主节点维持原上限 |
| 平台范围 | 本文及 docs/DEPLOYMENT.md | RunPod / Vast.ai / AutoDL 明确为已运行外部 API 节点纳管，自动拉起及销毁属于后续扩展 |

### Gate A 实测

每个执行终端清除代理并设置 `KOMA_DISABLE_QUEUE_WORKER=1`。Web build 与 Cloudflare check 串行执行。首次视觉比较发现颜色标签大小写差异，恢复 Wavelet 显示标签后重新完成 Web 单测、两端构建、CF 全量、Demo 与视觉检查。

| 检查 | 最终结果 |
|---|---|
| Python 全量 | **819 passed, 4 skipped, 0 failed**，73.40 秒，10 个已有弃用警告 |
| 根 Node 四项脚本套件 | **23 passed, 0 failed** |
| Web 全量单测 | **49 passed, 0 failed** |
| Web build → Cloudflare check | 串行成功，CF **126 passed, 0 skipped, 0 failed**，26 个 UI 文件同步及 Wrangler dry-run 通过 |
| build:demo | 通过 |
| test:visual | **34 passed**，37.5 秒 |
| test:visual:guard | 检出故意扰动的 **185432** 个像素，外层命令退出码 0 |
| Notebook | 14 个内嵌模块与规范化换行后的源码文本完整相等，包括末尾换行，0 差异 |
| Colab 清单 | `source_files()` 与 source-files.json 的 425 个路径完全一致，0 差异 |
| Cloudflare schema | schema.sql 与 SCHEMA_SQL 当前原始文本严格相同，0 差异，新增末尾换行测试通过 |
| 前端同步产物 | panel 与 Cloudflare 的 studio-app.js / studio-app.css 字节完全相同 |
| 跨端 ZIP | 默认双向执行，Python 真实缓存与 ZIP → Miniflare Worker → Python，视频和封面 200，视频帧数及媒体摘要保持一致 |
| 视觉基准 | 未更新基准截图，未放宽比较阈值 |

Windows 的四项既有跳过为 POSIX 进程组一项及符号链接权限三项。本机尝试 Ubuntu WSL 补跑，启动因 `HCS_E_HYPERV_NOT_INSTALLED` 失败。四项仍待具备对应能力的环境执行，已配置的 Linux CI 矩阵负责覆盖。默认跨端 ZIP 回归无跳过。

### Gate C 与备份范围

环境未找到 gitleaks，使用高置信密钥格式正则与静态赋值熵检查交付源码，并扫描 Git 历史公开源码 blob。扫描覆盖 425 个交付文件，其中 340 个文本文件，以及 816 个历史文本 blob。历史扫描零命中。交付源码 10 处静态赋值命中逐项确认属于开发占位值或受控测试常量，未发现未解释的密钥。`.gitleaks.toml` 保留精确匹配的无害 fixture 白名单，无整目录排除。

当前及历史 Git 路径均未发现 output / server-data / docker-data / credentials / 私密 .env 等交付文件。前端生成的 panel/studio-app.js 与 CSS 是项目既有交付产物，已按源码构建同步。临时视觉诊断写入系统临时目录。复核交接单与清单保留为历史审查证据，并指向本节结果。

提交前暂存区共 224 个变更文件，其中 162 个文本文件完成高置信正则扫描，未发现私密路径、构建缓存或密钥命中。`git diff --cached --check` 通过，新增文件中的三处空白问题已清理。

CI 的 Python 与 JavaScript 作业均补齐默认跨运行时测试需要的 Python / Node 依赖。当前分支为 `codex/phase5-video-preflight`，GitHub 远程为 `wynx1123/moss-kaggle`。提交和远程分支哈希以 Git 记录及最终交付回复为准，本地 Git bundle 备份在提交后创建并验证。真实 GPU、平台计费、线上部署、真实通知及设备 Gate B 仍待执行。

新增修复的失败复现与通过结果保留在本聊天的执行记录。更早一轮的完整“修复前失败”过程无法从现存历史恢复，前述每项已有回归已在最终全量套件中重新运行。

## 2026-12-10 修复前源码复核（历史记录）

本次重新读取 Gemini 缺陷交接单、相关 Python / Cloudflare / Web 控制流和回归测试，并实际重跑下列测试。当前处于修复与回归收敛阶段，Gate A 尚未通过。后文 2026-12-09 的测试数字属于历史结果。

### 本次执行结果

执行前清除了 HTTP_PROXY、HTTPS_PROXY、ALL_PROXY、GRPC_PROXY，并设置 KOMA_DISABLE_QUEUE_WORKER=1。

| 检查 | 本次结果 |
|---|---|
| Python 全量 `python -m pytest -q -rs` | **788 passed, 13 failed, 4 skipped**，74.89 秒。跳过项为 POSIX 进程组 1 项和 Windows 符号链接权限 3 项 |
| Python 定向，review_regressions / studio_backend / model_cache / media_runtime / batch_runtime | **88 passed, 2 failed**。失败为通知备份 configured 字段契约及 Notebook 内嵌源码过期 |
| Cloudflare，runtime / studio-phases6-8 / phase5-video 三个测试文件 | **67 passed, 4 failed, 0 skipped** |
| Cloudflare 并发预留失败单独复跑 | 再次失败，两个单槽节点出现 3 个 running 任务，预期为 2 |
| Web 全量单测 `npm --prefix web test` | **47 passed, 2 failed, 0 skipped** |
| 根 Node 四个共享脚本测试 | **23 passed, 0 failed** |
| `git diff --check`，本节写入前 | 退出码 0，存在 LF / CRLF 提示 |

Python 13 项失败分别来自 Notebook 同步 1 项、ColabControl 兼容路径 2 项、SeedVR2 预检与 golden 契约 9 项、通知备份字段契约 1 项。ColabControl.snapshot 新增 self.power.snapshot 调用，已有生命周期测试传入 power=None 后抛 AttributeError。需核对支持的调用契约并补齐实现及真实形状测试。

Cloudflare 4 项失败包含 SeedVR2 预检与共享向量 2 项、并发预留 1 项、同账号 CU 模式聚合 1 项。最后一项测试直接设置不存在于账号库的 account_id，新版按绑定账号取凭据时返回 404，需要按实际账号库 schema 构建测试并验证聚合行为。

Web 2 项失败均与 SeedVR2 旧默认字段和旧颜色枚举预期有关。需将共享契约完整迁移到可选参数语义并保留严格断言。

本次未执行 Web build、Cloudflare check 的构建与 dry-run 部分、Demo build、视觉测试、视觉 guard 和 Gate C 密钥扫描。当前无法记为 Gate A / Gate C 全绿。

### Gemini 缺陷逐项核对

| 编号 | 源码与本次证据 | 当前状态 |
|---|---|---|
| P0-1 | runtime-core 保留不确定分配 UUID，502/503/504/断网四个新增回归通过 | 本地目标路径通过，生产平台仍属 Gate B |
| P0-2 | 托管节点按绑定账号取凭据，换绑及 finishOff 清 start_config / boot_at，新增回归通过 | 本地目标路径通过，同账号聚合旧测试仍需修复并复验 |
| P0-3 | 前端使用显式 overrides，跳过占位符，在替换 / autopatch / LoRA 前应用普通值，锁定值在后应用，Python / Web 新增回归通过 | 本地目标路径通过，Notebook 尚未同步 |
| P1-1 | uses_pool / usesPool 按任务能力判断，Python / CF 的 LLM-only 节点回退主 GPU 回归通过 | 本地目标路径通过 |
| P1-2 | health / activity / LLM-only 空闲关机及 vram_total_gb 处理已修改，Python 定向回归通过，CF 模式读取已存在 | 主要实现已有，仍需补足 CF 活跃对话触发采样的专项证据 |
| P1-3 | 原生节点 schema fixture 附来源与摘要，IMAGE 推断、短边换算、可选控制及 overlap 回落已有，新增回归通过 | 共享 golden 和旧预检测试未完成同步，仍有失败 |
| P1-4 | Python / CF 接受并校验 LoRA，GPU 调用 apply_lora_overrides，VideoPage 展示并允许清空，新增三端相关回归通过 | 本地目标路径通过 |
| P1-5 | 缺省大小取 min(50 GiB, max_bytes)，流和响应头限制已有，UI 提供可选大小，3 个新增缓存回归通过 | 本地目标路径通过 |
| P1-6 | timestamps_sec / timestamps、尾帧、光流别名、parent_id 已处理，真实 Worker / DO 抽帧拼接测试通过 | 本地目标路径通过 |
| P1-7 | ChatStreamResponse 外层清理、BaseException 路径、独立关闭 response/client 已实现，五类异常清理回归通过 | 本地目标路径通过 |
| P1-8 | 默认跨端迁移已执行，Python 真实 _cache_media_results 导出 ZIP，真实 Worker 验证视频和封面 HTTP 200，再回迁 Python 通过，冲突与密钥生命周期新增回归通过 | 核心路径通过，旧通知 configured 字段契约仍失败 |
| P1-9 | 双端预算修改重算及关机清 boot_at 的新增回归通过，已限制会话起点使用活跃状态 | 部分完成。已启动 supervisor 的 supervise() 仍无限每 5 秒循环，StudioNodes.tick 仍遍历 off 托管节点，关机退出与轮询收敛未完成 |
| P2-1 | model_dataset 验证、存储和启动映射已有，CF 新增回归通过 | 本地目标路径通过 |
| P2-2 | 命名工作流由服务端冻结，双端拒绝伪造 bundle，CF 合并表单并校验锁定，新增回归通过 | 本地目标路径通过 |
| P2-3 | 新回归验证 503 后释放节点预留，但 queue catch 在 submitGeneration 抛异常时一律清 assigned_node_id / do_job_id | 修法仍有缺陷。503 / 断网存在上游已接收的情况，原有不确定提交所有权回归稳定失败，须保留归属并对账 |
| P2-4 | Python federation 模式移除 claim_next 上限 2，调度循环求节点槽位总数，新增 5 任务 claim 回归通过 | 本地 claim 路径通过，自动测试尚未证明全部真实节点并发派发 |
| 平台范围澄清 | 本文已有 RunPod / Vast / AutoDL 外部网关纳管说明 | DEPLOYMENT.md 尚缺三平台对应范围说明 |

### 产物同步与后续顺序

- Notebook 14 个内嵌模块逐个读取比较，9 个一致，5 个存在实质源码差异。过期模块为 koma_api.py、media_runtime.py、panel/video_constraints.py、model_cache.py、workflow_forms.py。比较忽略末尾空白后仍有差异。
- Colab source-files.json 相对 source_files() 缺少 docs/GEMINI_REVIEW_HANDOVER.md、tests/fixtures/native_media_nodes.json、tests/test_model_cache.py、tests/test_review_regressions.py，未发现多余条目。
- Cloudflare schema.sql / SCHEMA_SQL 在统一换行并 trim 后一致，原始文本严格比较仍有差异。
- “先补测试、修复前失败”的历史执行过程尚无法从现存记录完整恢复，现有通过结果仅证明当前版本对应路径通过。
- 下一步先补齐剩余 P1 路径、ColabControl / 备份字段契约和 SeedVR2 共享向量，再修复 P2-3 不确定提交所有权并复核其余 P2 项，之后同步全部产物并完成 Gate A。随后执行 Gate C 清洁与安全检查，整理提交并推送。
- 当前分支 codex/phase5-video-preflight，最新提交 e0c6286，修复仍未提交。真实 GPU、线上服务、通知渠道及设备 Gate B 保持未验，v3.0 生产验收尚未通过。

## 逐项核对

| 交接要求 | 实现与入口 | 验证与边界 |
|---|---|---|
| Phase 5：32 倍数、H3 5+17k、Wan 4k+1、原始 LTX 8k+1 | web/src/videoUtils.js、panel/video_constraints.py、双端 /api/video/validate | 同一 JSON 向量、类型/边界/舍入测试；低显存提示不承诺不会 OOM |
| Ref2V、2–6 关键帧路线 A、尾段 5–9 帧路线 B | 视频工坊、media_runtime.py；冻结工作流与语义绑定；按段执行再合片 | 实际 FastAPI + 模拟 ComfyUI + 真实 FFmpeg；真实 H3/Wan/LTX 生成未验收 |
| SeedVR2 单图/视频精修 | 精修页、灯箱入口；尺寸/倍率、颜色、降噪、分块、4n+1 时间窗 | 通过实际节点 schema 探测参数；请求的设置没有对应绑定时明确拒绝；真实模型精修未验收 |
| 抽帧与精确裁剪/淡化/光流拼接 | GPU /video/extract-frames、/video/stitch；面板同源管理 API | 真实 FFmpeg 验证两段各 5 帧裁后段 2 帧得到 8 帧；faststart；临时文件与取消清理 |
| 多媒体图库与 Range | PNG/MP4/WebM、poster、父作品、SQLite/D1 元数据、R2 与 Python 受控文件流 | 实际 HTTP 206、后缀范围、416、删除墓碑、视频导入、大小边界；视频单件上限 100 MiB |
| Phase 6：独立 llama-server | llm_runtime.py、colab/start_llm.py、colab/koma_llm.ipynb | 绑定 127.0.0.1:8090；固定版本 CUDA 源码构建、GGUF SHA256；真实子进程所有权/退出验证；CUDA 构建与真实模型未在 Colab 实测 |
| OpenAI 文本兼容接口 | 双端 /v1/chat/completions、合并 /v1/models，沿用 Bearer API Key | 官方 Python/JavaScript SDK 的普通请求、SSE 和模型列表已实际调用本地网关通过；上游为可控替身 |
| LLM 创作副驾驶 | 多会话 SQLite/D1、Markdown、系统预设、绘图/分镜/视频动作 | 浏览器离线交互与持久队列验证；Markdown 不执行任意 HTML |
| CU 分账与预算 | 官方 /tun/m/ccu-info 采样、usage_ledger、账号独立 Image/Video/LLM/Idle、日/周/月图表 | 余额差额归属于上一采样区间的模式；同账号并行按 Video > Image > LLM > Idle 优先级标记，属于近似归因，不是精确分摊；预算冻结派发并调用原安全停机流程；不接受浏览器伪造消费值 |
| Windows/macOS/Termux 启动 | scripts/launch_windows.bat、launch_macos.command、install_termux.sh | 自动 venv、依赖、首次密码与浏览器；本地 Windows dry-run；其他系统干净环境待 CI/设备验证 |
| Android APK | mobile/ Capacitor + 原生多服务器、图片分享、队列前台通知 | 实际 assembleDebug 和 apksigner verify 通过；开发 APK 在 output/android/；真机安装与后台验收未执行 |
| 静态 Demo | VITE_DEMO_MODE=1、内置样例与本地 API、build:demo、GitHub Pages workflow | 真实浏览器无外部请求、无 JS 错误、视频可解码；工作流已配置但未发布 |
| Phase 7：动态节点表单 | /api/studio/workflow-form；GPU 实际 object_info，分组、枚举/范围、隐藏/锁定 | 保存冻结 bundle，连接输入不可作为标量改写；离线明确标记未核验，在线实际 schema 校验 |
| 作品演化与 AB | parent_id/operation、/api/studio/lineage、灯箱血缘树和卷帘 | 绘图/蒙版/精修/视频入队保存来源；浏览器多代作品树和 AB 交互测试 |
| 角色卡一致性 | 参考图、核心外观、LoRA 组合、负向词；绘图/分镜/Ref2V 一键应用 | SQLite/D1 持久化、离线 Demo 和实际交互；输出人物一致性取决于模型与工作流 |
| Drive/R2/HF 模型缓存 | model_cache.py；摘要校验、启动预取、Comfy 模型链接、LRU/磁盘水位 | 已挂载 Drive、本地小权重预取/复用/链接/清理测试；R2 为 HTTPS 下载源；Drive 交互挂载由 Colab 用户授权 |
| Phase 8：多节点算力池 | 节点标签/显存/负载/成本路由、并发预留、持久作业幂等收据 | 外部 Koma 网关实际并发协议测试；Kaggle、多个独立 Colab 与本地/云端点可纳管 |
| 多 Colab 生命周期 | 每节点账号、会话、网关密钥、分配 UUID、endpoint、部署目录和状态独立 | 双账号/双节点并行测试、重复 on 不重复申请、停止仅处理 owned endpoint、官方确认后 off；真实多卡未验收 |
| 按量云显卡 | external 节点连接已运行 Koma 网关的 RunPod/Vast/AutoDL/本地 GPU | 已实现统一接入和路由；不自动采购、创建或销毁这些平台的计费实例 |
| 通知中心 | Telegram、Discord、Bark、ntfy、飞书、钉钉、自定义 webhook | 队列完成/失败、连续失败、GPU ready、空闲释放、CU/Kaggle 余量、预算；受控本地缩略图附件，不公开鉴权 URL |
| 无密钥整站备份迁移 | JSON 元数据与 ZIP 全媒体；项目、画师、工作流、角色卡、预设、血缘 | Python ↔ CF 实际 ZIP 互导；摘要/CRC/路径/墓碑/冲突校验；500 MiB / 5000 媒体；凭据不导出，导入节点默认禁用 |
| CI/CD 与视觉回归 | .github/workflows/ci.yml、demo-pages.yml、封装构建与密钥扫描 | Python/Node 多系统矩阵、Miniflare/dry-run、32 张像素基准、故意扰动检出；远端 Actions 首跑待推送 |

## 使用新功能

先按 README 启动任一部署形态。在绘图台顶部切换图像、视频、精修或对话，主导航继续保留队列、工作流、图库和 GPU 引擎。

视频/SeedVR2 使用导入的 ComfyUI API 工作流；先在工作流页核验并安装真实依赖，再在视频/精修页选择。能力探测显示实际可用节点、模型与 FFmpeg。自动推导的语义不满足自定义图时，可在高级绑定设置指定 node_id/input。不要把 H3 profile 用于不符此帧数学约束的其他模型版本。

独立 Colab LLM 不需要安装图像模型数据集：先运行 python colab/build_bundle.py，将源码包上传到 colab/koma_llm.ipynb，按单元格填写 GGUF 来源及 SHA256。也可在现有 GPU 网关安装 llama-server 后通过工作台管理它；独占模式先等待 ComfyUI 任务完成、卸载模型，再占用显存。停止只处理本管理器创建的子进程。

GPU 引擎 → 工作台管理中可设置模型、预算、Drive/R2/HF 缓存、节点、通知和备份。多 Colab 节点先在账号库授权，再添加“由工作台管理”节点并绑定账号；运行期间禁止改绑或删除。外部节点需要自行启动 Koma GPU 网关并设置 KOMA_ENABLE_JOBS=1；只填写不含内嵌凭据的服务地址，访问令牌单独保存。

模型来源必须包含 source、name/filename 和 sha256。下载大小上限 size 可选，未指定时取 50 GiB 与当前缓存容量的较小值，下载期间继续校验响应头和实际字节数。HF 还需 repo，R2 需 HTTPS url，Drive 需已挂载的 drive_root。可用 target 如 loras/character.safetensors、controlnet/model.safetensors 将缓存链接到 ComfyUI 分类目录。没有 SHA256 的下载不执行。

整站 ZIP 包含作品原文件及视频封面；JSON 仅包含元数据。两种包都剥离凭据和带密钥的 URL。恢复不会启用节点、恢复 OAuth 或自动开 GPU；应重新配置访问密钥。原站删除墓碑会阻止旧备份复活已删作品，同名不同内容会返回冲突。

预算的每日上限按全站 UTC 自然日汇总（北京时间 08:00 换日），单次上限按账号的当前运行时会话汇总。同账号多个节点的 CU 只有账号余额可供采样，按模式优先级近似归因。熔断状态持久保存，修改预算后按最新账本重算，仍超限时继续保持熔断。提高阈值至满足恢复条件或关闭保护后才解除，普通设置保存继续保留保护。

## 验收命令

    $env:KOMA_DISABLE_QUEUE_WORKER='1'
    Remove-Item Env:HTTP_PROXY,Env:HTTPS_PROXY,Env:ALL_PROXY,Env:GRPC_PROXY -ErrorAction SilentlyContinue
    python -m pytest -q
    node --test tests/progress.test.js tests/artists.test.js tests/power_controls.test.js tests/recent_results.test.js
    npm --prefix web test
    npm --prefix web run build
    npm --prefix cloudflare run check
    npm --prefix web run build:demo
    npm --prefix web run test:visual
    npm --prefix web run test:visual:guard

最终执行结果会在本节记录，未执行的检查不能由已有代码或 Mock 通过替代。真实账号/GPU、线上部署、GitHub Actions、Android 真机、macOS/Termux 干净环境仍须保留交接文档 Gate B 的验收记录。

## 本轮最终验证

以下结果来自 2026-12-09 当前工作区，测试前清除了代理变量，并设置了 `KOMA_DISABLE_QUEUE_WORKER=1`。

| 验证 | 实际结果 |
|---|---|
| Python 全量 | `770 passed, 5 skipped, 0 failed`；10 个 FastAPI/WebSocket 弃用警告 |
| Panel 共享脚本 | `23 passed, 0 failed` |
| Web 单测 | `46 passed, 0 failed` |
| Web 生产构建 | `npm --prefix web run build` 通过 |
| 静态 Demo 构建 | `npm --prefix web run build:demo` 通过 |
| Playwright 桌面/手机视觉 | `34 passed` |
| 视觉 guard | 外层命令退出码 0，并检测到故意扰动的 `185432` 像素差异 |
| Cloudflare 检查 | `105 passed, 0 failed, 1 optional skipped`；资源同步和 `wrangler deploy --dry-run` 通过 |
| 交付源码 Gitleaks | 422 个 Git 已跟踪及未跟踪交付源码文件扫描，`0 leaks` |
| Git 空白检查 | `git diff --check` 通过；仅有换行格式提示 |
| 跨运行时归档互导 | 使用刷新后的 Python/Cloudflare ZIP fixture 独立互导通过，覆盖 PNG、MP4、poster、项目、工作流、角色卡、画师、血缘和用量 |

Cloudflare 测试中的 Python 归档导入仍是 1 项 optional skip，因为测试进程默认不提供跨运行时 fixture。上表的跨运行时互导是单独使用刷新 fixture 完成的实测，不能把 optional skip 记成自动化测试通过。

当前工作区仍包含未提交和未跟踪实现文件，因此 Gate C 的 Git clean tree 项目保持未验收。源码秘密扫描已经通过，但这不替代提交前的工作区清理。

## 未完成的真实验收

- Ref2V → MP4 入库 → Range 拖动 → 续写 → 精确拼接；路线 A 多关键帧与 SeedVR2 单图/视频，在真实 L4/A100 上检查画质、帧数、显存和长任务取消。
- 独立 Colab CUDA llama-server 构建、真实 GGUF、独占/共存显存以及账号 CU 实际采样与预算释放。
- Kaggle 与至少两个 Colab 账号同时在线出图，验证平台所有权、心跳、断网分配对账和官方释放确认。
- Cloudflare 线上 R2 Range、完整整站迁移、真实通知渠道和 Actions 首次运行。
- Android 真机分享/通知/休眠，macOS 与 Termux 全新安装环境。

这些验收未执行前，不把 v2.4–v3.0 标为生产发布完成。

独立复核请按[贡献指南](../CONTRIBUTING.md)与 [CI 和视觉测试说明](CI_AND_VISUAL_TESTS.md)验证。早期 Gemini 复核清单保留在开发仓库中。
