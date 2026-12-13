# Koma Studio × Civitai LoRA 接入方案

**从「绘图工坊 → 找 LoRA」进入。** 打开时按当前底模推荐，随时能切到全部搜索。选定版本后，工作台会查找目标节点上的文件、按需下载并加入本次绘图。手填文件名和权重的操作仍然可用。生成由自己的 ComfyUI 执行。

[打开离线交互示意](CIVITAI_LORA_DEMO.html) · [体验真实的 MOSS 胶片搜索结果（JSON）](https://civitai.com/api/v1/models?types=LORA&query=35mm&baseModels=MOSS%20Image&limit=5&nsfw=false)

## 当前版本与验收

Python 面板和 Cloudflare 独立版均已接入。公开搜索仅展示符合筛选条件的已发布 LoRA。需要授权的文件可在抽屉中保存 Civitai 令牌。当前版本仅对标准单采样分支自动追加，支持 KSampler 和 KSamplerAdvanced。复杂分支、无法确定的依赖和不匹配的底模会显示原因。

- 「适配工作流」检查所选节点上的内置流程和工作流库，按四项一组加载。检查使用已保存参数、锁定值和本次步数。只允许切到可确认兼容、依赖就绪、采样输出连通的工作流。不会自动安装缺失的基础模型或节点。
- 「切换并加入」建立临时绘图草稿，使用目标工作流自带的槽位以及新加入的 LoRA。绘图和分镜使用同一草稿。点「恢复原工作流与槽位」即可取回原设置。操作不修改全局工作流，刷新页面会结束临时草稿。
- 「自动」路由在使用该功能时固定到主节点。下载、加入、入队和执行会分阶段复核目标。原始提示词只在浏览器中用于推荐排序。收藏按版本保存在部署端，不能代替权重备份。
- 适配判断依赖采样分支实际加载的底模文件名、Civitai 架构标签、已核对的版本和 Base/SFT 字样。暂不自动比对权重内部的张量形状。未知底模只允许人工核对后加入，不进入自动推荐。

**部署时一起更新绘图前端、控制端和 GPU 网关。** 使用独立构建包时可在解压目录按项目原有方式启动。若从源码重建，先运行 `npm --prefix web run build`。Python 面板需重启。Kaggle 用 `python build_batch.py` 重建并更新运行中的 Notebook。Colab 用 `python colab/build_bundle.py` 重建源码包。Cloudflare 独立版用 `node cloudflare/scripts/build.mjs` 和 `node cloudflare/scripts/runtime-bundle.mjs` 更新静态资源和 GPU 源码包，再按原部署流程发布。旧网关缺少 `/loras/check` 或 `workflow_ready` 时无法确认挂载。

**验收范围。** 已实测 Civitai 公开搜索和版本元数据。桌面及手机流程使用模拟接口。面板到队列和网关的串联测试使用 `marker_512_test`，在提交 ComfyUI 前核对采样器、CLIP、文件和权重。尚未实测受限文件下载和 GPU 成图。上线时可固定种子、提示词、工作流和采样参数，对比同一文件关闭与启用两次出图，并在节点重启后重新核验。

## 1. 用户怎么用

假设当前底模是 MOSS Image Base，想做「雨夜街道，35mm 胶片」。

1. 点「找 LoRA」。推荐区显示当前底模、目标节点、可用磁盘和推荐原因。GPU 关机时也能搜索和收藏，节点状态显示「待确认」，不自动开机。
2. 搜「胶片」可选 `35mm`、`film` 等同义词。支持直接输入英文、作者、标签、模型页链接或指定版本链接。默认只看适合当前底模的版本，切到「全部」可浏览其他架构。可按热度、最新、下载量排序。
3. 在卡片查看预览、作者、版本、适用底模、文件大小、触发词、授权与原页链接。选版本后一起刷新文件、触发词和推荐理由。点「收藏」仅将该版本存入我的库。
4. 点「加入」或「下载并加入」。校验成功后出现可调权重的动态槽位。用户可以勾选触发词、撤销插入、关闭或移除槽位。默认只影响当前绘图草稿，原工作流与已排队任务保持不变。
5. 选中一个 LoRA 后点「适配工作流」，查看其他可用工作流及不兼容原因。确认切换后单独保存本次草稿。

### 真实候选如何呈现

| Civitai 版本 | 适合展示给用户的理由 | 建议操作 |
|---|---|---|
| [MOSS 35mm · 3449403](https://civitai.com/models/3035672?modelVersionId=3449403) | 命中胶片风格，项目清单已有同一文件 | 节点核实已有时直接加入，已经挂载时定位原槽调权 |
| [Cine35 · 3508328](https://civitai.com/models/3077934?modelVersionId=3508328) | 作者注明 MOSS Base、雨夜街景，提供触发词 `cine35mm photo` | 没装时显示约 284 MiB，已用其他胶片 LoRA 时优先建议单独对比 |
| [Moss detail tweaker](https://civitai.com/models/3007815) | Base 版 `3412961` 和 SFT 版 `3429070` 都标为 `MOSS Image` | 按实际底模优先展示对应版本。切换版本时保留原文件，需用户确认才替换 |
| [Watercolor Style · 132247](https://civitai.com/models/121538?modelVersionId=132247) | 该版本面向 SDXL 1.0 | MOSS 下可搜、可收藏，提供「查看适配底模」，禁止直接混用 |

**已核对的项目数据。** 2026-12-13 通过 Civitai 公开接口取得版本和文件信息，[项目清单](../colab/model-manifest.json)中的 6 个 LoRA 与对应文件的完整 SHA-256 全部相同。可用这些映射初始化资产库，实际节点是否有文件仍须现场检查。

| 项目名称 | 模型 ID | 版本 ID | 文件 ID |
|---|---:|---:|---:|
| DMD 8 步加速 | 3015496 | 3422966 | 3317312 |
| 文字滑块 | 3008688 | 3414043 | 3306621 |
| 35mm 胶片 | 3035672 | 3449403 | 3349094 |
| 细节增强 | 3007815 | 3412961 | 3305415 |
| 年龄滑块 | 3008912 | 3414383 | 3307029 |
| AsiaFace 滑块 | 3049507 | 3467697 | 3371224 |

`细节增强.safetensors` 在上游使用另一个文件名。按摘要就能识别项目中的同一份文件，同时保留工作流依赖的原名。六个版本的 `trainedWords` 均为空。MOSS 35mm 作者在简介中另提到 `analogue film`，可标为「作者用词建议」，不把它当作必填触发词。

## 2. 推荐怎么做

**先判断能否使用，再按创作目标排序。** 初版用可解释规则，无需启动大语言模型。推荐列表最多先展示 3 项，每项给出一两条具体理由。

1. **识别实际底模。** 内置流程读目标节点的 `unet`、`lora` 和 `turbo`。自定义流程读当前采样分支的 `UNETLoader.unet_name` 或 `CheckpointLoader.ckpt_name`，合并工作流表单覆盖值。优先匹配本地 SHA-256 清单和用户确认过的映射。未知文件可征得同意后用官方 `by-hash` 查询。MOSS Base、SFT、8 步按钮只调参数，不能据此认定加载了哪个模型。
2. **按版本筛选。** 用 `modelVersions[].baseModel` 区分架构，用已核对的版本映射及作者信息细分 Base/SFT 等变体。明确不兼容的版本仅在全部搜索展示。信息不足时标「待确认」，允许手动确认底模或选用其他版本。仅凭名称、文件扩展名或共用 VAE 不作兼容承诺。
3. **按需要找候选。** 合并项目清单、用户收藏、目标节点已安装文件和 Civitai 结果。中文搜索先用本地小词表扩展，如「水彩 → watercolor」。默认只在本地匹配提示词，联网只提交用户搜索词或用户确认的关键词，不发送原始提示词、角色卡和图片。
4. **按理由排序。** 同一适配等级内先看风格、题材、角色等标签命中，再看相同底模的收藏或好评记录、节点已有文件，最后参考社区口碑。按完整摘要去重，同类风格给替代选项。已有 DMD 加速时不重复推荐加速 LoRA，默认保护工作流的加速槽。没有可信候选就说明原因并开放全部搜索。
5. **保留用户决定权。** 权重优先沿用本人在该底模的设置，再展示有来源的作者建议。普通风格 LoRA 可沿用现有界面初值 `MODEL 0.8 / CLIP 0`，标明是起点。滑块按各自范围处理，支持负值。后续提供固定种子和其他参数的 A/B 试图，明确显示需额外生成几张，确认后才消耗算力。

可选的对话入口支持「帮我找适合当前底模的雨夜胶片风格」。本地 LLM 负责提取关键词和解释真实候选，只能引用候选返回的版本 ID。下载、改参数、换底模和出图仍需用户操作。

## 3. 接入路径

| 层级 | 复用项目现有实现 | 需要增加的部分 |
|---|---|---|
| React 绘图页 | [绘图槽位](../web/src/pages/DrawPage.jsx)、[底模字段](../web/src/workflowModelSwitcher.js)、[提示词去重](../web/src/promptTools.js) | 共用一个搜索抽屉，显示版本、收藏、适配理由和节点状态。工作流缺依赖时也能按文件名打开 |
| 面板与独立 Worker | [Python Studio](../panel/studio.py)、[Cloudflare Studio](../cloudflare/src/standalone/studio.js) | 同一套登录后接口，处理目录查询、文件选择、凭据、下载派发。收藏和来源映射分别存 SQLite 或 D1 |
| GPU 节点 | [异步下载与校验](../model_cache.py)、[下载进度](../web/src/components/NodeDownloadModal.jsx)、[依赖检查](../workflow_support.py) | 增加按摘要识别已有文件和 ComfyUI 可见性检查，按目标节点去重。权重由节点直接下载，无需浏览器或 Worker 中转大文件 |
| 生成与队列 | [请求快照](../web/src/App.jsx)、[槽位转换](../web/src/loraSlots.js)、[网关挂载](../koma_api.py) | 提交前与派单前检查组合，绑定有完整依赖的节点。保存实际文件摘要、版本、顺序、权重，支持复现 |

### Civitai 官方接口

| 用途 | 请求 |
|---|---|
| 关键词和底模搜索 | `GET /api/v1/models?types=LORA&baseModels=MOSS%20Image&query=35mm&nsfw=false&limit=12` |
| 模型页或指定版本 | `GET /api/v1/models/{modelId}`、`GET /api/v1/model-versions/{versionId}` |
| 识别已有文件 | `GET /api/v1/model-versions/by-hash/{sha256}`，批量时可用官方 `POST /api/v1/model-versions/by-hash` |
| 下载确定的文件 | 使用选定版本中对应 `files[].downloadUrl`，保留区分文件的参数，不直接取第一个版本或拼默认下载链接 |

关键词搜索翻页使用 `metadata.nextCursor`，不和 `page` 混用。对公开查询做短时缓存、输入防抖和请求合并。遇到 429 按服务端提示退避，超时保留本地库可用。默认 `nsfw=false`，预览继续检查分级，缺图显示占位。简介转为纯文本，保留作者、原页及许可说明。受限、归档、无下载权限的版本明确说明原因，不绕过授权或自动购买。

### 已实现的站内接口

| 接口 | 行为 |
|---|---|
| `GET /api/studio/loras/search` | 接受关键词、标签、作者、底模、排序和游标，返回精简的版本卡片 |
| `GET /api/studio/loras/search?modelId=…&versionId=…` | 可单独指定模型或版本。粘贴原页链接时只提取可信域名下的数字 ID |
| `GET /api/studio/loras/library`、`PUT /api/studio/loras/library/{versionId}` | 读写版本收藏，不要求 GPU 在线 |
| `POST /api/studio/loras/install` | 收到 `versionId`、`fileId`、`node_id` 后重新查询并核对文件，返回已存在的相对文件名或下载任务 ID |
| `POST /api/studio/loras/check` | 给定工作流、实际覆盖参数和目标节点，返回可挂载位置、缺失文件、无法应用的原因、已安装文件的相对路径 |

安装接口内部复用 GPU `/cache/download`，明确传入 `source=url`、选定文件的 `url`、生成的唯一 `filename`、`target_dir=loras` 和 `sha256`。Civitai 的下载路径常以版本数字结尾，省略 `filename` 会让下载器推断出没有扩展名的文件名。进度和取消复用 `/api/studio/cache/downloads` 与 `/api/studio/cache/downloads/{id}/cancel`。首版推荐排序可以共用前端纯函数，安装和派单校验由服务端执行。

## 4. 加入到生成的关键约束

- **文件与权限。** 仅自动安装已发布、可下载的 LoRA 模型文件，要求 `Model`、`SafeTensor`、`.safetensors` 和完整 SHA-256，拦截扫描异常和超出空间预算的文件。服务端核对版本和文件从属关系，校验 HTTPS 来源与重定向。公开搜索不需要令牌。受限下载按官方授权处理，401 提示配置令牌，403 提示核对访问权限，404 保留原记录并标记失效。
- **凭据。** 个人部署复用 [Python 私有配置](../panel/workflow_library.py) 或 [Worker 加密 KV](../cloudflare/src/standalone/credentials.js)。两端都支持 `PUT /api/workflows/credentials`。控制端只向官方源站发送 Bearer 令牌，GPU 通过核验后的短时地址下载。令牌按部署保存，适合个人或可信环境。
- **校验与复用。** 项目清单和下载元数据只提供期望摘要。节点先核验实际文件，命中则复用现有相对路径。新文件使用 `civ_<versionId>_<fileId>_<摘要前12位>.safetensors` 规避当前按 basename 落盘的重名问题，校验用完整摘要。下载完成后查 ComfyUI `/object_info`，能枚举才标记「本节点可用」。该结果只代表可见性，效果需要实测。
- **添加与切换。** 记录平台、节点实例、工作流哈希、底模和插入位置。下载期间上下文变化只通知已下载。切换后重新检查保留的动态槽位。单一且能识别的 KSampler 分支可自动追加，多采样器或非标准图要求选定已有槽位或明确提示暂不支持。无法接入 CLIP 时明确说明，避免静默忽略。图像网关 `loras[]` 上限 16，按合并后的实际提交项计数，超限在入队前提示。
- **多节点与回退。** 自动调度时先确认下载目标，本次绘图用 `route_requirements.node_id` 固定到该节点。`preferred_models` 只影响排序。派发前若节点重启、缓存清理或文件缺失，提示恢复或重新选择。当前浏览器回退队列不传目标节点，建议仅允许已核验的主引擎直接生成。选了其他节点时保留草稿，等服务端队列恢复。
- **最终工作流与复现。** 网关应用 LoRA 后还会处理 `locked_values`。应按最终生效的工作流检查底模、挂载位置、文件和权重，发现被锁定值覆盖时明确提示。作品用独立记录保存版本和完整摘要，现有 `loras[]` 只传相对文件名、权重、开关和可选的工作流槽位 `node_id`。它与算力路由里的 `node_id` 含义不同。

## 5. 建议交付顺序

| 阶段 | 交付和验收 |
|---|---|
| 第一版 · 绘图工坊 | 两种部署均可关机搜索与收藏，支持中文别名、链接选版和底模推荐。以 MOSS 35mm 验收已装复用，以 Cine35 验收选节点、进度、取消、校验、添加、触发词和真实出图。保留手动槽位 |
| 第二版 · 复用与比较 | 已提前实现按 LoRA 反查工作流。后续考虑按底模保存组合、固定种子对比、从图库还原版本。用户主动选择后按权限持久化到私人 Drive 或 R2 |
| 第三版 · 个性化 | 结合本人标记的好评、收藏和常用组合优化排序，选配对话推荐。视频、特殊采样图按具体工作流增加适配和实测 |

首版上线前，在 Python 与 Worker 使用相同的响应样本测试分页、权限、缺图、同名异版、哈希不符、重复点击、切节点和复杂工作流。至少完成一次真实 GPU 的下载、出图和重启后复查。失败时保留原草稿和已有文件，不显示「已应用」。

官方参考 · [模型搜索](https://developer.civitai.com/site/reference/models) · [版本、文件与哈希](https://developer.civitai.com/site/reference/model-versions) · [认证](https://developer.civitai.com/site/guide/authentication) · [下载说明](https://developer.civitai.com/site/guide/cli#download)
