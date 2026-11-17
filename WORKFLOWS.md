# 上传和分享自定义工作流

每个用户都可以使用自己的底模、LoRA 和节点组合。工作流库保存在 VPS，Kaggle 负责检查当前环境并执行；保存工作流不会下载模型或安装插件。

## 页面操作

1. 在 ComfyUI 设置中开启开发者选项，使用 **Export (API)** / **Save (API Format)** 导出 JSON。普通界面 JSON 里的 `nodes`、`links` 和自定义节点的 widget 参数无法可靠通用转换，上传时会给出重新导出的说明。
2. 打开首页「工作流」，选择或拖入 JSON，填写保存名称，点击「保存并检查依赖」。机器关机时也能保存；此时模型显示「尚未确认」，不能启用。
3. 检查依赖列表。每个模型显示文件名、所在节点、模型目录和当前状态；缺失插件显示节点类型、作者仓库或 GitHub 搜索入口。
4. 缺模型时，优先打开作者提供的来源；没有来源时使用 Hugging Face / Civitai 搜索，确认模型版本和文件名。已配置的少量 MOSS 文件会显示项目配置来源。所有来源链接均标为未在线验证。
5. 把文件放到列出的 `ComfyUI/models/...` 目录。Kaggle 部署可将相同目录结构打成 dataset，并在 notebook 中挂载或链接进去。插件放在 `ComfyUI/custom_nodes`，安装依赖后重启 ComfyUI；模型清单也需要刷新或重启后重新检查。
6. 如果实例里已有同名文件，但位于另一子目录，选择候选名称并点击「保存模型名称映射」。只修改选中节点的模型输入，不自动替换其他文件或提示词。多个同名候选也需要用户选择。
7. 检查通过后点击「检查并启用」。启用前会重新校验；缺依赖、缺必需参数或非法下拉选项会阻止切换。检查其他工作流不会改变当前使用的流程。

可以在每个模型、缺失节点下填写下载来源并保存，再点列表中的「导出」分享。导出的工作流包包含模型名称映射和来源，其他用户可直接上传。

同名上传需要明确勾选覆盖；正在使用的流程需要先切回内置，或者用其他名称保存，才能修改节点和模型映射。

## 支持的文件格式

支持 ComfyUI API 节点字典、含 `prompt` 节点字典的 ComfyUI 请求导出，以及以下工作流包：

```json
{
  "format": "moss-workflow/v1",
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
      "loras/my_style/style.safetensors": "https://example.com/author/model-page",
      "diffusion_models/my_base.safetensors": "https://example.com/author/base-page"
    },
    "nodes": {
      "MyCustomNode": "https://github.com/example/ComfyUI-CustomNodes"
    }
  }
}
```

这是格式示例，链接是占位示例；实际生成还需采样、解码和图片输出节点。模型来源 key 推荐使用「模型目录/工作流内文件名」，也兼容单独的文件名；节点来源 key 使用 `class_type`。来源只作为用户点击的链接展示，服务器不会请求这些 URL。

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

默认库文件位于 `panel/workflow_data/library.json`，平铺部署则是 `workflow_data/library.json`；可通过 `MOSS_WORKFLOW_LIBRARY` 配置绝对路径。备份这个 JSON 即可备份已保存流程、来源及选中状态。写入采用临时文件和原子替换，读取失败时保留原文件并报告错误。

Kaggle 新实例就绪后，面板会重新检查并恢复已选工作流；生成前也会确认恢复成功。如果缺少所需模型，选中状态仍保留在 VPS，页面会显示恢复错误，生成接口返回错误，用户可以补齐模型或明确切回内置流程。

首次升级时，如果 VPS 尚未建立工作流库，面板会尝试从在线网关导入已保存流程。这个迁移需要网关支持新的 `/workflow/export/{name}`；旧网关请先更新 notebook 或重新上传原始 JSON。模型文件、插件、生成图片不包含在工作流备份中。

部署需一起更新根目录 `workflow_support.py`、`moss_api.py`、`build_batch.py` 生成的 notebook、`panel/panel.py`、`panel/workflow_library.py`、首页和管理页。平铺 VPS 部署应把 `workflow_library.py` 与 `panel.py` 放在一起。部署配置校验会检查共享模块是否存在。

## 控制台 API

以下接口需要登录 cookie，客户端的生图 Bearer key 不开放工作流管理：

| 方法 | 路径 | 内容 |
|---|---|---|
| GET | `/api/workflows` | 列表、选中状态、在线状态、恢复错误 |
| POST | `/api/workflows` | `{name, workflow, sources?, overwrite?}`，保存但不启用 |
| POST | `/api/workflows/check` | `{name}` 或 `{workflow, sources?}`，不改变当前工作流 |
| POST | `/api/workflows/use` | `{name}`，检查通过后启用 |
| POST | `/api/workflows/off` | `{}`，切回内置并保存选择 |
| POST | `/api/workflows/map` | `{name, mappings:[{node_id,input,filename}]}`，修改指定模型输入 |
| POST | `/api/workflows/sources` | `{name, sources:{models:{},nodes:{}}}`，更新来源 |
| GET | `/api/workflows/export/{name}` | 导出可再次上传的工作流包 |
| DELETE | `/api/workflows/{name}` | 从 VPS 库删除；删除当前流程时切回内置 |

旧 `/api/up/workflow...` 路径会转到工作流库；其上传行为也变为只保存，请再调用 `/use` 启用。

网关直连接口需要 `MOSS_GATEWAY_KEY` 的 Bearer 认证。`POST /workflow` 的 `use` 默认 true，此时先检查再保存并启用；`use:false` 可仅保存。支持按名称 `POST /workflow/check` 以及 `GET /workflow/export/{name}`。网关自身保存到 Kaggle 临时目录；VPS 库才负责跨实例持久化。

检查报告保留旧 `missing_nodes` / `missing_models` 字段，并新增 `verified`、`dependencies`、`node_dependencies`、`invalid_inputs`、`unverified_models`、`warnings`。`ok:false` 既可能是缺依赖，也可能是无法确认当前环境，请结合 `verified` 和详细报告判断。
