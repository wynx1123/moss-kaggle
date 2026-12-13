# API 兼容范围与链路验证

Python 服务器控制台与 Cloudflare Workers 控制台都支持调用第三方服务，也可以把平台节点开放给第三方客户端。部署入口见 [服务器指南](DEPLOYMENT.md) 和 [Cloudflare 指南](../cloudflare/README.md)。

## 在 Studio 调用外部 API

打开「高级管理 → 外部 API 设置」，或在创作页点「外部 API」。对话与生图各保存一组协议、Base URL、模型 ID 和服务商 API Key。保存后到「对话」或「图像」选择来源。每次刷新默认使用平台节点。发送到外部对话服务的内容包含当前对话历史、系统提示词与附件，服务商可能按次计费。

| 用途 | 协议 | 官方 Base URL | 自动追加路径 |
|---|---|---|---|
| 对话 | OpenAI Chat Completions | `https://api.openai.com/v1` | `/chat/completions` |
| 对话 | Claude Messages | `https://api.anthropic.com/v1` | `/messages` |
| 对话 | Gemini | `https://generativelanguage.googleapis.com/v1beta` | `/models/{模型}:streamGenerateContent?alt=sse` |
| 生图 | OpenAI Images | `https://api.openai.com/v1` | `/images/generations` |
| 生图 | NovelAI | `https://image.novelai.net` | `/ai/generate-image` |

兼容服务可填写公网 HTTPS 基础地址。仅填域名时会自动补上表中的版本，带路径时请自行填写版本。不要带查询参数或完整操作路径。Gemini 模型 ID 省略 `models/`。密钥保存在 Python 私密配置文件或 Worker 加密 KV 中，读取设置和备份不会返回密钥。切换协议或地址需重填密钥。已登录面板的用户共享配置和服务商额度。

外部文生图每批最多 8 张，默认 2 路并发，可在 1–4 路间调整，多批共用上限。每张单独请求，支持逐张取消，停止等待后服务商仍可能计费。可在站内切换页面。队列保存在当前标签页，刷新或关闭会中断未完成任务。节点工作流、图生图、LoRA 和分镜持久队列继续使用平台节点。

外部生图支持 ZIP、Base64、图片二进制和可下载的 HTTPS 链接。结果自动进入项目图库。打开「云端图库」并启用自动同步后，生成图片还会推送到配置的 JSimages/R2 图床。图床可能产生公开外链。推送失败可从图库手动重试。若服务商仅返回限制跨域下载的临时链接，需及时打开链接自行保存。普通文件导入不会自动上传图床。

## 第三方客户端调用平台

以下客户端生图接口使用当前 MOSS 模型或用户启用的 ComfyUI 工作流。`model` 字段不会下载或切换到 OpenAI/NovelAI 的模型。平台对外的对话接口使用 OpenAI `/v1/chat/completions`。Claude 和 Gemini 的原生协议用于 Studio 主动调用外部服务。

## 地址与鉴权

| 连接方式 | Base URL 示例 | Bearer 密钥 |
|---|---|---|
| OpenAI 客户端访问服务器或独立 Worker | `https://example.com/koma/v1` | 控制台的 `KOMA_API_KEY` |
| NovelAI 协议客户端访问服务器或独立 Worker | `https://example.com/koma` | 控制台的 `KOMA_API_KEY` |
| OpenAI 客户端直连网关 | `https://xxx.trycloudflare.com/v1` | Kaggle 的 `KOMA_GATEWAY_KEY` |
| NovelAI 协议客户端直连网关 | `https://xxx.trycloudflare.com` | Kaggle 的 `KOMA_GATEWAY_KEY` |

把示例域名改成自己的地址；Colab 默认路径为 `/koma-colab`，自定义路径以安装向导输出为准。客户端密钥使用控制台的 `KOMA_API_KEY`，网关进程接收的环境变量也叫 `KOMA_API_KEY`，但网关的值属于独立管理凭据。控制台不会把客户端密钥透传给 GPU。服务器未设置客户端密钥时关闭 Bearer 通道，已登录网页仍可使用；Cloudflare 安装脚本会生成客户端密钥并保存在本机私有 secrets JSON。

服务器新向导提供统一入口，nginx 应保留平台前缀；已有双进程手动部署须剥离对应前缀，见部署指南。Cloudflare 直接处理平台前缀，不依赖服务器转发。返回图片 URL 需要登录 cookie 或客户端 Bearer；控制台图片分别存入服务器缓存或 Cloudflare R2，已保存图片可在 GPU 关机后读取。直接访问 GPU 隧道的图片依赖临时运行时，释放后失效。

## 接口矩阵

| 接口 | 网关 | 服务器 / 独立 Worker | 返回 |
|---|---|---|---|
| `GET /v1/models` | 支持 | 支持 | OpenAI model list |
| `POST /v1/images/generations` | 支持 | 支持 | OpenAI `created` + `data[]` |
| `POST /images/generations` | 别名 | 别名 | 同上 |
| `POST /api/generate` | 无 | 网页接口 | 强制 `data[].url`，独立 Worker 仅允许登录 cookie |
| `POST /ai/generate-image` | 支持 | 支持 | 默认 PNG ZIP；指定 JSON Accept 时为 JSON |
| `POST /ai/generate-image-stream` | 支持 | 支持 | SSE 保活 + 最终图片事件 |
| `POST /ai/upscale` | HTTP 501 | 转发 HTTP 501 | 暂未实现 |
| 工作流、电源、管理、状态 | 网关管理密钥 | 登录 cookie | 管理接口不接受客户端 Bearer |

独立 Worker 的 Bearer 权限仅覆盖生图协议和 `/files/` 的 GET/HEAD；`/api/runtime-jobs` 也需要登录。它不提供旧 `/api/up/*` 透传路径或网关管理端口。工作流、画师串和图库记录存入 D1，图片存入 R2，凭据加密存入 KV；这些内容不会自动从另一套服务器部署迁移。

不支持 OpenAI Chat/Responses、图片编辑/变体，也不支持完整 NovelAI 账户、订阅、标签建议、img2img、inpaint、参考图和角色区域控制。不要让客户端为了连接测试调用这些接口。

## OpenAI 参数

支持 `prompt`、`n`（1–4）、`size`（宽x高）、`width`/`height`、`response_format`（`url` 或 `b64_json`）、`steps`、`cfg_scale`/`guidance_scale`、`negative_prompt`、`seed`、`seeds`、`lora_strength`、`upscale`。默认返回 `b64_json`。

- `size` 优先于 `width`/`height`；宽高范围 256–2048，按 16 对齐后总面积不超过 1536²。`size=auto` 不支持。
- 步数 1–50，CFG 0–12，LoRA 强度 -4–4；0 关闭默认风格 LoRA，负强度会传入 ComfyUI。
- `seed` 为 0–2⁶⁴−1 的整数或十进制字符串；指定单个种子时每张递增。`seeds` 长度必须等于 `n`，提供时优先使用列表。避免用 JavaScript Number 保存超过 2⁵³−1 的种子。
- 每个 `data[]` 额外带实际 `seed` 十进制字符串；网页历史会保存它，随机生成也可复用。
- 仅 PNG；请求 `output_format=jpeg/webp`、透明背景或 `stream=true` 会返回 422。`quality`、`style`、`user` 等附加字段不会驱动 MOSS 的质量档位或模型选择。需要可复现的效果，请用受支持的参数及工作流。

OpenAI Python SDK 示例（两种部署通用）：

```python
import base64
import os
from openai import OpenAI

client = OpenAI(
    base_url="https://example.com/koma/v1",
    api_key=os.environ["KOMA_API_KEY"],
    timeout=3700,
    max_retries=0,
)
result = client.images.generate(
    model="moss-image",
    prompt="anime girl, watercolor background",
    size="1024x1024",
    response_format="b64_json",
    extra_body={"steps": 8, "seed": "18446744073709551614"},
)
with open("out.png", "wb") as out:
    out.write(base64.b64decode(result.data[0].b64_json))
```

服务器生成接口没有幂等重试机制，因此示例关闭 SDK 重试。独立 Worker 支持 `Idempotency-Key`：同一平台、相同 key 和请求内容复用原任务；内容不同返回 409。只有重复请求带同一 key 才能避免重新计算。关闭页面不等于取消已经接收的任务。

## 网页实时进度接口

控制台 `POST /api/generate-stream` 沿用 OpenAI 图片请求参数，每次仅支持 `n=1`，返回图片 URL。服务器透传 GPU 流；独立 Worker 通过 Durable Object 查询 GPU 的真实任务回执。独立 Worker 网页接口需要登录 cookie，协议客户端可使用 `/v1/images/generations` 的 Bearer 认证。原 OpenAI / NovelAI 接口保持原响应协议。

SSE 事件分为 `progress`、`final`、`error`，网页流带 `job_id`。GPU 进度可包含递增 `seq` 和时间 `at`；独立 Worker 的最终事件不保证这些附加字段。采样进度示例：

```text
event: progress
data: {"job_id":"…","seq":5,"at":123,"source":"comfy-websocket","prompt_id":"…","node":"7","phase":"sampling","current":3,"total":8,"percent":37.5}

event: final
data: {"job_id":"…","seq":9,"at":124,"data":[{"url":"https://gateway/files/koma_….png","seed":"42","revised_prompt":"…"}]}

```

`current/total/percent` 是 ComfyUI 实际发送的**当前节点**进度，未上报数值时为 null，不估算整个工作流百分比。`transport=connected/reconnecting` 表示 WebSocket 状态；每 10 秒 SSE 注释心跳只确认传输。断线时保留真实 history 检查；原 WebSocket client ID 用于重连，事件按 prompt ID 隔离。

浏览器仅在 404/405 明确表示接口不存在时回退旧 `/api/generate`，其余网络错误和流中断不会重复 POST。服务器直连流在尚未提交引擎时可以取消；已提交图片继续执行。独立 Worker 一旦创建 Durable Object 任务，关闭页面也会继续排队、生成并保存到 R2，用户可登录查看 `/api/runtime-jobs` 的状态；GPU 重启导致中断时记录错误，不重新提交原计算。流开始前鉴权/校验错误使用 HTTP 状态码；流开始后失败使用 `event: error` 的 `message`。

测试 `tests/test_progress_stack.py` 使用本地协议模拟器和真实 socket，断言「3/8」在引擎完成前、发送后 1 秒内抵达控制台，并验证重连没有多提交。它不消耗 GPU。

## NovelAI 参数与返回

请求使用 `input`（或 `prompt`）、`action=generate` 和 `parameters`。支持 `width`、`height`、`steps`、`scale`、`n_samples`、`seed`、`uc`/`negative_prompt`，及 MOSS 的 `lora_strength`/`upscale` 扩展。负面提示词优先读取 `negative_prompt`，显式空字符串会保持为空。

默认 HTTP 200 返回 `application/zip`，包含 `image_0.png` 等。`Accept: application/json` 则返回 HTTP 201：

```json
{"images":[{"image":"base64 PNG","index":0,"seed":123}]}
```

SSE 只支持 `n_samples=1`、`stream=sse`。生成完成前发送 `: connected`/`: keep-alive` 注释；最终帧如下，没有伪造的中间预览：

```text
event: final
data: {"event_type":"final","gen_id":0,"samp_ix":0,"image":"base64 PNG"}

```

流开始前的非法参数返回 HTTP 422；流开始后的计算失败使用 `event: error`，JSON 包含 `event_type=error` 和 `message`。客户端必须处理这两种错误途径。

`sampler`、`noise_schedule`、`sm`、质量预设等 NovelAI 专用选项不驱动 MOSS 采样配置。默认采样器由网关环境配置；自定义采样器请在工作流内配置。携带非空参考图、图生图、角色分区参数会明确拒绝，不会静默生成不符合请求的图片。

当前 SillyTavern release 的内置 NovelAI 路由固定请求官方域名，因此仅有协议兼容不足以直接连接。使用支持自定义 Base URL 的扩展，或适配其服务端路由；本项目不伪造 NovelAI 订阅信息。

## 工作流和超时

两种控制台在生成前都会恢复用户选中的工作流，并核对 GPU 内容。恢复失败时返回错误；选中工作流文件丢失或损坏时不会回退到内置流程。

无占位符的自定义工作流保留其原有 steps/CFG，只有客户端显式传入时才覆盖。带占位符的工作流会用请求值或网关默认值填充。提示词中的 `%seed%` 等字样保持原文，不会被重复替换。

网关每张图片的 `KOMA_TIMEOUT` 默认 900 秒，包含等待 GPU 锁的时间；VPS 的 `KOMA_PROXY_TIMEOUT` 默认 3700 秒，为最多 4 张顺序生成留出余量。nginx 示例及修复脚本的读写超时也更新为 3700 秒。升级已有 nginx 配置时需运行对应修复脚本并通过 `nginx -t`；自定义网关超时时应同时调整 VPS、nginx 和客户端超时。

外部 CDN/隧道仍有独立超时和带宽限制，本地的超时调整不会取消它们。独立 Worker 的 JSON/ZIP 响应也受 Cloudflare 请求限制；浏览器断连不会停止已接收的 DO 任务。网页走 URL 返回，避免大型 base64；独立 Worker 每张 PNG 保存上限为 32 MiB。SSE 带保活但仍依赖连接允许流式响应。

错误码：401 鉴权失败，400/422 参数不合法，409 工作流依赖、选择或幂等内容冲突，429 配额或队列限制，502 后端失败，503 机器未就绪，504 等待/生成超时，501 未实现功能。OpenAI 错误使用 `error.message/type`；NovelAI 使用 `message`，状态字段在服务器为 `statusCode`、独立 Worker 为 `status`。流开始后的错误应按事件内容处理。

## 验证依据

`tests/test_api_compatibility.py`、`tests/test_live_stack.py`、`tests/test_progress_stack.py` 验证服务器协议与本地 HTTP 链路。`cloudflare/tests/standalone-router.test.mjs` 使用实际入口和构建资源验证登录与权限，`standalone-gateway.test.mjs` 使用真实本地 DO/D1/R2/KV、Python 网关和 GPU 回执验证协议、任务去重及断连保存。推理使用本地 ComfyUI 协议模拟器；这些测试不消耗 GPU，不代表所有真实客户端或线上 GPU 已验证。

协议格式参考：[NovelAI 官方 Swagger](https://image.novelai.net/docs/index.html)、[流式客户端源码项目的说明](https://github.com/yuanhuakk/novelai-sdk-unofficial/blob/master/docs/en/image-generation/streaming.md)；SillyTavern 接线限制参考其 [release 服务端源码](https://github.com/SillyTavern/SillyTavern/blob/release/src/endpoints/novelai.js)。核对日期：2026-11-15。
