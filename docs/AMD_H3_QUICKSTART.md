# 在 AMD Radeon Cloud 用 MiniMax H3 FL2VA 生成带声音的视频

已有可信的 `koma-amd-h3-share.zip` 时，核对发布者提供的 SHA256，解压到本机私人目录。云端只需上传其中的 `koma-amd-h3.ipynb`。只有源码时，先在项目根目录生成分享包，输出目录需尚不存在。

```sh
python scripts/build_amd_h3_release.py --output-dir output/amd-h3/release
```

## 1. 在已开机的机器上运行

1. 在实例的 JupyterLab 新建私人目录，上传并打开 Notebook。选择 Linux 上的 Python 3.11+ 内核，内核需预装相互匹配的 ROCm 版 PyTorch、torchvision 和 torchaudio。确认平台允许公网调用，并核对模型和上游代码的许可条件。
2. 点击 **Run All**。启动器校验内嵌 ZIP，安装固定版本的 ComfyUI，以最多 128 路分段下载并校验四个权重。权重共约 51.5 GB，另需为环境和输出预留磁盘空间。H3 依赖 Qwen3-VL 文本编码器，清理旧对话模型时请保留它。
3. 等待部署完成。默认自检生成 256×256、22 帧、2 步的短片，解码检查视频和音轨。私下下载 `/workspace/koma-h3/node.json`。公网连接只用于带鉴权的网关 API，日常操作在本机工作台完成。

也可在云端私人目录上传独立的 `koma-amd-h3.zip` 并运行以下命令。

```sh
python koma-amd-h3.zip --download-connections 128 --tunnel
```

## 2. 接入工作台

- **Windows** 安装 Python 3.10+，将 `node.json` 拖到 [connect_amd_h3.cmd](../scripts/connect_amd_h3.cmd)。缺少依赖时，脚本会在 `output/amd-h3/private/venv` 中安装。将节点文件保存为 `output/amd-h3/private/node.json` 后，下次可直接双击脚本。
- **已有工作台** 打开「模板库 → 视频生成 → MiniMax H3 FL2VA → 接入 AMD 视频节点」，选择「导入 node.json」。授权检查通过后，在该节点上点击「开始生成视频」。同一个节点已通过脚本接入时，可直接打开视频工坊。
- **其他平台** 在本机解压目录使用 Python 3.10+ 虚拟环境运行以下命令。

```sh
python -m pip install -r requirements.txt
python scripts/connect_amd_llm.py --h3 --node-file ./node.json
```

使用接入脚本时，打开 [本机工作台](http://127.0.0.1:8767/)，登录密码保存在 `output/amd-h3/private/studio/panel-access.json`。生成期间保留接入进程。若云端无法回连自己的公网地址，节点文件会标记 `public_verified=false`。脚本会在本机核对实例身份、匿名访问限制和授权视频能力，检查成功后才启动工作台。

## 3. 生成和分享

在「创作台 → 视频」选择「纯文生视频」，输入主体、动作、运镜与声音。确认 `minimax-h3-t2v` 通过能力检查，点击「生成视频 · 加入队列」。刷新页面可以继续查看进度。完成后在图库播放或下载 MP4。

| 预设 | 尺寸 | 帧数和时长 | 步数 | 单次 ComfyUI 实测 |
| --- | --- | --- | --- | --- |
| 快速预览 | 512×640 | 73 帧，3.04 秒 | 12 | 111.92 秒 |
| 默认画质 | 512×896 | 124 帧，5.17 秒 | 20 | 637 秒 |

两次均使用 24 fps、H.264 视频和 AAC 音轨。测试使用单卡 gfx1100、49,136 MiB 显存、ROCm 7.2.4 和 PyTorch 2.10.0。两次提示词不同，计时不含部署、下载和回传。验证范围为 Comfy-Org 的 FL2VA INT8 ConvRot，BF16 尚未实测。具体权重、摘要和版本见 [H3 清单](../workflows/minimax-h3-t2v.manifest.json)。

分享整套部署时，发送原始 `koma-amd-h3-share.zip` 和 SHA256。只分享参数时，点击「导出视频配置」，对方可在视频工坊导入。分享包也附带 `koma-minimax-h3-preview.video.json` 和 `koma-minimax-h3.video.json`。参数文件不含提示词、种子、素材、地址或密钥。**不要分享运行目录、节点文件、登录文件、连接码、日志或已执行的 Notebook。**

## 断线与升级

- 下载中断时保留实例、工作目录和缓存，重跑同一单元即可续传。关闭网页或本机接入脚本不会释放实例，请留意平台费用和自动释放时间。
- 新版 Notebook 请放入新的私人目录，保持 `WORK` 和首次部署的工作流设置不变。启动器会保留不同的同名 ZIP 或工作流。首次安装可设置 `TEMPLATE_FILE` 或传入 `--template-file`。以后切换参数直接在网页导入即可。
- 重跑会复用健康的服务。需要升级时，先等所有队列清空，再只重启已确认归属的旧版服务。若公网地址或网关实例发生变化，重新下载节点文件，选择原节点重新接入。
