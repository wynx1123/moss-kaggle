# Colab 部署与本地 CLI

Colab 可以由 [服务器控制台](../docs/DEPLOYMENT.md) 或 [独立 Cloudflare 控制台](../cloudflare/README.md) 自动申请、部署和关机，两种方式都与 Kaggle 并存。新安装优先使用对应向导，配置自己的 Google 凭据和可访问的模型数据集；两个部署的数据独立，需要分别导入工作流和画师串。

下面的本地 CLI 方式用于已有浏览器运行时。它把源码、ComfyUI、鉴权网关和观察面板部署到该 VM，复用 Kaggle 模型数据集并逐个核对 `colab/model-manifest.json` 中的九个 SHA256；另下载 Anime LoRA 和 RealESRGAN 放大模型。使用自己的数据集副本时，目录、文件和校验值应与模型清单匹配。

## 接入已有浏览器运行时

本地 CLI 使用 `google-colab-cli==0.8.0`。官方当前支持 Linux / macOS；本次已在 Windows Python 3.12 中验证登录、会话接入、文件传输和远程执行。OAuth 凭据由 CLI 保存到系统凭据管理器。

```powershell
uv tool install google-colab-cli==0.8.0
colab sessions
```

在浏览器的 Colab notebook 中连接 T4；保持只有这一台运行时。使用 CLI 自己的 Python 运行 `adopt_session.py`，它登记现有运行时为 `moss-colab`，不会另申请 GPU。Windows 示例：

```powershell
$colabPython = Join-Path (uv tool dir) 'google-colab-cli/Scripts/python.exe'
& $colabPython colab/adopt_session.py
colab status -s moss-colab
$kaggleConfig = Join-Path $env:USERPROFILE '.kaggle/kaggle.json'
python colab/deploy.py --kaggle-config $kaggleConfig --verify
```

Kaggle 凭据必须能读取配置的模型数据集。指定自己的副本时，在部署前设置 `$env:MOSS_COLAB_MODEL_DATASET='你的账户/你的数据集'`；未设置时使用项目代码中的默认数据集。部署归档只包含源码与公共示例，不包含凭据、权重、部署 secrets、私有运行数据或本地输出；凭据单独上传到当前 VM 的 `~/.kaggle/kaggle.json`，权限为 600。

在同一 notebook 的代码格运行：

```python
from google.colab import output
output.serve_kernel_port_as_iframe(8081, height=1100, cache_in_notebook=False)
```

登录密码和 API key 下载到本地 `output/colab/access.json`。观察面板使用 8081，网关使用 8000，ComfyUI 使用 8188；网关和 ComfyUI 只监听回环地址。网页可生图、使用提示词库及管理工作流，本地观察模式的 GPU 开关机禁用，释放运行时使用 CLI 或 Colab。使用 managed 服务器或独立 Worker 后，自动开关机在管理控制台提供。

```powershell
colab exec -s moss-colab -f colab/status.py
colab download -s moss-colab /content/moss-runtime/openai-smoke.png output/colab/openai-smoke.png
colab stop -s moss-colab
```

`colab stop` 释放当前 Colab 运行时。`/content` 是临时磁盘，删除运行时会清空源码、模型和服务；下次连接后重新部署。下载的作品、配置和验证回执保留在本地 `output/colab/`。

默认使用项目的 int8 模型、8 步 DMD、Anime LoRA 和默认显存模式（让文本编码器在 T4 上运行）。`smoke_test.py` 通过真实 HTTP 验证控制台登录、网关鉴权、Colab 电源操作隔离，以及 OpenAI PNG 和 NovelAI ZIP 图片的尺寸与完整性，不使用模拟 ComfyUI。

## 服务器自动开关机模式

新安装使用 `python scripts/setup_server.py`，它创建两平台配置和共享数据目录；具体步骤见服务器指南。以下变量供已有双进程服务器手动维护使用，把示例目录替换成自己的部署目录。

已有服务器可用独立 `moss-colab-panel` 进程运行 `panel.panel:app`，监听 `127.0.0.1:25679`，nginx 转发 `/moss-colab/`。原 `moss-panel` 继续服务 Kaggle 的 `/moss/`。两进程设相同 `MOSS_PANEL_PASSWORD`、`MOSS_SECRET`、客户端 `MOSS_API_KEY`、`ARTIST_LIBRARY_DB` 和 `MOSS_GALLERY_DB`；各自使用独立 `MOSS_POWER_STATE_FILE`、`MOSS_WORKFLOW_LIBRARY`、`MOSS_IMAGE_CACHE`。

Colab 进程另需配置：

```dotenv
MOSS_RUNTIME_PROVIDER=colab
MOSS_KERNEL=colab:moss-colab
MOSS_BASE_PATH=/moss-colab
MOSS_COLAB_SESSION=moss-colab
MOSS_COLAB_STATE=/srv/moss/colab-private/state.json
MOSS_COLAB_PYTHON=/srv/moss/colab-venv/bin/python
MOSS_COLAB_CLI=/srv/moss/colab-venv/bin/colab
MOSS_COLAB_AUTH=adc
GOOGLE_APPLICATION_CREDENTIALS=/srv/moss/colab-private/oauth-adc.json
MOSS_COLAB_KAGGLE_CONFIG=/srv/moss/kaggle-private/kaggle.json
MOSS_COLAB_ACCESS_FILE=/srv/moss/colab-private/access.json
```

私有目录权限 700，OAuth ADC、会话、运行时密钥及环境文件权限 600。`access.json` 与本地 CLI 部署格式相同，服务器的 `MOSS_GATEWAY_KEY` 使用其中 `api_key`。`colab/manager.py` 自动恢复具名会话，持久保存分配 UUID 和拥有的 endpoint，只有核实对应运行时消失才显示关机；状态查询失联不会释放用户运行中的 GPU。

开机下载并校验配置数据集中的九个模型、启动 ComfyUI 和鉴权网关，再建立 HTTPS 隧道。Colab 保留 ComfyUI 默认显存策略和 RAM pressure cache；`moss_cleanup_guard.py` 保护 Easy-Use 的清理节点，原工作流节点、连接及 hash 保持不变。缺失工作流依赖使用已保存来源和访问令牌补齐；新节点在任务空闲后加载。作品经 `/moss-colab/files/` 鉴权下载，服务器缓存可在关机后读取。`/content` 随 GPU 释放清空，服务器保存的工作流、画师串和访问配置供下一次开机恢复。

## 独立 Cloudflare 自动开关机模式

在 `cloudflare/` 运行 `npm run setup`，完成 Worker 与 D1/KV/R2 部署，在「配置引擎」导入 Google authorized_user 凭据和模型数据集权限。此模式不依赖上述服务器或本机 CLI 常驻；Durable Object 管理运行时、开关机与生成任务，工作流和图库元数据保存到 D1，图片保存到 R2，凭据加密保存到 KV。关机后继续保留已保存图片与工作流。

本地 CLI 登记的 `moss-colab` 与独立 Worker 分配的运行时分别管理。已有运行时的观察面板不应代替管理控制台修改电源意图。工作流格式和生图协议通用，迁移时导出、导入 JSON，访问凭据另行配置；完整差异见 [API 指南](../docs/API_COMPATIBILITY.md)。
