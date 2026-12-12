# 魔搭与 AMD Radeon Cloud 接入

工作台提供魔搭 ModelScope 与 AMD Radeon Cloud 两个 Notebook 算力渠道。节点通过带密钥的 Koma 网关加入算力池，参与图片、视频和可选 LLM 任务调度。Python 面板和独立 Cloudflare 均支持。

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

## 启动网关

按机器选择一个命令：

```bash
# 魔搭 CPU
python notebooks/bootstrap.py --provider modelscope --instance-type cpu

# 魔搭 NVIDIA
python notebooks/bootstrap.py --provider modelscope --instance-type gpu

# 魔搭 AMD
python notebooks/bootstrap.py --provider modelscope --instance-type amd

# AMD Radeon Cloud
python notebooks/bootstrap.py --provider amd --instance-type gpu
```

默认使用项目下的 `koma-notebook-runtime/`，安装 ComfyUI 和项目依赖，不下载内置 MOSS 模型。此目录已排除在 Git 和源码归档之外。自定义工作目录时建议放在项目源码以外，例如追加 `--work /workspace/koma-runtime`。

按需追加参数：

| 参数 | 用途 |
|---|---|
| `--workflow /path/workflow.json` | 安装 ComfyUI API JSON、UI JSON 或包含模型来源的 Koma 工作流；缺失来源或授权时返回明确错误 |
| `--builtin-models` | 下载并校验内置 MOSS 四个核心权重，需 `~/.kaggle/kaggle.json` 及对应私有数据集访问权限 |
| `--with-llm` | 编译 CPU / CUDA / ROCm 对应的 llama-server，之后通过工作台 LLM 页面配置 GGUF 模型 |
| `--tunnel` | 建立只转发网关 8000 端口的公网 HTTPS 地址：AMD Radeon Cloud 优先自动检测并复用内置 `rc-tunnel`，其余平台回退至 `cloudflared`（自动支持 `KOMA_GITHUB_PROXY`） |
| `--print-token` | 在终端打印一键连接码 `koma-node://...`（同步写入 `0600` 权限的 `node.token`），可直接粘贴到工作台一键接入并测活 |

> **国内 / AMD 云优化提示**：面板生成的自动拉取命令默认使用 **无 blob 稀疏浅克隆**（仅下载 ~250 KB 运行时文件，跳过示例图片与前端测试截图）并按 `ghfast.top` → `gh-proxy.org` → 直连顺序自动回退；启动器针对 `amd` 与 `modelscope` 会自动注入 `KOMA_GITHUB_PROXY=https://ghfast.top,https://gh-proxy.org` 与 `KOMA_SKIP_COMFY_TEMPLATES=1`（过滤 600+ MB 冗余模板包）。AMD Base 镜像未预装 `unzip` 时，可使用 `python3 -m zipfile -e <archive.zip> .` 解压项目源码。

例如，在允许外部访问的 AMD 实例上安装自己的 ROCm 兼容工作流并输出连接码：

```bash
python notebooks/bootstrap.py --provider amd --instance-type gpu \
  --workflow /workspace/my-workflow.json --tunnel --print-token
```

CPU 适合小模型与调试。大显存不保证 CUDA 专用自定义节点、量化算子或内置 MOSS 量化模型能在 AMD 上运行；需要工作流及其依赖支持对应后端。

## 3 步极速导入工作台

1. 打开工作台左侧的 **魔搭** 或 **AMD Radeon** 独立工作台，点选对应实例规格卡片，一键复制启动命令。
2. 在实例终端进入项目目录运行该命令，等待输出 `KOMA 一键连接码`（`koma-node://...`）或 `node.json` 路径。
3. 将 `koma-node://...` 连接码粘贴到向导第 3 步输入框并点击 **一键接入**（也支持导入 `node.json` 或手动填写表单），系统会自动保存节点并立刻执行健康检查与显存探测。
4. 前往左侧导航栏 **负载探针**，可实时查看所有平台（Kaggle / Colab / 魔搭 / AMD / 外部节点）的在线状态、延迟（ms）、显存已用/总量、CPU、系统内存、磁盘剩余与当前队列负载（默认每 5 秒自动轮询，支持暂停与手动探测）。
5. 在任意在线节点的探针卡片上点击 **模型下载**，即可通过 HuggingFace、HF-Mirror（国内镜像）、ModelScope（魔搭）或直链 HTTPS URL 下发后台下载任务并自动软链至 ComfyUI 目标目录，实时追踪下载进度；也可通过 **Google Drive 模型库**（复用 Colab OAuth 凭据，含 `drive.readonly` 权限）检索云盘中的 `.safetensors`（LoRA）与 `.gguf`（模型）并一键下发到节点。

网关地址必须能由部署工作台的服务器访问。默认 `http://127.0.0.1:8000` 只适用于同一实例内的控制台；远程服务器需要平台提供的网关转发或允许使用的 HTTPS 隧道。独立 Cloudflare 要求公网 HTTPS 地址，不能访问实例回环地址。Notebook 的网页登录地址不能直接填作网关。

`access.json` 保存网关密钥，重跑使用同一密钥；`node.json` 也含密钥，应私下传输。启动器只打印路径和设备信息，不打印密钥。工作台的普通节点列表与迁移备份不包含密钥；备份导入后需重新配置连接。

## 电源、销毁与数据

目前两个新渠道接入的是算力池。平台创建实例、开机、停止、销毁均由平台控制；工作台不提供未经验证的自动生命周期 API。停用或删除算力池节点不代表停止平台计费。

AMD 截图允许 2 / 8 小时后自动销毁，销毁会删除临时工作区。结束前保存作品、工作流和模型来源。实例重建后重新运行脚本并更新连接；临时隧道地址也可能变化。

作品仍存入当前工作台的图库空间；顶层 Kaggle / Colab 工作区与其自动电源策略继续沿用原有机制。新渠道没有独立的顶层图库命名空间。连接状态在算力池查看。

## 排错

- **GPU 未检测到或后端不匹配**：检查平台镜像及 GPU 分配。AMD 的 `torch.version.hip` 应有值，`torch.cuda.is_available()` 应为真。
- **端口 8188 / 8000 被占用**：停止该实例已有服务，或使用干净实例。启动失败会清理本次启动的服务；运行日志在工作目录的 `comfy.log`、`gateway.log`、`tunnel.log`。
- **健康检查离线**：核对地址可达性、连接文件是否来自当前实例、平台是否允许外部访问及网关密钥。不要使用已经过期的隧道地址。
- **工作流缺少模型或自定义节点**：补齐工作流中的模型来源与访问令牌；CUDA 专用节点需要替换为 CPU / ROCm 支持的实现。
- **没有符合任务的节点**：检查启用状态、健康检查结果、任务能力标签和实际显存门槛。
