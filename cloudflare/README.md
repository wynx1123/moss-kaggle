# MOSS Studio · Cloudflare 面板

Cloudflare Workers 托管完整工作台、登录页、管理页和连接状态页，代理到 Kaggle / Colab 两个 Python 控制台。生图、开关机、工作流、自动补齐节点与模型、画师库、图库及删除功能均可从 Cloudflare 入口使用。

线上入口：[Kaggle 工作台](https://moss.wynx1123y.cc.cd/moss/) · [Colab 工作台](https://moss.wynx1123y.cc.cd/moss-colab/)。登录使用现有控制台密码。

常驻服务器保存共享 SQLite 图库与画师库、各平台工作流及电源状态；ComfyUI 在 GPU 上执行生成。Cloudflare 无需保存 Kaggle、Google 凭据、控制台密码或网关密钥。

## 功能与路径

| 路径 | 功能 |
|---|---|
| `/moss/` | Kaggle 工作台 |
| `/moss-colab/` | Colab 工作台 |
| 各入口的 `admin` | 设置、独立开关机、依赖访问凭据、GPU 状态 |
| 各入口的 `cloudflare` | 构建指纹、同步文件、后端连接状态和延迟 |
| 各入口的 `v1/images/generations` | OpenAI 图片 API |
| 各入口的 `ai/generate-image` | NovelAI 图片 API，支持 JSON / ZIP / SSE |

每次构建自动读取 `../panel/` 的 HTML、CSS、JavaScript 和壁纸，共用原工作台实现。画师串导入、工作流保存/验证/安装、参数复用、图库搜索/收藏/下载/单删/跨平台批量删除均同步。构建指纹统一更新资源版本，登录与管理接口不被缓存。

新图片经各自 Python 控制台的鉴权缓存返回；JSON 和逐事件 SSE 中的图片地址及图库平台前缀会改写到当前 Cloudflare 域名。已保存的作品在 GPU 关机后仍可浏览。

## 本地运行

需要 Node.js 22+、Python 3.12+ 和已启动的 Python 控制台。

```powershell
cd cloudflare
npm ci
Copy-Item .dev.vars.example .dev.vars
npm run dev
```

默认打开 `http://localhost:8787/moss/`。本地双控制台配置：

```dotenv
MOSS_BACKEND_URL="http://127.0.0.1:25678"
MOSS_PUBLIC_BASE_PATH="/moss"
MOSS_COLAB_BACKEND_URL="http://127.0.0.1:25679"
MOSS_COLAB_PUBLIC_BASE_PATH="/moss-colab"
MOSS_SHARED_SESSION="true"
```

`.dev.vars` 覆盖生产 vars，只用于本地开发且已排除提交。仅测试一个后端时也应移除配置中的第二个后端。

`MOSS_BACKEND_URL` / `MOSS_COLAB_BACKEND_URL` 必须指向 **Python 控制台**，包含其 Nginx 前缀。生产使用 HTTPS，例如 `https://wynx1123.cc.cd/moss` 和 `https://wynx1123.cc.cd/moss-colab`。GPU 临时隧道地址不能代替控制台地址；避免把后端地址配置为 Worker 自身。

## 登录与双平台兼容

生产配置 `MOSS_SHARED_SESSION="true"`：两个后端共享密码和 `MOSS_SECRET`，一次登录即可切换平台、读取两个平台的缓存图片并进行跨平台删除。Cookie 使用 `Path=/`，退出会移除共同会话。

不同会话签名的后端可设置 `MOSS_SHARED_SESSION="false"`，分别在各入口登录；Cookie 保持独立路径。需要浏览另一个平台的受保护图片时，也需先登录该入口。无效会话、匿名用户和 API key 均不能操作管理接口。

第三方生图客户端使用现有 `MOSS_API_KEY`；API 返回的 PNG 地址下载时也携带同一个 Bearer key。浏览器登录会话和第三方客户端权限保持后端定义的范围。

## 部署与更新

先按 [服务器部署指南](../docs/DEPLOYMENT.md) 配置两个后端，核对 [wrangler.jsonc](wrangler.jsonc) 中的 URL 与公开路径。

```powershell
npm run check
npx wrangler whoami
# 尚未登录时：npx wrangler login
npm run deploy
```

生产配置绑定 `moss.wynx1123y.cc.cd`，根路径跳转到 `/moss/`。不需要创建 D1、KV 或 R2。部署到自己的账户时，将 `routes` 中的域名改为自己在 Cloudflare 管理的域名；也可移除 `routes`，启用 `workers_dev`。使用与 Python 后端不同的域名。

界面更新后重新部署 Worker；Python 代码更新也需同步部署服务器。两个平台可同时配置，切换页面不会关闭另一台 GPU，运行时和工作流状态相互独立。

## 可选：Cloudflare Access 后端

如后端已启用 Access，可创建对应 Service Token，并设置 Worker secrets：

```powershell
npx wrangler secret put MOSS_BACKEND_ACCESS_CLIENT_ID
npx wrangler secret put MOSS_BACKEND_ACCESS_CLIENT_SECRET
```

Worker 仅在访问后端时附加这些头，不返回到浏览器；浏览器提交的同名 Access 头和转发头被忽略。依赖下载平台的访问令牌继续通过管理页保存到服务器私有文件。

## 验证

```powershell
npm run check
```

检查包含资产构建、Worker 单元测试、真实 Wrangler + 两个真实 Python 控制台的 HTTP 集成，以及实际部署 dry-run。GPU 边界使用模拟服务，测试无需申请 GPU。

联调覆盖共同/独立登录、跨站写入保护、会话与 Cookie、画师导入/编辑/冲突/删除、工作流上传/导出/检查/映射/来源/安装/启用/删除、离线共享图库与跨平台删除、图片鉴权、OpenAI URL/base64、NovelAI ZIP 和立即可读的流式结果。

生成和开关机写操作只转发一次；断线不会自动重新提交。客户端可以停止等待，已经被 GPU 接受的任务由原网关继续收尾；本地 Wrangler 的立即断开上游行为不作为取消任务保证。后端不可达时返回 502，写操作提示结果尚未确认，应先检查任务与图库。

Cloudflare 与原后端代理的请求时限仍然生效，网页使用已有 SSE 心跳与进度接口。首次 GPU 请求还包含模型加载时间。

新域名的浏览器预设、收藏、自定义壁纸和旧本地历史独立于 VPS 域名。服务器保存的图库、画师库和各平台工作流可以继续使用。登录限流沿用后端代理信任策略；部署后可从日志核对来源识别。
