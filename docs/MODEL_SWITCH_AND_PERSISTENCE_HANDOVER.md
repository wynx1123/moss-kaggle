# Koma Studio 模型持久化、热切换与部署简化交接文档

更新日期：2026-12-11
基线快照：`moss-kaggle-phase5-video-preflight`

---

## 一、修复了什么（审查缺陷修复清单）

| 问题编号 | 问题描述 | 修复位置 | 修复内容 |
|---|---|---|---|
| FIX-1 | 双端强制拦截 `llm.filename` 中的子目录 `/` | `panel/studio.py`（`validate_settings`）、`cloudflare/src/standalone/studio.js`（`cleanSettings`） | 放行安全相对路径（如 `Q4_K_M/model.gguf`），继续拦截 `..`、`\`、`:` 及前导 `/` |
| FIX-2 | `LLMManager` 来源硬编码为 `hf`，无法复用 Drive / R2 持久化缓存 | `llm_runtime.py`、`panel/studio.py`、`cloudflare/src/standalone/studio.js` | 为 `llm` 配置增加 `source`（`hf \| r2 \| drive`）与可选 `url` 字段，统一通过 `ModelCache.fetch` 拉取 |
| FIX-3 | `exclusive` 模式下从 LLM 切回生图/视频时直接报错拒绝 | `koma_api.py`（`_acquire_comfy_port`） | 增加 `KOMA_LLM_AUTO_YIELD`（默认 `1`）：当 `active_chats == 0` 且 `llama-server` 处于 `ready` 时自动停止释放显存给 ComfyUI |
| FIX-4 | 托管 Colab 节点即使只跑 LLM 也强制要求 `kaggle.json` | `panel/studio_nodes.py`（`StudioNodes.controller`） | 仅在非 `llm-only` 模式且未跳过数据集时要求 `kaggle.json` |
| FIX-5 | Python `select_node` 在 `node_lock` 同步锁内串行探测健康状态 | `panel/studio.py`（`StudioService.select_node`） | 将超时节点的 `health_node()` 探测移出 `with self.node_lock:` 临界区，避免阻塞并发调度 |
| FIX-6 | `colab/start_llm.py` 每次开机现场编译 `llama.cpp` 耗时过长 | `colab/start_llm.py`（`install`） | 优先检测并复用 `KOMA_DRIVE_ROOT/bin/<revision>/llama-server`，首次编译完成后自动回存 Drive |
| FIX-7 | 前后端 `StudioEngine.jsx` 默认值与后端略有漂移 | `web/src/components/StudioEngine.jsx` | 对齐默认 `context_length: 8192`、`max_gb: 100`、`low_watermark_gb: 5` |

---

## 二、实现了什么功能

### 1. 双向模型持久化（Google Drive 回写）
- **`model_cache.py`**：新增 `ModelCache.persist_to_drive(name)`、校验后的 `/cache/export`、流式 `/cache/import`，支持 Drive 回写和 Cloudflare R2 私有对象恢复。
- **双端网关转发**：`panel/studio.py` 与 `cloudflare/src/standalone/studio.js` 已打通 Drive 持久化。Cloudflare 端新增私有 R2 模型列表、GPU 缓存上传和 GPU 恢复接口，模型对象按 SHA-256 分层存储并保存文件名、大小和摘要元数据。

### 2. Hugging Face 仓库自动解析（免手填 SHA-256）
- **`model_cache.py` & `cloudflare/src/standalone/studio.js`**：新增 `resolve_hf_repo(repo)` 与 `POST /api/studio/cache/resolve-hf` 接口。输入 `owner/repo` 即可自动获取模型文件列表（`.gguf` / `.safetensors` / `.pt` / `.pth` / `.bin` / `.onnx`）、文件大小与 LFS `sha256`。

### 3. LLM 热切换接口与旁路模型切换器（UI）
- **`llm_runtime.py`**：新增 `LLMManager.switch(payload)` 与 `POST /llm/switch`（双端 `/api/studio/llm/switch`），支持在运行状态下自动停止旧进程、保存新配置并拉起新模型。
- **`web/src/components/ModelSwitcherBar.jsx`**：新增旁路切换抽屉组件，并已挂载至：
  - `web/src/pages/ChatPage.jsx`（对话页旁路切 GGUF 模型 + Drive 持久化）
  - `web/src/pages/DrawPage.jsx`（绘图页旁路缓存与持久化）
  - `web/src/pages/VideoPage.jsx`（视频页旁路缓存与持久化）
- **`web/src/components/StudioEngine.jsx`**：私有大模型区块新增「自动解析 HF GGUF」按钮与来源选择（`hf / drive / r2 / local`）。
- **`web/src/api.js`**：新增 `resolveHfRepo`、`persistModelCache`、`getCacheStatus`、`getLlmStatus`、`switchLlm`。
- **R2 操作**：`web/src/api.js` 与 `ModelSwitcherBar` 新增 R2 私有模型列表、上传、恢复并应用到工作流或恢复后热切换 LLM。

### 4. 部署角色预设与模型亲和路由
- **`web/src/components/NodePool.jsx` & 双端校验**：新增 `deploy_profile`（`hybrid` / `llm-only` / `image-lite` / `video`），选定 `llm-only` 时自动配置 `capabilities: ['llm']` 并透传 `KOMA_DEPLOY_PROFILE` 环境变量。
- **`koma_api.py` `/health` & 双端 `select_node` / `selectNode`**：`/health` 新增返回 `cached_models` 与 `loaded_llm`；调度路由支持 `preferred_models` 参数，优先选择已缓存或已加载目标模型的节点。
- **首次指纹锁定**：Python 与 Cloudflare 设置支持 `trust_on_first_use`。显式开启后，首次下载会计算 SHA-256 并原子写入本地指纹索引，LLM 节点会回写运行配置。Cloudflare LLM 切换收到节点摘要后会同步 D1 设置。

---

## 三、做了哪些测试与构建

| 检查项 | 执行命令 / 范围 | 结果 | 说明 |
|---|---|---|---|
| Python 字节码编译 | `python3 -m py_compile`（覆盖全部修改的 7 个 `.py` 文件） | **通过** | 无语法或导入错误 |
| 新增单元测试 | `tests/test_model_switching_and_persistence.py`（6 项：Drive 摘要覆盖、R2 导入流、首次指纹、HF 解析、安全子目录、`preferred_models`） | **通过** | 使用临时目录与内存流验证 |
| Python 核心定向回归 | `$env:KOMA_DISABLE_QUEUE_WORKER='1'; python -m pytest -q tests/test_model_switching_and_persistence.py tests/test_model_cache.py tests/test_colab_deployment_profiles.py tests/test_studio_backend.py` | **74 passed** | 覆盖模型缓存、首次指纹、R2 流式导入、部署 profile 与 Studio 后端 |
| Cloudflare 全量检查 | `npm --prefix cloudflare run check` | **128 passed，Wrangler dry-run 通过** | Node 24.15.0 本地执行，负向路径中的 403、409 日志属于预期诊断 |
| Web 单元测试 | `npm --prefix web test` | **56 passed** | 包含 UNETLoader / CheckpointLoader 快捷替换逻辑 |
| 根目录 Node 套件 | `node --test tests/progress.test.js tests/artists.test.js tests/power_controls.test.js tests/recent_results.test.js` | **23 passed** | 全部通过 |
| Cloudflare JS 语法检查 | `node --check cloudflare/src/standalone/studio.js cloudflare/src/standalone/studio-pool.js web/src/api.js` | **通过** | 全部通过 |
| 前端生产构建 | `npm --prefix web run build` | **通过** | 已生成 `panel/studio-app.js`（568.80 kB）与 `panel/studio-app.css`（39.53 kB） |
| Web 视觉回归 | `npm --prefix web run test:visual` | **33/34 通过** | 仅移动端托管 Colab 节点编辑器截图出现 333 像素差异，功能用例通过 |
| Python 全量回归 | `python -m pytest -q` | **826 passed，4 failed，4 skipped** | 初次全量执行包含批处理 notebook 未同步和旧 LLM 生命周期配置两项可修复失败，两个真实多进程栈在 Windows 本地启动超时。批处理与 LLM 用例已修正并单独通过，真实多进程栈仍列为环境验收项 |
| 批处理产物同步 | `python build_batch.py` 与 `tests/test_batch_runtime.py` | **3 passed** | 已重新生成并提交与当前网关源码一致的 `batch/koma_batch.ipynb` |
| 独立 LLM 生命周期回归 | `tests/test_batch_runtime.py tests/test_llm_sdk.py::test_llm_manager_owns_real_child_and_rejects_an_occupied_port` | **4 passed** | 覆盖 TOFU 配置下的进程占用、启动、对话占用和停止 |

---

## 四、还有哪些没做完（后续待办）

### 1. 代码与交互层面待完善项
1. **Cloudflare runtime profile 的真实 GPU 验收**：Cloudflare Worker 端的 R2 双向模型通道、Colab profile 环境变量和 GPU `/cache/export`、`/cache/import` 已实现，仍需在真实 Worker + GPU 节点上验证大文件流式上传、断开重试和恢复后的 ComfyUI 模型枚举。
2. **`image-lite` 的网络裁剪**：当前 Colab `image-lite` 只校验和链接核心模型，但 Kaggle ZIP 仍包含完整模型包。要减少网络流量和解压空间，需要拆分数据集或改为按模型下载。
3. **LLM-only 的托管配置来源**：本地 `colab/deploy.py` 已支持 `KOMA_COLAB_LLM_CONFIG` 上传到远端。面板仍需在真实托管节点配置中提供对应私有 LLM JSON，完成免 Kaggle 凭据的开机验收。
4. **新平台 Provider 适配器**：Hugging Face Spaces（ZeroGPU）、Lightning AI Studio、Modal 等免费/额度平台尚未编写生命周期适配器（仍仅托管 Kaggle 与 Colab，外部节点走 API 纳管）。

### 2. 环境验证与打包发布待办（Gate A / Gate B）
1. **复跑 Python 多进程栈和移动端视觉基线**：Python 全量套件中的两个真实服务栈需要在未并行运行其他测试的条件下单独复跑，移动端托管节点编辑器截图需要确认是环境漂移还是基线变化。
2. **真实 GPU 与双平台验收（Gate B）**：
   - Colab 挂载 Google Drive 后验证：HF 解析拉取 GGUF → `persist_to_drive` 持久化 → 重启实例从 Drive 秒级恢复 → `ChatPage` 旁路热切换模型 → 提交生图任务触发 `auto_yield` 显存自动让渡。
   - Cloudflare R2 验证：GPU 缓存 → 私有 R2 → 新节点 `/cache/import` 恢复 → SHA-256 与 ComfyUI 工作流选项一致。
   - 多节点模型亲和路由（`preferred_models`）在真实多 Colab / Kaggle 节点池中的命中调度验收。

### 3. 子代理复核结论
1. 已修复本地缓存来源校验、TOFU 导入摘要覆盖、LLM 摘要回写并发覆盖、底座模型快捷替换的同名权重误选，以及 TOFU 模型预设丢失摘要。
2. R2 当前通过 Worker 单请求流式通道承载模型上传和恢复，超大模型仍受 Cloudflare Worker、隧道和 R2 单请求限制。真实大文件传输需要后续改为 R2 multipart 上传与 GPU 侧受保护拉取，再执行 Gate B 验收。
3. Cloudflare 托管 Colab 的 `deploy_profile` 已完成节点字段校验和本地 Colab 环境透传，Worker 直启 runtime 的 profile 与私有 LLM 配置仍需补充专用启动配置后再验收。
