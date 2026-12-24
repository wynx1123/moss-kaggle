# Colab 部署与本地 CLI

Colab 可以由 [服务器控制台](../docs/DEPLOYMENT.md)、[Docker 控制台](../docs/DOCKER.md) 或 [独立 Cloudflare 控制台](../cloudflare/README.md) 自动申请、部署和关机。新安装可单独使用 Colab。首次由本人完成 Google 授权，之后在工作台开机即可复用授权。只有选择 Kaggle 私有模型数据集时才需要额外提供 Kaggle 凭据。

下面的本地 CLI 方式用于已有浏览器运行时。它把源码、ComfyUI、鉴权网关和观察面板部署到该 VM。默认从 Hugging Face 拉取四个核心权重，共约 17 GB，按[模型清单](model-manifest-huggingface.json)逐个核对 SHA256。默认 `image-lite` 配置使用 8 步 DMD，关闭额外的 Anime LoRA 和 RealESRGAN 放大。

## 接入已有浏览器运行时

本地 CLI 使用 `google-colab-cli==0.8.0`。官方当前支持 Linux / macOS；本次已在 Windows Python 3.12 中验证登录、会话接入、文件传输和远程执行。OAuth 凭据由 CLI 保存到系统凭据管理器。

```powershell
uv tool install google-colab-cli==0.8.0
colab sessions
```

在浏览器的 Colab notebook 中连接 T4；保持只有这一台运行时。使用 CLI 自己的 Python 运行 `adopt_session.py`，它登记现有运行时为 `koma-colab`，不会另申请 GPU。Windows 示例：

```powershell
$colabPython = Join-Path (uv tool dir) 'google-colab-cli/Scripts/python.exe'
& $colabPython colab/adopt_session.py
colab status -s koma-colab
python colab/deploy.py --verify
```

命令中的 `--verify` 会在当前 GPU 运行真实出图验证并下载结果，消耗平台额度。只想部署时可以去掉此参数。使用自己的九模型数据集时，在上面的部署步骤改用下面这组命令。

```powershell
$env:KOMA_COLAB_MODEL_DATASET = '你的账户/你的数据集'
$kaggleConfig = Join-Path $env:USERPROFILE '.kaggle/kaggle.json'
python colab/deploy.py --kaggle-config $kaggleConfig --verify
```

要恢复公开模型，设置 `$env:KOMA_COLAB_MODEL_DATASET = 'huggingface'`。私有数据集需要相应的读取权限。部署归档只包含源码与公共示例，私有数据集所需的 Kaggle 凭据会单独上传到当前 VM 的 `~/.kaggle/kaggle.json`。

在同一 notebook 的代码格运行：

```python
from google.colab import output
output.serve_kernel_port_as_iframe(8081, height=1100, cache_in_notebook=False)
```

登录密码和 API key 下载到本地 `output/colab/access.json`。观察面板使用 8081，网关使用 8000，ComfyUI 使用 8188；网关和 ComfyUI 只监听回环地址。网页可生图、使用提示词库及管理工作流，本地观察模式的 GPU 开关机禁用，释放运行时使用 CLI 或 Colab。使用 managed 服务器或独立 Worker 后，自动开关机在管理控制台提供。

```powershell
colab exec -s koma-colab -f colab/status.py
colab download -s koma-colab /content/koma-runtime/openai-smoke.png output/colab/openai-smoke.png
colab stop -s koma-colab
```

`colab stop` 释放当前 Colab 运行时。`/content` 是临时磁盘，删除运行时会清空源码、模型和服务；下次连接后重新部署。下载的作品、配置和验证回执保留在本地 `output/colab/`。

`smoke_test.py` 通过真实 HTTP 验证控制台登录、网关鉴权、Colab 电源操作隔离，以及 OpenAI PNG 和 NovelAI ZIP 图片的尺寸与完整性。验证结果保存在 `output/colab/smoke-receipt.json`。验证完成或出现异常后，请及时停止本次测试的运行时并在平台确认已释放。

## 服务器自动开关机模式

新安装使用 `python scripts/setup_server.py`，它创建两平台配置和共享数据目录；具体步骤见服务器指南。以下变量供已有双进程服务器手动维护使用，把示例目录替换成自己的部署目录。

已有服务器可用独立 `koma-colab-panel` 进程运行 `panel.panel:app`，监听 `127.0.0.1:25679`，nginx 转发 `/koma-colab/`。原 `koma-panel` 继续服务 Kaggle 的 `/koma/`。两进程设相同 `KOMA_PANEL_PASSWORD`、`KOMA_SECRET`、客户端 `KOMA_API_KEY`、`ARTIST_LIBRARY_DB` 和 `KOMA_GALLERY_DB`；各自使用独立 `KOMA_POWER_STATE_FILE`、`KOMA_WORKFLOW_LIBRARY`、`KOMA_IMAGE_CACHE`。

Colab 进程另需配置：

```dotenv
KOMA_RUNTIME_PROVIDER=colab
KOMA_KERNEL=colab:koma-colab
KOMA_BASE_PATH=/koma-colab
KOMA_COLAB_SESSION=koma-colab
KOMA_COLAB_STATE=/srv/koma/colab-private/state.json
KOMA_COLAB_PYTHON=/srv/koma/colab-venv/bin/python
KOMA_COLAB_CLI=/srv/koma/colab-venv/bin/colab
KOMA_COLAB_AUTH=adc
GOOGLE_APPLICATION_CREDENTIALS=/srv/koma/colab-private/oauth-adc.json
KOMA_COLAB_MODEL_DATASET=huggingface
# 选择私有模型数据集时，改填 用户名/数据集名 并启用下一行
# KOMA_COLAB_KAGGLE_CONFIG=/srv/koma/kaggle-private/kaggle.json
KOMA_COLAB_ACCESS_FILE=/srv/koma/colab-private/access.json
```

私有目录权限 700，OAuth ADC、会话、运行时密钥及环境文件权限 600。`access.json` 与本地 CLI 部署格式相同，服务器的 `KOMA_GATEWAY_KEY` 使用其中 `api_key`。`colab/manager.py` 自动恢复具名会话，持久保存分配 UUID 和拥有的 endpoint，只有核实对应运行时消失才显示关机；状态查询失联不会释放用户运行中的 GPU。

开机后，运行时会下载并校验所选模型，启动 ComfyUI 和鉴权网关，再建立 HTTPS 隧道。Colab 保留 ComfyUI 默认显存策略和 RAM pressure cache。`koma_cleanup_guard.py` 保护 Easy-Use 的清理节点，原工作流节点、连接及 hash 保持不变。缺失工作流依赖使用已保存来源和访问令牌补齐，新节点在任务空闲后加载。作品经 `/koma-colab/files/` 鉴权下载，服务器缓存可在关机后读取。`/content` 随 GPU 释放清空，服务器保存的工作流、画师串和访问配置供下一次开机恢复。

## 独立 Cloudflare 自动开关机模式

在 `cloudflare/` 运行 `npm run setup`，完成 Worker 与 D1/KV/R2 部署，在「配置引擎」完成 Google 授权或导入 `authorized_user` 凭据。此模式不依赖上述服务器或本机 CLI 常驻。Durable Object 管理运行时、开关机与生成任务，工作流和图库元数据保存到 D1，图片保存到 R2，凭据加密保存到 KV。关机后继续保留已保存图片与工作流。

本地 CLI 登记的 `koma-colab` 与独立 Worker 分配的运行时分别管理。已有运行时的观察面板不应代替管理控制台修改电源意图。工作流格式和生图协议通用，迁移时导出、导入 JSON，访问凭据另行配置；完整差异见 [API 指南](../docs/API_COMPATIBILITY.md)。
