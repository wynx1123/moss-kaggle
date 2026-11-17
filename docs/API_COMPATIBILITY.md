# API 兼容范围与链路验证

控制台 2.3.0 支持稳定 VPS 地址转发 OpenAI Images 和 NovelAI 生图协议。所有生成仍由当前 MOSS 模型或用户启用的 ComfyUI 工作流执行。这里提供的是生图协议适配，`model` 字段不会下载或切换到 OpenAI/NovelAI 的模型。

## 地址与鉴权

| 连接方式 | Base URL 示例 | Bearer 密钥 |
|---|---|---|
| OpenAI 客户端访问 VPS | `https://example.com/moss/v1` | VPS 的 `MOSS_API_KEY` |
| NovelAI 协议客户端访问 VPS | `https://example.com/moss` | VPS 的 `MOSS_API_KEY` |
| OpenAI 客户端直连网关 | `https://xxx.trycloudflare.com/v1` | Kaggle 的 `MOSS_GATEWAY_KEY` |
| NovelAI 协议客户端直连网关 | `https://xxx.trycloudflare.com` | Kaggle 的 `MOSS_GATEWAY_KEY` |

网关进程接收的环境变量名是 `MOSS_API_KEY`；notebook 从 Kaggle Secret `MOSS_GATEWAY_KEY` 读取后传给它。控制台使用自己的网关密钥转发，不把客户端的密钥透传给 Kaggle。VPS 未设置 `MOSS_API_KEY` 时关闭客户端 Bearer 通道，已登录网页仍可使用。

nginx 配置应剥掉 `/moss/` 前缀后再转给控制台，`MOSS_BASE_PATH=/moss` 用于页面和登录跳转。标准生图返回的图片 URL 指向当前隧道的 `/files/...`，可直接下载；Kaggle 重启后旧图片直链会失效，应及时保存图片。

## 接口矩阵

| 接口 | 网关 | VPS | 返回 |
|---|---|---|---|
| `GET /v1/models` | 支持 | 支持 | OpenAI model list |
| `POST /v1/images/generations` | 支持 | 支持 | OpenAI `created` + `data[]` |
| `POST /images/generations` | 别名 | 别名 | 同上 |
| `POST /api/generate` | 无 | 网页接口 | 强制 `data[].url` |
| `POST /ai/generate-image` | 支持 | 支持 | 默认 PNG ZIP；指定 JSON Accept 时为 JSON |
| `POST /ai/generate-image-stream` | 支持 | 支持 | SSE 保活 + 最终图片事件 |
| `POST /ai/upscale` | HTTP 501 | 转发 HTTP 501 | 暂未实现 |
| 工作流、电源、管理、状态 | 网关管理密钥 | 登录 cookie | 管理接口不接受客户端 Bearer |

不支持 OpenAI Chat/Responses、图片编辑/变体，也不支持完整 NovelAI 账户、订阅、标签建议、img2img、inpaint、参考图和角色区域控制。不要让客户端为了连接测试调用这些接口。

## OpenAI 参数

支持 `prompt`、`n`（1–4）、`size`（宽x高）、`width`/`height`、`response_format`（`url` 或 `b64_json`）、`steps`、`cfg_scale`/`guidance_scale`、`negative_prompt`、`seed`、`seeds`、`lora_strength`、`upscale`。默认返回 `b64_json`。

- `size` 优先于 `width`/`height`；宽高范围 256–2048，按 16 对齐后总面积不超过 1536²。`size=auto` 不支持。
- 步数 1–50，CFG 0–12，LoRA 强度 -4–4；0 关闭默认风格 LoRA，负强度会传入 ComfyUI。
- `seed` 为 0–2⁶⁴−1 的整数或十进制字符串；指定单个种子时每张递增。`seeds` 长度必须等于 `n`，提供时优先使用列表。避免用 JavaScript Number 保存超过 2⁵³−1 的种子。
- 每个 `data[]` 额外带实际 `seed` 十进制字符串；网页历史会保存它，随机生成也可复用。
- 仅 PNG；请求 `output_format=jpeg/webp`、透明背景或 `stream=true` 会返回 422。`quality`、`style`、`user` 等附加字段不会驱动 MOSS 的质量档位或模型选择。需要可复现的效果，请用受支持的参数及工作流。

OpenAI Python SDK 示例（VPS）：

```python
import base64
import os
from openai import OpenAI

client = OpenAI(
    base_url="https://example.com/moss/v1",
    api_key=os.environ["MOSS_API_KEY"],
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

生成接口没有幂等请求/取消机制，自动重试超时请求可能重复计算，因此示例关闭 SDK 重试。

## 网页实时进度接口

控制台 `POST /api/generate-stream` 透传网关 `POST /generate-stream`，沿用 OpenAI 图片请求参数，但每次仅支持 `n=1`；返回图片 URL。控制台支持登录 cookie 或客户端 Bearer，网关要求网关 Bearer。原 OpenAI / NovelAI 接口保持原响应协议。

SSE 事件分为 `progress`、`final`、`error`，都带 `job_id`、递增 `seq` 和服务器时间 `at`。采样进度示例：

```text
event: progress
data: {"job_id":"…","seq":5,"at":123,"source":"comfy-websocket","prompt_id":"…","node":"7","phase":"sampling","current":3,"total":8,"percent":37.5}

event: final
data: {"job_id":"…","seq":9,"at":124,"data":[{"url":"https://gateway/files/moss_….png","seed":"42","revised_prompt":"…"}]}

```

`current/total/percent` 是 ComfyUI 实际发送的**当前节点**进度，未上报数值时为 null，不估算整个工作流百分比。`transport=connected/reconnecting` 表示 WebSocket 状态；每 10 秒 SSE 注释心跳只确认传输。断线时保留真实 history 检查；原 WebSocket client ID 用于重连，事件按 prompt ID 隔离。

浏览器仅在 404/405 明确表示接口不存在时回退旧 `/api/generate`，其余网络错误和流中断不会重复 POST。断线前尚未提交给引擎的工作取消；已提交的单张图片继续执行至结束或既有超时，继续持有 GPU 锁。流开始前鉴权/校验错误使用 HTTP 状态码；流开始后失败使用 `event: error` 的 `message`。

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

网页接口和 VPS 标准生成接口都会先恢复用户选中的工作流。恢复失败时返回错误；选中工作流文件丢失/损坏时网关也不会回退到内置流程。

无占位符的自定义工作流保留其原有 steps/CFG，只有客户端显式传入时才覆盖。带占位符的工作流会用请求值或网关默认值填充。提示词中的 `%seed%` 等字样保持原文，不会被重复替换。

网关每张图片的 `MOSS_TIMEOUT` 默认 900 秒，包含等待 GPU 锁的时间；VPS 的 `MOSS_PROXY_TIMEOUT` 默认 3700 秒，为最多 4 张顺序生成留出余量。nginx 示例及修复脚本的读写超时也更新为 3700 秒。升级已有 nginx 配置时需运行对应修复脚本并通过 `nginx -t`；自定义网关超时时应同时调整 VPS、nginx 和客户端超时。

外部 CDN/隧道仍有独立超时和带宽限制，本地的超时调整不会取消它们。阻塞式 JSON/ZIP 请求应优先用低步数；网页走 URL 返回，避免大型 base64 经过 VPS。SSE 带保活但仍依赖代理允许流式响应。

错误码：401 鉴权失败，422 参数不合法，409 工作流依赖/选择异常，502 后端或转发失败，503 机器未启动，504 等待/生成超时，501 未实现功能。OpenAI 错误使用 `error.message/type`；NovelAI 错误使用 `message/statusCode`。上游已有的 JSON 错误和状态码由 VPS 保留。

## 验证依据

`tests/test_api_compatibility.py` 覆盖协议格式、鉴权边界、前缀剥离、精确种子、参数覆盖、工作流损坏、ComfyUI 终态以及超时；`tests/test_live_stack.py` 启动真实本地 HTTP 服务验证 mock ComfyUI → 网关 → VPS → 图片下载、ZIP、JSON、SSE 和工作流恢复。它们无需 GPU或真实第三方账号。未用真实 OpenAI SDK、NovelAI 客户端或线上 GPU 验证。

协议格式参考：[NovelAI 官方 Swagger](https://image.novelai.net/docs/index.html)、[流式客户端源码项目的说明](https://github.com/yuanhuakk/novelai-sdk-unofficial/blob/master/docs/en/image-generation/streaming.md)；SillyTavern 接线限制参考其 [release 服务端源码](https://github.com/SillyTavern/SillyTavern/blob/release/src/endpoints/novelai.js)。核对日期：2026-11-15。
