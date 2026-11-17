# 在已有 Colab 运行时部署

本目录把项目源码、ComfyUI、鉴权网关和网页控制台部署到普通 Colab。复用私有 Kaggle 数据集中的九个模型，逐个核对 SHA256；另下载项目使用的 Anime LoRA 和 RealESRGAN 放大模型。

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
python colab/deploy.py --kaggle-config 'D:\杂活文件\.kaggle\kaggle.json' --verify
```

Kaggle 凭据必须能读取 `parklijie/moss-image-6lora-8step-dmd-models`。部署归档包含源码，不包含凭据、权重或本地输出；凭据单独上传到当前 VM 的 `~/.kaggle/kaggle.json`，权限为 600。

在同一 notebook 的代码格运行：

```python
from google.colab import output
output.serve_kernel_port_as_iframe(8081, height=1100, cache_in_notebook=False)
```

登录密码和 API key 下载到本地 `output/colab/access.json`。控制台使用 8081，网关使用 8000，ComfyUI 使用 8188；网关和 ComfyUI 只监听回环地址。网页可生图、使用提示词库及管理工作流，Colab 的 GPU 生命周期由 Colab 管理，网页的 Kaggle 开关机和自动开关机在此模式下禁用。

```powershell
colab exec -s moss-colab -f colab/status.py
colab download -s moss-colab /content/moss-runtime/openai-smoke.png output/colab/openai-smoke.png
colab stop -s moss-colab
```

`colab stop` 释放当前 Colab 运行时。`/content` 是临时磁盘，删除运行时会清空源码、模型和服务；下次连接后重新部署。下载的作品、配置和验证回执保留在本地 `output/colab/`。

默认使用项目的 int8 模型、8 步 DMD、Anime LoRA 和默认显存模式（让文本编码器在 T4 上运行）。`smoke_test.py` 通过真实 HTTP 验证控制台登录、网关鉴权、Colab 电源操作隔离，以及 OpenAI PNG 和 NovelAI ZIP 图片的尺寸与完整性，不使用模拟 ComfyUI。

## 服务器自动开关机模式

常驻服务器上以独立 `moss-colab-panel` 进程运行 `panel.panel:app`，监听 `127.0.0.1:25679`，nginx 转发 `/moss-colab/`。原 `moss-panel` 继续服务 Kaggle 的 `/moss/`。两进程设相同 `MOSS_PANEL_PASSWORD`、`MOSS_SECRET`、客户端 `MOSS_API_KEY` 和 `ARTIST_LIBRARY_DB`；各自使用独立 `MOSS_POWER_STATE_FILE`、`MOSS_WORKFLOW_LIBRARY`。

Colab 进程另需配置：

```dotenv
MOSS_RUNTIME_PROVIDER=colab
MOSS_KERNEL=colab:moss-colab
MOSS_BASE_PATH=/moss-colab
MOSS_COLAB_SESSION=moss-colab
MOSS_COLAB_STATE=/home/ubuntu/moss/colab-private/state.json
MOSS_COLAB_PYTHON=/home/ubuntu/moss/colab-venv/bin/python
MOSS_COLAB_CLI=/home/ubuntu/moss/colab-venv/bin/colab
MOSS_COLAB_AUTH=adc
GOOGLE_APPLICATION_CREDENTIALS=/home/ubuntu/moss/colab-private/oauth-adc.json
MOSS_COLAB_KAGGLE_CONFIG=/home/ubuntu/.kaggle/kaggle.json
MOSS_COLAB_ACCESS_FILE=/home/ubuntu/moss/colab-private/access.json
```

私有目录权限 700，OAuth ADC、会话、运行时密钥及环境文件权限 600。`access.json` 与本地 CLI 部署格式相同，服务器的 `MOSS_GATEWAY_KEY` 使用其中 `api_key`。`colab/manager.py` 自动恢复具名会话，持久保存分配 UUID 和拥有的 endpoint，只有核实对应运行时消失才显示关机；状态查询失联不会释放用户运行中的 GPU。

开机自动下载并校验九个 Kaggle 模型、启动 ComfyUI 和鉴权网关，再建立 HTTPS 隧道。Colab 保留 ComfyUI 默认显存策略和 RAM pressure cache；`moss_cleanup_guard.py` 保护 Easy-Use 的清理节点，在系统内存不足以容纳 GPU 权重时保留模型缓存，防止强制卸载导致内存溢出，原工作流节点、连接及 hash 保持不变。T4 上原六 LoRA 工作流 512×512、8 步实测热生成为 14.45 秒和 14.13 秒，冷启动加载约 97 秒。网关依赖安装器在任务空闲后加载新节点；用户作品经 `/moss-colab/files/` 鉴权下载。`/content` 随 GPU 释放清空，服务器保存的工作流、画师串及访问配置在下一次开机后恢复。
