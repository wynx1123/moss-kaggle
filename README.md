# Koma Studio（画格工坊）

支持 **Kaggle 和 Colab** 双算力的个人影像暗房与 AI 创作工作台（原生支持 MOSS-Image 与自定义 ComfyUI 工作流）：输入提示词、自由更换画师串、导入工作流、管理 GPU，并把图片与参数保存在项目图库或同步至 Cloudflare R2 云端图库。两个平台可以只用一个，也可以同时使用；各自的 GPU、开关机状态和工作流选择互不影响。

算力池另支持 **魔搭 ModelScope（CPU / NVIDIA / AMD）** 和 **AMD Radeon Cloud** Notebook 渠道，提供启动脚本、连接文件导入、实际显存检测与任务分发。平台开机和销毁由用户在平台操作；接入步骤与平台限制见 [Notebook 渠道指南](docs/NOTEBOOK_CHANNELS.md)。

在 AMD 上生成带声音的视频，可按 [MiniMax H3 FL2VA 部署指南](docs/AMD_H3_QUICKSTART.md) 上传单个 Notebook。点击 **Run All** 后，下载私有连接文件并拖到 Windows 启动脚本，或从「模板库 → 视频生成」接入已有工作台。内置实测的快速预览和默认画质两档，支持单独分享参数。

在 AMD 实例上部署对话模型，按 [AMD 快速部署指南](docs/AMD_QUICKSTART.md) 上传一个笔记本并点击 **Run All**。可选 Qwen4-35B-A3B RP Uncensored Q5 或默认的 Qwen3.5 Q5。接入后点击 **创作台 → 对话 → 搜索换模型**，输入名称或粘贴 Hugging Face 链接，即可选择推荐版本、下载、校验、试聊和复制 API 地址。网页换模支持公开的单文件 GGUF 文本模型。

## 视频、对话与算力工作台

Phase 5–8 新增视频与 SeedVR2 精修、LLM 对话与分镜联动、CU 预算、角色卡/动态节点表单/作品血缘、多 Colab 节点池、模型缓存、通知和整站 ZIP 迁移。Windows/macOS 启动脚本在 scripts/；Android 构建在 mobile/；独立 LLM Notebook 在 colab/koma_llm.ipynb。实现、用法与尚未完成的真实平台验收见 [逐项核对记录](docs/IMPLEMENTATION_PROGRESS.md)。

## 选择部署方式

| 方式 | 需要准备 | 配置与图片保存在哪里 |
|---|---|---|
| **独立 Cloudflare** | Cloudflare 账号、Node.js 22+、自己的 GPU 平台凭据 | 图片在 R2，图库与工作流在 D1，小配置与加密凭据在 KV；Durable Objects 管理 GPU 和任务 |
| **Docker 容器** | Docker + Docker Compose、自己的 GPU 平台凭据（可选先体验） | 持久化 `/data` 卷（SQLite、图片缓存、工作流、云图库配置与私有凭据）；零宿主机 Python/Node 依赖 |
| **自己的服务器** | Linux / macOS / Windows、Python、自己的 GPU 平台凭据 | 服务器私有目录、SQLite 和图片缓存；不需要 Cloudflare 账号 |

三种方式都能管理 Kaggle 和 Colab。ComfyUI 和模型运行在 GPU 平台上，网页与图库保存在所选部署环境。

## 第一次开机验证

1. **只用 Colab 时，先完成一次 Google 授权。** 可在支持网页授权的配置页按提示登录，或[导出并导入可刷新的凭据](#凭据与-api)。只用 Kaggle 时准备自己的 `kaggle.json` 和 GPU 额度。自建面板还需一个 Kaggle 能访问的公网地址。
2. **保留默认公开模型。** 新安装从 Hugging Face 下载 MOSS-Image SFT、文本编码器、VAE 和 8 步 DMD LoRA，共约 17 GB。GPU 需要能访问[清单中的下载地址](colab/model-manifest-huggingface.json)。公开模型无需 Kaggle 数据集授权，默认关闭额外的 Anime LoRA 和超分放大。已有私有数据集配置可继续使用。
3. **先在一个平台实测。** 登录工作台，保存配置后开机。控制台会申请 GPU、安装依赖、下载并校验权重、启动 ComfyUI 和网关。待就绪后，用内置生图流程提交一张 512 × 512 的图片，例如输入「窗边的陶瓷花瓶，柔和晨光」。首次出图还需把模型载入显存。
4. **核对结果与费用。** 打开图库确认能查看原图，再从工作台关机，核对平台已释放 GPU。保存凭据与安装控制台不会申请 GPU，开机、等待部署和出图可能消耗额度。浏览器关闭不会主动释放 GPU。

## 部署到 Cloudflare

```bash
cd cloudflare
npm ci
npm run setup
```

向导会处理 Cloudflare 登录，询问项目名、可选域名和工作台密码，并部署 Worker、D1、KV、R2、GPU 管理与运行时源码。默认可用 `workers.dev` 地址，不必购买域名。Cloudflare 账号需要先启用 R2；若首次部署提示启用，完成后重跑同一个命令。

打开部署结果中的地址，登录后进入 **“配置引擎”**，按需配置 Colab 或 Kaggle。Kaggle 项目名留空时会使用当前账号下的 `koma-cloudflare`。若同名项目已经在用，请改填一个新的项目名。默认模型来源留空即可使用公开权重，也可以指定自己的 Kaggle 数据集，或勾选“只下载当前工作流的依赖”。

更新源码后，在 `cloudflare/` 运行一个命令：

```bash
npm run deploy
```

更新复用已有部署配置、密钥和存储，不需要重新导入凭据。完整步骤、凭据导出、数据保存、开发与限制见 [Cloudflare 部署指南](cloudflare/README.md)。

## 使用 Docker 部署

```bash
cp .env.example .env
# 在 .env 中设置 KOMA_PANEL_PASSWORD（如需托管 Kaggle/Colab，再按需挂载 ./credentials）
docker compose up -d --build
```

首次启动默认打开单面板 `http://127.0.0.1:8765/`。要通过文件自动配置，请按 [Docker 部署指南](docs/DOCKER.md) 启用凭据挂载。只提供 Google 凭据即可托管 Colab，提供 Kaggle 凭据和公网地址即可托管 Kaggle。两者都满足时会启用双引擎。

## 部署到自己的服务器

Kaggle 模式需要 Python 3.10+；包含 Colab 时需要 Python 3.12+。从项目目录运行：

```bash
python scripts/setup_server.py
python scripts/run_server.py
```

向导让你选择 Kaggle / Colab / 两者，输入凭据文件路径和隐藏的登录密码，再安装独立虚拟环境。前台入口使用一个端口，默认 `http://127.0.0.1:8765`：Kaggle 为 `/koma/`，Colab 为 `/koma-colab/`。Linux 可选当前用户的 systemd 后台服务。

Kaggle 自动开机需要可从 GPU 访问的服务器公网地址。单独使用 Colab 和默认公开模型时，只需 Google 凭据。重跑向导会更新依赖和启动 notebook，同时保留已有密码、密钥、电源意图、工作流和图库。详细参数、公网转发与备份见 [服务器部署指南](docs/DEPLOYMENT.md)。

## 工作台功能

| 功能 | 说明 |
|---|---|
| 生图与进阶编辑 | 正负提示词、文生图 / 图生图（`img2img`） / 在线涂鸦蒙版局部重绘（`inpaint`）、尺寸、步数、种子、连续生成、放大及真实采样进度；支持 MOSS Base / SFT 参数防呆、可视化坐标排版器与 Markdown 分镜批量解析 |
| 任务队列 | 提交即冻结完整参数快照，排队期间改提示词或切工作流不串扰；全局悬浮 SSE 实时进度条 |
| 双平台 | 独立开关机、工作流选择、运行状态和任务；切换页面不会关闭另一台 GPU |
| 自动开关机 | 按配置自动启动、空闲关机、启动超时和运行时限；释放经平台确认才显示关机 |
| 工作流 | 支持 API JSON 与 LiteGraph UI JSON 自动转换、多 LoRA 独立槽位与动态尾链串接、导入/导出、模型映射与 GPU 实际 hash 验证 |
| 依赖下载 | 已知模型和节点自动拉取；支持自定义直链、GitHub 节点仓库及 Hugging Face / Civitai / GitHub 令牌 |
| 画师串与词库 | TXT / JSON / 粘贴导入画师串（保权重、双平台共用），内置 954 条离线动漫词条与风格模板 |
| 项目图库与云同步 | 跨平台浏览、项目文件夹管理、标签筛选、WebP 缩略图/预览/原图三级加载（支持 HTTP Range）、拖拽与 Ctrl+V 导入、批量 ZIP 打包（含 JSON 旁车）、支持接入 `0-RTT/JSimages` 等 Cloudflare R2 云端图库（自动同步、远程清理、URL/Markdown/BBCode 一键复制） |
| 外部 API 设置 | [对话接入 OpenAI、Claude、Gemini，文生图接入 OpenAI Images、NovelAI](docs/API_COMPATIBILITY.md)。支持 1–4 路异步并发和云端图库自动同步 |
| API | OpenAI 图片生成与编辑接口（`/v1/images/generations`、`/v1/images/edits`）及 NovelAI 兼容 JSON / ZIP / SSE；支持客户端 API key |

机器离线也可以保存工作流；依赖完整、GPU 接受实际内容并确认 SHA256 后才显示生效。缺失模型优先复用当前机器已有文件，再按保存的来源下载；授权文件可在管理页填写访问令牌。详见 [工作流指南](docs/WORKFLOWS.md)。

新作品保存图片及提示词、尺寸、步数、种子、工作流等参数；成功缓存后，GPU 关机仍可浏览。删除作品会保存删除标记，迟到的旧缓存不会把它重新加入图库。“清空记录”只清当前浏览器历史。

## 凭据与 API

Colab 自动管理需要 Google `authorized_user` JSON，包含 `client_id`、`client_secret` 和 `refresh_token`。已有本地 Colab CLI 登录时可导出：

```bash
python scripts/authorize_colab.py --output output/colab-credentials.json
```

导出工具需要先安装 `google-colab-cli==0.8.0`，可复用本地登录或打开 Google 授权页。Kaggle 使用设置页创建的 Legacy API Key 文件 `kaggle.json`，账号需要通过平台要求的 GPU 验证。选择私有模型数据集时，再确认账号具备读取权限。凭据只导入自己部署的控制台，避免提交到代码库或贴入聊天。

网页使用控制台密码登录；第三方客户端使用 `Authorization: Bearer <KOMA_API_KEY>`。Kaggle 的 OpenAI Base URL 为 `https://你的地址/koma/v1`，Colab 为 `https://你的地址/koma-colab/v1`；NovelAI Base URL 使用对应平台路径。返回的鉴权图片地址下载时也携带 API key，管理接口使用登录会话。完整字段见 [API 兼容说明](docs/API_COMPATIBILITY.md)。

## 运行边界

Kaggle / Colab 可能排队、额度不足、拒绝分配或提前结束运行时。模型下载、校验和冷加载需要时间；原六 LoRA、T4、512×512、8 步的历史热请求约 14–20 秒，冷请求约 94 秒，开机与下载另计。

默认每节点串行执行；支持双端口并发和多个独立 Colab/外部节点按标签并行调度。关闭网页或网络断开不会自动重新提交；先查看状态与图库，再决定是否提交新任务。停止请求不等于已释放 GPU，网页会等待平台核实。独立 Cloudflare 的流式接口每次生成一张，单张 PNG 保存上限 32 MB；平台 API 与 Cloudflare 服务额度仍然适用。

两种部署的数据各自独立，不自动共享数据库或图片；迁移时明确导出需要保留的数据。浏览器历史、预设和自定义壁纸还受当前域名与浏览器存储影响。

## 开发与文档

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
npm --prefix web ci
npm --prefix web test
npm --prefix web run build
node --test tests/progress.test.js tests/artists.test.js tests/power_controls.test.js
npm --prefix cloudflare ci
npm --prefix cloudflare run check
```

自动测试使用本地 HTTP 服务、workerd / Miniflare 持久存储及模拟 GPU 边界，不需要申请 GPU。真实生图与平台开关机单独验证。

- [工程交接书、验收标准与后续演进蓝图（v2.3 → v3.0）](docs/HANDOVER_AND_ROADMAP.md)
- [Phase 5–8 实现与验收记录](docs/IMPLEMENTATION_PROGRESS.md)
- [Phase 5 预检增量历史](docs/PHASE5_PROGRESS.md)
- [Docker 部署指南](docs/DOCKER.md)
- [服务器部署](docs/DEPLOYMENT.md)
- [独立 Cloudflare 部署](cloudflare/README.md)
- [Colab CLI 与已有运行时](colab/README.md)
- [模型数据集](docs/DATASET.md)
- [工作流与依赖](docs/WORKFLOWS.md)
- [提示词资源](docs/PROMPT_LIBRARY.md)
- [第三方声明](docs/THIRD_PARTY_NOTICES.md)

源码主要位于 `panel/`、`cloudflare/`、`colab/` 与根目录运行时模块；安装和授权工具在 `scripts/`。本地私有配置、凭据、权重、生成图片、`server-data/`、`output/` 和构建产物不进入源码提交与 GPU 源码归档。
