# 项目审查记录

**修复状态（2026-11-15）：下列 13 项已在本地源码修复，原审查内容保留供追溯。** 67 项新增回归/集成测试和原有 13 项鉴权测试全部通过；部署脚本通过 Bash 语法检查，notebook 已重新生成并核对内嵌模块。真实 HTTP 集成测试覆盖模拟 ComfyUI → 网关 → 控制台、独立客户端密钥、工作流代理、图片直链和 NovelAI zip。未部署到生产 VPS/Kaggle，线上使用过的固定凭据仍需轮换；配置步骤见 README 的“安全配置与验证”。

审查日期：2026-11-15（Asia/Shanghai）。范围：当前本地项目的 Python 源码、控制台 HTML、部署脚本、示例工作流与 batch notebook。目录没有 Git 历史，因此按整个项目审查；未访问生产 VPS、公网隧道或 Kaggle，也未运行实际 GPU 生图。

发现 6 项 P1（优先修复）和 7 项 P2（后续修复）。以下结果来自源码检查和本地隔离复现，不表示已核实线上部署状态。

## P1：优先修复

### 1. 部署脚本包含固定登录密码和 API key

位置：[panel/deploy_moss_path.sh](D:/杂活文件/moss-kaggle/panel/deploy_moss_path.sh:3)。

脚本直接保存固定的 PASS 和 APIKEY，并写入 systemd。拿到项目副本的人可以获得部署使用的凭据；重复部署还会覆盖管理员后来轮换的值。报告不重复列出凭据内容。

建议：从部署环境或权限受控的 EnvironmentFile 读取，缺失时拒绝部署。如果线上使用过这些值，应轮换密码/API key，并更新会话签名密钥使旧登录凭证失效。

### 2. 默认公网网关绕过控制台登录

位置：[build_batch.py](D:/杂活文件/moss-kaggle/build_batch.py:62)、[moss_api.py](D:/杂活文件/moss-kaggle/moss_api.py:178)。

notebook 默认 API_KEY 为空，并通过 cloudflared 暴露整个网关。check_auth 在空 key 时直接放行，因此掌握隧道 URL 的人可以绕过 VPS 登录，直接生图、上传/删除工作流、调用 /shutdown。隧道 URL 还会发布到固定的 ntfy topic。

复现：使用默认空 key 时，无 Authorization 的生图请求和 /shutdown 均返回 200；关机文件写入在测试中被模拟。

建议：公网部署必须配置独立的网关 key，并对缺失 key 拒绝启动；同时处理第 4 项中的控制台转发凭据。图片直链可以保留访问能力，但应与管理和计算接口分开设计。

### 3. /workflow/use 漏掉鉴权

位置：[moss_api.py](D:/杂活文件/moss-kaggle/moss_api.py:610)。

该路由直接读取 JSON 并改写 _active.txt，没有调用 check_auth。即使设置了网关 key，未认证请求仍可以切换全局工作流，影响后续所有用户生成任务。

复现：配置 key 后，匿名 GET /workflow 返回 401；匿名 POST /workflow/use 对已保存工作流返回 200，并确实改变 active。

建议：在读取请求和写文件之前调用 check_auth，补充网关管理接口的鉴权覆盖。

### 4. 控制台没有向受保护网关发送凭据

位置：[panel/panel.py](D:/杂活文件/moss-kaggle/panel/panel.py:558)、[生图转发](D:/杂活文件/moss-kaggle/panel/panel.py:655)、[关机](D:/杂活文件/moss-kaggle/panel/panel.py:591)。

工作流代理仅发送 content-type；生图和关机同样没有 Authorization。控制台接受的 Bearer 只在本机完成校验。因此，一旦给公网网关启用 key，正常登录和合法 Bearer 客户端也无法完成这些操作。

复现：以本地 ASGI 网关为上游、两端配置相同测试 key，合法 Bearer 调 /api/generate 返回 502（上游 401），合法 cookie 调 /api/up/workflow 返回 401。

建议：配置服务端持有的上游 key，为生图、管理代理和所有关机调用统一附加 Authorization。上游凭据不应依赖浏览器传入。

### 5. 隧道发现接受未认证发布者提供的地址

位置：[panel/panel.py](D:/杂活文件/moss-kaggle/panel/panel.py:429)、[候选选择](D:/杂活文件/moss-kaggle/panel/panel.py:475)。

notebook 向固定 ntfy topic 发布裸 URL，面板读取同一 topic，只要求域名属于 trycloudflare.com 且 /health 返回非空 JSON。没有消息签名或实例身份验证。其他发布者可以提供自己的有效隧道，并伪造 /health，使面板选择它并把用户提示词及管理请求转发过去。

复现：模拟 topic 提供一个不可信发布者的隧道、/health 返回正常 JSON，poller 将其写入 STATE.url。验证的是选择逻辑，未向真实 topic 发布消息。

建议：对发现消息签名，校验 kernel/实例标识、时间和随机 nonce；确认候选实例持有预期服务端密钥后再切换。仅限制域名后缀不能确认所有者身份。

### 6. 开机逻辑丢失旧实例地址，并允许重复推送

位置：[panel/panel.py](D:/杂活文件/moss-kaggle/panel/panel.py:571)、[_do_push](D:/杂活文件/moss-kaggle/panel/panel.py:613)。

_handle_power('on') 在线程启动前将 STATE.url 清空，而 _do_push 随后从同一位置读取旧地址，导致旧实例清理通常被跳过。与此同时，服务端只阻止 ready 状态的开机请求，booting/deploying 状态仍会创建新推送线程。直接调用 API、多个浏览器或重复点击强制开机均可触发，可能占满 Kaggle 会话数并重复消耗 GPU 配额。

复现：模拟仍有旧实例的 deploying 状态，开机后旧地址变为 None，执行推送线程时没有发出旧实例关机请求；再次开机后线程数量变为 2。

建议：在锁内保留旧地址并作为参数传给推送线程，使用独立的推送进行中标记或任务锁合并重复请求，确认旧实例停止后再提交新实例。

## P2：后续修复

### 7. ComfyUI 不可用时仍显示“就绪”

位置：[panel/panel.py](D:/杂活文件/moss-kaggle/panel/panel.py:498)。

网关 /health 在 ComfyUI 不可用时返回 HTTP 200 和非空 JSON，其中 status=degraded、comfy_ready=false。面板以 JSON 真值判定健康，候选选择、RUNNING 和 QUEUED 分支都存在相同判断。

复现：向 poller 提供网关实际的 degraded 响应，面板仍进入 ready。

建议：统一校验 status == 'ok' 且 comfy_ready is True；失败时显示部署中或异常并禁用生成按钮。

### 8. 生图参数缺少类型校验及资源上限

位置：[moss_api.py](D:/杂活文件/moss-kaggle/moss_api.py:438)、[NovelAI 参数](D:/杂活文件/moss-kaggle/moss_api.py:490)。

宽高和步数直接转数值并传给 ComfyUI，没有像素总量及最大步数限制；_round16 仅设置最小尺寸。异常类型和格式则在路由内抛出未处理异常。较大的合法整数可能导致 OOM 或长时间占用 GPU，错误输入返回 500 而非参数错误。

复现：size=1000000x1000000、steps=1000000000 的请求在替换生成函数后返回 200，这些值原样传入生成函数；n='invalid' 返回 500。未实际分配大图内存。

建议：为两个协议建立请求校验，限制单边尺寸、总像素、步数和种子范围，错误参数返回明确的 400/422。

### 9. %lora_strength% 不使用默认强度

位置：[moss_api.py](D:/杂活文件/moss-kaggle/moss_api.py:359)。

启用含 %lora_strength% 的工作流时，只有请求显式提供 lora_strength 才填充该占位符；否则遗留检查抛出 ValueError。控制台表单没有发送这个字段，因此这类宣称支持的工作流不能直接在面板使用。

复现：相同模板不传 lora_strength 返回 500，传 1.0 返回 200。直接调用 generate 得到“未填充的占位符：['%lora_strength%']”。

建议：用 LORA_STR 填充默认值，再覆盖请求中的显式值；同样为 warmup 等调用提供 steps/cfg 默认占位符值。

### 10. KSamplerAdvanced 的 seed 注入字段错误

位置：[moss_api.py](D:/杂活文件/moss-kaggle/moss_api.py:142)。

自动注入以类名包含 KSampler 匹配节点，随后一律写 inputs.seed。KSamplerAdvanced 使用 noise_seed，因此会保留导入时的实际种子，同时新增一个不起作用的 seed 字段。

复现：noise_seed=123 的高级采样器注入请求 seed=456 后，结果仍为 noise_seed=123，另加 seed=456。

建议：按采样器类型分别更新 seed/noise_seed，或按节点输入定义选择正确字段。

### 11. 下载续传可能永久损坏 .part 文件

位置：[fetch_models.py](D:/杂活文件/moss-kaggle/fetch_models.py:65)、[fetch_civitai.py](D:/杂活文件/moss-kaggle/fetch_civitai.py:56)。

已有部分文件时直接以 ab 写入，没有确认服务器是否返回 206 及正确的 Content-Range。服务器忽略 Range 返回完整内容时会重复追加；fetch_models 在 .part 已达到目标大小时也不直接完成或重置，而是继续追加。失败后保留超大的 .part，后续重试无法恢复。

复现：10 字节目标、已有 4 字节部分文件，模拟服务器返回完整内容，连续尝试后 .part 变为 14、24 字节；已有完整 10 字节 .part 时再尝试变为 20 字节。

建议：只有正确的 206 响应允许追加；200 响应从头覆盖，已完整的部分文件校验后原子改名，超大部分文件重置。Civitai 路径还应处理完整部分文件的 416 响应。

### 12. 首次部署脚本与当前鉴权要求不兼容

位置：[panel/setup_vps.sh](D:/杂活文件/moss-kaggle/panel/setup_vps.sh:24)。

首次部署写入的 systemd 配置没有 MOSS_PANEL_PASSWORD，而 panel.py 在密码缺失时立即 SystemExit(2)，因此脚本创建的服务进入重启循环。它还使用旧 kernel id，与当前 batch 元数据不一致；重新执行会覆盖已有正常服务配置。

证据：脚本没有任何 MOSS_PANEL_PASSWORD 注入；现有 test_01_missing_password_exits 已验证缺密码拒绝启动。

建议：与当前部署脚本共用配置生成逻辑，部署前验证密码等必填变量，保留已有有效配置，并从 batch 元数据读取 kernel id。

### 13. nginx 缓冲修复脚本重复执行会产生重复指令

位置：[panel/fix_moss_buffering.py](D:/杂活文件/moss-kaggle/panel/fix_moss_buffering.py:18)。

每次运行都会在 proxy_read_timeout 前插入整组缓冲指令，但不会移除上次插入的内容。第二次执行会生成重复的 proxy_buffering 等指令，nginx -t 失败；无效配置已经写到磁盘，脚本却没有回滚或非零退出。

复现：仅执行脚本的字符串转换，不读写 nginx 配置，连续两次转换后的 proxy_buffering on 指令数量分别为 1、2。

建议：用可识别的配置块幂等替换，校验临时配置成功后再落盘，失败恢复备份并返回非零状态。

## 验证记录

- 现有 `python panel/test_auth.py`：13/13 通过。
- 16 个 Python 文件通过 AST 语法解析。
- notebook 内嵌网关与 moss_api.py 一致，8 个静态 cell 模板与构建脚本一致并通过语法解析。
- 本地读取 DMD 权重头部，确认 diffusion_model 前缀存在，USE_TURBO 判断为 True；未发现该判断的问题。
- 使用临时目录、TestClient、ASGITransport 和受控模拟复现上述路径，没有启动真实 GPU 任务或执行真实关机、部署、消息发布。
- 本轮未修改业务代码，仅新增此审查记录。
