# MOSS-Image 生图工作台（Kaggle / Colab · OpenAI / NovelAI 双协议）

配套的 `cloudflare/` 扩展可独立托管现有工作台、管理页和登录页，并接入同一个 Python 控制台。每次构建自动同步 `panel/` 界面；新增连接状态页显示真实后端连接、GPU 状态和前端同步版本，支持可选的独立 Colab 控制台入口。

也支持复用浏览器中已连接的 Colab T4 运行时；本地 CLI 部署、模型校验和真实双协议生图验证见 [Colab 部署说明](colab/README.md)。

服务器同时提供 [Kaggle 工作台](https://wynx1123.cc.cd/moss/) 和 [Colab 工作台](https://wynx1123.cc.cd/moss-colab/)。两个入口共用登录与画师串库，电源和工作流状态各自保存。Colab 服务器模式可申请、部署和释放具名 GPU 运行时；关机以 Google 返回的运行时列表为准。

切换平台不会关闭另一平台。两个入口使用相同的 OpenAI / NovelAI 请求格式，客户端只需切换 Base URL；模型、工作流和依赖是否可用仍由各自的 GPU 检查。

生成按钮位于提示词下方，作品紧接左侧参数区域。画师串支持 TXT/JSON/粘贴导入、编辑、切换、停用和导出；保留 SD/NovelAI 权重，历史复用不会重复追加。工作流卡片显示服务器保存状态、GPU 实际内容 hash 与依赖安装状态；可自动补齐已识别的节点/模型，或提供下载直链及平台访问令牌，详见 [工作流说明](WORKFLOWS.md)。

作品集默认以图库浏览，可切换参数卡片，搜索、收藏、查看大图、下载或复用生成参数。新作品的图片和参数保存在服务器，两个 GPU 入口共用 `MOSS_GALLERY_DB`，各用独立的 `MOSS_IMAGE_CACHE`；GPU 关机后仍能查看已缓存作品。旧浏览器记录继续显示，缺少参数的旧缓存图不会假造提示词。

支持单张删除和勾选批量删除。服务器作品会移除图库记录和缓存原图，并保存删除标记，防止旧浏览器记录或缓存扫描重新加入；旧外链或 data 图片仅删除当前浏览器记录。原“清空记录”仍只清浏览器，不删除服务器图库。

## 安全配置与验证（2026-11-15 修复）

公网网关现在必须配置密钥，控制台会验证隧道消息签名与实例身份，旧版本发布的裸 URL 不再被自动采用。

1. 网站开机使用面板发放的一次性启动凭证，经 HTTPS 领取 `MOSS_GATEWAY_KEY`；凭证只用于当前私有 notebook，领取后立即失效，排队超过启动时限也会失效。直接手动推送原始 `batch/` 时，仍需在 Kaggle Secrets 创建并授权 `MOSS_GATEWAY_KEY`；本地运行可用同名环境变量。构建脚本不会将长期密钥写入 notebook。
2. VPS 的 `~/moss/.panel.env` 设置 `MOSS_PANEL_PASSWORD` 和相同的 `MOSS_GATEWAY_KEY`，文件权限设为 600。参考 `panel/panel.env.example`；可选的 `MOSS_API_KEY` 用于第三方客户端访问控制台，与网关密钥可以不同。
3. VPS 同时更新控制台 Python、三个 HTML、根目录的 `moss_security.py`、`moss_power.py`、`workflow_support.py`、`panel/workflow_library.py`、`batch/` 和部署脚本，再运行 `bash panel/deploy_moss_path.sh`。部署脚本同时支持完整项目目录与已有的 `panel.py` 平铺布局；平铺布局中应把部署脚本与 `deploy_config.py` 放在一起运行。

部署脚本会保留已保存的配置，从 batch 元数据读取 kernel id；缺少必填配置时保持现有服务不变。首次部署用 `bash panel/setup_vps.sh`。密码通过环境变量覆盖后重新部署时，会同步轮换会话签名密钥；直接编辑环境文件改密码时，应同时更换 `MOSS_SECRET`。

2.5.1 修复后台开机读取 Kaggle Secrets 返回 HTTP 400 的阻塞：网站开机不再依赖此接口。面板仅保存凭证的 SHA-256，临时推送文件自动删除；错误凭证、过期、关机后领取和重复领取均拒绝。新提交仍未被观测到时，旧版本的 COMPLETE/ERROR 不会在五分钟后覆盖开机意图。CLI 推送同时传入最长运行时间，让 Kaggle 平台也限制单次运行时长。

提交前通过 Kaggle 官方额度 API 核实实际剩余和预留时间；单次运行时限取设置上限与可用额度减一分钟的较小值，可用额度不足三分钟时拒绝提交。对于平台保持 `CANCEL_ACKNOWLEDGED` 的取消运行，只有同时核实 GPU 预留时间为零、当前提交已被观测到，才确认停止；无法核实或仍有 GPU 预留时继续显示停止中。

旧部署脚本中曾保存固定凭据。如果线上使用过这些值，需要更换密码、客户端 API key 和会话签名密钥。网关密钥只保存在 Kaggle Secrets 与 VPS 的私有配置中，不应提交到代码仓库。

OpenAI/NovelAI 直连网关现在都需要 `Authorization: Bearer <MOSS_GATEWAY_KEY>`。`/health`、`/identity` 和随机文件名的图片直链保持公开访问。生成宽高为 256–2048，总像素不超过 1536²，步数为 1–50，张数为 1–4，非法参数返回 422。

本地验证（不需要 GPU、Kaggle 凭据或公网访问）：

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
python panel/test_auth.py
```

## 控制台（手机 / 电脑通用）

```
https://wynx1123.cc.cd/moss/
```

走 VPS 上的 nginx（`/moss/` 子路径）+ Cloudflare，证书用现成的 `*.wynx1123.cc.cd` 通配符。
面板本体只监听 `127.0.0.1:25678`，外网只能经 nginx 进来（原来的 `http://IP:25678` 已关闭）。

nginx 片段在 `/etc/nginx/sites-available/wynx1123.conf` 的 `location ^~ /moss/`，
脚本见 `panel/add_moss_nginx.py`、`panel/fix_moss_buffering.py`。

### 两个必须知道的实现细节

1. **子路径适配**：三个 HTML 按入口设置 `<base href="/moss/">` 或 `<base href="/moss-colab/">`，所有 fetch/href/action 使用相对路径，
   浏览器自动带前缀；nginx 把对应前缀剥掉再转给独立面板。
   302 跳转由 nginx 的 `proxy_redirect default` 自动补前缀。
2. **生成响应与图片下载**：网页 SSE 生成接口返回图片 URL，避免把大段 base64 放进最终事件。Kaggle 保留随机文件名的网关直链；服务器管理的 Colab 通过 `/moss-colab/files/{name}` 鉴权读取，并把成功获取的 PNG 缓存在 VPS。历史环境曾出现大响应约 2KB/s 的限速；当前一次 347,375 字节图片代理下载约 1.3 秒，也观测到一次冷请求超时，因此这些记录不能作为所有图片的固定传输速度。

跑在 Oracle 云 VPS（`oci-arm-4c24g`）上，systemd 服务名 `moss-panel`。

### 双平台与 Colab 控制模式

| 入口 | OpenAI Base URL | NovelAI Base URL |
|---|---|---|
| Kaggle | `https://wynx1123.cc.cd/moss/v1` | `https://wynx1123.cc.cd/moss` |
| Colab | `https://wynx1123.cc.cd/moss-colab/v1` | `https://wynx1123.cc.cd/moss-colab` |

服务器管理模式（managed）由 VPS 的 Colab 管理器控制开机、部署、工作流恢复和 GPU 释放。服务器保存的选择与电源意图是权威状态，释放成功以 Google 运行时列表的确认结果为准。

Colab notebook 内的本地观察模式（observer）用于查看已经连接的 GPU、当前工作流和 hash；没有服务器管理器时不提供 GPU 开关机，自动轮询只读取并镜像当前流程，不自动切换或恢复服务器的选择。两个面板同时打开时，工作流启用、依赖安装与电源操作统一在服务器管理入口完成。配置与 CLI 使用见 [Colab 部署说明](colab/README.md)。

两个服务器面板分别配置 `MOSS_WORKFLOW_LIBRARY` 和 `MOSS_POWER_STATE_FILE`，Colab 另有 `MOSS_COLAB_STATE`；`ARTIST_LIBRARY_DB` 指向同一个 SQLite 文件，`MOSS_PROVIDER_LINKS` 指向两个入口。共用登录的部署也应共用会话签名配置。

### 持久图片缓存

服务器管理的 Colab 建议设置 `MOSS_IMAGE_CACHE=/home/ubuntu/moss/image-cache`，使用 VPS 持久磁盘，避免放在 Colab `/content` 或部署时会清空的临时目录。默认是面板目录下的 `workflow_data/images`；缓存目录权限为 700，PNG 文件为 600，读取仍需面板认证。

首次成功读取后，缓存图片可在 GPU 关机或更换运行时后继续下载。尚未成功传到 VPS 的图片仍依赖原运行时；清理缓存会删除服务器副本。冷请求的连接和读取超时均为 12 秒，仅网络错误或上游 5xx 重试一次，404 不重试；无效 PNG 和超过 32 MB 的响应不会写入缓存。观察模式保留原代理行为。

### 鉴权

- 所有页面和接口都要登录，未登录 → 302 到 `/login`（`/api/*` 返回 401 JSON）
- 密码登录 → `moss_session` cookie（HttpOnly / SameSite=Lax / 30 天），HMAC-SHA256 签名，密钥持久化在 `~/moss/.secret`
- 同一 IP 连续 5 次密码错误 → 锁 60 秒（429）
- 标准 OpenAI/NovelAI 生图接口和 `POST /api/generate` 支持 `Authorization: Bearer <MOSS_API_KEY>`；管理接口只接受登录 cookie。OpenAI SDK 的 Base URL 填控制台地址加 `/v1`（例如 `https://example.com/moss/v1`），NovelAI 协议客户端填控制台根地址（例如 `https://example.com/moss`）。标准接口保留请求的响应格式。
- 密码、客户端 API key 和网关密钥通过权限为 600 的环境文件注入：

```bash
sudo nano /home/ubuntu/moss/.panel.env
sudo systemctl restart moss-panel
```

### 管理面板 `/admin`

- 状态区：phase、Kaggle 状态、上游 URL、运行时长、开机/关机
- 工作流管理：列表 / 启用 / 校验（列缺的节点和模型）/ 删除
- 运行信息：控制台版本、启动时间、Python 版本、kernel id、上游健康检查结果、最近 100 行面板日志
- API 用法区块：base url + curl 示例，一键复制

`GET /healthz` 给探活使用；登录页和外观资源公开，`GET /api/power-state` 提供不含密钥的签名电源状态供 notebook 验证。其余控制台数据与电源写入接口仍需登录。

- 页面：提示词 + 尺寸/张数/步数/seed → 生成 → 直接保存到手机相册
- **开机**：调 `kaggle kernels push` 拉起 Kaggle 机器（约 5–8 分钟，含 13GB 权重下载）
- **关机 / 取消排队**：先持久化停机请求，再通知 `/shutdown`；新版 notebook 的启动保护也会主动读取该请求。页面等待 Kaggle 终态确认停止。
- 状态：实时显示 off / booting / deploying / ready，并自动跟随隧道地址变化

代码在 `panel/`：`panel.py`（FastAPI 控制台 + 反向代理）、`index.html`（前端）、`setup_vps.sh`（部署脚本）。

### 工作台外观与快捷操作

首页、管理页和登录页右上角的「壁纸与外观」支持浅色、深色、跟随系统，以及全屏壁纸搭配毛玻璃卡片。内置动漫日落、山岚、暮色和纯色背景，也可上传最多 12 张本地 JPG、PNG、WebP / AVIF 图片（单张不超过 15 MB，自动压缩）。卡片不透明度、背景遮罩、背景模糊、毛玻璃强度和图片水平位置均可即时调整。

首页可保存最多 12 个描述与参数预设；作品支持搜索、收藏、复用参数、下载和设为壁纸。电脑按 Ctrl / Cmd + Enter 快速生成。表单、预设、作品记录和外观设置保存在当前浏览器；上传的壁纸保存在 IndexedDB，不会上传服务器。更换浏览器或清理站点数据会丢失本地作品列表；Kaggle 直链受实例生命周期影响，已缓存的 Colab 图片可通过原服务器图片链接继续读取。

升级前端时需同步部署 `panel/studio.css`、`panel/studio.js`、`panel/wallpapers/`、三个 HTML 和 `panel/panel.py`（平铺部署保持 `wallpapers/` 相对目录）。这些外观资源可在未登录时读取，提示词库和管理接口继续要求登录。

### 真实生成进度与排队停机保护（2.4）

网页通过 `POST /api/generate-stream` 接收 SSE，网关为每张图建立独立 ComfyUI WebSocket，并使用相同 `client_id` 提交工作流。页面显示引擎实际发送的当前节点 `value/max`，如「采样中 3/8 步 · 当前节点 37.5%」。该百分比不代表整张图的完成比例；解码、放大、加载等未上报数值的阶段仅显示阶段名称。10 秒心跳用于确认连接；WebSocket 断开会重连，并继续检查真实 history。浏览器断流不会自动重提任务，35 秒无数据/心跳时给出连接异常提示。

生成栏的「取消」阻止后续图片、撤销尚未提交的本地请求；已提交给 ComfyUI 的图片继续运行至完成或原超时，以保持 GPU 锁并避免并行重复计算。「创作引擎」里的「取消排队 / 关机」则保存整台实例的停机请求。两者的范围不同。

原版本排队取消只能等待隧道出现后发 `/shutdown`，且重启控制台会丢失取消标记。新版将意图写入 `MOSS_POWER_STATE_FILE`（默认 `panel/workflow_data/power.json`），控制台重启后仍持续停止实例；收到终态前不会宣称关机成功。不要在升级时删除此文件。

Kaggle CLI 没有取消队列命令，其公开状态响应也不提供取消所需的会话 ID，因此控制台保存停机请求**不等于平台队列已经撤销**。排队尚未撤销时，页面提供该 notebook 的 Kaggle 链接，请在那里点 Cancel Run；旧 notebook 必须使用此入口。新版 notebook 在配置格、下载模型前验证控制台签名状态，停机意图为 off 时退出；运行中每约 5 秒检查，失联超过 120 秒或运行达到默认 2 小时也停止，防止长时间无人值守占用额度。平台启动容器到执行配置格之间仍可能消耗短时间额度。

部署顺序：先更新 VPS 的 `panel.py`、`index.html`、`admin.html`、`studio.css`、`progress.js` 和根目录 `moss_power.py`，保留原外观资源；再安装网关新增依赖 `websockets>=15,<17`，运行 `python build_batch.py`，使用含 `moss_progress.py`、`moss_power.py`、`moss_api.py` 的新版 notebook。旧运行中的 notebook 不会自动获得启动保护。构建配置的控制台地址默认是本站 `/moss`，可通过 notebook 环境变量 `MOSS_CONTROL_URL` 修改；`MOSS_MAX_RUNTIME` 可调整最大运行秒数（默认 7200）。控制台需先上线 `/api/power-state`，否则新版 notebook 会中止启动，不继续下载模型。

本地验证覆盖真实 HTTP + WebSocket + SSE 传输、重连、跨任务隔离、取消边界、前端拆包及停机持久化；协议测试使用模拟 ComfyUI，不代表线上 GPU 已验证。

## 导入自己的工作流

首页也提供可搜索、收藏、导入的动漫词条与画面风格库，支持插入正负提示词和应用风格模板。用法见 [提示词库指南](PROMPT_LIBRARY.md)，来源与 MIT 授权见 [第三方说明](THIRD_PARTY_NOTICES.md)。VPS 部署需包含 `panel/prompt_library.js` 与 `panel/prompt_catalog.json`。

首页「工作流」支持保存自定义 ComfyUI API JSON、检查模型和节点、显式映射同名文件、编辑下载来源，以及导出可分享的工作流包。各平台的工作流库保存在 VPS，机器关机时也能上传；检查通过后启用，Kaggle 或服务器管理的 Colab 重启后重新校验并恢复。

缺失模型会列出放置目录、作者提供的下载来源，或 Hugging Face / Civitai 搜索入口；缺失节点显示仓库或 GitHub 搜索入口。检查其他流程不会切换当前流程，恢复失败也不会误用内置流程生成。

操作步骤、格式示例、API、检查范围及升级方法见 [自定义工作流指南](WORKFLOWS.md)。部署时需要同时更新 `workflow_support.py` 和 `panel/workflow_library.py`，并运行 `python build_batch.py` 重新生成 notebook。

## 当前 GPU 网关地址

```
{对应控制台 /api/status 返回的 url}
```

每次 GPU 重启可能改变，两个平台的 URL 各自独立，以对应控制台的 `/api/status` 为准。第三方客户端使用上表中的固定服务器入口。

- 健康检查: `GET {BASE}/health`
- 统计: `GET {BASE}/stats`
- 模型列表: `GET {BASE}/v1/models`
- 关机: `POST {BASE}/shutdown`

## 部署内容

| 组件 | 文件 / 取值 |
|---|---|
| 底模 | `moss_image_sft_int8_convrot.safetensors`（5.4GB，int8） |
| 文本编码器 | `qwen3.5_9b_w4a8_gptq.safetensors`（7.3GB，int4） |
| VAE | `flux2-vae_small.safetensors` |
| 动漫 LoRA | `MOSS-Image-Anime-LoRA-ComfyUI.safetensors`（强度 1.0） |
| 加速 LoRA | `MOSS-Image-SFT-8-steps-dmd.safetensors`（8 步 DMD） |
| 采样 | `euler` / `simple` / 8 步 / CFG 1.0 / 1024² 默认 |
| 硬件 | Kaggle 免费 T4（ComfyUI 只吃一张） |

## OpenAI 协议

```bash
curl -X POST $BASE/v1/images/generations \
  -H "Authorization: Bearer $MOSS_GATEWAY_KEY" \
  -H "content-type: application/json" \
  -d '{"model":"moss-image","prompt":"1girl, anime style, cherry blossoms","n":1,
       "size":"1024x1024","response_format":"b64_json","steps":8,"seed":12345}'
```

支持字段：`prompt` `n`(≤4) `size`(`1024x1024`/`832x1216`/`宽x高`) `response_format`(`b64_json`|`url`)
`steps` `cfg_scale` `seed` `seeds` `negative_prompt` `lora_strength`。

这些接口也可通过 VPS 使用：将 `$BASE` 换成控制台根地址，鉴权换成 `$MOSS_API_KEY`。`/api/generate` 是网页专用接口，会强制返回 URL；第三方客户端应使用 `/v1/images/generations`。完整字段、错误码和兼容边界见 [API_COMPATIBILITY.md](API_COMPATIBILITY.md)。

Python SDK：

```python
from openai import OpenAI
c = OpenAI(base_url=f"{BASE}/v1", api_key=__import__("os").environ["MOSS_GATEWAY_KEY"],
           timeout=3700, max_retries=0)  # 访问 VPS 时改用 MOSS_API_KEY
r = c.images.generate(model="moss-image", prompt="1girl, anime style",
                      size="1024x1024", response_format="b64_json")
open("out.png", "wb").write(__import__("base64").b64decode(r.data[0].b64_json))
```

## NovelAI 协议

```bash
curl -X POST $BASE/ai/generate-image \
  -H "Authorization: Bearer $MOSS_GATEWAY_KEY" \
  -H "content-type: application/json" \
  -d '{"input":"1girl, silver hair, night city","model":"nai-diffusion-4-5-full",
       "action":"generate","parameters":{"width":832,"height":1216,"scale":1,
       "steps":8,"n_samples":2,"seed":424242,"uc":"lowres, bad anatomy"}}' -o out.zip
```

返回 zip，内含 `image_0.png`、`image_1.png`。`n_samples` ≤ 4，`uc`/`negative_prompt` 都可作负面提示。
`Accept: application/json` 时返回 HTTP 201，结构为 `{"images":[{"image":"base64 PNG","index":0,"seed":123}]}`。`/ai/generate-image-stream` 支持单张 SSE 最终图片事件和保活，暂不提供采样过程预览或 msgpack。

SillyTavern 的内置 NovelAI 服务端路由在当前 release 源码中固定使用官方域名，不能直接把 MOSS 地址填入普通连接配置；需要支持自定义 NovelAI Base URL 的客户端/扩展或适配其服务端路由。这里兼容请求和图片返回格式，实际运行的是 MOSS 模型。详见兼容说明。

## 实测性能（T4）

2026-11-17，在同一个 Colab T4 运行时，原 `MOSS_6LoRA_8步DMD_推荐组合` 工作流以 **512×512、8 步、六个 LoRA** 实际完成：

| 请求 | 耗时 |
|---|---|
| 首次冷请求，包含模型加载 | 约 97 秒 |
| 随后的两次热请求 | 14.45 秒、14.13 秒 |

这组数字只对应上述运行时、原工作流和参数，不推广到 1024×1024、更高步数、多张图片或其他模型；开机、部署和模型下载另计。当前 Colab 保留 ComfyUI 默认 RAM pressure cache；`moss_cleanup_guard.py` 让 Easy-Use 清理节点仅在系统 RAM 足够时强制卸载 GPU 模型，原节点、连接和工作流 hash 保持不变。不要用 `--cache-none` 作为长期修复，它会丢弃可复用缓存，使后续请求重新计算。

以下为 Kaggle 内置模型的历史测量，工作流与上述 Colab 六 LoRA 测量不同：

| 请求 | 耗时 |
|---|---|
| 1024² 单张（首张，含预热） | 77s |
| 832×1216 两张（NAI） | 55s |
| 稳态单张 | ~22–40s |

历史环境的非流式长请求曾触发 Cloudflare 约 100 秒的响应等待限制；网页 SSE 提供实际进度和心跳。发生网络超时后，先检查真实任务状态，避免重复提交仍在执行的任务。

## 生命周期

以下描述 Kaggle batch kernel；Colab 使用具名运行时的申请和释放流程，见 [Colab 部署说明](colab/README.md)。

- 这是一个 **batch kernel**（`kaggle kernels push` 启动），靠最后一格 `while True: sleep(300)` 保活。
- Kaggle 会在 9 小时左右掐断 batch；也可能因配额/闲置提前结束。**隧道地址届时失效**。
- 每次重启 kernel 地址都会变，新地址会自动发布到 ntfy topic `moss-img-7f3a91`：

```bash
curl -s "https://ntfy.sh/moss-img-7f3a91/json?poll=1" | tail -1
```

## 重新部署（纯 CLI，不用浏览器）

```bash
export KAGGLE_CONFIG_DIR=/path/to/.kaggle     # 含 kaggle.json
export PYTHONUTF8=1                            # Windows 必需

cd moss-kaggle/batch
kaggle kernels push -p .                       # 启动
kaggle kernels status parklijie/moss-anime-api # 看状态
kaggle kernels output parklijie/moss-anime-api -p out   # 跑完后取输出文件
```

改配置：编辑 `moss-kaggle/batch/moss_batch.ipynb` 第 1 格（或改 `build_batch.py` 重新生成后 push）。

## 已知限制

- 手部仍会偶发崩（MOSS 本身的问题，LoRA 救不了）。
- 不支持图生图 / 放大（`/ai/upscale` 返回 501；MOSS 的编辑 LoRA 未接）。
- 单实例串行，并发请求排队。
- 8 步 DMD 会牺牲一点细节；要极致质量把 `steps` 提到 16–20（会接近 100 秒上限）。
# 自动开关机与额度保护（2.5）

首页「创作引擎」和管理页中展开「自动开关机」，可以设置连续无生图任务的分钟数，默认 30 分钟，0 表示关闭空闲关机。设置保存到 VPS，关闭网页后仍然生效。开启「点击生成时自动开机」后，网页先提交一次开机请求，等待真实就绪，再提交生成；取消开机等待会保存停机请求，不重复提交图片。

空闲时间从引擎就绪或最后一项生成任务完成开始计时。网关统计执行和排队中的任务，并检查 ComfyUI 队列；状态轮询、浏览页面和读取图片不会重置计时。条件关机先在任务入口锁内复核，避免与新任务同时发生。

VPS 定时检查并重发停止指令，notebook 内部守护线程独立检查签名配置、空闲和运行时限；控制台或已经启动的网关失联超过 120 秒也会退出。默认开机 / 排队等待上限 20 分钟，总运行时长上限 120 分钟，这两项也可设置，总时长到点会中断任务。平台只接受取消请求时仍显示「关机中」，直到 Kaggle 返回最终结束状态才显示「已关机」。排队撤销和 GPU 回收由 Kaggle 执行，无法保证请求发送后立刻停止计算额度；Kaggle CLI 当前没有提供可用的队列取消接口。

模型主文件由 `parklijie/moss-image-6lora-8step-dmd-models` 挂载，兼容旧目录和 `datasets/<owner>/<dataset>` 目录，六个 LoRA 使用符号链接。默认跳过自动生图热身，服务就绪后首次用户生成再读取模型；挂载不代表模型已经载入 GPU。notebook 会记录链接耗时和 128 MiB 的实际读取吞吐，页面显示的是本次采样测量，不估算平台排队速度。缺少必要大模型时直接停止开机，避免悄悄下载整套权重；少量缺失的附加 LoRA / 放大模型仍按原逻辑补齐。

