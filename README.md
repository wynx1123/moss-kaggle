# Koma Studio · 画格工坊

**把分镜写成任务，把图片和生成参数一起存进自己的图库。** Koma Studio 是可自托管的 AI 创作工作台。你可以用 MOSS-Image 生图、导入 ComfyUI 工作流、接入对话模型，也可以在不同 GPU 上排队制作一组镜头。

[本地演示](#先试离线演示) · [部署选择](#选择部署方式) · [第一次出图](#第一次开机验证) · [API](docs/API_COMPATIBILITY.md) · [参与贡献](CONTRIBUTING.md) · [MIT + NO CLAUDE 许可](LICENSE)

![离线演示中的作品图库，包含三个示例镜头和一段视频](web/tests/e2e/__screenshots__/desktop/gallery.png)

[桌面创作台](web/tests/e2e/__screenshots__/desktop/image-workshop.png) · [分镜解析](web/tests/e2e/__screenshots__/desktop/storyboard-parser.png) · [手机端对话](web/tests/e2e/__screenshots__/mobile/chat.png)

## 先试离线演示

只需 Node.js 22+。在项目根目录运行以下两条命令，第一次安装依赖需要联网。

```bash
npm --prefix web ci
npm --prefix web run demo
```

打开 [http://127.0.0.1:5189/](http://127.0.0.1:5189/)，在「创作台」选择 **分镜解析 → 填入示例 → 一键入队 2 条分镜**。打开「任务队列」查看进度，再去「作品图库」查看两个新增镜头。按 `Ctrl+C` 停止演示。

演示使用浏览器本地样片和模拟任务，无需账号、模型或 GPU，不产生推理费用。请勿在演示中填写真实凭据。要实际生成内容，请选择下方部署方式并接入自己的算力或 API。

也可以在 **设置中心 → 渠道设置 → 平台连接** 展开「首次生图清单」。用空白草稿填入示例，点击「开始生成」，再回到清单查看模拟的缓存和释放状态。演示中的模型、图像、用量和释放回执均为模拟数据。

## 工作台可以做什么

- **从创意到分镜**。在对话里整理镜头，选择角色卡，把多条分镜送入队列。每条任务保留提交时的提示词、参考图和参数。
- **在自己的图库里迭代**。按项目整理图片和视频，对比修改前后，导出原图与参数。完成缓存的作品在 GPU 关机后仍可查看。
- **按任务选择算力**。Kaggle 和 Colab 可以单独或同时接入，分别控制开关机和工作流。使用已有实例可参考 [AMD 对话模型](docs/AMD_QUICKSTART.md)、[MiniMax H3 视频](docs/AMD_H3_QUICKSTART.md) 或 [Notebook 手动部署](docs/NOTEBOOK_CHANNELS.md)。
- **接入已有工具**。支持 [ComfyUI 工作流](docs/WORKFLOWS.md)、[OpenAI 与 NovelAI 兼容接口](docs/API_COMPATIBILITY.md) 和 [Android 客户端](mobile/README.md)。各后端支持范围以对应部署指南为准。

## 选择部署方式

| 方式 | 需要准备 | 配置与图片保存在哪里 |
|---|---|---|
| **独立 Cloudflare** | Cloudflare 账号、Node.js 22+、自己的 GPU 平台凭据 | 图片在 R2，图库与工作流在 D1，小配置与加密凭据在 KV；Durable Objects 管理 GPU 和任务 |
| **Docker 容器** | Docker + Docker Compose、自己的 GPU 平台凭据（可选先体验） | 持久化 `/data` 卷（SQLite、图片缓存、工作流、云图库配置与私有凭据）；零宿主机 Python/Node 依赖 |
| **自己的服务器** | Linux / macOS / Windows、Python、自己的 GPU 平台凭据 | 服务器私有目录、SQLite 和图片缓存；不需要 Cloudflare 账号 |

三种方式都能管理 Kaggle 和 Colab。ComfyUI 和模型运行在 GPU 平台上，网页与图库保存在所选部署环境。模型权重需要另行下载。请先核对所用平台的远程访问、运行时和额度政策，以及模型与工作流的许可证。

如果只想在自己的电脑启动单面板，可运行 `python scripts/launch.py`。Windows 也可以双击 `scripts/launch_windows.bat`，macOS 可以运行 `sh scripts/launch_macos.command`。首次启动需要 Python 3.10+（Colab 需要 3.12+），会安装独立环境并提示设置密码。默认访问 [http://127.0.0.1:8765/](http://127.0.0.1:8765/)，数据保存在 `server-data/`。已运行服务器向导时沿用它的配置和密码。

## 第一次开机验证

先打开 **设置中心 → 渠道设置 → 平台连接 → 首次生图清单**。适用于托管的 Kaggle 和 Colab 主节点。查看清单不会申请 GPU。启动、等待部署和出图都可能消耗额度，开启自动开机后，提交任务也可能启动 GPU。

1. **配置一个平台。** Colab 可按页面提示登录或[导入可刷新的凭据](#凭据与-api)。Kaggle 需要自己的凭据、GPU 额度及 GPU 能访问的公网回连地址。支持自动隧道的面板可将地址留空，启动时再建立隧道。
2. **核对模型与磁盘。** 完整下载默认 MOSS-Image 权重约需 17 GB（15.83 GiB），另需运行空间。GPU 需要能访问[下载地址](colab/model-manifest-huggingface.json)。按需加载、私有数据集与其他模型的空间需求不同。节点就绪后可以点「读取磁盘」核对可用空间。
3. **用主节点出一张图。** 保存配置，点击「启动并部署」对应的平台按钮。就绪后，在清单点「填入示例草稿」再点「开始生成」。已有草稿时可以直接前往生图，建议先试 512 × 512。
4. **核对原图再关机。** 回到清单，确认「原图已缓存」，在图库打开原图。点击「释放 GPU」后等待「平台已确认释放」。清单只核验近期已完成的主节点图片任务。若缺少记录、核验失败或手动强制重置过状态，请到平台控制台确认实例和计费状态。关闭浏览器不会主动释放 GPU。

## 找回参数、核对用量与反馈问题

- **作品图库 → 一键复现** 会列出工作流、模型和 LoRA 的差异。可切换目标节点重新检查，确认「载入草稿」后才替换当前参数，不会自动下载、开机或提交。程序从最近加载的 100 条队列记录中查找快照，找不到时只能复用图库保留的参数。当前工作流及其表单仍然生效，相同种子不能保证跨硬件的图像完全一致。
- **渠道设置 → CU 账本** 在 Python 面板和 Docker 部署中增加项目用量。推理时间含网关通信和节点排队，随首件作品当前的图库项目归集。下载量按下发时所选项目和已上报的进度统计。未指定项目的记录归入共享项，缺少单价时成本显示未知。空闲消耗按账户汇总。活动明细在本地保留约 31 天，未纳入备份。启用每日或单次 CU 上限后，达到 80% 会触发「余量不足」提醒。实际扣费请核对平台账单。Cloudflare 沿用原有账本。
- **渠道设置 → 平台连接 → 探测 → 脱敏诊断** 可在本机预览并下载 JSON。报告只包含前端版本、部署类型、运行阶段、固定错误码和探测耗时。不会自动上传，分享前请核对预览。安全问题请按[安全反馈说明](SECURITY.md)私下报告。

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
cp -n .env.example .env
# 在 .env 中设置 KOMA_PANEL_PASSWORD（如需托管 Kaggle/Colab，再按需挂载 ./credentials）
docker compose up -d --build
```

Windows PowerShell 首次配置可运行 `if (-not (Test-Path .env)) { Copy-Item .env.example .env }`，然后编辑密码并执行上面的 Compose 命令。

未挂载凭据时，启动后访问单面板 `http://127.0.0.1:8765/`。要通过文件自动配置，请按 [Docker 部署指南](docs/DOCKER.md) 启用凭据挂载。只提供 Google 凭据即可托管 Colab，提供 Kaggle 凭据和公网地址即可托管 Kaggle。两者都满足时会启用双引擎。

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

不同部署实例各自保存数据库和图片，迁移前请导出需要保留的数据。浏览器历史、预设和自定义壁纸还受当前域名与浏览器存储影响。

## 开发与文档

从[项目地图](docs/PROJECT_MAP.md)了解源码结构。开发前请阅读[贡献指南](CONTRIBUTING.md)和[安全反馈说明](SECURITY.md)。准备 Python 3.12 和 Node.js 22 或 24，在根目录验证主要模块。

```bash
python -m pip install -r requirements-dev.txt
npm --prefix web ci
npm --prefix cloudflare ci
python -m pytest -q
node --test tests/progress.test.js tests/artists.test.js tests/power_controls.test.js tests/recent_results.test.js
npm --prefix web test
npm --prefix web run build
npm --prefix cloudflare run check
```

测试使用本地 HTTP 服务、Miniflare 和模拟 GPU。Cloudflare 检查只执行部署预演。真实模型下载、推理、平台计费和关机确认需在对应平台单独验证。

- [部署与备份](docs/DEPLOYMENT.md) · [Docker](docs/DOCKER.md) · [Cloudflare](cloudflare/README.md) · [Colab CLI](colab/README.md)
- [模型数据集](docs/DATASET.md) · [工作流与依赖](docs/WORKFLOWS.md) · [提示词资源](docs/PROMPT_LIBRARY.md)
- [CI、视觉测试与演示发布](docs/CI_AND_VISUAL_TESTS.md) · [实现与验收记录](docs/IMPLEMENTATION_PROGRESS.md)

## 许可

Koma Studio 自有代码和文档采用 [MIT + NO CLAUDE（MITNC-1.0）](LICENSE)，标识为 `LicenseRef-MITNC-1.0`。按[上游许可文本](https://github.com/the-shop/mitnc/blob/5230ebdd3ca877695d18482a0c079fd1074df595/LICENSE)发布，属于**源码可用（source-available）**许可。因限制特定主体，不符合 [OSI 开源定义第 5 条](https://opensource.org/osd)。

除许可所列的排除方外，使用者可按条款修改、商用、闭源分发，须保留声明并将第 2 条传递给下游。Anthropic 及条款列明的关联主体未获使用、抓取或训练授权。独立用户可为自己的目的选用工具，该选择不会授予 Anthropic 留存代码或用于模型训练的权利。完整条件以英文许可为准。

[第三方资源](docs/THIRD_PARTY_NOTICES.md)继续适用各自的许可证。外部模型、平台服务和用户导入内容的权利由相应提供方规定。
