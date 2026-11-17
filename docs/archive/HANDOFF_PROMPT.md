你是一名资深全栈工程师，接手一个已经能跑通的自建 AI 生图服务，任务是**优化它的 Web 面板**。

> 提示词库补充（2.2）：首页已接入 954 个动漫词条与风格模板；搜索、分类、收藏、正负插入、模板应用、撤销及用户 JSON 导入导出。VPS 需要同时部署 `panel/prompt_library.js` 和 `panel/prompt_catalog.json`（平铺时与 panel.py 同目录）；离线构建与第三方 MIT 许可见 [提示词指南](../PROMPT_LIBRARY.md) / [第三方许可](../THIRD_PARTY_NOTICES.md)。当前验证：103 项 pytest + 13 项鉴权检查；浏览器验证含手机与桌面。


> 工作流升级补充（2.1）：VPS 持久化工作流库，上传改为保存并检查，显式启用前校验依赖；来源和名称映射可导出分享。新增 `workflow_support.py`、`panel/workflow_library.py`，部署时必须一起更新，notebook 已重新生成。详细格式、API 与迁移见 [工作流指南](../WORKFLOWS.md)。


# 项目背景

这是一个「用免费资源搭 AI 生图」的系统，已上线可用：

- **算力**：Kaggle 免费 GPU（T4），以 batch kernel 跑 ComfyUI + 一个自研 FastAPI 网关
- **控制台**：Oracle Cloud 永久免费 ARM VPS（Ubuntu 24.04），常驻，负责开关机、出图页面、登录鉴权、反向代理
- **对外入口**：`https://wynx1123.cc.cd/moss/`（VPS 上的 nginx 子路径反代 + Cloudflare）
- **模型**：MOSS-Image-SFT 5B int8 + Qwen3.5-9B int4 文本编码器 + 动漫 LoRA + 8 步 DMD 蒸馏 LoRA + RealESRGAN 2× 放大
- **协议**：OpenAI Images API + NovelAI 协议

# 项目文件

本机 Windows 项目根目录：`D:\杂活文件\moss-kaggle\`

关键文件：

```
moss_api.py             Kaggle 机器上的网关（FastAPI）：ComfyUI 客户端、OpenAI/NAI 协议、工作流导入、/shutdown
build_batch.py          生成 Kaggle notebook 的构建脚本（cell 模板都在这）
batch/moss_batch.ipynb  实际推给 Kaggle 的 notebook
batch/kernel-metadata.json
panel/panel.py          VPS 控制台：鉴权、管理面板、反代、Kaggle CLI 调度、ntfy 隧道发现
panel/index.html        出图页面（手机优先，原生 JS 无框架）
panel/admin.html        管理面板（状态、工作流、日志、API 用法）
panel/login.html        登录页
panel/test_auth.py      13 项鉴权回归测试（python panel/test_auth.py）
panel/add_moss_nginx.py 往 nginx 插 /moss/ 反代（幂等，自动备份）
workflows/anime_8step_2x.json  示例工作流（带占位符）
tests/support/mock_comfy.py           本地假 ComfyUI，用于无 GPU 调试
README.md               部署使用说明
HANDOFF.md              完整交接文档（先读这个）
```

部署位置：

- VPS：`ubuntu@161.153.67.249`（sudo 免密，密钥登录），代码在 `/home/ubuntu/moss/`，systemd 服务 `moss-panel`，监听 `127.0.0.1:25678`
- Kaggle：kernel `parklijie/moss-anime-api2`，凭据在 `D:\杂活文件\.kaggle\kaggle.json`
- Kaggle 机器的隧道地址不固定，notebook 启动后会把它发到 ntfy topic `moss-img-7f3a91`，控制台轮询发现

# 系统怎么跑（先理解再动手）

```
浏览器 → Cloudflare → VPS nginx (/moss/) → panel.py :25678
                                              ├─ 登录鉴权（HMAC cookie）
                                              ├─ /api/power → kaggle kernels push（开机）
                                              │              或 POST 上游 /shutdown（关机）
                                              └─ /api/generate → 转发到 Kaggle 机器网关
Kaggle 机器：ComfyUI :8188 ← moss_api.py 网关 ← cloudflared 隧道
```

四个必须知道的约束（踩过坑的）：

1. **`/kaggle/working` 是临时的**：Kaggle 会话重启就清空，模型每次开机要重新下（5–8 分钟）
2. **隧道 URL 每次开机都变**：不能硬编码，靠 ntfy 签名消息发现 + 实例挑战验证 + 健康检查；网关与 VPS 必须配置一致的 MOSS_GATEWAY_KEY
3. **Cloudflare 对这条域名的大响应只有 ~2KB/s**：所以 `/api/generate` 强制返回图片 URL（指向隧道），浏览器直连取图；任何几 MB 的 JSON 都会卡死
4. **Cloudflare 100 秒超时**：单张生图必须 <100s，所以用 8 步蒸馏 LoRA

另外：Kaggle 最多 2 个并发批处理会话，没有官方 stop API，强杀只能 `kaggle kernels delete <id> -y`（会连带删 kernel，之后 push 可重建）。

# 现有功能

**出图页 `/moss/`**：提示词、尺寸（1024²/512²/832×1216/1216×832/768²）、张数、步数、seed、负面提示、2× 放大开关、结果网格与下载、状态条、开机关机、工作流卡片（上传 ComfyUI API 格式 JSON / 启用 / 校验 / 删除）

**管理面板 `/moss/admin`**：运行状态、工作流管理、最近日志、API 用法

**鉴权**：密码登录 → HttpOnly HMAC cookie；同 IP 5 次失败锁 60s；`/api/generate` 额外支持 Bearer；`/healthz` 公开

# 优化目标（按优先级）

1. **模型持久化**（收益最大）：首次开机时在 Kaggle 机器内部把模型打包成 Kaggle Dataset（`kaggle datasets create`，走内网不上传家宽），之后每次开机挂载 `/kaggle/input/...` 并软链到 `ComfyUI/models/`，开机 8min → 1–2min
2. **工作流持久化**：工作流存 VPS `~/moss/workflows/`，开机后自动推回机器，避免重置即丢
3. **空闲自动关机**：N 分钟无请求自动调 `/shutdown`，防止忘记关机烧配额
4. **历史记录 / 画廊**：保存 prompt + 参数 + 图，支持一键复用参数
5. **参数预设**：草稿 512 / 竖图人物 / 横图场景 等一键切换
6. **错误可读化**：上游 500 时把 ComfyUI 报错翻译成人话（缺节点 / 缺模型 / OOM）并给修复建议
7. **队列与进度**：当前串行，多请求排队；希望有任务队列 + 进度反馈
8. **移动端**：PWA、加主屏、更好用的结果浏览

# 工作要求

- **不要破坏同机其它服务**：VPS 上还有 3000 / 5244 / 8443 / 18999 / 6080 等服务在跑，nginx 配置改动前必须 `nginx -t` 并备份
- **保持鉴权**：新增的所有接口默认都要登录；只有明确需要公开的（如 `/healthz`）才放行
- **不要硬编码凭据**：密码 / API Key 走 systemd 环境变量，Kaggle 凭据走 `KAGGLE_CONFIG_DIR`
- **改完必须自测**：`python panel/test_auth.py` 要 13/13 通过，并执行 `python -m pytest -q`；其中真实 HTTP 集成测试会启动 `tests/support/mock_comfy.py`、网关和控制台，无需 GPU
- **部署前先在本机跑通**，再 scp 到 VPS 并 `systemctl restart moss-panel`
- **Windows 上跑 kaggle CLI 记得 `set PYTHONUTF8=1`**，否则中文路径报 gbk 解码错

# 交付

1. 改好的代码（保持现有目录结构）
2. 一份变更说明：改了什么、为什么、怎么验证
3. 如果改了 nginx 或 systemd，附上需要执行的命令
4. 自测输出（`test_auth.py` 全绿 + 端到端验证截图或 curl 输出）

先读 `HANDOFF.md` 和 `README.md`，再动手。
