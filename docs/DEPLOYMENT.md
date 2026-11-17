# 服务器部署与数据保存

MOSS Studio 使用三个层次：Cloudflare 提供网页与 API 入口，常驻 Python 服务器保存配置并管理 GPU，Kaggle / Colab 中的 ComfyUI 执行生成。

```mermaid
flowchart LR
    U[浏览器 / 图片客户端] --> C[Cloudflare Worker]
    C --> K[Kaggle Python 控制台]
    C --> L[Colab Python 控制台]
    K --> KG[Kaggle ComfyUI]
    L --> LG[Colab ComfyUI]
    K --> D[持久画师库 / 图库]
    L --> D
```

Cloudflare 转发到控制台，不直接访问 GPU 临时地址。GPU 更换后，固定网页和客户端地址仍保持可用。

## 1. 准备 Kaggle 后端

服务器建议使用 Python 3.12+。源码、`panel/`、`batch/`、`colab/` 和根目录运行时模块应位于同一个完整项目目录。安装依赖：

```bash
python3 -m pip install -r requirements.txt 'kaggle>=1.6,<2'
python3 build_batch.py
```

将可用的 Kaggle CLI 凭据单独放到服务器 `.kaggle/kaggle.json`。配置参考 [panel.env.example](../panel/panel.env.example)：

```dotenv
MOSS_PANEL_PASSWORD="设置自己的登录密码"
MOSS_SECRET="独立生成的长随机会话签名密钥"
MOSS_GATEWAY_KEY="GPU 网关的长随机密钥"
MOSS_API_KEY="第三方图片客户端的独立密钥"
MOSS_BASE_PATH="/moss"
MOSS_RUNTIME_PROVIDER="kaggle"
KAGGLE_CONFIG_DIR="/home/ubuntu/.kaggle"
```

部署前将 `batch/kernel-metadata.json` 的 `id` 改为自己的 `账户/kernel`，并核对数据集来源。部署脚本由该元数据生成 `MOSS_KERNEL`；在 `.panel.env` 填写同名变量不会覆盖它。

将上述配置填写到项目根目录的 `.panel.env`。已有 Ubuntu 部署脚本固定读取 `/home/ubuntu/moss/.panel.env`，运行用户为 `ubuntu`：

```bash
cd /home/ubuntu/moss
cp panel/panel.env.example .panel.env
# 编辑 .panel.env，填写自己的配置后再运行部署
chmod 600 .panel.env
bash panel/setup_vps.sh
```

环境文件权限为 `600`，私有目录为 `700`。

默认服务为 `moss-panel`，监听 `127.0.0.1:25678`。Nginx 将 `/moss/` 前缀剥离后转发给这个服务；HTTPS 域名和 Nginx 配置按服务器环境设置。已有部署更新使用 `bash panel/deploy_moss_path.sh`，它会验证配置和服务，失败时恢复原配置。

网站开机通过一次性凭证给 notebook 提供网关密钥；若手动提交 notebook，需要在 Kaggle Secrets 配置并授权 `MOSS_GATEWAY_KEY`。模型数据集配置见 [DATASET.md](DATASET.md)。

## 2. 添加 Colab 后端

Colab 使用独立的 `moss-colab-panel` 进程和 `127.0.0.1:25679`，Nginx 对应 `/moss-colab/`。在服务器安装并授权 `google-colab-cli==0.8.0`，将它的 Python / CLI 路径以及私有 ADC 文件传给控制台。

详细操作和环境变量见 [Colab 指南](../colab/README.md)。主要配置包括：

```dotenv
MOSS_RUNTIME_PROVIDER="colab"
MOSS_KERNEL="colab:moss-colab"
MOSS_BASE_PATH="/moss-colab"
MOSS_COLAB_SESSION="moss-colab"
MOSS_COLAB_STATE="/home/ubuntu/moss/colab-private/state.json"
MOSS_COLAB_PYTHON="/home/ubuntu/moss/colab-venv/bin/python"
MOSS_COLAB_CLI="/home/ubuntu/moss/colab-venv/bin/colab"
MOSS_COLAB_AUTH="adc"
GOOGLE_APPLICATION_CREDENTIALS="/home/ubuntu/moss/colab-private/oauth-adc.json"
MOSS_COLAB_KAGGLE_CONFIG="/home/ubuntu/.kaggle/kaggle.json"
MOSS_COLAB_ACCESS_FILE="/home/ubuntu/moss/colab-private/access.json"
```

两个服务可以共用密码、`MOSS_SECRET` 和 `MOSS_API_KEY`，但不能共用电源、运行时或工作流状态文件。Colab 管理器持久保存分配 UUID 与拥有的 endpoint，申请期间持续更新状态；释放成功以 Google 返回的运行时列表为准。

只有 `MOSS_FORCE_URL`、没有 `MOSS_COLAB_STATE` 的 Colab 面板属于观察模式：读取已有运行时，不提供自动申请或释放 GPU，也不自动覆盖服务器选择的工作流。

## 3. 设置独立状态与共享图库

| 配置 | Kaggle 示例 | Colab 示例 |
|---|---|---|
| `MOSS_POWER_STATE_FILE` | `/home/ubuntu/moss/kaggle-private/power.json` | `/home/ubuntu/moss/colab-private/power.json` |
| `MOSS_WORKFLOW_LIBRARY` | `/home/ubuntu/moss/kaggle-private/library.json` | `/home/ubuntu/moss/colab-private/library.json` |
| `MOSS_IMAGE_CACHE` | `/home/ubuntu/moss/kaggle-private/images` | `/home/ubuntu/moss/colab-private/images` |
| `ARTIST_LIBRARY_DB` | 共享 `/home/ubuntu/moss/artist-library.sqlite3` | 同左 |
| `MOSS_GALLERY_DB` | 共享 `/home/ubuntu/moss/gallery.sqlite3` | 同左 |

两个服务还需要相同的平台导航：

```dotenv
MOSS_PROVIDER_LINKS='{"kaggle":"/moss/","colab":"/moss-colab/"}'
```

图库索引保存提示词和生成参数；每种 GPU 的 PNG 进入自己的缓存目录。首次成功传到服务器的图片在 GPU 释放后仍可访问。网页新图会自动保存参数，旧缓存图若缺少参数则如实显示未知。

备份共享 SQLite 文件、两套电源 / 工作流文件、私有环境配置和两个图片缓存目录。更新源码时保留这些目录，不放进 GPU 的 `/content` 临时磁盘。删除图库作品会记录持久删除标记，同时移除对应服务器 PNG；旧记录再次提交不会恢复它。

## 4. 接入 Cloudflare

使用 [cloudflare/README.md](../cloudflare/README.md) 配置两套后端。默认公开路径与 Nginx 一致：`/moss/` 和 `/moss-colab/`。共同登录模式需要后端共享会话签名；独立签名的后端使用独立登录模式。

Cloudflare 自动同步 HTML、CSS、JavaScript 和壁纸，代理登录、管理、图库、工作流、画师库和图片接口。Python 与 GPU 权重仍按以上流程部署。私有 Kaggle、Google、图片平台访问凭据留在服务器，不放入 Worker 静态资源。

## 5. 更新与检查

先确认没有正在执行或排队的生成任务，再更新并重启控制台。申请 / 部署 GPU 期间避免重启所属控制台，以免中断它的管理进程。

```bash
python3 build_batch.py
python3 colab/build_bundle.py
sudo systemctl restart moss-panel moss-colab-panel
sudo systemctl is-active moss-panel moss-colab-panel
```

然后重新构建并部署 Cloudflare。验证两入口登录、状态、工作流 hash、图库、图片下载及实际流式生图；用复制的测试图片检查单张和跨平台批量删除。测试完成后按需要关机，并确认平台已释放运行时。

首次生图需要加载模型，T4 上原六 LoRA、512×512、8 步冷请求约 94 秒，热请求约 14–20 秒。查看网页的真实采样阶段与服务器任务队列，避免在网络超时后重复提交已经接受的任务。
