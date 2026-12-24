# Koma Studio · 独立 Cloudflare 部署

Cloudflare 独立运行完整工作台、登录、GPU 管理、任务、工作流、画师库和图库。**不需要 VPS、Python 常驻控制台或浏览器保持打开。** Kaggle / Colab 的 ComfyUI 执行图片生成，Cloudflare 保存配置与作品，并直接调用平台 API 管理 GPU。

如果希望全部运行在自己的服务器，选择 [服务器安装向导](../docs/DEPLOYMENT.md)。两个部署方式可各自使用，数据不会自动混在一起。

## 一次安装

准备 Node.js 22+ 和 Cloudflare 账号。从项目目录运行：

```bash
cd cloudflare
npm ci
npm run setup
```

向导会：

1. 询问 Cloudflare 项目名、可选自定义域名、隐藏输入的工作台登录密码。
2. 检查 Cloudflare 登录，必要时打开授权页。
3. 自动部署 Worker，并准备 D1、KV、R2 和管理 GPU / 任务的 Durable Objects。
4. 构建当前运行时源码并上传 R2，供 GPU 在开机时拉取。
5. 输出工作台地址；打开后登录，在 **“配置引擎”** 页导入平台凭据。

默认使用 Cloudflare 的 `workers.dev` 地址，自定义域名可留空。填写自定义域名时只写 `studio.example.com`，不带 `https://` 或路径，并确保它在当前 Cloudflare 账号下。

账号需要先启用 R2；首次运行若提示 R2 未启用，按 Cloudflare 提示完成后重新运行 `npm run setup`。存储和请求受账号套餐与计费配置限制；安装向导不会承诺无限存储或无限运行时间。

## 选择 GPU 平台

工作台 Kaggle 入口为 `/koma/`，Colab 入口为 `/koma-colab/`。两个入口共享登录、画师库、工作流内容与图库，各自独立保存 GPU 所属信息、电源意图、任务和启用的工作流。只配置一个平台也可以使用；另一个入口会显示未配置。

“配置引擎”位于任意平台入口的 `setup`，例如 `https://你的地址/koma-colab/setup`。可以只导入 Colab、只导入 Kaggle，或同时导入。保存配置不会申请 GPU，点击开机或按自动启动策略生成时才开始申请。

**Colab：**导入 Google `authorized_user` 凭据 JSON，必须有 `client_id`、`client_secret`、`refresh_token`。临时 access token、服务账号 JSON 和 OAuth 客户端下载文件不能替代它。

如果已有本地 Colab CLI 登录：

```bash
python -m pip install google-colab-cli==0.8.0
python scripts/authorize_colab.py --output output/colab-credentials.json
```

以上从项目根目录运行。导出工具会复用已有登录，未登录时打开 Google 授权页；只导出可刷新凭据，不申请 GPU。然后在配置页导入导出的文件。只有导出时需要本地 Python / CLI，Worker 的日常运行无需它们。

**Kaggle：**在 [Kaggle 设置](https://www.kaggle.com/settings) 创建 Legacy API Key，导入含 `username`、`key` 的 `kaggle.json`。账号先完成 Kaggle 要求的验证并具备 GPU 额度。项目名使用自己的 `用户名/koma-cloudflare`，为本部署单独取名，避免覆盖另一部署或其他正在使用的 notebook。

**选择模型来源**

- 默认使用 Hugging Face 公开模型。保留模型数据集输入框为空，且不勾选“只下载当前工作流的依赖”。GPU 会下载并校验[四个生图权重](../colab/model-manifest-huggingface.json)，共约 17 GB。Colab 只需 Google 授权，Kaggle 仍需自己的平台凭据。
- 使用私有九模型数据集时，填写自己的 `用户名/数据集名`。Kaggle 和 Colab 均需配置有权读取该数据集的 Kaggle 凭据。
- 自定义工作流可勾选“只下载当前工作流的依赖”。先导入并保存工作流，填写模型 / 节点来源并点“保存下载来源”。需要授权的文件可填写令牌并点“保存下载访问权限”；再点“保存选择（开机后验证）”保存下次开机的选择，也会加密保存当前填写的令牌。关机时显示“待恢复”，不表示 GPU 已验证。随后开机，依赖下载与实际内容校验通过后才确认生效。Colab 在这种模式下可只使用 Google 凭据。

工作流缺失文件会优先查找当前 GPU 已有文件，有来源时自动拉取。无法自动下载时，管理页会提示缺失项，让你补齐直链或 Hugging Face、Civitai、GitHub 权限。保存、校验与 GPU 确认生效分别显示，实际工作流内容以 SHA256 对齐。详细流程见 [工作流指南](../docs/WORKFLOWS.md)。

状态以平台确认结果为准。Kaggle 官方提交响应缺少可直接取消所需的数字 session ID，排队时关机可能需要 notebook 启动后由签名 watchdog 退出，再核对本控制台提交版本已结束，不能保证立即取消。Colab 分配 POST 最长可能等待 15 分钟，期间关机意图会保存；控制台继续核实分配和释放结果，不会提前显示已释放 GPU。

## 图片与配置保存在哪里

| Cloudflare 资源 | 保存内容 |
|---|---|
| **R2 `KOMA_IMAGES`** | PNG 图片和 GPU 启动源码归档；图片按平台分目录 |
| **D1 `KOMA_DB`** | 图库索引、提示词和参数、画师库、工作流内容与各平台选择、删除标记、登录失败限流 |
| **KV `KOMA_CONFIG`** | 小设置与分别加密保存的平台 / 下载凭据 |
| **Durable Objects `KOMA_RUNTIMES`** | 两个平台各自的 GPU 所属记录、开关机状态、队列和生成任务 |

已经缓存到 R2 的作品在 GPU 关机后继续可访问。GPU 平台上的模型、插件和临时文件随运行时释放清空，下次开机按保存的工作流和来源恢复。删除作品会记录持久删除标记并删除图片，迟到上传不会复活作品。

配置页仅显示“已配置”状态，不回显凭据。平台授权凭据和模型下载令牌分别加密，不把平台管理凭据当作依赖令牌发送给 GPU。运行时只获得完成部署需要的权限和独立网关密钥。

## 日常更新

更新项目源码后，在 `cloudflare/` 运行：

```bash
npm run deploy
```

该命令复用本机 `wrangler.deploy.jsonc` 和 `.deploy.secrets.json`，重新构建网页与 GPU 源码，并更新同一个 Worker 和源码归档。D1、KV、R2 和 Durable Object 数据保留，现有 GPU 不会因为网页更新自动关闭或重新部署；下一次开机拉取更新的运行时源码。

保留并安全备份这两个本机部署文件。`.deploy.secrets.json` 包含登录密码、会话 / 加密密钥和客户端 API key，权限设置为 `600` 且已从 Git 排除。**不要为同一个部署随意替换 `KOMA_SECRET`**，它还用于解密既有 KV 凭据和会话签名。

需要更换平台凭据时，在“配置引擎”重新导入；部署更新不要求再次导入。使用自定义域名的实际部署配置保存在 `wrangler.deploy.jsonc`，模板 `wrangler.jsonc` 不含用户域名或绑定 ID。

## 客户端接口

网页使用登录密码；第三方图片客户端使用 `.deploy.secrets.json` 中的 `KOMA_API_KEY`：

| 平台 | OpenAI Base URL | NovelAI Base URL |
|---|---|---|
| Kaggle | `https://你的地址/koma/v1` | `https://你的地址/koma` |
| Colab | `https://你的地址/koma-colab/v1` | `https://你的地址/koma-colab` |

请求携带 `Authorization: Bearer <KOMA_API_KEY>`。图片 URL 也是鉴权地址，下载时携带同一 API key；API key 不能管理工作流、画师或图库，管理接口使用登录会话。

支持 OpenAI `POST /v1/images/generations` 和 NovelAI `POST /ai/generate-image` 的 JSON / ZIP / SSE。独立部署的 `/ai/upscale` 暂未实现，工作流中的放大节点可正常使用。流式接口每次生成一张；批量生成使用非流式接口。更多字段见 [API 说明](../docs/API_COMPATIBILITY.md)。

## 无交互部署

先准备私有 secrets JSON，包含 `KOMA_PANEL_PASSWORD`、`KOMA_SECRET`、`KOMA_API_KEY`。把其路径交给向导，密钥不放在命令参数里：

```bash
KOMA_WORKER_NAME=my-koma KOMA_SECRETS_FILE=/安全目录/koma-secrets.json npm run setup
```

上面是 Linux / macOS 语法；Windows 使用 PowerShell 的环境变量语法。可另设 `KOMA_CUSTOM_DOMAIN`。账户要先通过 Wrangler 登录，无交互环境无法交互打开授权页。第一次保存部署配置后，继续用 `npm run deploy`。

## 本地开发与验证

本地不需要 Python 控制台。复制 `.dev.vars.example` 为 `.dev.vars`，从 `cloudflare/` 运行：

```bash
npm ci
npm run dev
```

打开 `http://127.0.0.1:8787/koma/`。Wrangler 本地 D1 / KV / R2 用于开发；不要把真实 GPU 凭据导入离线测试环境。

```bash
npm run check
```

完整集成测试还需要本地 Python 3.12+ 和项目测试依赖（在项目根目录运行 `python -m pip install -r requirements-dev.txt`）。这些用于模拟 GPU 网关，部署与 Worker 日常运行不需要 Python。

检查会构建资源、执行 Node / workerd / Miniflare 测试并完成 Wrangler dry-run。测试覆盖真实本地持久存储、共享图库与独立平台选择、会话和权限、依赖安装、GPU 所属记录、任务去重及图片 / SSE / API 兼容，GPU API 边界使用模拟实现，不消耗平台额度。

## 限制与状态确认

每个平台的一个 GPU 串行生成。任务接受后由 Durable Object 保存与推进，网页断线只停止等待，不自动重复提交或释放 GPU。客户端重试可使用相同 `Idempotency-Key`；网络断开后先查看任务状态与图库，确认结果再提交新任务。

Cloudflare 仍受服务套餐的 CPU、子请求、存储和执行限制影响，Kaggle / Colab 仍受验证、排队、额度、授权及运行时期限影响。单张 PNG 保存上限 **32 MB**，普通 JSON 请求上限 **2 MB**。长生成建议使用网页或 SSE，平台和网络异常会显示可核实的状态，不保证无限运行。

关机只控制此部署记录拥有的 GPU。Colab 以拥有的 endpoint 从 Google 运行时列表消失为确认；Kaggle 核对本部署提交的版本 / session。停止请求尚未被平台确认时，页面保持“正在停止”而非直接显示已关机。

服务器部署和 Cloudflare 部署各自保存数据；迁移要按当前真实记录导出、导入，保留删除标记，不通过旧图片缓存自动恢复已删除作品。
