# MOSS 生图面板 — 项目交接文档

> 当前排查（2026-11-16 22:53，北京时间）：2.5.3 已部署至 Oracle `/home/ubuntu/moss`，备份 `/home/ubuntu/moss-backups/20261116-144345`，发布 hash `d66a971ba846ced3712abb31febff00aa2e3d6048f9f20054f3f8ea9a9003831`。运行 8 首图长期占据队列；运行 9 的鉴权 `/diagnostics` 确認卡在 `CLIPTextEncode` / `MOSSImageTEModel_ prepared for dynamic VRAM loading. 9295MB Staged`，GPU 0/1 均 0% 且显存不推进。增加鉴权实时诊断、超时删除当前 prompt / 仅中断匹配任务、无法确认中断则停止接收并写 STOP。2.5.3 notebook 改为 `--disable-dynamic-vram --disable-async-offload --disable-mmap`，仍使用原模型与挂载数据集。184 项全量 pytest、29 项相关回归、4 项引擎恢复回归、13 项鉴权检查通过。上游类似模型问题 https://github.com/Comfy-Org/ComfyUI/issues/17609 （不同显卡，未获维护者确认），只能辅助判断。**尚未实测出图成功**：修复版 Kaggle version 11 已按用户睡觉前要求取消；今晚禁止重新开机或提交生图。误触发旧配置的 version 10 已通过官方 `CancelKernelSession` 停止，CLI `CANCEL_ACKNOWLEDGED` 且 reserved=0；约剩 1253 秒 GPU 额度，run 11 限时 1193 秒。一次性验证脚本 `output/deploy/generation_test.py` 只在 ready 且空队列时发送一张 512²/8 步/不放大苹果图，已发送后不会重试。服务端标记 `generation-vram-repair.json`，实时证据 `generation-repair-diagnostics.json`，验证事件 `generation-repair-events.json`。只读状态脚本 `engine_live.py`；`generation_boot.py` 会开机，不能当作普通状态脚本。验证等待进程已终止，未提交验证图。官方 version 11 / session 370319054 已 CANCEL_ACKNOWLEDGED，网页显示 Cancelled；面板 phase=off、持久化停止意图已保存；官方 time_used=106746.631464 秒、time_reserved=0 秒、total_time_allowed=108000 秒，本轮排队未增加已用额度。2.5.3 修复已部署，但未完成真实 PNG 实测，不得宣称出图已恢复。

> 2.5.0 已部署（2026-11-16 21:25，北京时间）：新增首页 / 管理页「自动开关机」，配置持久化到 `workflow_data/power.json`。默认空闲 30 分钟、开机/排队上限 20 分钟、总运行上限 120 分钟。网页可「开机并生成」，等待真实就绪后只提交一次图片；取消自发开机等待会保存停止请求。VPS 定时检查与 notebook 内部生命周期守护独立执行；条件关机在网关任务入口锁内复核，并检查 ComfyUI 队列，断流后的任务仍计为忙。签名策略接口 `/api/power-policy`，活动接口 `/activity`，条件关机 `/shutdown-if-idle`；平台接受取消请求尚不等于最终停止。大模型与六个 LoRA 使用挂载链接，默认不再自动生成热身图；首图仍需要模型加载。CPU 实测确认当前挂载路径 `/kaggle/input/datasets/parklijie/moss-image-6lora-8step-dmd-models/moss-models`，旧路径也兼容。两个 64 MiB 样本速度 157.65 / 137.19 MiB/s，结果 `output/deploy/mount-benchmark.json`；这是挂载后 CPU 文件系统读取，排队/准备仍有数分钟，不能代表 GPU 秒开。CPU probe `parklijie/moss-mount-speed-cpu-probe-20261116` 已 COMPLETE；生产 GPU 未由本次工作启动。176 项 pytest 与 13 项鉴权自测通过，公网配置、手机布局、自动开机/取消等待已验证；GPU idle 释放没有做实际出图测试。升级前 2.4 备份 `/home/ubuntu/moss-backups/20261116-132110`，最终部署前备份 `/home/ubuntu/moss-backups/20261116-132518`。CLI 生产状态当前返回 ERROR（最终停止状态），Kaggle 展示页旧版本 3 返回 COMPLETE；面板按 CLI 显示实际状态，不以网关断连伪报关机。

> 2.4.0 已部署 Oracle Cloud（2026-11-16 20:51，北京时间）：已替换 `/home/ubuntu/moss` 的控制台、共享模块、前端与 24 格 notebook；公网入口 https://wynx1123.cc.cd/moss/。Kaggle `parklijie/moss-anime-api2`（kernel ID 145202520）已绑定 `MOSS_GATEWAY_KEY` Secret，现有密码、API key 和会话密钥保留在私有 `.panel.env`。原版 2.0 备份 `/home/ubuntu/moss-backups/20261116-124828`；最终部署前备份 `/home/ubuntu/moss-backups/20261116-125113`，回执见服务器 `deployment-receipt.json` 与本地 `output/deploy/deployment-receipt.json`。真实节点进度采用 POST SSE + 独立 ComfyUI WebSocket，断流不重提任务；持久化停机意图及 notebook 签名 watchdog 已部署（失联 120 秒 / 运行 7200 秒退出），保留 `workflow_data/power.json`。平台排队撤销仍需 Kaggle Cancel Run，界面明确显示未确认状态。已验证公网健康、旧会话、鉴权、壁纸切换、手机布局及停机签名；163 项 pytest + 13 项鉴权自测通过。部署没有 push/启动 Kaggle，没有进行 GPU 出图实测；下次从控制台开机才会提交新版 notebook。部署中修正 systemd 路径引用及 Cloudflare 拒绝默认 urllib 请求头的问题。

> 提示词库补充（2.2）：首页已接入 954 个动漫词条与风格模板；搜索、分类、收藏、正负插入、模板应用、撤销及用户 JSON 导入导出。VPS 需要同时部署 `panel/prompt_library.js` 和 `panel/prompt_catalog.json`（平铺时与 panel.py 同目录）；离线构建与第三方 MIT 许可见 [提示词指南](../PROMPT_LIBRARY.md) / [第三方许可](../THIRD_PARTY_NOTICES.md)。当前验证：103 项 pytest + 13 项鉴权检查；浏览器验证含手机与桌面。


> 工作流升级补充（2.1）：VPS 持久化工作流库，上传改为保存并检查，显式启用前校验依赖；来源和名称映射可导出分享。新增 `workflow_support.py`、`panel/workflow_library.py`，部署时必须一起更新，notebook 已重新生成。详细格式、API 与迁移见 [工作流指南](../WORKFLOWS.md)。


> 交给其他 AI / 开发者接手时，把本文件 + 项目目录一起给出去。
> 最后更新：2026-11-16

> 安全修复补充：当前网关必须设置密钥；VPS 使用 `.panel.env` 配置 `MOSS_PANEL_PASSWORD` 和 `MOSS_GATEWAY_KEY`，后者与 Kaggle Secrets 的同名密钥一致。部署时需同时上传根目录 `moss_security.py`。发现消息现在带签名并验证实例身份，旧裸 URL 不再采用。开发验证执行 `python -m pytest -q` 和 `python panel/test_auth.py`；配置和迁移以 README“安全配置与验证”为准。

## 1. 这个项目是什么

一个自建的 AI 生图服务，跑在**免费**资源上：

- **算力**：Kaggle 免费 GPU（T4 / P100），以 batch kernel 方式运行 ComfyUI + 自研网关
- **控制台**：Oracle Cloud 永久免费 ARM VPS（Ubuntu 24.04），常驻，负责开关机 + 出图页面 + 鉴权
- **对外入口**：`https://wynx1123.cc.cd/moss/`（VPS 上的 nginx + Cloudflare，走现成的 `*.wynx1123.cc.cd` 通配符证书）
- **模型**：MOSS-Image-SFT 5B（int8）+ Qwen3.5-9B 文本编码器（int4）+ 动漫 LoRA + 8 步 DMD 蒸馏 LoRA + RealESRGAN 2× 放大
- **协议**：同时提供 OpenAI Images API 和 NovelAI 协议

设计目标：不用花钱买 GPU，需要时开机、用完关机，避免浪费 Kaggle 每周 30 小时的配额。

## 2. 代码在哪

### 本机（Windows）

项目根目录：`D:\杂活文件\moss-kaggle\`

| 文件 | 作用 |
|---|---|
| `moss_api.py` | **Kaggle 机器上的网关**（FastAPI）。ComfyUI 客户端、OpenAI/NAI 双协议、工作流导入、`/shutdown` |
| `build_batch.py` | 生成 Kaggle batch notebook 的构建脚本（内含全部 cell 模板），输出到 `batch/` |
| `batch/moss_batch.ipynb` | 实际推给 Kaggle 的 notebook（22 个 cell：装依赖→下模型→起 ComfyUI→写网关→起网关→热身→隧道→保活） |
| `batch/kernel-metadata.json` | Kaggle kernel 元数据（id / GPU / Internet） |
| `panel/panel.py` | **VPS 控制台**（FastAPI）：登录鉴权、管理面板、反向代理、Kaggle CLI 调度、ntfy 隧道发现 |
| `panel/index.html` | 出图页面（手机优先，原生 JS，无框架） |
| `panel/admin.html` | 管理面板（状态、工作流管理、日志、API 用法） |
| `panel/login.html` | 登录页 |
| `panel/test_auth.py` | 13 项鉴权自测（`python panel/test_auth.py`） |
| `panel/add_moss_nginx.py` | 往 nginx 插 `/moss/` 反代（幂等，带备份） |
| `panel/fix_moss_buffering.py` | 调整 `/moss/` 的 proxy_buffering 参数 |
| `panel/deploy_moss_path.sh` | 部署 systemd + 自检脚本 |
| `panel/setup_vps.sh` | 首次装依赖 / 建 systemd |
| `workflows/anime_8step_2x.json` | 示例工作流（占位符版，1024² 生成 + 2× 放大） |
| `workflows/marker_512_test.json` | 验证"工作流是否真的生效"的测试用工作流（硬编码 512） |
| `tests/support/mock_comfy.py` | 本地假的 ComfyUI，用于无 GPU 调试网关 |
| `README.md` | 部署与使用说明 |

Kaggle 凭据：`D:\杂活文件\.kaggle\kaggle.json`（username + key）

### VPS（Oracle ARM）

- 主机：`161.153.67.249`，别名 `oci-arm-4c24g`，用户 `ubuntu`（sudo 免密，密钥登录）
- 代码目录：`/home/ubuntu/moss/`（panel.py / index.html / admin.html / login.html / batch/）
- systemd：`moss-panel.service`，监听 `127.0.0.1:25678`
- nginx：`/etc/nginx/sites-available/wynx1123.conf` 里的 `location ^~ /moss/`
- 密钥 / 密码：保存在权限为 600 的 `/home/ubuntu/moss/.panel.env`，systemd 通过 `EnvironmentFile=` 加载

### Kaggle

- kernel id：`parklijie/moss-anime-api2`（当前已删除；`kaggle kernels push -p batch` 会用同 id 重建）
- 隧道地址发布：ntfy topic `moss-img-7f3a91`（notebook 启动后 POST 上去，控制台轮询发现）

## 3. 三条链路怎么协作

```
手机/电脑
   │ https
   ▼
Cloudflare ──► VPS nginx (/moss/) ──► panel.py :25678
                                        │
                    ┌───────────────────┼────────────────────┐
                    │                   │                    │
              登录/鉴权            /api/power            /api/generate
                    │                   │                    │
                    │           kaggle kernels push      httpx 转发
                    │                   │                    │
                    │                   ▼                    ▼
                    │            Kaggle 批处理 kernel ──► ComfyUI (127.0.0.1:8188)
                    │                   │
                    │            cloudflared 快速隧道（每次开机换域名）
                    │                   │
                    └──── 从 ntfy 读隧道地址，健康检查后切换 ────┘
```

关键设计：

1. **控制台必须常驻**：所以放在 VPS，而不是 Kaggle（机器关了就访问不到，也开不了机）
2. **隧道地址是易变的**：notebook 把 URL 发到 ntfy，控制台每 60s 拉一次、从新到旧挑第一个健康的
3. **图片不走控制台转发**：Cloudflare 对这条域名的大响应只有 ~2KB/s，几 MB 的 base64 会卡死。所以 `/api/generate` 强制上游返回**图片 URL**（指向隧道），浏览器直连取图
4. **子路径适配**：三个 HTML 都有 `<base href="/moss/">`，所有 fetch/action/href 用相对路径；nginx 剥掉 `/moss/` 再转给后端（后端不感知前缀），302 由 `proxy_redirect default` 自动补前缀

## 4. 现有功能

### 出图页 `/moss/`
- 提示词、尺寸（1024² / 512² / 832×1216 / 1216×832 / 768²）、张数、步数、seed、负面提示、2× 放大开关
- 结果网格 + 保存/下载
- 状态条（off / booting / deploying / ready / stopping / error），开机 / 关机按钮
- 工作流卡片：上传 ComfyUI **Export (API)** 格式 JSON、启用、校验（列出缺的节点和模型）、删除、切回内置

### 管理面板 `/moss/admin`
- 状态区（phase、Kaggle 状态、上游 URL、运行时长、开关机）
- 工作流管理
- 运行信息（版本、启动时间、Python 版本、kernel id、上游健康、最近 100 行日志）
- API 用法与复制按钮

### 网关协议（Kaggle 机器上）
- `POST /v1/images/generations`（OpenAI）/ `POST /ai/generate-image`（NAI，返回 zip）
- `GET /health` `/stats` `/v1/models`
- `GET|POST /workflow*`（导入、启用、删除、校验）
- `POST /shutdown`（写 STOP 文件，保活循环退出 → 批处理结束 → GPU 释放）

### 鉴权
- 密码登录 → `moss_session` cookie（HMAC-SHA256 签名，HttpOnly，30 天）
- 同 IP 连续 5 次失败锁 60s
- `POST /api/generate` 额外支持 `Authorization: Bearer <MOSS_API_KEY>`
- `GET /healthz` 是唯一公开接口

## 5. 性能与限制（实测）

| 项目 | 数值 |
|---|---|
| 1024² / 8 步 / 无放大 | ~30s |
| 1024² / 8 步 / 2× 放大（输出 2048²） | ~50s |
| 512² / 8 步 | ~14s |
| 768² / 8 步 | ~19s |
| 冷启动（下载 13GB + 起服务） | 5–8 分钟 |
| Kaggle GPU 配额 | 30 小时/周，单会话最长 9 小时，最多 2 个并发批处理会话 |

## 6. 已知的坑（接手前必读）

1. **`/kaggle/working` 是临时的**：会话重启就清空。用户上传的工作流会丢，模型要重新下（这就是为什么每次开机 8 分钟）
2. **隧道 URL 每次开机都变**：只能靠 ntfy 发现，不要硬编码
3. **Cloudflare 大响应极慢**：见上面第 3 条，任何 >100KB 的 JSON 响应都会卡死，必须走 URL
4. **Cloudflare 100 秒超时（524）**：所以生图必须压到 100s 内 → 用 8 步 DMD 蒸馏
5. **批处理会话数量上限 2**：旧实例不清掉会导致新 push 排队甚至被拒（`Maximum batch GPU session count reached`）。没有官方 stop API，最靠谱的强杀是 `kaggle kernels delete <id> -y`（会连带删掉 kernel）
6. **容器可能被重置**：出现过 `/health` 正常但 `/workflow` 空的情况，随后 cloudflared 也断了。控制台对此的兜底是"从 ntfy 找最新健康 URL"，但机器彻底没了就无解
7. **Windows 上传含中文路径**：`kaggle` CLI 需要 `PYTHONUTF8=1`，否则报 gbk 解码错
8. **工作流占位符**：`%prompt% %negative% %width% %height% %seed% %steps% %cfg% %lora_strength%`；没占位符时网关会自动定位 KSampler 注入

## 7. 待优化清单（优先级建议）

1. **模型持久化**（收益最大）：首次开机时把模型打包成 Kaggle Dataset（在机器内 `kaggle datasets create`，不走用户家宽），之后每次开机挂载 `/kaggle/input/...` + 软链，开机时间 8min → 1–2min
2. **工作流持久化**：工作流存 VPS，开机后自动推送回机器，避免重置即丢
3. **空闲自动关机**：N 分钟无请求自动 `/shutdown`，防止忘记关白烧配额
4. **历史记录 / 画廊**：保存每次生成的 prompt + 参数 + 图，支持复用参数
5. **参数预设**：常用组合（竖图人物 / 横图场景 / 草稿 512）一键切换
6. **更好的错误提示**：上游 500 时把 ComfyUI 的报错翻译成人话（缺节点 / 缺模型 / OOM）
7. **队列与并发**：当前串行，多请求会排队；可加任务队列 + 进度反馈
8. **移动端体验**：PWA、离线壳、从相册/相机的图生图（需接 MOSS 的 edit LoRA）

## 8. 开发与调试

```bash
# 本机跑网关（不需要 GPU，用假 ComfyUI）
python tests/support/mock_comfy.py                          # 端口 8188
MOSS_WF_DIR=./_wf MOSS_OUT_DIR=./_out \
  MOSS_API_KEY=local-test-key \
  uvicorn moss_api:app --port 8002

# 本机跑控制台（需要密码）
MOSS_PANEL_PASSWORD=test123 MOSS_FORCE_URL=http://127.0.0.1:8002 \
  uvicorn panel.panel:app --port 8099
# 访问 http://127.0.0.1:8099 ，密码 test123

# 鉴权回归测试
python panel/test_auth.py        # 13/13 应全过

# 重新生成 Kaggle notebook 并推送
python build_batch.py
set PYTHONUTF8=1
set KAGGLE_CONFIG_DIR=D:\杂活文件\.kaggle
kaggle kernels push -p batch
kaggle kernels status parklijie/moss-anime-api2

# 部署到 VPS（本机用 ssh-skill 脚本，或直接 scp）
scp panel/*.py panel/*.html ubuntu@161.153.67.249:/home/ubuntu/moss/
ssh ubuntu@161.153.67.249 "sudo systemctl restart moss-panel && sudo systemctl is-active moss-panel"
```

## 9. 凭据（不要写进代码，只放环境变量）

- Kaggle：`D:\杂活文件\.kaggle\kaggle.json`
- 面板密码 / API Key：VPS 上 `/etc/systemd/system/moss-panel.service` 的 `Environment=`
- nginx / 域名 / 证书：VPS 现有配置，注意别破坏同机其它服务（3000 / 5244 / 8443 / 18999 / 6080 等端口都在用）
# 2026-11-16 开机排查补充（优先于下方旧记录）

最终结果：2.5.1 已于 14:13:31 UTC 部署，备份 `/home/ubuntu/moss-backups/20261116-141331`，发布包 SHA-256 `0ec3ef509351a01926c75b84a5de62c487fa02d78502b224450a98fd1c4f77d3`。182 项 pytest、13 项鉴权检查通过。

真实验证 version 7 / run 370299661 一直 QUEUED，22:03:49 北京时间面板收到用户手动 off，Kaggle 同时取消。未执行 notebook，不能宣称 bootstrap 实机、ready 或生图已验证。没有再发起开机。官方额度 API 实测：used 105354.831464 秒、reserved 0、total 108000 秒，可用约 44.1 分钟，11 月 21 日 UTC 重置。默认 120 分钟运行预算超过本次剩余额度，已补充提交前额度检查：平台 timeout=min(设置上限，可用秒数-60)，不足三分钟拒绝提交；该预算限制做了回归测试，但未再申请 GPU 验证。

Kaggle 此次取消最终一直返回 CANCEL_ACKNOWLEDGED，网页却显示 cancelled，runInfo wasKilled=true / exitCode=137。新版同时查询官方 GPU 预留额度，只有预留为 0 且当前提交已被观测到才显示 off；未知额度或仍预留时继续 stopping。不要仅靠 ACK 或等待固定时间确认释放。

之前关于“无官方取消 API”的描述过时：当前 `kagglesdk`（注意包名，不是 `kaggle_sdk`）存在 `ApiCancelKernelSessionRequest`、`cancel_kernel_session` 和 `/api/v1/kernels/cancel-session/{kernel_session_id}`。本轮仅确认源码存在，没有确定 batch run 到 session ID 的映射，**没有集成该 API**；不要猜 session ID 或把 run ID 当 session ID。官方 SDK 的 `get_accelerator_quota_statistics` 已通过生产凭据成功实测并接入面板。

- 用户反馈无法开机。生产 version 6 / run 370295726 在 17.2 秒内失败；Kaggle 日志确认配置格 `UserSecretsClient().get_secret("MOSS_GATEWAY_KEY")` 返回 HTTP 400。网页显示的默认 version 3 是最后成功版本，不能代表最新运行；须看 `mostRecentRunId` 或明确的 `scriptVersionId`。
- Kaggle Secret 1152488 的标签与 kernel 145202520 的绑定仍存在，后台 run 仍取不到。因此 2.5.1 的网站开机改用一次性短时凭证，经 HTTPS `/api/bootstrap-key` 领取长期网关密钥。服务器只持久化凭证 SHA-256；私有临时 notebook 上传后删掉；领取成功后失效；关机、过期、错误 kernel、错误凭证及重放都拒绝。手动 raw CLI 推送模板仍依赖 Kaggle Secrets。
- 修正 poller 新开机超过 300 秒时旧 COMPLETE/ERROR 会覆盖 on 意图的风险；等待新运行期间使用 `awaiting_run` 和可配置启动时限。领取凭证本身不能清掉 awaiting_run，必须等平台 RUNNING/QUEUED。
- CLI push 加 `--timeout` 最长运行秒数，作为 Kaggle 平台级时限；VPS + notebook 两层保护保留。
- 179 项 pytest、13 项鉴权自测通过。一次性凭证、重放/取消/过期、私有临时文件、运行时限及旧 terminal 状态均有回归测试。
- 首次 2.5.1 部署备份 `/home/ubuntu/moss-backups/20261116-134743`。当前受控真实验证只发起一次：version 7 / run 370299661，13:48:24 UTC 提交；默认 idle 30 / startup 20 / max runtime 120 分钟。尚在跟踪，最终结果见部署回执和后续补充，不能把排队当作成功开机。
- 本地诊断/验证脚本在 `output/deploy/boot_*.py`，必须通过 `output/deploy/remote.py` 和 ssh-skill；不要输出密钥、密码或环境文件。`boot_verify.py` 有回执标记以避免重复提交；`boot_stop.py` 发出一次关机后后续只查询。

