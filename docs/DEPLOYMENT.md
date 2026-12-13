# 服务器安装与独立部署

Koma Studio 提供三种可任选的部署方式：**Docker 容器**（见 [Docker 部署指南](DOCKER.md)）、**自己的服务器**（本页），或 **独立 Cloudflare Worker**（见 [Cloudflare 指南](../cloudflare/README.md)）。服务器与 Docker 方式均不要求 Cloudflare 账号，不依赖 Worker、D1、R2 或 KV，直接保存工作流、画师库和图库并管理 Kaggle / Colab GPU。

RunPod、Vast.ai、AutoDL 当前仅支持通过外部 API 节点纳管已运行的 Koma GPU 网关。请先在对应平台创建实例、启动网关并启用 `KOMA_ENABLE_JOBS=1`，再在节点池填写地址和访问令牌。实例的自动拉起和销毁属于后续扩展，计费实例的生命周期需在平台侧管理。

## 用安装向导部署服务器

准备完整项目源码和 Python。Kaggle 模式需要 Python 3.10+；包含 Colab 时需要 Python 3.12+。向导和前台入口支持 Linux、macOS、Windows，Linux 还可安装当前用户的 systemd 服务。Windows 的 Colab CLI 需要系统凭据存储组件正常工作；跨平台进程锁与启动入口有离线回归测试，实际 GPU 权限、额度仍由对应平台决定。

从项目目录运行：

```bash
python scripts/setup_server.py
```

Linux / macOS 如果解释器命令为 `python3`，将示例中的 `python` 换成 `python3`。向导会依次让你：

1. 选择 Kaggle、Colab 或两者并存。
2. 仅在启用 Kaggle 算力或指定 Kaggle 私有数据集时，填写 `kaggle.json` 文件路径。单独使用 Colab 和默认模型时，向导会跳过这一步。
3. 选择 Colab 时，填写 Google `authorized_user` JSON 文件路径。
4. 输入控制台登录密码，输入过程不回显。
5. 选择 Kaggle 时，填写可从 GPU 访问的服务器公网 HTTP(S) 地址和自己的 `账户/kernel`。
6. 自动安装独立虚拟环境与项目依赖，包含 Kaggle CLI；Colab 另安装 `google-colab-cli==0.8.0`。
7. 在 Linux 可选择安装当前用户的 systemd 后台服务。

安装向导只准备服务器，不申请或停止 GPU。安装完成后，一个命令启动两个平台的统一网站入口：

```bash
python scripts/run_server.py
```

默认监听 `127.0.0.1:8765`，Kaggle 入口为 `/koma/`，Colab 入口为 `/koma-colab/`。首页会进入已启用的第一个平台。两个平台共享登录与图库，但独立记录开关机意图、GPU 所属信息、工作流选择、网关密钥和图片缓存。

`127.0.0.1` 用于本机或反向代理。直接监听服务器网卡可以在安装时指定：

```bash
python scripts/setup_server.py --host 0.0.0.0 --port 8765
```

公网地址填写 `https://你的域名` 或 `http://公网IP:8765`，不带 `/koma/` 路径。使用 Nginx、Caddy 或已有 HTTPS 代理时，将整个站点转发到 `127.0.0.1:8765`，**保留 `/koma/` 与 `/koma-colab/` 路径及原始 Host**，并允许长时间流式响应。Kaggle 从该地址领取一次性启动凭证并检查关机意图，不能填写只在服务器本机可访问的地址。Colab 自动管理通过 Google API 和运行时 HTTPS 隧道通信，不需要注册 Cloudflare 账号。

服务器入口已关闭请求访问日志；Colab 管理和部署日志写入私有目录，已知密码、网关/API 密钥、OAuth 刷新令牌和运行时令牌经过过滤。

## 凭据文件

Kaggle 文件需要包含 `username`、`key`。Kaggle 和 Colab 默认在 GPU 上从 Hugging Face 下载[四个生图权重](../colab/model-manifest-huggingface.json)，共约 17 GB。请确保运行时可联网并留出依赖安装和模型下载空间。

使用自己的九模型数据集时，启动向导前指定 `python scripts/setup_server.py --model-dataset 用户名/数据集名`。Kaggle 账号需有读取权限，文件需匹配[私有模型清单](../colab/model-manifest.json)。重跑向导会沿用已保存的模型来源。要改回公开模型，使用 `python scripts/setup_server.py --model-dataset huggingface`。

Google 文件必须包含：

```json
{
  "type": "authorized_user",
  "client_id": "…",
  "client_secret": "…",
  "refresh_token": "…"
}
```

OAuth 客户端下载文件和服务账号 JSON 不能直接代替这个文件。如果已有本地 Colab CLI 登录，可导出可刷新凭据：

```bash
python scripts/authorize_colab.py --output output/colab-credentials.json
```

然后把导出的文件路径交给向导。该脚本只导出凭据，不申请 GPU。文件导入只保留必需字段，不打印内容，也不复制短期 access token。首次授权由账号本人在 Google 完成，后续开机可复用。授权撤销或失效时，需要重新授权并更新凭据。

## 首次实测

先选一个平台，确认本次账号有可用 GPU 额度。登录后选择内置生图工作流并开机。首次部署包含环境安装和模型下载，网络较慢时可在启动前适当调高开机超时上限。等工作台显示就绪后，生成一张 512 × 512 图片，在图库里确认原图能打开。最后回到工作台关机，等平台确认释放，再刷新图库检查缓存。页面断开或网关离线时仍需到平台核对 GPU 状态。

## 重跑、更新和备份

默认数据都保存在项目的 `server-data/`，该目录已从 Git 和 Colab 源码归档中排除：

| 路径 | 保存内容 |
|---|---|
| `server.json` | 启用平台、监听地址、登录/API 配置及启动环境 |
| `credentials/` | Kaggle 和 Google 可刷新凭据 |
| `shared/` | 两平台共享的画师库和图库 SQLite 索引 |
| `kaggle/` | Kaggle 电源意图、工作流库、图片缓存和私有启动 notebook |
| `colab/` | Colab 电源意图、工作流库、GPU 所属记录、CLI 会话、运行时密钥、图片缓存和日志 |

Linux / macOS 的私有目录权限为 `700`、配置与凭据文件为 `600`。Windows 使用当前用户目录与系统文件权限；复制备份时应保留目录的访问限制。

重跑向导时，密码回车保留，已有密钥和状态文件保持不变。只启用其中一个平台不会删除另一个平台的数据，之后可以再次选择两者并存。Colab 的 `KOMA_GATEWAY_KEY` 必须等于其私有 `access.json` 的 `api_key`，它与公开客户端 `KOMA_API_KEY` 是不同密钥；向导会核对这个关系，避免部署成功却无法连接引擎。

配置和图库需要长期放在服务器磁盘。GPU 临时磁盘中的模型和尚未缓存的图片仍会在运行时释放后消失；已缓存到服务器的作品可继续访问。备份整个 `server-data/`，SQLite 文件应在服务停止时复制，或使用 SQLite 备份工具。

更新源码后重跑向导，会从当前源码重建 Kaggle 的私有 notebook，并安装依赖。该构建不改仓库里的 `batch/kernel-metadata.json`，也不写入长期网关密钥。Colab 每次部署从当前源码构建归档。

安装环境和前台控制台停止并不等同于 GPU 关机。需要停止 GPU 时，先在所属平台入口点击关机并等待真实平台确认释放；再停服务器服务。保留服务器运行，才能继续执行自动开关机和状态核实。

## Linux 后台服务

向导可安装当前用户的服务，服务名根据配置路径自动生成，例如 `koma-studio-12345678.service`。它使用当前 Python 虚拟环境和实际项目路径，不要求用户名为 `ubuntu`，也不要求项目放在固定目录。

也可以安装后显式启用：

```bash
python scripts/setup_server.py --systemd
```

安装结果会输出实际服务名，然后可以使用：

```bash
systemctl --user status koma-studio-12345678.service
systemctl --user restart koma-studio-12345678.service
journalctl --user -u koma-studio-12345678.service
```

需要退出登录后继续运行或开机自动运行时，让管理员为运行用户启用 `loginctl enable-linger 用户名`。没有 user systemd 会话的服务器可使用前台命令交给已有进程管理器。

## 无交互安装

凭据与密码都通过文件路径传入，避免密码出现在命令历史和进程参数中：

```bash
python scripts/setup_server.py --providers both \
  --kaggle-json /安全目录/kaggle.json \
  --google-json /安全目录/google-authorized-user.json \
  --password-file /安全目录/panel-password.txt \
  --public-url https://你的域名 \
  --kernel 你的账户/koma-studio \
  --host 127.0.0.1 --port 8765
python scripts/run_server.py
```

Windows 将多行命令写成一行，或使用 PowerShell 续行符。只启用一个平台时使用 `--providers kaggle` 或 `--providers colab`。自定义持久目录使用 `--data-dir /任意私有目录`，启动时使用向导输出的 `--config` 路径。`--model-dataset 账户/数据集` 可指定九模型数据集的授权副本。

`--no-install` 只生成配置和 notebook，可用于离线准备；在安装虚拟环境前无法启动服务。首次安装仍必须提供登录密码，重跑无交互安装可省略 `--password-file` 来保留密码。

## 检查是否跑通

启动后依次验证两个入口的登录、画师库导入和共享图库，再分别点击开机。机器离线时仍能保存工作流；只有 GPU 检查通过且实际工作流 SHA256 对齐后，页面才确认生效。缺失模型或节点使用已保存来源自动拉取，受限下载在页面填写 Hugging Face、Civitai 或 GitHub 访问令牌，详细说明见 [工作流指南](WORKFLOWS.md)。

使用小尺寸、少步数各生成一张图片，确认真实采样状态、保存的提示词、下载文件与工作流 hash。关机后确认所属平台已释放 GPU，另一平台保持独立工作；已缓存作品应继续可访问。

## 附录：已有手动 VPS 部署

已有 `/home/ubuntu/koma` 部署可以继续保留原独立 panel 服务与 Nginx 路径。下面是旧脚本方式，适用于原先固定用户名和目录的服务器；新安装使用上面的跨平台向导。

```bash
python3 -m pip install -r requirements.txt 'kaggle>=1.6,<2'
python3 build_batch.py
cd /home/ubuntu/koma
cp panel/panel.env.example .panel.env
# 填写密码、网关密钥、API 密钥、Kaggle 凭据目录和共享数据路径
chmod 600 .panel.env
bash panel/setup_vps.sh
```

旧 Kaggle 配置使用 `KOMA_BASE_PATH=/koma`，服务 `koma-panel` 监听 `127.0.0.1:25678`。提交前将 `batch/kernel-metadata.json` 的 `id` 与数据集改成自己的；旧部署脚本由该元数据生成 `KOMA_KERNEL`。手动提交 notebook 需要配置并授权 Kaggle Secret `KOMA_GATEWAY_KEY`。

旧 Colab 配置使用 `KOMA_RUNTIME_PROVIDER=colab`、`KOMA_BASE_PATH=/koma-colab`、`KOMA_KERNEL=colab:koma-colab`，服务 `koma-colab-panel` 监听 `127.0.0.1:25679`，其他变量见 [Colab 手动指南](../colab/README.md)。须设置 `KOMA_COLAB_STATE`、`KOMA_COLAB_PYTHON`、`KOMA_COLAB_CLI`、`KOMA_COLAB_AUTH=adc`、`GOOGLE_APPLICATION_CREDENTIALS`、`KOMA_COLAB_KAGGLE_CONFIG` 和 `KOMA_COLAB_ACCESS_FILE`。只有临时 `KOMA_FORCE_URL` 而没有管理状态的配置属于观察模式，不提供自动申请和释放 GPU。

这两个旧服务可以共享密码、`KOMA_SECRET`、`KOMA_API_KEY`、`ARTIST_LIBRARY_DB` 和 `KOMA_GALLERY_DB`。分别设置 `KOMA_POWER_STATE_FILE`、`KOMA_WORKFLOW_LIBRARY`、`KOMA_IMAGE_CACHE`，平台导航为 `KOMA_PROVIDER_LINKS='{"kaggle":"/koma/","colab":"/koma-colab/"}'`。旧 Nginx 对每个 panel **剥离对应前缀**，与新统一入口保留前缀的转发方式不同，不要混用。

旧源码更新命令：

```bash
python3 build_batch.py
python3 colab/build_bundle.py
sudo systemctl restart koma-panel koma-colab-panel
sudo systemctl is-active koma-panel koma-colab-panel
```

旧 `panel/deploy_koma_path.sh` 仍用于原服务器环境的配置验证和部署恢复。可以继续使用已有服务器模式，或按 [Cloudflare 指南](../cloudflare/README.md) 另行部署独立 Worker。将旧环境迁移到新向导前，先备份私有环境文件、两套电源和工作流、共享 SQLite 与图片缓存；向导不会自动迁移旧目录。
