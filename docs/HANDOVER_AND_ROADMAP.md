# Koma Studio（画格工坊）工程交接书、验收标准与后续演进总蓝图（v2.3 → v3.0）

> **交接对象**：后续维护工程师 & **ChatGPT / Codex 等 AI 编程助手**  
> **仓库地址**：`https://github.com/wynx1123/moss-kaggle`（默认分支 `main`）  
> **当前基线版本**：`v2.3`（Phase 1–4 已全部落地，基线提交 `61deb83`）  
> **交接日期**：2026-12-09  
> [Phase 5–8 实现与验收记录](IMPLEMENTATION_PROGRESS.md)列出了尚未完成的真实平台验收。复核步骤见 [CI 和视觉测试说明](CI_AND_VISUAL_TESTS.md)。

---

## 一、项目现状快照（v2.3 基线）

**Koma Studio（画格工坊）** 是一个支持 **Kaggle + Google Colab 双算力**、兼容 **Python 自建服务器 / Docker 容器 / 独立 Cloudflare Workers 三形态部署** 的个人 AI 影像暗房与创作工作台。

### 1. 已完成里程碑（Phase 1 – Phase 4）

| 阶段 | 版本 | 核心交付能力 | 关键提交 | 状态 |
| :--- | :---: | :--- | :---: | :---: |
| **Phase 1** | `v2.0` | React 19 + Vite 6 现代工作台（`web/` 单一源码构建到 `panel/` 与 `cloudflare/dist/`）、5 大视图（绘图台/队列/工作流/图库/引擎）、PWA、MOSS Base/SFT 参数防呆、MOSS 坐标排版器、Markdown 分镜批量解析器、全局悬浮 SSE 进度条 | `93ea91c` | ✅ 已完成 |
| **Phase 2** | `v2.1` | `img2img` 图生图、在线涂鸦蒙版 `inpaint`、OpenAI `/v1/images/edits`、ComfyUI LiteGraph UI-JSON 自动转 API-JSON、多 LoRA 独立槽位与动态尾链串接 | `93ea91c` | ✅ 已完成 |
| **Phase 3** | `v2.2` | 项目文件夹（SQLite + D1）、三层渐进式媒体（WebP 缩略图/高清预览/原图 + HTTP 206 Range）、批量 ZIP（含 JSON 旁车）、拖拽/粘贴上传导入、**0-RTT/JSimages（Cloudflare R2 云端图库）** 同步/远程清理/多格式外链、黑川暗房/宣纸 UI 重构、Docker 多阶段容器化与全仓品牌重塑 | `93ea91c` / `497c84b` / `4c3554d` | ✅ 已完成 |
| **Live 运维加固** | `v2.2.x` | 单面板 Kaggle ↔ Colab 在线切换与页面内凭据管理、新版 Kaggle `KGAT_` Bearer Token 自动识别、禁止 `127.0.0.1` 回环回调、Kaggle 关机额度复核与 **0-GPU 占位一键撤销排队** | `8dc2042` / `3ccfd1e` / `ec7a628` | ✅ 已完成 |
| **Phase 4** | `v2.3` | **Web 内嵌 Google OAuth2 PKCE 向导 + 便携 `colab-credentials.json` 密码复验导出**、**无头 CLI `--no-keyring` 导出**、**Colab 多账号库（最多 12 个）与一键切换**、**多卡型（T4/L4/G4/V100/A100/H100）+ High-RAM (`shape=hm`)**、**显存下限防降级 + 自动排队抢卡**、**服务端持久化任务队列（SQLite + D1/DO）**、**双端口 ComfyUI 并发（8188+8189）** 与 **会话鉴权 `/comfy/` HTTP/WS 安全代理** | `5c37476` / `61deb83` | ✅ 已完成 |

### 2. v2.3 基线自动化测试（共 629 项全绿）

下表保留 v2.3 基线的历史结果。Phase 5–8 当前工作区的最终验证结果见 [Phase 5–8 实现与验收记录](IMPLEMENTATION_PROGRESS.md) 的“本轮最终验证”。

| 测试套件 | 运行命令 | 当前结果 |
| :--- | :--- | :--- |
| Python 后端 + 网关 + Colab 管理器 + Phase 4 | `python -m pytest -q`（测试时请清除代理变量，见第五节） | **514 passed, 4 skipped, 0 failed** |
| Cloudflare Workers（含真实 Miniflare DO/D1/R2/KV + `wrangler deploy --dry-run`） | `npm --prefix cloudflare run check` | **71 passed, 0 failed** + 干跑通过 |
| Panel 前端共享脚本 | `node --test tests/progress.test.js tests/artists.test.js tests/power_controls.test.js tests/recent_results.test.js` | **23 passed, 0 failed** |
| React Studio 前端逻辑 + 生产构建 | `npm --prefix web test && npm --prefix web run build` | **21 passed, 0 failed** + 构建通过 |

---

## 二、核心架构全景与关键源码地图

### 1. 系统拓扑（三形态统一架构）

```mermaid
flowchart LR
    WEB["web/ (React 19 + Vite 6 源码)"] -->|"npm --prefix web run build"| PANEL_ASSETS["panel/studio-app.{js,css} + index.html"]
    PANEL_ASSETS -->|"Python FastAPI 直出 + SHA256 koma_rev"| PY["Python 控制台 / Docker (panel/panel.py)"]
    PANEL_ASSETS -->|"cloudflare/scripts/build.mjs 同步"| CF["Cloudflare Workers (cloudflare/src/index.js)"]

    PY -->|"SQLite (gallery/artists/queue) + 本地 0600 凭据"| PY_STORE["data_dir/ (docker-data/)"]
    CF -->|"D1 + R2 + KV (AES-GCM) + Durable Objects"| CF_STORE["Cloudflare 边缘持久存储"]

    PY -->|"Kaggle CLI / Colab Supervisor (colab/manager.py)"| GPU["远端 GPU 运行时 (Kaggle / Colab)"]
    CF -->|"官方 REST SDK + 原生 workerd WebSocket"| GPU

    GPU --> GW["koma_api.py (Bearer 鉴权网关 + /comfy/ 代理)"]
    GW --> COMFY1["ComfyUI :8188"]
    GW -.->|"KOMA_DUAL_PORT=1"| COMFY2["ComfyUI :8189"]
```

### 2. 关键模块与文件地图

#### A. GPU 端网关与运行时（根目录 + `colab/`）
| 文件 | 职责 |
| :--- | :--- |
| `koma_api.py` | 运行在 GPU 机器上的 FastAPI 网关：OpenAI `/v1/images/{generations,edits}`、NovelAI `/ai/generate-image*`、SSE `/generate-stream`、双端口 ComfyUI 并发池（`COMFY_URLS`）、`/health`（含 GPU 型号/显存/并发数）、`/activity`、`/recent-results`、Bearer 鉴权 `/comfy/*` 与 `/comfy/ws` 反向代理 |
| `workflow_support.py` / `workflow_install.py` | ComfyUI LiteGraph UI-JSON ↔ API-JSON 自动转换、模型与 GitHub 节点依赖解析与安装 |
| `koma_power.py` / `koma_security.py` / `koma_progress.py` | 电源状态持久化、HMAC 签名挑战-响应证明、ComfyUI WebSocket 实时步数进度监听 |
| `colab/manager.py` | Python 端 Colab 生命周期守护进程：所有权防误删、分配心跳、`High-RAM (shape=hm)`、显存下限防降级自动释放、自动排队抢卡退避 |
| `colab/start_services.py` / `colab/deploy.py` | Colab VM 内拉起 ComfyUI（支持 `KOMA_DUAL_PORT=1` 双实例 `8188+8189`）、`koma_api` 与网关隧道 |
| `build_batch.py` | 生成 Kaggle Batch 启动 Notebook 与元数据 |

#### B. Python / Docker 控制台（`panel/` + `docker/` + `scripts/`）
| 文件 | 职责 |
| :--- | :--- |
| `panel/panel.py` | 主 FastAPI 控制台：Cookie 会话鉴权、防爆破限流、Kaggle/Colab 轮询与开关机、0-GPU 撤销排队、`/api/engine-setup*`、`/api/colab-oauth/*`、`/api/colab-accounts*`、`/api/queue*` 后台调度线程、`/api/gallery*`、`/api/cloud-gallery/*`、会话鉴权 `/comfy/*` & `/comfy/ws` 反向代理 |
| `panel/engine_setup.py` | 单面板引擎配置与私密凭据存储（`0600` 原子写入）、Colab 多账号库（`colab-accounts.json`）与自动迁移 |
| `panel/colab_oauth.py` | 纯 stdlib + `httpx` Google OAuth2 PKCE (`S256`) 远程授权码流程、`id_token` 邮箱解析、单次消费流存储 |
| `panel/queue_store.py` | SQLite WAL 持久化任务队列（`generation_queue` + `queue_meta`），支持并发控制与重启僵尸任务恢复 |
| `panel/gallery_library.py` / `panel/image_cache.py` / `panel/cloud_gallery.py` | 项目图库 SQLite、WebP 缩略图/预览缓存与 HTTP Range、JSimages/R2 云图库双通道鉴权同步 |
| `panel/colab_control.py` | Panel 侧管理 `colab/manager.py` 子进程（含 `stop_worker()` 热切换账号重启） |
| `docker/entrypoint.py` / `Dockerfile` / `docker-compose.yml` | 多阶段容器镜像构建与单/双面板自动探测入口 |
| `scripts/authorize_colab.py` | 无头零 keyring Google Colab OAuth2 PKCE 命令行导出工具（`--no-keyring`） |

#### C. Cloudflare Workers 独立部署（`cloudflare/`）
| 文件 | 职责 |
| :--- | :--- |
| `cloudflare/src/index.js` / `src/standalone/router.js` | Worker 主入口、双平台路由（`/koma`、`/koma-colab`）、Cookie/Bearer 鉴权边界、会话鉴权 `/comfy/*`（HTTP + 原生 WebSocket）代理 |
| `cloudflare/src/standalone/runtime.js` / `runtime-core.js` / `runtime-providers.js` | Durable Object `KomaRuntime` 状态机、Kaggle JSON SDK、Colab 官方 API（含 `shape=hm`、账号指纹缓存失效、显存防降级、自动排队抢卡 DO Alarm）、作业幂等收据 |
| `cloudflare/src/standalone/colab-oauth.js` / `setup.js` / `credentials.js` | Web Crypto PKCE + AES-GCM 加密 KV 流存储、Colab 多账号库、密码复验与 D1 防爆破、`/api/setup` & `/api/colab-accounts*` |
| `cloudflare/src/standalone/queue.js` | D1 持久化队列（`generation_queue` + `queue_meta`），自动同步/派发至 `KomaRuntime` Durable Object |
| `cloudflare/src/standalone/storage.js` / `schema.sql` / `schema.js` / `cloud_gallery.js` | D1 + R2 图库/项目/批量 ZIP/防复活墓碑/云图库（**注意：`schema.sql` 与 `schema.js` 必须永远保持完全一致！**） |
| `cloudflare/ui/setup.html` / `setup.js` | Cloudflare `/setup` 独立配置页（OAuth PKCE 向导、多账号切换、卡型/High-RAM/显存下限/自动抢卡/双端口） |

#### D. React Studio 前端（`web/`）
| 文件 | 职责 |
| :--- | :--- |
| `web/src/App.jsx` / `web/src/api.js` | 应用主壳层、全局状态、服务端持久化队列轮询同步、统一相对路径 API 客户端 |
| `web/src/pages/DrawPage.jsx` | 绘图台（txt2img/img2img/inpaint、MOSS Base/SFT、LoRA 槽位、排版器、分镜批量入队） |
| `web/src/pages/QueuePage.jsx` | 服务端持久化队列页（并发 `1×/2×` 切换、实时进度、取消、重跑、快照详情与复用） |
| `web/src/pages/WorkflowsPage.jsx` | 工作流导入/导出、依赖核验与在线安装 |
| `web/src/pages/GalleryPage.jsx` + `components/LightboxModal.jsx` + `CloudGalleryModal.jsx` | 项目图库、筛选、批量操作/ZIP、R2 云图库配置与同步 |
| `web/src/pages/EnginePage.jsx` | GPU 状态与电源策略、Kaggle 额度与 0-GPU 撤销排队、ComfyUI 安全代理入口、Colab OAuth PKCE 向导、多账号管理、全卡型/High-RAM/显存下限/自动抢卡/双端口设置 |

---

## 三、双端 API 契约速查（Python & Cloudflare 对齐）

| 能力域 | 路由 | 鉴权要求 | 说明 |
| :--- | :--- | :--- | :--- |
| 身份登录 | `POST /login`、`GET/POST /logout` | 公开 / 会话 | HMAC-SHA256 `koma_session` Cookie + IP 防爆破 |
| 状态与电源 | `GET /api/status`、`POST /api/power`、`GET/POST /api/power-settings` | Cookie（变更需同源） | Python Kaggle 额外支持 `action: "cancel-queue"`（0-GPU 撤销排队） |
| 引擎配置 | Python: `GET/PUT /api/engine-setup`、`POST /api/engine-setup/provider`<br>CF: `GET/POST /api/setup` | **仅 Cookie** + 同源 | 绝不回传任何密钥原文 |
| Colab OAuth2 PKCE | `GET /api/colab-oauth/status`、`POST /api/colab-oauth/{start,exchange,export}` | **仅 Cookie** + 同源 | `export` 需常量时间校验面板密码 + 失败限流 + `Cache-Control: no-store` |
| Colab 多账号 | `GET/POST /api/colab-accounts`、`POST /api/colab-accounts/{id}/activate`、`PATCH/DELETE /api/colab-accounts/{id}` | **仅 Cookie** + 同源 | GPU 活跃期拒绝切换/删除当前活动账号（`409`） |
| 持久化队列 | `GET/POST /api/queue`、`PUT /api/queue/settings`、`POST /api/queue/clear`、`POST /api/queue/{id}/{cancel,retry}`、`DELETE /api/queue/{id}` | **仅 Cookie** + 同源 | SQLite（Python）/ D1+DO（CF），支持 `concurrency: 1 | 2` |
| 视频 / 精修参数预检（Phase 5 首增量） | `GET /api/video/profiles`、`POST /api/video/validate` | **仅 Cookie**；POST 严格同源 | 仅数值预检，响应 `preflight_only: true`，不申请 GPU、不生成媒体；实际任务通过 /api/queue 的 job_type: video 或 seedvr2 提交 |
| ComfyUI 安全代理 | `GET /comfy` → `302 /comfy/`、`ANY /comfy/{path}`、`WS /comfy/ws` | **仅 Cookie**（拒绝 Bearer！）+ 同源 | 服务端注入 `GATEWAY_KEY`，防 `..` 穿越，`CSP: frame-ancestors 'self'` |
| 图库与云同步 | `/api/gallery*`、`/api/gallery/projects*`、`/api/gallery/batch`、`/api/gallery/import`、`/api/cloud-gallery/*` | **仅 Cookie** + 同源 | `/files/{name}` 支持 Cookie 或 Bearer + HTTP 206 Range |
| 第三方生图协议 | `/v1/models`、`/v1/images/{generations,edits}`、`/ai/generate-image*` | Cookie 或 `Bearer KOMA_API_KEY` | 供 SillyTavern / OpenAI SDK / NovelAI 客户端接入 |

---

## 四、给 ChatGPT / 后续开发者的红线与硬约束（CRITICAL）

在开始任何新功能开发前，**必须无条件遵守以下 6 条红线**：

1. **零密钥入库红线**
   - 绝对禁止在任何 Git 跟踪文件中硬编码真实 Google `client_secret`（如 `GOCSPX-...`）、`refresh_token`（`1//0...`）、Kaggle `KGAT_...` Token、面板密码、隧道密钥或 Cloudflare Token。
   - 严禁提交 `.env`、`docker-data/`、`server-data/`、`credentials/`、`output/`。
   - 提交前务必跑正则扫描：`GOCSPX-|AIza[0-9A-Za-z_-]{35}|1//0[a-zA-Z0-9_-]{30,}`（测试代码仅可使用无害假串）。

2. **双端严格对齐红线（Clean-Room Parity）**
   - 凡是前端需要消费的新 API、数据库表、配置字段，必须**同时实现 Python 服务器端与 Cloudflare Workers 独立端**。
   - 修改 Cloudflare 数据库结构时，必须**同步更新** `cloudflare/src/standalone/schema.sql` 与 `cloudflare/src/standalone/schema.js`，否则 `standalone-gallery-phase3.test.mjs` 的 schema parity 测试会直接失败。

3. **鉴权与安全边界红线**
   - 所有管理接口、凭据接口、队列接口、图库写接口、`/comfy/*` 代理：**严格仅接受 `koma_session` Cookie，明确拒绝 `Authorization: Bearer` 第三方生图 API Key**。
   - 所有变更型请求（`POST/PUT/PATCH/DELETE`）及 WebSocket 握手必须校验同源（Python `_verify_same_origin` / CF `sameOrigin`）。
   - 任何可能包含凭据的异常对象（尤其是 Colab/Kaggle SDK 异常、HTTP 响应体）绝不允许直接透出到前端或公开日志，必须经过脱敏（参考 `safeRuntimeError`）。

4. **GPU 电源与计费安全红线**
   - 未经官方平台 API 确认结束前，绝不能把状态置为 `off`。
   - 只能释放本控制台创建并持久记录所有权的 `endpoint` / `kaggle_version`，绝不能误杀用户其他 Colab 运行时。
   - GPU 分配请求超时/断网时，只能通过原 `pending_allocation` UUID / `request_id` 对账，禁止盲目重复 `POST` 开多台 GPU。

5. **前端单一源码构建链路**
   - 严禁直接手改 `panel/studio-app.js` 或 `cloudflare/dist/`。
   - 正确链路永远是：修改 `web/src/**` → `npm --prefix web test && npm --prefix web run build` → `npm --prefix cloudflare run build`（自动把 `panel/` 同步至 `cloudflare/dist/` 并生成 revision）。

6. **已知环境与测试坑位（踩坑备忘）**
   - **代理环境变量冲突**：本地运行自动化测试（pytest / Miniflare）时**必须清除** `HTTP_PROXY`、`HTTPS_PROXY`、`ALL_PROXY`、`GRPC_PROXY`，否则 `httpx` / `undici` 会把 `127.0.0.1` 测试请求绕道代理导致失败；而中国大陆网络环境运行**实机本地服务**访问 Google OAuth 时，需保留 `HTTP_PROXY` + `HTTPS_PROXY` + `NO_PROXY=localhost,127.0.0.1,::1` 并移除 `ALL_PROXY`。
   - **Python 测试隔离**：运行 `pytest` 时建议设置 `KOMA_DISABLE_QUEUE_WORKER=1`；修改 `panel.CFG` 或环境变量的测试必须使用 `monkeypatch.setitem` / `monkeypatch.setenv` 确保还原；单测中不要拉起真实 `colab/manager.py` 子进程（通过 mock `panel._activate_colab_control`）。
   - **Cloudflare Workers `fetch` 绑定陷阱**：在 Workers 中发起 WebSocket 升级不能用 `this.fetch(...)`（会报 `Illegal invocation`），必须先解绑 `const fetcher = this.fetch; fetcher(...)`。
   - **ESM 模块隔离**：纯 Node.js 单元测试直接导入的 `cloudflare/src/standalone/*.js` 文件不要在顶层静态 `import { DurableObject } from 'cloudflare:workers'`，需要测试真 Worker / DO 路由时使用 `Miniflare`（参考 `cloudflare/tests/phase4.test.mjs`）。
   - **Quick Tunnel 限流**：`cloudflared tunnel --url` 在高并发下常遇 `429 Error 1015`，长期自建公网回连建议使用已登录账号的命名隧道（`cloudflared tunnel run`）。

---

## 五、后续完整演进规划（Phase 5 → Phase 8 详细工程设计）

> 以下规划已细化到模块边界、数据模型、API 契约、关键算法约束与验收口径，ChatGPT 可按阶段逐个拆解成 PR 推进。

---

### Phase 5（`v2.4`）：视频全链路（MiniMax H3 / Wan / LTX-Video）与 SeedVR2 精修工坊

**目标**：从“静帧暗房”升级为“图文 + 视频 + 4K 精修”一体化多模态创作台，同时打通图库视频流播放与分段拼接。

**执行进度（2026-12-09）**：参数约束、视频/SeedVR2 持久队列、实际 GPU 工作流执行协议、FFmpeg、视频图库与 Range 均已实现；Phase 6–8 也已接入工作台。逐项实现、自动测试证据与未完成的真实 GPU/平台验收见 [Phase 5–8 实现与验收记录](IMPLEMENTATION_PROGRESS.md)。[Phase 5 执行记录](PHASE5_PROGRESS.md) 保留预检增量历史。

#### 5.1 核心子系统设计

1. **视频生成约束引擎（前后端共享纯函数校验）**
   - **MiniMax H3 / 主流 DiT 视频模型参数对齐**：
     - 分辨率对齐：宽高严格 32 的倍数（`snap32`，例如 `512×896`、`768×1280`、`1280×704`），并按显存档位提供防 OOM 预警（T4 15GB 提示降分辨率或启用 VAE Tiling / Offload，L4 22.5GB / A100 40GB 解锁高清长帧）。
     - 帧数约束由模型 profile 决定：MiniMax H3 为 `frames = 5 + 17 * k`（如 `22 / 39 / 56 / 73 / 90 / 107 / 124`，24 fps），Wan 为 `4k + 1`，原始 LTX-Video v0.9.x profile 为 `8k + 1`（不代表 LTX 2.5）。原蓝图把 Wan / LTX 合并为 `1 + 4k` 的表述已纠正。秒数 ↔ 帧数换算须同时遵守 profile 的帧率与帧数步长，不能只取整秒数乘帧率。
   - **三大视频创作模式**：
     - **Ref2V（单图参考生视频）**：直接从图库/绘图台「送入视频工坊」，绑定参考帧 + 运镜提示词 + 运动强度。
     - **路线 A（多关键帧插值 / Storyboard-to-Video）**：支持传入 2–6 张关键帧（首帧、中段关键帧、尾帧）与过渡提示词，后端按段生成并自动调用 `ffmpeg` 拼接。
     - **路线 B（尾段续写 / Tail Continuation）**：自动截取已有视频末尾 `N` 帧（默认 5–9 帧）作为下一段条件输入，实现无限续写，拼接时按重叠帧数精确裁剪避免闪烁跳帧。

2. **SeedVR2 单图 / 视频超分精修面板**
   - **单图精修**：在灯箱（`LightboxModal`）与独立精修抽屉中新增「SeedVR2 精修」入口，支持目标短边/倍率（`1.5× / 2× / 4×`）、降噪强度、颜色校正（`wavelet / adain`）、分块尺寸（`tile_size` 防爆显存）。
   - **视频精修**：支持从图库选定 MP4/WebM 视频，设置时间窗批量帧大小（`batch_size` 满足 `4n+1` 约束）与临时帧缓存清理，输出精修后的新视频并保留父资产关联。

3. **视频抽帧与重叠裁剪拼接服务（GPU 端 + 服务端）**
   - 在 `koma_api.py` 新增 `/video/extract-frames`（返回末帧/指定时间戳 PNG）、`/video/stitch`（按 `overlap_frames` + 可选淡入淡出/光流过渡调用 `ffmpeg` 无损/CRF 18 H.264 + `faststart` 拼接）。
   - 依赖检查：启动时探测 `ffmpeg` / `ffprobe`，缺失时在 UI 返回明确提示与一键安装建议。

4. **图库多媒体升级（SQLite + D1 + R2 HTTP 206 Range）**
   - **Schema 扩展**（向后兼容旧图片记录）：
     - `gallery_images` 保持向后兼容，新增元数据字段（存储在 `metadata` JSON 中即可零破坏迁移，或新增可选索引列）：`media_type`（`'image' | 'video'`）、`mime_type`（`'image/png' | 'video/mp4' | 'video/webm'`）、`duration_sec`、`fps`、`frame_count`、`poster_name`（首帧 WebP 封面图）、`parent_id`（来源图片/视频 ID）。
   - **文件命名与路由扩展**：
     - 放行安全视频文件名正则 `koma_\d{1,13}_[0-9a-f]{8}\.(png|mp4|webm)`。
     - **Python**：复用并加固 `panel/panel.py` 现有 HTTP `206 Partial Content` Range 切片逻辑，支持大视频流式分块读取（`StreamingResponse`，避免一次性 `read_bytes()` 爆内存！）。
     - **Cloudflare R2**：`GET /files/{name}` 原生透传 `Range` 给 `env.KOMA_IMAGES.get(key, { range })`，返回真实 `206 Partial Content` + `Content-Range` + `Accept-Ranges: bytes`，视频容量上限按需放宽至 100MB（支持 R2 Multipart）。
   - **React 前端**：
     - 新增 `web/src/pages/VideoPage.jsx`（或绘图台内切换 `图像 / 视频 / 精修` 三模式标签，移动端底部导航保持 5 个主入口避免拥挤）。
     - `GalleryPage` & `LightboxModal` 支持视频封面角标（时长 + `MP4` 标签）、内联 HTML5 `<video controls playsInline preload="metadata">` 播放、一键「抽尾帧续写」「抽关键帧回绘图台」「SeedVR2 精修」。

#### 5.2 Phase 5 交付与验收指标
- [x] `web/src/videoUtils.test.js`：32 倍数、`5+17k` 帧数、重叠帧裁剪计算 100% 单元测试覆盖（2026-12-09，行 / 分支 / 函数覆盖率均为 100%；仅参数预检底座）。
- [x] Python + Cloudflare 双端 `test_phase5_video.py` / `cloudflare/tests/phase5-video.test.mjs`：视频入库、封面图生成、HTTP 206 Range 播放、持久化队列提交 `job_type: "video" | "seedvr2"`、错误隔离与防复活墓碑的自动化测试已通过；真实 GPU 生成仍待验收。
- [ ] 真机实测：Colab L4/A100 跑通 Ref2V 生成 MP4 → 入库 → 浏览器拖动进度条（验证 206 Range）→ 抽尾帧续写拼接成片。

---

### Phase 6（`v2.5`）：LLM Studio 对话台、CU 分账统计与全端封装

**目标**：复用 Colab 高算力运行私有开源大模型（`llama-server`），并与画图/视频创作闭环联动；同时提供完整的成本可视化与零门槛多端客户端封装。

#### 6.1 核心子系统设计

1. **独立 Colab `llama-server` 托管与 OpenAI 文本兼容接口**
   - 在 GPU 端新增独立进程管理器（不与 ComfyUI 抢占同一端口，支持互斥模式“释放 ComfyUI 显存切到 LLM”或大显存 A100/H100 共存模式）：
     - 监听 `127.0.0.1:8090`，自动下载/校验 GGUF 模型（支持 HF Repo + 文件名配置 + 上下文长度/GPU 层数 `-ngl`）。
     - 控制台暴露标准 OpenAI 文本接口：`POST /v1/chat/completions`（支持流式 SSE `stream: true`）、`GET /v1/models`（合并图像模型与文本模型），复用现有 `Bearer KOMA_API_KEY` 鉴权体系！
   - **LLM Studio 对话台 & 创作副驾驶（`web/src/pages/ChatPage.jsx`）**：
     - 多会话 SQLite / D1 持久化、Markdown + 代码高亮渲染、系统提示词预设库（如「MOSS 动漫分镜师」「Danbooru 标签翻译官」「H3 运镜脚本师」）。
     - **一键联动闭环**：对话气泡下方提供「发送到绘图台」「发送到分镜批量队列」「发送到视频工坊」按钮，把 LLM 生成的分镜脚本直接送入持久化任务队列！

2. **Colab CCU / CU 分账统计与预算守护**
   - 接入官方 Colab 消费查询接口 `/tun/m/ccu-info`（见已安装的 `colab_cli/client.py:get_consumption_user_info()`）：
     - 定期采样账户剩余 CU、每小时消耗速率（`burn_rate`），并按运行模式打标签分账：**图像生成（Image）**、**视频渲染（Video）**、**大模型对话（LLM）**、**空闲损耗（Idle）**。
     - 存储到 SQLite `usage_ledger` / D1 `usage_ledger` 表，在引擎页与管理后台绘制日/周/月消耗曲线与按账号汇总看板。
     - **预算熔断开关**：支持设置单次/每日 CU 上限，达到阈值自动触发空闲关机保护并推送告警。

3. **全端零门槛封装**
   - **Windows / macOS 一键启动包**：`scripts/launch_windows.bat`、`scripts/launch_macos.command`（自动探测 Python/venv、安装依赖、拉起 `127.0.0.1:8765` 并自动打开系统浏览器）。
   - **Termux（Android 本地运行）一行脚本**：`scripts/install_termux.sh`（自动安装 `python`、`libjpeg-turbo`、`pillow`、`cloudflared`，无需 root 在手机端常驻控制面板）。
   - **Android 独立 APK**：基于 Capacitor / Trusted Web Activity（PWA）构建轻量 Android 套壳，支持配置多套 Koma Studio 服务器地址、系统分享图片直接导入图库、后台通知栏显示队列进度。
   - **静态在线 Demo 模式（`VITE_DEMO_MODE=1`）**：内置 Mock API 中间件与样例作品/工作流，一键部署到 GitHub Pages / Cloudflare Pages 供访客免登录交互体验全部 UI。

#### 6.2 Phase 6 交付与验收指标
- [x] `POST /v1/chat/completions` 流式与非流式通过 OpenAI Python/JS SDK 兼容性测试。
- [x] CU 分账表在 Python SQLite 与 Cloudflare D1 双端对齐，账号切换后按 `account_id` 独立记账。
- [x] `npm --prefix web run build:demo` 产物可纯静态打开且零网络报错。
- [ ] Windows `.bat`、macOS `.command`、Termux 脚本完成干净环境验证。

---

### Phase 7（`v2.6`）：动态工作流表单、作品血缘树与冷启动极速化

**目标**：大幅降低 ComfyUI 自定义工作流使用门槛，强化多图/多镜头角色一致性与冷启动速度。

1. **ComfyUI 动态节点参数表单（Zero-Placeholder UX）**
   - 解析任意导入工作流中的可调输入（文本提示词、种子、步数、CFG、LoRA、LoadImage、ControlNet 权重、数值滑块），自动生成分组表单并支持“锁定/隐藏高级节点”，彻底告别手工改 `%prompt%` 占位符。
2. **作品演化血缘树与 AB 对比灯箱**
   - 为每张图/视频维护 `parent_id` 与 `operation`（`txt2img` / `img2img` / `inpaint` / `upscale` / `seedvr2` / `ref2v`），在灯箱中可视化展示创作树，并提供 **Before/After 拖动卷帘对比滑块**。
3. **角色卡与一致性工作台（Character & Style Cards）**
   - 将「参考图 + 核心外观词 + 专属 LoRA 组合 + 负向词」封装为可复用角色卡，在绘图台、分镜批量与视频 Ref2V 中一键挂载，保证连载漫画/分镜角色脸型与服装一致。
4. **冷启动提速与模型资产管理**
   - 支持挂载 Google Drive / Cloudflare R2 / HF 镜像缓存常用 LoRA 与 ControlNet 权重，减少每次 Colab 重开机的重复下载耗时；GPU 端增加磁盘水位自动清理（优先清理临时预览与最久未用模型）。

---

### Phase 8（`v3.0`）：多节点算力联邦池、通知中心与生产级运维体系

**目标**：从“双平台单机切换”演进为“多账号 + 多云 + 本地显卡”的弹性个人算力集群。

1. **多节点算力联邦池（Multi-Worker Pool）**
   - 抽象统一 `ComputeNode` 接口：同时纳管 Kaggle、多个 Colab 账号、本地 PC 显卡（直连/隧道）、以及按量云显卡（RunPod / Vast.ai / AutoDL）。
   - 持久化队列调度器升级为**标签路由引擎**：根据任务标签（如 `min_vram >= 24GB`、`needs_video`、`needs_llm`）自动派发到最合适或最便宜的在线节点，支持真正的多节点并行出图。
2. **全渠道 Webhook 与通知中心**
   - 支持配置 Telegram Bot、Discord Webhook、Bark、ntfy、飞书/钉钉机器人；关键事件推送：批量队列全部完成（附缩略图）、自动抢卡成功、GPU 空闲即将关机、CU/Kaggle 额度低于阈值、任务连续失败告警。
3. **一键整站备份/迁移与 CI/CD 全矩阵**
   - **安全导出/导入工作台快照**：打包导出 `gallery.sqlite3` 元数据、项目结构、画师串库、工作流库与常用预设（**严格剥离所有密钥与 OAuth 凭据**），支持 Python ↔ Docker ↔ Cloudflare 跨部署迁移。
   - **GitHub Actions CI/CD**：自动运行 Python pytest、Cloudflare Miniflare + `wrangler dry-run`、React vitest/node-test、安全秘密扫描（gitleaks）以及 Playwright 桌面/移动端关键页面视觉快照回归。

---

## 六、项目完整验收标准（Acceptance Gates）

在每个 Phase 交付、合并 PR 或发布 Release 前，需逐项通过以下三道验收门禁：

### Gate A：自动化回归门禁（强制 100% 通过）
```powershell
# PowerShell（Windows）示例；Linux/macOS 请用 unset 清除代理变量
Remove-Item Env:HTTP_PROXY,Env:HTTPS_PROXY,Env:ALL_PROXY,Env:GRPC_PROXY -ErrorAction SilentlyContinue
$env:KOMA_DISABLE_QUEUE_WORKER = '1'

# 1. Python 全量测试
python -m pytest -q

# 2. Panel 共享前端脚本测试
node --test tests/progress.test.js tests/artists.test.js tests/power_controls.test.js tests/recent_results.test.js

# 3. React Studio 测试与生产构建
npm --prefix web test
npm --prefix web run build

# 4. Cloudflare 同步构建 + 全量 Miniflare 测试 + wrangler 干跑校验
npm --prefix cloudflare run check
```

### Gate B：当前 v2.3 实机端到端待测清单（需真实账号/GPU 人工配合验收）
> 以下自动化测试已通过模拟边界验证，上线生产前建议按序做一次真实账号/GPU 验收：

- [ ] **Colab Web OAuth2 PKCE + 多账号**：
  1. 在 `http://127.0.0.1:8765/` 或公网域名进入「GPU 引擎 → Colab」，点击「1. 生成 Google 授权链接」→ 浏览器登录 Google 账号 A → 粘贴授权码并填备注「主号」→ 确认自动保存并显示邮箱。
  2. 点击下载 `colab-credentials.json`，再测试「输入面板密码验证导出」与错误密码拦截（403）。
  3. 重复授权 Google 账号 B，测试账号切换、改名、删除，并确认 GPU 运行中切换活动账号被正确拦截（409）。
- [ ] **Colab 真实开机 + High-RAM + 显存下限 + `/comfy/` 代理**：
  1. 勾选目标卡型（如 T4 / L4）+ High-RAM + 自动抢卡，点击启动 Colab GPU，核实状态从 `booting → deploying → ready` 且显示真实 GPU 型号与显存。
  2. 点击「打开 ComfyUI 控制台 ↗」打开 `/comfy/`，确认 ComfyUI 网页与 WebSocket 正常加载；新开无痕窗口访问 `/comfy/` 确认被拦截跳转登录。
  3. 点击「释放 GPU 关机」，核实等待 Google 官方确认后再切为 `已关机`。
- [ ] **服务端持久化队列跨刷新验收**：
  1. 在绘图台连续提交 2–3 张任务，确认顶部显示「服务端持久化」。
  2. 任务运行中按 `F5` 强制刷新页面（或用手机登录同一控制台），确认进度条与排队列表完整保留，完成后成图自动入库。
- [ ] **Kaggle 实机闭环**：
  1. 确认公网隧道在线（如命名 Cloudflare Tunnel），启动 Kaggle GPU → 生成 1 张图 → 确认入库与三级缩略图 → 点击关机并确认 `time_reserved == 0`。
- [ ] **Cloudflare Workers 线上部署验收**：
  1. 在 `cloudflare/` 执行 `npm run setup`（或 `npm run deploy`），登录 `/koma-colab/setup`，导入便携 `colab-credentials.json` 并测试 `/koma-colab/api/queue`、`/koma-colab/comfy/` 与 R2 图库。

### Gate C：安全与 Git 卫生门禁
- [ ] `git status` 无未跟踪临时文件、无 `.env` / `docker-data/` / `credentials/` / `*.sqlite3` / `*.png` 私有资产。
- [ ] 全仓密钥扫描零命中真实凭据。
- [ ] 新增写路由全部具备 Cookie 鉴权 + 同源校验 + `Cache-Control: no-store`。

---

## 七、给 ChatGPT / Codex 的开箱即用接手提示词（直接复制使用）

将下面这段提示词作为首条消息发给 ChatGPT（配合仓库代码或 GitHub 链接），即可无缝衔接继续推进 Phase 5 及后续功能：

```text
你现在接手的是 GitHub 仓库 `wynx1123/moss-kaggle`（项目名：Koma Studio / 画格工坊，当前基线版本 v2.3，Phase 1–4 已全部完成并通过 629 项自动化测试）。

在编写任何代码之前，请先完整阅读仓库中的 `docs/HANDOVER_AND_ROADMAP.md` 与 `README.md`，并严格遵守其中的全部架构规范与 6 条红线：
1. 零密钥入库：绝不在任何代码、配置或测试中硬编码真实 Google/Kaggle/Cloudflare 密钥，不提交 `.env`、`docker-data/`、`credentials/`。
2. 双端严格对齐：任何新后端 API、配置项、数据库表必须在 Python 服务器（`panel/`）与 Cloudflare Workers（`cloudflare/src/standalone/`，且 `schema.sql` 与 `schema.js` 必须完全同步）同时实现。
3. 鉴权与安全边界：管理接口、凭据接口、队列接口、图库写接口、`/comfy/*` 仅允许 Cookie 会话 + 同源校验，明确拒绝第三方 Bearer API Key；任何上游错误禁止泄漏凭据。
4. GPU 电源与计费安全：未经官方平台确认不显示已关机，不误删非本控制台拥有的运行时，断网不重复扣费提交。
5. 前端单一构建源：只改 `web/src/**`，完成后必须执行 `npm --prefix web test && npm --prefix web run build` 和 `npm --prefix cloudflare run build`。
6. 交付门禁：每个子任务完成后，必须补齐 Python + Cloudflare + Web 对应自动化测试，并跑通全部 4 套回归测试（`pytest -q`、`node --test tests/*.test.js`、`npm --prefix web test`、`npm --prefix cloudflare run check`），零失败后再整理提交说明。

请先确认你已理解 `docs/HANDOVER_AND_ROADMAP.md` 中的架构与 Phase 5（v2.4 视频全链路与 SeedVR2 精修）设计，然后给出 Phase 5 的第 1 个可独立测试、可回滚的增量实施计划（先不要写代码，等我确认方案后再动工）。
```
