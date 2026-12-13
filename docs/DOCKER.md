# Docker 部署指南 · Koma Studio（画格工坊）

Koma Studio 提供多阶段构建的官方 [Dockerfile](../Dockerfile) 与 [docker-compose.yml](../docker-compose.yml)：

- **构建阶段**：基于 `node:22-alpine` 自动编译 `web/` React 前端。
- **运行阶段**：基于 `python:3.12-slim`，内置 `tini`、Pillow WebP 缩略图依赖、`kaggle` 与 `google-colab-cli`，默认以**非 root 用户（UID 1000）**运行。
- **零向导自动启动**：支持用 `.env` + 凭据目录挂载直接启动，也支持在容器内运行交互式 `setup_server.py`。

---

## 1. 快速开始（Docker Compose）

### 方式 A：单面板快速启动（无需先配 GPU 凭据）

适合先体验界面、管理本地/云端图库（JSimages R2），或通过 `KOMA_FORCE_URL` 直连已有 GPU 网关：

```bash
cp .env.example .env
# 编辑 .env，将 KOMA_PANEL_PASSWORD 改为强密码
docker compose up -d --build
```

启动后访问：`http://127.0.0.1:8765/`

### 方式 B　通过文件托管 Kaggle 或 Colab

按实际使用的平台准备下表中的文件。新安装默认由 GPU 下载并校验约 17 GB 的公开权重。只用 Colab 时不需要配置 Kaggle 或公网回连地址。

| 要启用的平台 | 放入 `credentials/` 的文件 | 需要的环境变量 |
|---|---|---|
| Colab | `colab-credentials.json` | `KOMA_PANEL_PASSWORD` |
| Kaggle | `kaggle.json` | `KOMA_PANEL_PASSWORD`、`KOMA_PUBLIC_URL` |
| 两者 | 上述两个文件 | `KOMA_PANEL_PASSWORD`、`KOMA_PUBLIC_URL` |

1. 准备本地凭据目录（已在 `.gitignore` 与 `.dockerignore` 排除，不会进入镜像或 Git）：

```bash
mkdir -p credentials
# 使用 Kaggle 算力或私有模型数据集时，放入 Kaggle Legacy API Key
cp /path/to/kaggle.json credentials/kaggle.json
# 使用 Colab 时，放入 Google authorized_user JSON（可用 scripts/authorize_colab.py 导出）
cp /path/to/colab-credentials.json credentials/colab-credentials.json
```

> 若宿主机 Linux 文件权限为 `600` 且属主非 UID `1000`，请确保容器用户（UID `1000`）可读（例如 `chown 1000:1000 credentials/*.json`）。容器入口启动后会将其复制到 `/data/credentials/` 并自动收紧为 `0600`。

2. 在 [docker-compose.yml](../docker-compose.yml) 中取消挂载注释：

```yaml
    volumes:
      - koma_data:/data
      - ./credentials:/credentials:ro
```

3. 编辑 `.env`：

```dotenv
KOMA_PANEL_PASSWORD=你的强密码
KOMA_PROVIDERS=auto
KOMA_MODEL_DATASET=huggingface
# 仅在启用 Kaggle 自动开机时填写，不带 /koma 后缀
# KOMA_PUBLIC_URL=https://studio.example.com
```

4. 构建并启动：

```bash
docker compose up -d --build
docker compose logs -f koma
```

容器会在端口 `8765` 提供已启用的工作台。默认仅绑定宿主机回环地址，远程使用请先配置反向代理。
- 首页自动跳转到已启用的第一个引擎
- Kaggle 工作台 `http://127.0.0.1:8765/koma/`，OpenAI 入口为 `/koma/v1`
- Colab 工作台 `http://127.0.0.1:8765/koma-colab/`，OpenAI 入口为 `/koma-colab/v1`

登录后在工作台开机才会申请 GPU。实测时先用内置流程生成一张图，确认图库已保存原图，再关机并核实平台已释放 GPU。若已有私有模型数据集，把 `KOMA_MODEL_DATASET` 改成自己的 `用户名/数据集名`，确保已挂载可读取该数据集的 `kaggle.json`。

---

## 2. 纯 `docker run` 单命令用法

```bash
docker build -t koma-studio:latest .

docker run -d \
  --name koma-studio \
  --restart unless-stopped \
  -p 8765:8765 \
  -e KOMA_PANEL_PASSWORD="你的强密码" \
  -e KOMA_PROVIDERS="auto" \
  -e KOMA_PUBLIC_URL="https://你的域名" \
  -v koma_data:/data \
  -v "$(pwd)/credentials:/credentials:ro" \
  koma-studio:latest
```

如仅使用 Kaggle 或直连模式、希望减小镜像体积，可在构建时关闭不需要的 CLI：

```bash
docker build --build-arg INSTALL_COLAB=0 -t koma-studio:lite .
```

---

## 3. 持久化数据与升级备份

所有状态统一保存在 `/data` 卷中，重建镜像或升级容器**不会丢失**密码签名密钥、图库、画师库、工作流或电源状态：

```text
/data/
├── server.json                  # 托管模式运行配置（0600）
├── credentials/                 # 私有凭据副本（0700 / 0600）
├── shared/
│   ├── .secret                  # Session 签名密钥（单面板模式）
│   ├── gallery.sqlite3          # 跨平台共享图库与项目索引
│   ├── artist-library.sqlite3   # 跨平台共享画师串库
│   └── cloud-gallery.json       # JSimages / CF R2 云图库配置（0600）
├── kaggle/                      # Kaggle 缓存图片、工作流、电源意图与动态生成的 batch notebook
└── colab/                       # Colab 缓存图片、工作流、会话状态与访问凭据
```

更新源码并平滑升级：

```bash
git pull
docker compose up -d --build
```

备份数据卷（导出为 `.tar.gz`）：

```bash
docker run --rm -v koma_data:/data -v "$(pwd):/backup" alpine \
  tar czf /backup/koma-data-backup.tar.gz -C /data .
```

---

## 4. 反向代理与 HTTPS（Nginx / Caddy）

启用 Kaggle 自动开机时，Kaggle GPU 需要回连 `KOMA_PUBLIC_URL` 领取一次性凭证。建议通过 Nginx 或 Caddy 暴露 HTTPS，并关闭 SSE 缓冲：

### Caddy 示例

```caddyfile
studio.example.com {
    reverse_proxy 127.0.0.1:8765 {
        flush_interval -1
    }
}
```

### Nginx 示例

```nginx
location / {
    proxy_pass http://127.0.0.1:8765;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_buffering off;
    proxy_cache off;
    proxy_read_timeout 3700s;
}
```

---

## 5. 进阶：在容器内运行交互式向导

如果需要像本机那样交互式定制配置，可直接运行：

```bash
docker compose run --rm koma python scripts/setup_server.py --data-dir /data --host 0.0.0.0 --no-install
docker compose up -d
```

容器启动脚本检测到 `/data/server.json` 已存在后，会自动修正容器内 Python/Colab 可执行路径并接管启动。
