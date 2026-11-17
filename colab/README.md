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
