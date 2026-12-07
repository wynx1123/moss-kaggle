# 上传和分享自定义工作流

每个用户都可以使用自己的底模、LoRA 和节点组合。工作流保存到服务器磁盘或独立 Cloudflare 部署的 D1，Kaggle 和 Colab 各自检查当前环境并执行。页面分别显示「已保存」与「GPU 已确认生效」；生效确认会比对实际工作流内容的 SHA256，避免同名流程被误认为已启用。

打开自己的控制台域名，通过顶部平台入口切换；默认 Kaggle 路径为 `/koma/`，Colab 为 `/koma-colab/`，自定义路径以部署输出为准。同一部署共用登录、画师串库和图库，电源与工作流选择独立，切换入口不会关闭另一平台。相同 API 工作流可以导入两个平台，依赖需分别检查，下载发生在当前选中的 GPU。服务器与 Cloudflare 是两种可自由选择的独立部署，数据不会自动跨部署同步。

## 页面操作

1. 在 ComfyUI 设置中开启开发者选项，使用 **Export (API)** / **Save (API Format)** 导出 JSON。普通界面 JSON 里的 `nodes`、`links` 和自定义节点的 widget 参数无法可靠通用转换，上传时会给出重新导出的说明。
2. 打开首页「工作流」，选择或拖入 JSON，填写保存名称，点击「保存并检查依赖」。机器关机时也能保存；此时模型显示「尚未确认」。独立 Cloudflare 可以再点「保存选择（开机后验证）」保存下次开机的选择，页面显示「待恢复」；GPU 就绪并检查通过后才确认生效。服务器部署可以离线保存和检查，首次选择流程需先开机，再点「检查并启用」。
3. 检查依赖列表。每个模型显示文件名、所在节点、模型目录和当前状态；缺失插件显示节点类型、作者仓库或 GitHub 搜索入口。
4. 缺模型或节点时点击「自动补齐依赖」。项目已配置 MOSS 基础组件、六个常用 LoRA、Anime LoRA 和 RealESRGAN 来源，并识别 `easy cleanGpuUsed` 对应的 ComfyUI-Easy-Use 节点仓库。启用或恢复已选工作流时，也会尝试自动补齐有明确来源的依赖。
5. 其他文件请在依赖卡片填写 **模型文件直链** 或 **HTTPS GitHub 节点仓库链接**，点击「保存下载来源」。私有或需授权文件可在「下载访问权限」填写 Hugging Face、Civitai 或 GitHub 令牌。服务器在在线点击「自动补齐依赖」时把令牌保存到权限为 600 的私有配置；独立 Cloudflare 可离线点击「保存下载访问权限」，或直接保存流程选择，将令牌加密保存到 KV。都不包含在工作流导出中。下载在当前 Kaggle/Colab GPU 中进行，支持模型续传和复用已存在文件；安装节点依赖后会等当前生图完成，在确认队列空闲时重启 ComfyUI。页面显示下载字节数、安装结果及重新检查报告；需要令牌、链接失效或缺少来源时提示用户。
6. 如果实例里已有唯一同名文件，自动补齐会在工作流要求的目录建立符号链接复用，包含 Kaggle 只读 dataset 中的模型，无需重新下载。多个同名候选需要用户选择名称并点击「保存模型名称映射」。映射只修改选中节点的模型输入。
7. 在线时点击「检查并启用」会重新校验；缺依赖、缺必需参数或非法下拉选项会阻止切换。独立 Cloudflare 的工作流依赖模式需要先保存并离线选择流程，再开机自动下载；离线选择不等于 GPU 已确认生效。检查其他工作流不会改变当前使用的流程。

可以在每个模型、缺失节点下填写下载来源并保存，再点列表中的「导出」分享。导出的工作流包包含模型名称映射和来源，其他用户可直接上传。

已存在模型默认折叠，展开后仍可查看来源和修改映射；较长的依赖列表独立滚动。作品紧接左侧参数区域，不会被右侧工作流详情推到页面底部。

同名上传需要明确勾选覆盖；正在使用的流程需要先切回内置，或者用其他名称保存，才能修改节点和模型映射。

## 支持的文件格式

支持 ComfyUI API 节点字典、含 `prompt` 节点字典的 ComfyUI 请求导出，以及以下工作流包：

```json
{
  "format": "koma-workflow/v1",
  "workflow": {
    "1": {
      "class_type": "LoraLoaderModelOnly",
      "inputs": {
        "lora_name": "my_style/style.safetensors",
        "strength_model": 0.8,
        "model": ["2", 0]
      }
    },
    "2": {
      "class_type": "UNETLoader",
      "inputs": {"unet_name": "my_base.safetensors", "weight_dtype": "default"}
    }
  },
  "sources": {
    "models": {
      "loras/my_style/style.safetensors": "https://example.com/models/style.safetensors",
      "diffusion_models/my_base.safetensors": "https://example.com/models/my_base.safetensors"
    },
    "nodes": {
      "MyCustomNode": "https://github.com/example/ComfyUI-CustomNodes"
    }
  }
}
```

这是格式示例，链接是占位示例；实际生成还需采样、解码和图片输出节点。模型来源 key 推荐使用「模型目录/工作流内文件名」，也兼容单独的文件名；节点来源 key 使用 `class_type`。下载链接应直接返回模型文件，不能是发布页或登录页。已保存的来源会供当前 GPU 下载使用。

上传 JSON 的总大小最多 2 MB，每个流程 1–2000 个节点，库最多 100 个流程。Windows 模型文件名中的反斜杠转换成正斜杠，提示词中的反斜杠保持原样；模型输入应使用相对文件名，不能使用绝对路径或 `..`。

## 依赖检查的范围

- 检查当前 ComfyUI `/object_info` 中的节点类型、必需输入和下拉选项，包含 optional 模型输入。
- 识别 checkpoint、UNet / diffusion model、文本编码器、VAE、LoRA、ControlNet、CLIP Vision、风格模型和放大模型。部分自定义 loader 的文件输入也会列出。
- 缺失节点也会尝试列出其模型文件；如果插件没安装，或模型输入是普通字符串而非文件清单，就显示「尚未确认」，不会误报为可运行。
- 来源是作者提供或项目已有配置的地址；搜索入口不表示找到了准确版本，文件内容和兼容性需要用户确认。
- 检查通过表示节点和已识别文件输入可用，不保证模型架构、显存容量或插件运行行为兼容。不枚举提示词内的 embedding、远程模型、运行时动态文件输入。

## 生成参数

支持 `%prompt%` `%negative%` `%width%` `%height%` `%seed%` `%steps%` `%cfg%` `%lora_strength%`。带占位符的工作流只替换占位符；建议复杂工作流明确标记希望由页面控制的输入。

没有占位符时，自动定位第一个 KSampler / KSamplerAdvanced，注入 seed，并沿直接连接的 CLIPTextEncode 和 latent 注入提示词、宽高；显式提交的 steps / CFG 也会注入。复杂提示词链、多采样器和其他采样节点请使用占位符。工作流内的放大链路优先于页面内置放大开关。

## 持久化、重启和迁移

服务器新向导默认把每个平台的库保存到 `server-data/<平台>/library.json`；旧手动部署默认为 `panel/workflow_data/library.json` 或平铺的 `workflow_data/library.json`，可通过 `KOMA_WORKFLOW_LIBRARY` 配置绝对路径。备份两套库 JSON 可保留已保存流程、来源及选中状态。下载令牌在相邻的私有 credentials JSON，需要另行保护和备份。

独立 Cloudflare 部署把工作流库和两平台的选中状态保存到 D1，下载凭据加密保存到 KV。两个平台共用库列表，选中状态独立；备份应包含 D1、KV 和解密所需的 `KOMA_SECRET`。迁移单个流程时直接导出、导入 `koma-workflow/v1` JSON，令牌另行配置。

Kaggle 或 Colab 新实例就绪后，控制台在生成前重新检查并恢复已选工作流。Colab 本地观察面板只读取当前 GPU 的选择和 hash、保存工作流镜像，自动轮询不会切换管理控制台的选择。如果缺少所需模型，持久选择仍保留，有已知来源时会尝试下载；其他依赖会提示填写来源或令牌。恢复成功前生成接口返回错误，用户也可以切回内置流程。运行状态与依赖检查包含工作流 hash；网关 `/stats` 的 `last_workflow` 与 `last_workflow_hash` 记录最后一次真正生成的流程，独立 Worker 不透传该管理接口。

Colab managed 模式由服务器或独立 Worker 保存电源意图与工作流选择，并控制运行时申请、部署及释放；observer 模式用于观察已有运行时，不提供 GPU 开关机或自动恢复工作流。同时打开本地观察面板时，工作流启用、依赖安装和电源操作统一使用管理控制台入口。

服务器图片保存到 `KOMA_IMAGE_CACHE`，新向导默认为 `server-data/<平台>/images`；独立 Worker 在标记生成完成前把 PNG 保存到 R2。已保存图片在 GPU 关机后仍可通过认证图片接口下载，服务器尚未读入缓存的图片仍依赖原运行时。作品不包含在工作流 JSON 备份中，需要单独备份缓存或 R2；图库元数据还需备份 SQLite 或 D1。

首次升级时，如果 VPS 尚未建立工作流库，面板会尝试从在线网关导入已保存流程。这个迁移需要网关支持新的 `/workflow/export/{name}`；旧网关请先更新 notebook 或重新上传原始 JSON。模型文件、插件、生成图片不包含在工作流备份中。

部署需一起更新根目录 `workflow_support.py`、`workflow_install.py`、`koma_api.py`、`build_batch.py` 生成的 notebook、`panel/panel.py`、`panel/workflow_library.py`、`panel/image_cache.py`、`panel/workflow_install.js` 和首页。Colab 通过部署归档使用相同模块，另需包含 `koma_cleanup_guard.py` 及新版 `colab/start_services.py`。可用 `KOMA_COMFY_ROOT`、`KOMA_COMFY_PID_FILE`、`KOMA_COMFY_LOG` 指定受管理的 ComfyUI；重启前核对进程工作目录和 `main.py` 命令。

## Colab 缓存策略与实测范围

保留 ComfyUI 默认 RAM pressure cache，并启用 `koma_cleanup_guard.py` 对 Easy-Use 清理节点的系统内存保护。RAM 不足以容纳 GPU 模型卸载时保留模型缓存；原工作流节点、连接和 hash 不变。`--cache-none` 会使后续请求丢失可复用缓存，不应作为长期配置。

2026-11-17，同一 Colab T4 上原 `MOSS_6LoRA_8步DMD_推荐组合` 工作流，**512×512、8 步、六个 LoRA** 的首次冷请求约 97 秒，随后两次热请求为 14.45 秒、14.13 秒。冷请求含模型加载，运行时开机及部署下载另计；这些指标不推广到其他分辨率、步数、张数或工作流。

## 控制台 API

以下接口需要登录 cookie，客户端的生图 Bearer key 不开放工作流管理：

| 方法 | 路径 | 内容 |
|---|---|---|
| GET | `/api/workflows` | 列表、选中状态、在线状态、恢复错误 |
| POST | `/api/workflows` | `{name, workflow, sources?, overwrite?}`，保存但不启用 |
| POST | `/api/workflows/check` | `{name}` 或 `{workflow, sources?}`，不改变当前工作流 |
| POST | `/api/workflows/use` | `{name}`，在线检查通过后启用；独立 Cloudflare 离线时仅保存下次开机的选择，返回 `runtime_verified:false` |
| POST | `/api/workflows/off` | `{}`，切回内置并保存选择 |
| POST | `/api/workflows/map` | `{name, mappings:[{node_id,input,filename}]}`，修改指定模型输入 |
| POST | `/api/workflows/sources` | `{name, sources:{models:{},nodes:{}}}`，更新来源 |
| POST | `/api/workflows/install` | `{name, credentials?:{huggingface?,civitai?,github?}}`，启动后台依赖安装 |
| GET | `/api/workflows/install` | 安装状态、逐文件进度、错误和安装后的检查报告 |
| GET | `/api/workflows/export/{name}` | 导出可再次上传的工作流包 |
| DELETE | `/api/workflows/{name}` | 从持久库删除，并清除对应选中状态 |

旧服务器 `/api/up/workflow...` 路径会转到工作流库；其上传行为也变为只保存，请再调用 `/use` 启用。独立 Worker 使用表中的接口，不提供旧透传别名。

网关直连接口需要管理网关的 Bearer 认证。`POST /workflow` 的 `use` 默认 true，此时先检查再保存并启用；`use:false` 可仅保存。支持按名称 `POST /workflow/check` 以及 `GET /workflow/export/{name}`。网关自身保存到 GPU 临时目录，服务器库或 Cloudflare D1 才负责跨实例持久化。

检查报告保留旧 `missing_nodes` / `missing_models` 字段，并新增 `verified`、`dependencies`、`node_dependencies`、`invalid_inputs`、`unverified_models`、`warnings`。`ok:false` 既可能是缺依赖，也可能是无法确认当前环境，请结合 `verified` 和详细报告判断。
