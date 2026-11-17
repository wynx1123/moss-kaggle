# MOSS Studio

一个同时支持 **Kaggle 和 Colab** 的 MOSS-Image 生图工作台。写提示词、切换画师串、导入工作流、管理 GPU，再把作品保存在图库中；手机和电脑使用同一套界面。

Cloudflare Workers 提供网页和 API 入口，常驻 Python 控制台负责 GPU 管理与持久数据，ComfyUI 在 Kaggle / Colab GPU 上生成图片。

## 使用入口

| 入口 | Kaggle | Colab |
|---|---|---|
| Cloudflare 工作台 | [打开](https://moss.wynx1123y.cc.cd/moss/) | [打开](https://moss.wynx1123y.cc.cd/moss-colab/) |
| 服务器工作台 | [打开](https://wynx1123.cc.cd/moss/) | [打开](https://wynx1123.cc.cd/moss-colab/) |
| Cloudflare OpenAI Base URL | `https://moss.wynx1123y.cc.cd/moss/v1` | `https://moss.wynx1123y.cc.cd/moss-colab/v1` |
| Cloudflare NovelAI Base URL | `https://moss.wynx1123y.cc.cd/moss` | `https://moss.wynx1123y.cc.cd/moss-colab` |

Cloudflare 配置见 [Cloudflare 部署说明](cloudflare/README.md)。服务器地址同样支持 `/v1` 和 `/ai/generate-image`。登录使用控制台密码；第三方客户端使用 `MOSS_API_KEY`。

## 可以做什么

| 功能 | 说明 |
|---|---|
| 生图 | 正负提示词、尺寸、步数、种子、连续生成、放大和实时采样进度；生成按钮固定在提示词下方 |
| 双 GPU | Kaggle / Colab 同时配置，独立开关机、工作流和运行状态；切换页面不会关闭另一台 |
| 自动开关机 | 点击生成时先开机、空闲关机、启动等待和运行时限；关机等待平台确认 |
| 工作流 | 导入、保存、启用、导出、删除、模型映射及实际内容 hash 验证 |
| 补齐依赖 | 自动安装已识别节点和模型；支持自定义下载地址与私有平台访问令牌 |
| 画师串 | TXT / JSON / 粘贴导入，编辑、选择、停用、导出，保留权重并避免复用时重复追加 |
| 图库 | 跨平台浏览、搜索、收藏、看大图、左右切换、下载及复用参数 |
| 删除作品 | 单张或勾选批量删除，保存删除标记，防止旧缓存重新加入 |
| API | OpenAI 图片接口、NovelAI JSON / ZIP / SSE；网页流式请求断线后不会自动重复提交 |
| Cloudflare | 自动同步全部工作台资源、登录和管理页，提供双平台入口与连接状态页 |

新作品的图片和提示词、尺寸、步数、种子、工作流等参数保存在服务器，GPU 关机后仍可浏览。旧缓存若没有提示词，会显示参数未知。收藏、预设和自定义壁纸等浏览器设置保存在当前域名；服务器图库、画师库和工作流可从两个入口继续使用。

## 日常使用

1. 登录，选择 Kaggle 或 Colab。已开启自动启动时可以直接点击生成。
2. 填写提示词，选择或导入画师串；在工作流卡片确认流程已保存、依赖完整、GPU hash 已验证。
3. 点击提示词下方的生成按钮。首次请求需要加载模型，后续请求可复用缓存。
4. 在作品集中查看图片与参数。勾选作品后点击“删除所选”，或在缩略图 / 大图中单张删除。

“清空记录”只清当前浏览器历史；作品删除会移除服务器图库记录和缓存图片。旧外链 / data 图片只删除当前浏览器记录。

## 部署

### Cloudflare 面板

需要 Node.js 22+、Cloudflare 账户和可访问的 Python 后端。

```powershell
npm --prefix cloudflare ci
npm --prefix cloudflare run check
cd cloudflare
npx wrangler whoami
# 尚未登录时：npx wrangler login
npm run deploy
```

生产配置在 [cloudflare/wrangler.jsonc](cloudflare/wrangler.jsonc)，同时设置 Kaggle 和 Colab 后端。每次构建自动读取 `panel/`，无需维护另一份工作台。完整配置、登录模式、本地运行和验证方式见 [Cloudflare 指南](cloudflare/README.md)。

### Python 控制台与 GPU

- [服务器部署指南](docs/DEPLOYMENT.md)：常驻后端、独立状态、持久图库及更新步骤。
- [Colab 指南](colab/README.md)：本地 CLI、复用已有运行时与服务器自动管理模式。
- [Kaggle 模型数据集](docs/DATASET.md)：模型布局、来源及数据集准备。
- [工作流指南](docs/WORKFLOWS.md)：导入格式、校验、依赖安装、模型映射及 API。

凭据与权重单独配置，不进入源码归档。先部署后端，再让 Cloudflare 指向后端的 HTTPS 控制台地址。

## 项目结构

```text
moss-kaggle/
├── panel/               网页、登录、管理和持久数据接口
├── cloudflare/          Worker、资源同步脚本与边缘入口测试
├── colab/               Colab CLI 部署、模型校验与运行时管理
├── batch/               Kaggle notebook 与元数据
├── docs/                API、部署、工作流、模型和提示词说明
│   └── archive/         历史交接与审查资料
├── scripts/             模型下载、取消 kernel 等命令
│   └── legacy/          保留的早期探测脚本
├── tests/               Python / JavaScript 与真实 HTTP 测试
├── examples/            示例图片、请求及旧诊断结果
├── build_batch.py       重建 Kaggle notebook
├── moss_api.py          ComfyUI 图片网关
├── moss_*.py            安全、进度、电源及模型缓存支持
└── workflow_*.py        工作流解析与依赖安装
```

本地凭据、GPU 权重、缓存图片、验证输出、`node_modules` 和 Cloudflare 构建产物已排除提交。

## 接口与开发

标准图片接口为 `POST /v1/images/generations`；NovelAI 兼容接口为 `POST /ai/generate-image`。访问 CF 或服务器时均使用 `Authorization: Bearer <MOSS_API_KEY>`。`response_format=url` 返回鉴权图片地址，下载时也应携带 API key；管理工作流、画师和图库使用登录会话。

完整字段、错误码、SSE 和兼容范围见 [API 说明](docs/API_COMPATIBILITY.md)，提示词资源见 [提示词库说明](docs/PROMPT_LIBRARY.md)。

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest -q
node --test tests/progress.test.js tests/artists.test.js
npm --prefix cloudflare run check
python build_batch.py
python colab/build_bundle.py
```

大部分测试使用模拟 GPU 和真实本地 HTTP 服务，不需要消耗 Kaggle / Colab 额度；线上生图与开关机另行验证。

## 性能与运行边界

2026-11-17，Colab T4、原六 LoRA 工作流、512×512、8 步：服务器首次请求约 **94 秒**，模型热缓存时实测约 **14–20 秒**。开机、下载约 17 GB 模型、校验和部署另计；其他尺寸与工作流耗时会不同。

GPU 平台仍可能排队、额度不足或提前结束运行时。网页显示实际状态；无法核实时不会把停止请求当成已关机。单实例串行执行，断线后先检查任务与图库再决定是否提交新任务。

第三方模型、节点与资源说明见 [第三方声明](docs/THIRD_PARTY_NOTICES.md)。
