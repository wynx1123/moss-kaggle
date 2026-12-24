# 魔搭与 AMD Radeon Cloud 接入

本页介绍如何在已有的 AMD Radeon Cloud 或魔搭 ModelScope 实例内手动启动工作台。网页的「渠道设置」提供 AMD 入口。魔搭请按下文在 Notebook 终端运行命令，使用平台私有预览访问。远程接入前请先核对实例的使用条款。

## 机器与运行环境

| 渠道 | 实例 | 内存 | 显存 | 推理后端 |
|---|---|---|---|---|
| 魔搭 | CPU，8 核 | 32 GB | 0 | CPU |
| 魔搭 | NVIDIA GPU，8 核 | 32 GB | 24 GB | CUDA |
| 魔搭 | AMD GPU，23 核 | 200 GB | 192 GB | ROCm |
| AMD Radeon Cloud | 1 GPU，16 核 | 55 GB | 连接后实测 | ROCm |

表中是截图的规格；保存连接文件和健康检查时使用设备实际显存。AMD 官方云的 55 GB 是系统内存，不作为显存参与路由。魔搭 AMD 实例和 AMD 官方云是不同渠道。

魔搭截图明确提示免费 Notebook 不应被远程调用。这类实例只在平台允许的 Notebook 内使用；远程算力池应选择平台明确允许提供外部 API 的实例或服务。启动器默认只监听实例的 `127.0.0.1`，`--tunnel` 仅供允许外部访问的部署使用。

## 在平台准备实例

1. 在平台手动启动实例，进入 Notebook 的 Linux 终端。
2. 上传并解压完整项目源码，或克隆自己的项目仓库，进入含 `notebooks/`、`colab/` 和 `koma_api.py` 的目录。
3. 选择已预装 PyTorch 的镜像：NVIDIA 用 CUDA；AMD 用 ROCm。AMD 截图的 Base 镜像为 ROCm 7.2.4、Python 3.12、PyTorch 2.10.0。魔搭 AMD 用其 ROCm 镜像。
4. 确保 `git`、Python 和 `pip` 可用；编译可选 LLM 时还需要 CMake 所需的 C/C++ 编译工具，AMD 需要 ROCm 开发工具链和 `hipcc`。

启动器会检测 PyTorch 后端和实际设备。AMD 镜像缺少 HIP 或看不到 GPU 时直接报错。安装依赖时固定已安装的 `torch`、`torchvision`、`torchaudio` 版本，避免把平台 ROCm 换成其他轮子；依赖版本冲突时需要换兼容镜像或工作流。

## 选择要部署的模型

在实例的 Linux 终端进入项目根目录。下文示例使用 AMD Radeon Cloud。选择魔搭时，按下表替换两项参数。**每次只运行一条部署命令**，生图和对话示例都需要网关端口 8000。计划一次验收两个模型时，可直接使用后面的双模型实测脚本。

| 实例 | 启动参数 |
|---|---|
| AMD Radeon Cloud | `--provider amd --instance-type gpu` |
| 魔搭 NVIDIA | `--provider modelscope --instance-type gpu` |
| 魔搭 AMD | `--provider modelscope --instance-type amd` |
| 魔搭 CPU | `--provider modelscope --instance-type cpu` |

### MOSS 生图一键模板

```bash
python notebooks/bootstrap.py --provider amd --instance-type gpu --builtin-models --model-source huggingface --smoke-image --with-panel
```

首次运行会安装 ComfyUI 和依赖，从公开 Hugging Face 清单下载约 15.83 GiB 的主模型、文本编码器、VAE 和 8 步 LoRA，并按 `colab/model-manifest-huggingface.json` 校验 SHA256。该路径无需 Kaggle 凭据。镜像下载失败会尝试原始地址。

使用已有私有 Kaggle 数据集时，请先在实例的 `~/.kaggle/kaggle.json` 配置有读取权限的账号，执行 `export KOMA_COLAB_MODEL_DATASET='自己的账号/数据集名'`，再将启动命令改成 `--model-source kaggle`。此模式会下载完整归档，权重需匹配[私有模型清单](../colab/model-manifest.json)。

`--smoke-image` 会实际消耗算力。它验证受保护的接口，使用内置工作流生成一张 256×256 的图，并检查 PNG 能否解码、尺寸是否正确、画面是否为纯色。通过后才启动面板并写入节点连接文件。记录在 `koma-notebook-runtime/image-smoke.json`。省略此参数可以跳过推理，这时启动成功只说明服务已启动。此检查无法判断画面质量，首次验收还应打开面板生成并查看一张目标分辨率的图。AMD 上的 INT8 ConvRot 算子仍需在目标镜像上实测。

### Qwen3.5 4B 视觉对话

```bash
python notebooks/bootstrap.py --provider amd --instance-type gpu --llm-preset qwen3.5-4b-vision-q4 --with-panel
```

这条命令专用于 AMD 轻量验收。启动器会编译或复用 llama-server，下载并校验约 3.34 GiB 的权重和视觉投影，启动独立对话网关，并检查中文、算术、代码和识图。查看 `llm-download.json`、`llm-bootstrap.json` 和 `llm-smoke.json` 可定位下载、启动和推理进度。加 `--no-smoke` 会将推理状态记为 `skipped`。默认 AMD 分享包使用更大的 `qwen4-amd-verified`，规格见 [AMD 快速部署](AMD_QUICKSTART.md)。

### 只准备网关或安装自定义工作流

```bash
python notebooks/bootstrap.py --provider amd --instance-type gpu --with-panel
```

这条命令安装 ComfyUI 并启动网关、面板，默认不下载内置模型。追加 `--workflow /workspace/my-workflow.json` 可导入 API JSON、UI JSON 或带来源的 Koma 工作流。按工作流要求提供可访问的权重和自定义节点。`--with-llm` 会额外准备 llama-server，之后可在面板手动配置 GGUF。独立对话参数 `--llm-preset`、`--template-file`、`--llm-only` 与生图配置互斥。

## 登录和验证

1. 等到终端输出 `"status": "ready"`。默认工作目录为项目下的 `koma-notebook-runtime/`。可在部署时追加 `--work /workspace/koma-runtime` 改到源码目录外的私有位置。
2. 通过平台的私有端口预览打开实例上的 `http://127.0.0.1:8081/`，在实例文件管理器中查看 `panel-access.json` 的 `password` 并登录。面板自动对接 `http://127.0.0.1:8000` 的网关。无需导入连接码。`--panel-port` 可以调整面板端口。浏览器直接访问本地电脑的回环地址无法打开云实例。
3. 在实例终端执行下面的只读命令，校验凭据和已就绪的服务能力。它读取 `node.json`，访问受保护的 `/v1/models` 与公开的 `/health`，输出脱敏 JSON。`ok` 为 `true` 且退出码为 0 表示通过。单看面板 `/healthz` 返回 200 只能说明面板进程在线。

```bash
python scripts/verify_deployment.py --node koma-notebook-runtime/node.json --mode ready
```

要复测正在运行的模型，将 `ready` 改成 `llm` 或 `image`，每次都会提交一条推理请求。`image` 检测到已选自定义工作流会直接退出，避免自动切换或运行未知工作流。首次加载较慢时可追加 `--timeout 1800`，超时后先核对任务状态再重试，服务端可能仍在执行。

## 在独立 AMD 实例依次验收两个模型

准备一台端口 8000、8081、8090、8188 空闲且至少有 32 GiB 可用磁盘的 Linux ROCm 实例。确保工作目录 `./private-run` 尚不存在。可在本机运行 `python scripts/build_amd_test_bundle.py`，将生成的源码 ZIP 上传到新目录并解压，或直接使用当前项目源码。只在准备好承担下载和推理费用后，在实例终端执行下列命令。

```bash
python tests/test_measure_notebook.py -q && python scripts/measure_notebook.py --work ./private-run --minutes 90 --max-gib 40
```

离线检查通过后，脚本依次启动 MOSS 生图和 Qwen3.5 4B 视觉对话，按轮清理本次启动的服务。它会预留 30 秒和 2 GiB，采样整个实例的非回环接收流量，其他程序的下载也会计入。采样可能有偏差，平台账单以实际使用量为准。查看 `private-run/result.json` 中两轮的 `ok`、`seconds` 和 `received_bytes`。失败时检查对应子目录的 `bootstrap.log` 和自检记录。脚本不会释放云实例，测试结束后仍须到平台确认停止或销毁。

## 可选的远程算力池接入

只有平台和当前实例允许外部访问时才启用此功能。跨机器部署时，面板所在服务器必须能访问网关。独立 Cloudflare 工作台需要可达的 HTTPS 网关地址。Notebook 网页登录地址不能作为网关地址。

1. 在支持远程调用的 AMD 实例上使用平台允许的 HTTPS 转发，或给部署命令追加 `--tunnel`，仅转发网关 8000。启动器优先使用可用的 `rc-tunnel`，否则尝试 `cloudflared`。面板 8081 保持私有。
2. 将工作目录下 `node.token` 的 `koma-node://...` 连接码私下导入工作台，或导入 `node.json`。`--print-token` 会把完整连接码打印在终端，避免在录屏、公开日志或共享 Notebook 中使用。
3. 查看节点健康检查、设备显存和实际可用能力。实例重建或临时隧道地址变化后重新导入连接。远程节点停用或删除后，仍须在平台控制台检查实例计费状态。

`access.json` 保存可复用的网关密钥。`node.json`、`node.token`、`panel-access.json` 和 `.panel-secret` 均为私有文件。不要提交工作目录，分享问题时仅提供脱敏报告。默认工作目录已从 Git 和源码归档排除。自定义工作目录请放在仓库外。

## 电源、销毁与数据

魔搭与 AMD 的实例创建、开机、停止和销毁由平台管理。启动器在已运行的实例内自动部署服务。普通部署命令返回后，网关和面板仍在后台运行。切换模型或实例类型前，先从平台停止已有服务或重启运行时。重复执行同一部署命令时，启动器会尝试复用当前工作目录的健康服务。

AMD 截图允许 2 / 8 小时后自动销毁，销毁会删除临时工作区。结束前保存作品、工作流和模型来源。实例重建后重新运行脚本并更新连接；临时隧道地址也可能变化。

作品仍存入当前工作台的图库空间；顶层 Kaggle / Colab 工作区与其自动电源策略继续沿用原有机制。新渠道没有独立的顶层图库命名空间。连接状态在算力池查看。

## 排错

- **GPU 未检测到或后端不匹配**：检查平台镜像及 GPU 分配。AMD 的 `torch.version.hip` 应有值，`torch.cuda.is_available()` 应为真。
- **端口 8188 / 8000 / 8081 被占用**：停止该实例已有服务，或使用干净实例。启动失败会清理本次启动的服务；运行日志在工作目录的 `comfy.log`、`gateway.log`、`panel.log`、`tunnel.log`。
- **健康检查离线**：核对地址可达性、连接文件是否来自当前实例、平台是否允许外部访问及网关密钥。不要使用已经过期的隧道地址。
- **工作流缺少模型或自定义节点**：补齐工作流中的模型来源与访问令牌；CUDA 专用节点需要替换为 CPU / ROCm 支持的实现。
- **没有符合任务的节点**：检查启用状态、健康检查结果、任务能力标签和实际显存门槛。
