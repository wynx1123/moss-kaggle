# 在 AMD Radeon Cloud 上部署 Qwen3.5 并接入 Koma Studio

已有 48 GiB 显存的 AMD 实例，建议从 **Qwen3.5-35B-A3B Uncensored Q5_K_M** 开始。云端需要 Linux、ROCm 版 PyTorch、Python 3.11 或更高版本。已有可信启动包和完整 SHA256 时，直接从第 2 步开始。生图与 LoRA 见文末的独立用法。

## 1. 在本机构建 ZIP

在项目根目录运行以下命令，使用仓库自带的面板资源。构建器只打包清单内的文件，模型由实例直接下载。

```sh
python scripts/build_amd_test_bundle.py --output koma-amd-q5.zip
```

保存输出中的 `sha256` 和 `llm_benchmark_command`。构建器拒绝覆盖已有 ZIP。重复构建请换一个文件名，并同步修改下文命令。

如果刚修改了网页，或要使用新版 LoRA 界面，可在安装 Node.js 和 npm 后改用独立构建目录。需要 LoRA 时确认结果中 `civitai_web` 为 `true`。

```sh
cd web
npm ci
npm run build -- --outDir ../output/amd-release/web
cd ..
python scripts/build_amd_test_bundle.py --web-dist output/amd-release/web --output output/amd-release/koma-amd-q5.zip
```

## 2. 上传并生成公网连接

用 Ego 进入已开机实例的 JupyterLab，在私人目录点击 **Upload Files** 或拖入 ZIP。在这个目录打开终端，先核对以下命令的输出与构建时的完整 SHA256 一致。

```bash
sha256sum koma-amd-q5.zip
```

确认平台允许公网调用后，在同一终端运行以下命令。**请保留 `--llm-preset` 和模型 ID**，无参数启动会进入 MOSS 生图模式。

```bash
python koma-amd-q5.zip --llm-preset qwen35-35b-a3b-uncensored-q5 --download-connections 128 --tunnel
```

首次启动会编译引擎、下载并校验模型、启动服务及自检。下载并发上限默认为 128 路，实际连接数取决于文件大小、下载源能否分段传输及限流情况。等终端输出 `"status": "ready"` 后再接入。

- `url` 是认证网关（8000）的临时 HTTPS 地址。云端面板（8081）保持私有，登录信息位于 `panel_access_file`。只需要网关可追加 `--no-panel`。
- `node_file` 指向私有的 `node.json`。用 Ego 在 JupyterLab 文件栏找到它，右键选择 **Download**，保存到本机。
- `--tunnel` 只把含密钥的连接码写入私有文件。若需要复制连接码，在私人终端将它换成 `--connect`，构建输出中的 `llm_launch_command` 使用这种方式。两个参数互斥。首次仅在实例内使用可省略两者，通过平台私有端口预览打开 8081。

**只分享核对过的模型模板。** 公网地址、连接码、`node.json`、`node.token`、`access.json`、`panel-access.json` 和整个运行目录都应保密。避免录屏、公开日志、聊天转发或提交到 Git。

## 3. 在本机接入

### 启动独立工作台

**Windows** 用户把刚下载的 `node.json` 拖到 [connect_amd_llm.cmd](../scripts/connect_amd_llm.cmd) 上。也可以先存到项目内的 `output/amd-q35/private/node.json`，再双击脚本。需要 Python 3.10 或更高版本。若提示缺少依赖，在项目根目录用窗口显示的 Python 路径执行 `python -m pip install -r requirements.txt`。

脚本验证节点身份、匿名访问被拒绝、鉴权后的模型列表和 17 × 23 的回答，再检查面板登录及模型状态。成功后保留窗口，打开 `http://127.0.0.1:8766`，登录信息在 `output/amd-q35/private/studio/panel-access.json`。按 Ctrl+C 仅停止本机工作台，云端实例继续运行。

**Linux 和 macOS** 用户将节点文件保存到上述位置后，可在项目根目录用以下命令启动同一工作区。若端口已被其他应用占用，请换一个 `--port`。省略 `--work` 时，Python 入口默认使用 `server-data/amd-llm`。

```sh
chmod 600 output/amd-q35/private/node.json
python scripts/connect_amd_llm.py --node-file output/amd-q35/private/node.json --work output/amd-q35/private/studio --port 8766
```

### 接入已有工作台

打开「GPU 引擎」→「AMD」→「对话」→「接入已有网关」，导入 `node.json`。若云端使用了 `--connect`，也可以粘贴完整的 `koma-node://` 连接码，点击「验证并接入」。在对话页选择该节点，发送一道简单算术题，确认能收到回答。

## 4. 选择模型并测速

| 内置预设 ID | 模型文件 | 上下文 | 适合的任务 |
| --- | ---: | ---: | --- |
| `qwen35-35b-a3b-uncensored-q5` | 23.06 GiB | 65,536 | 日常文本对话，优先速度 |
| `qwen35-35b-a3b-uncensored-q6` | 26.56 GiB | 65,536 | 用更高位宽复测自己的文本任务 |
| `qwen3.5-4b-vision` | 3.03 GiB | 8,192 | 轻量图文，体积包含视觉投影文件 |

磁盘还需留出依赖、编译和缓存空间。W7900D 使用 Q8_0 KV 缓存对照测试时，Q5 与 Q6 通过实例本机网关分别测得 84.02 和 79.75 tokens/s 的端到端中位数，两者均通过 6 次基础检查。4B 通过了单独的红色方块识别测试，文本检查通过 4/6。这些短题只能初筛，请用实际任务评估输出质量。当前 Q5 自动优化参数和引擎解码速度见 [AMD 实测记录](AMD_QWEN35_BENCHMARK.md)。

测速时，在云端原上传目录执行构建输出的 `llm_benchmark_command`，并在末尾加上 `--repeats 2 --output q5-report.json`。脚本会通过实例本机网关分别测试中文、Python 和 JSON 各两次。换模型请换报告名，避免覆盖。查看 `summary.cases` 中每项的通过次数、引擎解码速度和端到端速度。退出码 2 表示收到了回答但有基础检查未通过。

**换模型前先确认节点无任务**。在「GPU 引擎」→「高级管理」→「模型与预算」选中目标节点，点击「停止 LLM」。回到原上传目录，用同一份 ZIP 将第 2 步命令的预设 ID 换成目标 ID 后运行。启动器会保护正在运行的其他模型。保留实例和缓存即可。

## 5. 导入、导出和分享模板

在工作台「部署模板库」选择模型，点击「导出 JSON」。接收方通过「导入自定义模板 (.json)」加载。与内置 ID 同名时会添加 `-custom` 后缀。选择 AMD 后，可直接使用「AMD 公网部署与接入」生成的命令，其中已包含模板内容。

也可以在本机项目根目录用命令行导出并检查模板。导出时请选择尚不存在的文件名。分享前检查说明、仓库、下载地址、文件大小和 SHA256，移除私人路径、令牌或带签名的链接。

```sh
python -m notebooks.llm_presets export qwen35-35b-a3b-uncensored-q5 q5.template.json
python -m notebooks.llm_presets show ./q5.template.json
```

若使用 ZIP，把模板和 ZIP 上传到同一私人目录，在下次部署时运行以下命令。`--template-file` 与 `--llm-preset` 只能选一个。

```bash
python koma-amd-q5.zip --template-file ./q5.template.json --download-connections 128 --tunnel
```

## 断线与重试

- **启动中断**时，回到原上传目录，用同一份 ZIP 和原参数重试。启动器会检查已有文件并尝试复用。运行目录为 `koma-amd-<ZIP 摘要前 12 位>/koma-notebook-runtime`，其中 `llm-bootstrap.json`、`llm-download.json` 和 `llm-smoke.json` 分别记录启动、下载及自检信息。更换 ZIP 内容会创建新目录，遇到端口占用请先核对原服务归属。
- **公网连接失效**时，临时地址没有固定有效期。若平台提供 `rc-tunnel`，可先运行 `rc-tunnel status`。在云端重跑原命令并保留 `--tunnel` 或 `--connect`。启动器优先复用有效的 8000 隧道。省略参数不会关闭旧隧道，归属不明时先排查，避免误停其他任务。
- **地址发生变化**后，重新下载最新 `node.json`。若使用独立工作台，按 Ctrl+C 关闭原本机窗口中的服务，再用新文件启动。已有工作台可选「接入方式」→「重新接入 · 原节点」，再导入新文件，保留原节点 ID 和调度设置。
- **需要继续使用实例**时，保留机器和缓存，检查平台计费及自动销毁期限。普通断线和换模型都无需删除实例。下载问题见 [模型下载诊断](MODEL_DOWNLOAD_DIAGNOSIS.md)。

## 可选模式 · MOSS 生图与 LoRA

内置 MOSS Image SFT INT8 工作流的四个模型文件合计约 15.83 GiB，请另留依赖、缓存和出图空间。在没有其他服务使用相关端口的实例中，按前文上传并校验 ZIP，然后执行构建结果中的 `launch_command`。

```bash
python koma-amd-q5.zip
```

启动器将部署 ComfyUI、认证网关和私有面板。等 `status` 为 `ready`，在 `image_smoke_file` 查看自检结果，通过平台私有端口预览打开 8081。如需公网接入，在启动时加 `--tunnel`，再到已有工作台「GPU 引擎」→「AMD」→「生图」中选择远程接入并导入节点文件。

1. 在「绘图工坊」选中 AMD 节点，使用内置工作流，将尺寸设为 512 × 512，输入提示词并生成一张图片，确认网页能显示结果。
2. 打开「找 LoRA」，选择「版本 ID」，输入 `3429014` 查找 MOSS 文字滑块 SFT 版。查看「原页与许可」，确认工作流实际使用 MOSS SFT。遇到不兼容提示时，先看「适配工作流」列出的依赖和原因。
3. 默认从「Civitai 官方」下载。点击「下载并加入」，节点已有文件时点击「加入」。核对槽位中的文件和权重，再提交生成。对比效果时固定种子、提示词、尺寸、采样器、步数和 CFG。

若要测试临时工作流，在 MOSS SFT 节点的「找 LoRA」中点击「添加 512 测试工作流」，将 `marker_512_amd` 保存到库中。它采用内置 INT8 文本编码器、小型 VAE 和 8 步 DMD。保存不会切换全局工作流。点击卡片上的「适配工作流」，等节点核验通过再「切换并加入」。生成后可恢复原工作流与槽位。原版 `marker_512_test` 需要另装 GPTQ 文本编码器和完整 VAE。

AMD 默认从本项目在魔搭托管的 ComfyUI 仓库获取代码，也可用 `KOMA_COMFY_REPO` 指定其他可信来源。官方源返回 401 或 403 时，核对账号权限和模型许可，按需在「找 LoRA」→「配置令牌」中输入令牌。若仍收到 403，增加并发无法解决。仅在许可允许且卡片提供此选项时，才可手动改选「HF Mirror 公开归档 · 同 SHA256」。归档须匹配版本、文件 ID、大小和完整 SHA256，系统不会自动切换来源。
