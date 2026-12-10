# Koma Studio 模型持久化、热切换与部署简化交接文档

更新日期：2026-12-10  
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
- **`model_cache.py`**：新增 `ModelCache.persist_to_drive(name)` 与 `POST /cache/persist` 路由，支持将本地已校验缓存的模型原子复制到挂载的 `drive_root` 目录，避免免费实例销毁后重复下载。
- **双端网关转发**：`panel/studio.py` 与 `cloudflare/src/standalone/studio.js` 均已打通 `POST /api/studio/cache/persist`。

### 2. Hugging Face 仓库自动解析（免手填 SHA-256）
- **`model_cache.py` & `cloudflare/src/standalone/studio.js`**：新增 `resolve_hf_repo(repo)` 与 `POST /api/studio/cache/resolve-hf` 接口。输入 `owner/repo` 即可自动获取模型文件列表（`.gguf` / `.safetensors` / `.pt` / `.pth` / `.bin` / `.onnx`）、文件大小与 LFS `sha256`。

### 3. LLM 热切换接口与旁路模型切换器（UI）
- **`llm_runtime.py`**：新增 `LLMManager.switch(payload)` 与 `POST /llm/switch`（双端 `/api/studio/llm/switch`），支持在运行状态下自动停止旧进程、保存新配置并拉起新模型。
- **`web/src/components/ModelSwitcherBar.jsx`**：新增旁路切换抽屉组件，并已挂载至：
  - `web/src/pages/ChatPage.jsx`（对话页旁路切 GGUF 模型 + Drive 持久化）
  - `web/src/pages/DrawPage.jsx`（绘图页旁路缓存与持久化）
  - `web/src/pages/VideoPage.jsx`（视频页旁路缓存与持久化）
- **`web/src/components/StudioEngine.jsx`**：私有大模型区块新增「自动解析 HF GGUF」按钮与来源选择（`hf / drive / r2`）。
- **`web/src/api.js`**：新增 `resolveHfRepo`、`persistModelCache`、`getCacheStatus`、`getLlmStatus`、`switchLlm`。

### 4. 部署角色预设与模型亲和路由
- **`web/src/components/NodePool.jsx` & 双端校验**：新增 `deploy_profile`（`hybrid` / `llm-only` / `image-lite` / `video`），选定 `llm-only` 时自动配置 `capabilities: ['llm']` 并透传 `KOMA_DEPLOY_PROFILE` 环境变量。
- **`koma_api.py` `/health` & 双端 `select_node` / `selectNode`**：`/health` 新增返回 `cached_models` 与 `loaded_llm`；调度路由支持 `preferred_models` 参数，优先选择已缓存或已加载目标模型的节点。

---

## 三、做了哪些测试与构建

| 检查项 | 执行命令 / 范围 | 结果 | 说明 |
|---|---|---|---|
| Python 字节码编译 | `python3 -m py_compile`（覆盖全部修改的 7 个 `.py` 文件） | **通过** | 无语法或导入错误 |
| 新增单元测试 | `tests/test_model_switching_and_persistence.py`（4 项：`persist_to_drive`、`resolve_hf_repo`、安全子目录 GGUF、`preferred_models`） | **4 passed** | 使用 `httpx.MockTransport` 与临时目录验证 |
| Python 核心定向回归 | `KOMA_DISABLE_QUEUE_WORKER=1 python3 -m pytest -q tests/test_model_cache.py tests/test_llm_cleanup.py tests/test_llm_sdk.py tests/test_studio_backend.py tests/test_model_switching_and_persistence.py` | **73 passed, 2 failed** | 2 项失败均为沙盒环境限制：`test_p1_5_download_without_size_uses_capacity`（沙盒 `/tmp` 可用空间不足 30 GiB）与 `test_cloudflare_exported_archive_restores_in_python`（沙盒 Node 为 v18，Miniflare 需 Node >= 22） |
| Web 单元测试 | `npm --prefix web test` | **49 passed** | 全部通过 |
| 根目录 Node 套件 | `node --test tests/progress.test.js tests/artists.test.js tests/power_controls.test.js tests/recent_results.test.js` | **23 passed** | 全部通过 |
| Cloudflare JS 语法检查 | `node --check cloudflare/src/standalone/studio.js cloudflare/src/standalone/studio-pool.js web/src/api.js` | **通过** | 全部通过 |
| 前端生产构建 | `npm --prefix web ci && npm --prefix web run build` | **通过** | 已生成 `panel/studio-app.js`（559.51 kB）与 `panel/studio-app.css`（39.53 kB） |
| Cloudflare 资源同步 | `npm --prefix cloudflare run build` | **通过** | 已同步 26 个 UI 与运行时文件至 `cloudflare/` |

---

## 四、还有哪些没做完（后续待办）

### 1. 代码与交互层面待完善项
1. **R2 双向持久化上传**：目前 `persist_to_drive` 已实现本地模型回写 Google Drive，但「从 GPU 本地直接上传持久化到 Cloudflare R2 私有桶」尚未实现（当前 R2 仅支持下载）。
2. **`deploy_profile` 在启动脚本中的细粒度裁剪**：`panel/studio_nodes.py` 与前端已支持 `deploy_profile`（`llm-only` / `image-lite` / `video` / `hybrid`），且已放行纯 LLM 免 `kaggle.json`；但 `colab/runtime_setup.py` 与 `colab/start_services.py` 内部仍按默认流程拉取 9 模型包，尚未根据 `KOMA_DEPLOY_PROFILE=llm-only` 或 `image-lite` 自动跳过 ComfyUI 或只下载当前工作流模型。
3. **非 LFS 文件的可选指纹模式**：`resolve_hf_repo` 已能自动提取 LFS `sha256`，但对于极少数非 LFS 小文件或未提供哈希的直链，当前 `model_cache.py` 仍要求 64 位 `sha256`（后续可增加“首次下载自动计算并锁定指纹”的开关）。
4. **ComfyUI 底座模型旁路快捷替换**：当前生图/视频页的 `ModelSwitcherBar` 已支持“拉取缓存 + Drive 持久化”，但切换实际推理权重仍需在工作流里切换或配合动态表单，尚未做到直接覆盖 `UNETLoader` / `CheckpointLoader` 的快捷下拉。
5. **新平台 Provider 适配器**：Hugging Face Spaces（ZeroGPU）、Lightning AI Studio、Modal 等免费/额度平台尚未编写生命周期适配器（仍仅托管 Kaggle 与 Colab，外部节点走 API 纳管）。

### 2. 环境验证与打包发布待办（Gate A / Gate B）
1. **Node 22+ 环境下重跑 Cloudflare 全量检查**：请在本地 Node >= 22 环境执行 `npm --prefix cloudflare run check`（包含 Miniflare DO/R2 集成测试与 `wrangler deploy --dry-run`），并运行 `python -m pytest -q` 全量套件与 `npm --prefix web run test:visual`。
2. **真实 GPU 与双平台验收（Gate B）**：
   - Colab 挂载 Google Drive 后验证：HF 解析拉取 GGUF → `persist_to_drive` 持久化 → 重启实例从 Drive 秒级恢复 → `ChatPage` 旁路热切换模型 → 提交生图任务触发 `auto_yield` 显存自动让渡。
   - 多节点模型亲和路由（`preferred_models`）在真实多 Colab / Kaggle 节点池中的命中调度验收。
