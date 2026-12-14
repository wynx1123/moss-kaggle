# AMD Radeon PRO W7900D 上的 Qwen3.5 实测

2026 年 12 月 14 日，在 AMD Radeon Cloud 单卡 W7900D（48 GiB 显存、ROCm）上测试。**35B 文本对话优先选 Q5_K_M**。用新版启动包导入独立 JSON 模板后，引擎解码约 96 tokens/s，实例本机网关端到端中位数为 85.41 tokens/s，公网为 51.36 tokens/s。两条路径均通过 6 次基础检查。

## 新版启动包与独立 Q5 模板

启动包 `koma-amd-q5.zip` 通过 `--template-file` 载入包外的 `koma-q5.template.json`。使用 65,536 上下文上限、FP16 KV 缓存、Flash Attention、单槽、8 线程、batch 1024 和 ubatch 512。

| 请求路径 | 引擎解码（tokens/s） | 端到端（tokens/s） | 基础检查 |
| --- | ---: | ---: | ---: |
| 实例本机网关 | 95.61 | 85.41 | 6/6 |
| 公网 HTTPS 网关 | 95.73 | 51.36 | 6/6 |

两条路径的引擎速度接近。公网端到端速度受网络和回答长度影响，按题目统计，输出 53 个 token 的 JSON 为 36.68 tokens/s，输出 177 个 token 的 Python 为 64.25 tokens/s。公网组部分首轮请求已有提示词缓存，不能据此精确推算网络延迟。

另做了两项功能验收，耗时与上表的吞吐量分开记录。

- 公网匿名请求模型列表返回 HTTP 401。鉴权后能列出 Q5，计算 17 × 23 得到 391，合计 2.921 秒。
- 工作台显示 AMD GPU 节点处于 `ready` 状态，已加载 Q5，面板代理的算术检查通过，耗时 1.812 秒。工作台未接管实例的开关机。

## 同参数下的模型对照

三组均通过 Koma 网关串行调用 `/v1/chat/completions`，采用 Q8_0 KV 缓存、batch 256 和 ubatch 128。35B 使用 HauhauCS Aggressive 的两个 Uncensored 量化版本，4B 使用 Unsloth 的多模态版本。模型文件、版本和 SHA256 见[内置模板](../notebooks/llm_templates.json)。

| 模型和权重量化 | 上下文上限 | 引擎解码（tokens/s） | 本机端到端（tokens/s） | 基础检查 |
| --- | ---: | ---: | ---: | ---: |
| 35B-A3B Q5_K_M | 65,536 | 93.85 | 84.02 | 6/6 |
| 35B-A3B Q6_K | 65,536 | 88.97 | 79.75 | 6/6 |
| 4B IQ4_NL + F16 视觉投影 | 8,192 | 112.54 | 104.37 | 4/6 |

在这组基线中，Q5 的端到端中位数比 Q6 快约 5.4%，权重少占 3.49 GiB。两档均通过 6 次基础检查，更复杂的任务仍需单独评测。

## 直连 llama-server 的 Q5 缓存对照

固定 Q5_K_M 权重、65,536 上下文上限、全层 GPU 卸载、Flash Attention、单槽、8 线程、batch 1024 和 ubatch 512，仅更换 K/V 缓存数据类型。

| K/V 缓存 | 引擎解码（tokens/s） | 直连端到端（tokens/s） | 基础检查 |
| --- | ---: | ---: | ---: |
| Q8_0 | 93.47 | 85.61 | 6/6 |
| FP16 | 95.62 | 87.48 | 6/6 |

FP16 缓存的解码中位数提高约 2.3%，需要更多显存。当前 AMD 模板在显存至少 47 GiB、单槽、上下文不超过 65,536 且全层卸载时，为匹配内置 SHA256 的 35B Q5 文本权重自动选用这组 FP16 参数。两表的请求路径和启动参数有差异，不能用它们的差值估算网关开销。

## 如何理解结果

[测速脚本](../scripts/benchmark_llm.py)对中文、Python 和结构化 JSON 三道固定题各连续请求两次。每行取 6 次请求的中位数，包含未通过的请求。引擎解码取服务返回的 `timings.predicted_per_second`，端到端用输出 token 数除以客户端发起请求至读完整个响应的耗时，包含提示词处理和相应路径的通信时间。

- 固定 `temperature=0`、`seed=42`、`max_tokens=256`，关闭思考与流式输出。三题输入分别为 44、56、85 个 token，第二次均有提示词缓存命中，全部样本均未截断。结果仅覆盖短输入、单用户场景。
- 中文只检查汉字数量。Python 检查函数、返回语句和断言等结构，不执行生成的代码。JSON 检查算术结果和指定字段，4B 在这道题上两次都未通过。本次测速没有图片输入，也未测试拒答率或长上下文准确性。

## 128 路下载

四个文件的下载报告均记录请求和实际并发为 128，续传字节数和重试次数为零，SHA256 与模板一致。平均速度按文件大小除以下载及校验耗时计算，未计入引擎编译和模型加载。

| 文件 | 下载源 | 大小（GiB） | 耗时（秒） | 平均速度（MiB/s） |
| --- | --- | ---: | ---: | ---: |
| 35B Q5_K_M | HF Mirror | 23.06 | 122.05 | 193.5 |
| 35B Q6_K | HF Mirror | 26.56 | 128.02 | 212.4 |
| 4B IQ4_NL | ModelScope | 2.40 | 12.91 | 190.6 |
| 4B mmproj F16 | ModelScope | 0.63 | 3.69 | 173.8 |

## 复现

在带 ROCm PyTorch 和 Python 3.11 或更高版本的 Linux 实例上，选择启动包或源码中的一种方式。若模型已经就绪，直接执行测速命令并按实际端口和工作目录调整。

### 从独立 JSON 导入并测试公网

将启动包和单模型模板放在同一私有目录。以下命令开启网关隧道，把连接信息保存在实例私有工作目录中。

```bash
python koma-amd-q5.zip --template-file ./koma-q5.template.json --tunnel --download-connections 128
```

就绪后进入启动器打印的解压目录，执行下方的 `--work` 命令测试本机网关。在另一台装有项目源码的电脑上测试公网时，将本次节点的 HTTPS 网关地址和密钥分别放入私有环境变量 `KOMA_GATEWAY_URL` 和 `KOMA_API_TOKEN`，再从项目根目录运行下列命令。隧道变化后，以当前实例新生成的 `node.json` 为准。

```bash
python scripts/benchmark_llm.py --base-url "$KOMA_GATEWAY_URL" --repeats 2 --output public.json
```

### 从源码启动并测试本机网关和引擎

从项目根目录运行。第一条命令固定本机引擎端口 8090，要求它和网关端口 8000 空闲。已用启动包启动时跳过第一条命令。

```bash
KOMA_LLAMA_PORT=8090 python notebooks/bootstrap.py --provider amd --instance-type gpu \
  --llm-preset qwen35-35b-a3b-uncensored-q5 --download-connections 128

python scripts/benchmark_llm.py --work ./koma-notebook-runtime \
  --repeats 2 --output gateway.json

KOMA_API_TOKEN= python scripts/benchmark_llm.py --base-url http://127.0.0.1:8090/v1 \
  --repeats 2 --output direct.json
```

各组请用独立的输出文件名。环境变量仅在启动新网关进程时生效。

- **Q5 缓存对照**。在启动命令前加 `KOMA_LLAMA_KV_Q8=1`，再测直连速度。
- **Q5 网关基线**。在上一步基础上再设 `KOMA_LLAMA_BATCH_SIZE=256 KOMA_LLAMA_UBATCH_SIZE=128 KOMA_LLAMA_THREADS=''`，让引擎自行决定线程数。
- **其他模型**。将预设 ID 换成 `qwen35-35b-a3b-uncensored-q6` 或 `qwen3.5-4b-vision`。脚本在有题目未通过时仍会保存报告，退出码为 2。

在报告的 `samples` 内分别对两种速度取中位数。分享前删除私人路径和连接信息，保管好工作目录中的凭据。
