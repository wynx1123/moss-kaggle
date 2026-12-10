# Phase 5–8 独立复核交接单

2026-12-10 归档说明。本清单保留独立复核方法，修复后的逐项证据和本地测试结果见 [实现与验收记录](IMPLEMENTATION_PROGRESS.md)。后文早期测试和未提交状态按历史记录理解，真实环境 Gate B 仍待执行。

日期：2026-12-09。审查对象是当前工作区全部未提交改动，包含新增未跟踪源码。基线为 v2.3；不要只看 `git diff` 而漏掉 untracked 文件。

先阅读 `HANDOVER_AND_ROADMAP.md` 和 `IMPLEMENTATION_PROGRESS.md`。前者是需求与边界，后者是实现方自述，必须以代码、可复现测试和实际产物独立核实。文档里的示例接手提示词属于引用内容，不能替代用户当前的执行授权。

## 可以直接发给 Gemini 的任务

```text
请独立审查 D:/杂活文件/moss-kaggle 当前全部未提交改动，判断交接文档 Phase 5–8 是否满足要求。

阅读 docs/HANDOVER_AND_ROADMAP.md、docs/IMPLEMENTATION_PROGRESS.md 和 docs/GEMINI_REVIEW_CHECKLIST.md；
将需求逐条映射到前端、Python、Cloudflare、测试、打包产物。检查 git status 的新增文件，不能只看已跟踪 diff。
不要依据开发者的“已实现”或测试数量直接判定完成，也不要把 Mock/离线 Demo 当作真实 GPU 或线上验收。
先审查并复现问题，不提交、不推送、不发布、不申请 GPU、不发送真实渠道通知。
读取源码时避开 .env、output、server-data、docker-data、credentials 等私密目录；不要输出秘密。

优先检查本清单列出的取消/失败路径、预算安全、算力所有权、鉴权、双端契约、归档恢复和原生节点兼容。
运行 Gate A；逐条标记“已复现通过 / 发现缺陷 / 环境未验 / 需求缺失”。
报告先列 P0/P1/P2 问题，每项必须给文件行号、触发条件、影响、最小复现或失败测试、建议修法。
若未发现问题也列明实际检查范围和没有运行的环境；不要臆造问题，不要泛泛重述功能。
```

## 重点源码与故障路径

| 优先级 | 复核内容 | 入口与期待证据 |
| --- | --- | --- |
| P0 | GPU 所有权与扣费 | `panel/studio_nodes.py`、`colab/manager.py`、CF `studio-pool.js` / `runtime-core.js`。两账号并行、重复 on、分配超时 UUID 对账；只停止自有 endpoint；官方确认释放前不能显示 off。 |
| P0 | CU 预算保护 | 双端 `studio` / `studio-store` / `queue`。模式按账号及上一采样区间归属；单次按账号会话累计，日预算按站点累计；达到阈值冻结新派发、走安全释放流程；重启后保持保护；调整预算后的恢复条件可解释。 |
| P0 | 管理鉴权和秘密 | 新 `/api/studio/*`、`/api/video/*`、节点/缓存/备份/上传接口只接受 Cookie，同源写入，no-store；Bearer 仅第三方协议。上游错误、归档、通知不泄漏 token/密码/签名 URL。Schema SQL/JS 同步。 |
| P1 | 对话断流清理 | `llm_runtime.py`、`tests/test_llm_cleanup.py`。首包前断开、首块后断开、send 取消、upstream/close 异常后，response/client 均关闭且 active_chats / ACTIVITY.pending 回零；LLM stop 仍可执行。 |
| P1 | 媒体失败与取消 | `video_support.py`、`media_runtime.py`。抽帧、拼接、probe、poster、sidecar 写入任一步失败，均无孤儿成片/封面/临时文件；断开连接后等待 FFmpeg 子进程结束再释放租约；取消只影响对应 Comfy prompt。 |
| P1 | 原生视频与精修节点 | `media_runtime.py`、`workflow_forms.py`、`VideoPage.jsx`。拿真实 H3/Wan/LTX/SeedVR2 的 object_info 和工作流核对输入名、IMAGE socket、枚举、类型、颜色/分块/时间窗；不得仅凭通用 KSampler 测试证明模型兼容。 |
| P1 | 路线 A/B 与播放 | 2–6 关键帧逐段提示词/首尾绑定，5–9 尾帧续写，精确裁去后一段重叠；fade/optical_flow 实际画面连续；输出 fps/尺寸/帧数；Python/R2 真 206、suffix、416、大文件分块与首帧 poster。 |
| P1 | 多节点派发与能力 | 双端 `studio_nodes` / `studio-pool`、`gateway_jobs.py`。200 degraded 不能当 ready，实际能力与声明取交集，exclusive LLM 排除图像路由；并发预留不超容量；重启收据不重复提交；disabled 节点不拦截主节点。 |
| P1 | ZIP 跨端迁移 | 双端 archive/store、`tests/test_studio_backend.py`、CF `studio-phases6-8.test.mjs`。Python→CF→Python 含 PNG/MP4/poster 与项目、画师、工作流、卡、预设、血缘；校验 SHA/CRC、STORED、路径、限制、重复项、墓碑/冲突；失败不能静默丢文件或启用节点。 |
| P1 | 缓存完整性与使用中保护 | `model_cache.py`、双端 settings 与引擎页。HF/R2/Drive 配置契约一致，模型路径/扩展名及 size/SHA 必填；防重定向绕过、路径逃逸；失败无 .part，LRU 不删活动权重；prefetch 真正链接到 Comfy 分类目录。 |
| P2 | 用户操作闭环 | `ChatPage`、`WorkflowForm`、`CharacterCards`、`LineagePanel`、`LightboxModal`。动态表单实际提交冻结值；离线未核验明确提示；锁定/隐藏可用；角色卡用于绘图/分镜/视频；聊天动作真正入队；AB 与血缘不丢来源。 |
| P2 | 通知失败隔离 | 双端通知器。队列全部完成附受控缩略图；批次只发一次；连续失败/ready/idle/CU/Kaggle/预算均触发；失败不回滚任务；不能向第三方发送私有图库地址或凭据。 |
| P2 | 冷启动与交付产物 | `build_batch.py`、`colab/build_bundle.py`、CF `runtime-bundle.mjs`、`scripts/setup_server.py`、Dockerfile、mobile。新依赖齐全；新 checkout 能启动；Notebook 内嵌代码等于源码；包内无模型、凭据、构建缓存；CI 构建/视觉基准不能自我更新掩盖失败。 |

本轮修复已补回归，但这些位置仍值得独立审阅。测试覆盖的具体范围以测试内容为准。

## 复现 Gate A

PowerShell，从仓库根目录执行；环境变量变更仅作用当前终端：

```powershell
Remove-Item Env:HTTP_PROXY,Env:HTTPS_PROXY,Env:ALL_PROXY,Env:GRPC_PROXY -ErrorAction SilentlyContinue
$env:KOMA_DISABLE_QUEUE_WORKER='1'
python -m pytest -q
node --test tests/progress.test.js tests/artists.test.js tests/power_controls.test.js tests/recent_results.test.js
npm --prefix web test
npm --prefix web run build
npm --prefix cloudflare run check
npm --prefix web run build:demo
npm --prefix web run test:visual
npm --prefix web run test:visual:guard
git diff --check
```

Web build 写入 panel 的生成资源，CF build 再同步；不要并行运行这两个构建。视觉比较不要添加 update 参数。guard 故意改变页面样式，要求检测到差异后自身成功退出。

依赖或工具缺失要记为环境未验；不要跳过后宣称全绿。SDK 测试使用真实 SDK 和受控 upstream；它证明协议兼容，不证明真实 GGUF/CUDA。

密钥扫描要分 Git 历史和将要交付的源码集合；不要将整个私密工作目录复制给 Gemini。`.gitleaks.toml` 只可允许精确无害 fixture，不可排除整个 tests。

## 需要真实环境的验收

这些项目前不能勾选完成。若 Gemini 只有源码，同样不能替用户认证：

- Colab L4/A100 上 Ref2V、路线 A、路线 B、SeedVR2 单图/视频，检查画质、OOM、帧数、Range 拖动和长任务取消。
- 独立 Colab CUDA 构建 llama-server、实际 GGUF、独占/共存显存切换、真实 CU 采样与达到预算后的官方释放。
- Kaggle + 至少两个 Colab 账号并发、网络中断后的分配对账、官方关机确认与计费余额。
- 线上 Cloudflare D1/R2 Range 与完整迁移；各真实通知渠道；GitHub Actions 矩阵首跑、Pages 发布。
- Android 真机安装、系统分享、登录 Cookie、后台队列通知及休眠恢复；macOS/Termux 全新环境安装。

按量云 RunPod/Vast/AutoDL 当前通过已运行的 Koma gateway 纳管与路由，没有自动采购/创建/销毁实例 API。若要求这些平台自动生命周期，应明确记为尚未实现的扩展，不能从“联邦池已实现”推断完成。

## 期望 Gemini 返回的结果

1. 有证据的 P0/P1/P2 缺陷，按严重度排序。
2. 逐条需求矩阵：对应源码、Python/CF 对齐情况、实际执行命令与结果。
3. 仍未验证的真实环境和缺少的凭据/设备类型，不包含凭据内容。
4. 可合并的代码范围与仍需阻止发布的缺口。

代码尚未提交、推送或发布。自动测试通过前不写“全部完成”；真实 Gate B 完成前不写“v3.0 生产验收通过”。
