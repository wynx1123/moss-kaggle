# CI、静态演示与视觉回归

`.github/workflows/ci.yml` 在主分支推送、PR 或手动触发时执行以下门禁：

| 门禁 | 环境 | 内容 |
| --- | --- | --- |
| Python | Ubuntu 24.04 / Windows 2025 × Python 3.11 / 3.12 | 全量 pytest，含真实 OpenAI Python / JavaScript SDK 调用本地 gateway；GPU 上游由测试替身提供 |
| JavaScript | Ubuntu 24.04 / Windows 2025 × Node 22 / 24 | Panel 共享脚本、React 单测与构建、Cloudflare Miniflare、Wrangler dry run |
| 视觉 | Windows 2025 × desktop / mobile | Playwright Chromium 像素比较、离线聊天与视频、ZIP 导出/恢复、托管节点生命周期 |
| 密钥 | Ubuntu 24.04 | Gitleaks 扫描 Git 历史；禁止向 PR 发送评论 |
| 启动器 | Windows / Ubuntu / macOS × Python 3.12 | 首次运行计划 dry run；Unix shell 脚本语法检查 |
| Android | Ubuntu 24.04 / Temurin Java 21 / SDK 35 | Capacitor 同步与 Gradle assembleDebug，上传 debug APK |

Python 使用 `requirements-dev.txt`，并安装 `web` 的开发依赖以运行 JavaScript SDK 测试。测试环境清除代理并设置 `KOMA_DISABLE_QUEUE_WORKER=1`。所有 job 具有只读仓库权限；Pages 发布 job 单独申请部署权限。

## 本地执行

~~~powershell
npm --prefix web ci
npx --prefix web playwright install chromium
npm --prefix web run build:demo
npm --prefix web run test:visual
~~~

测试会启动仅监听 `127.0.0.1:5189` 的静态服务。`demo-dist` 使用浏览器本地 Mock API、内嵌 SVG 和浏览器生成的 WebM，后端与第三方服务均不参与。测试阻止外部 HTTP 请求，并检查请求失败、页面异常和横向溢出。演示状态保存在当前浏览器，演示 ZIP 只用于恢复演示样例；真实跨部署归档由服务器导出。

## 像素基准与审阅

基准位于 `web/tests/e2e/__screenshots__/{desktop,mobile}/`，覆盖绘图、视频、SeedVR2、对话、分镜解析、动态工作流、图库、AB 对比、角色卡、模型/预算/缓存、CU、算力池、托管节点编辑、通知、备份与服务器。屏幕分别为 `1440×1000` 和 `390×844`。Playwright 精确锁定 `1.65.2`，由 lockfile 固定 Chromium revision；时间、语言、时区、缩放、颜色模式、动画与样例数据固定。测试专用 Noto Sans SC 子集字体和 SIL OFL 许可位于 `web/tests/assets`，避免中文字体缺失。测试字体不进入生产包。

`toHaveScreenshot` 实际比较 PNG 像素，允许最多 50 个超过颜色阈值 0.1 的像素变化。基准缺失会使普通测试失败；CI 不执行更新。失败产物包含 expected、actual、diff PNG、HTML 报告与 Playwright trace，Actions 保留 14 天。

确认 UI 变更后，在 Windows、相同 Node / Playwright 版本运行：

~~~powershell
npm --prefix web run build:demo
npm --prefix web run test:visual:update
git diff --stat -- web/tests/e2e/__screenshots__
npm --prefix web run test:visual
~~~

逐张审阅更新的图片后再提交基准。不要在失败 CI 中自动接受新图；若 GitHub runner 首次执行出现系统字体栅格化差异，先比较 diff，再在该 runner 产物与相同环境中人工确认。当前基准于 2026-12-09 在 Windows 本机 Chromium 生成并完成比较；本机会因 `HCS_E_HYPERV_NOT_INSTALLED` 无法启动 Linux 容器，因此未宣称验证 Linux 截图。远端 Actions / Pages 仍须在仓库首次运行确认。

## 验证比较器确实会拒绝变化

~~~powershell
npm --prefix web run test:visual:guard
~~~

该命令只在测试页面将导航背景改为亮粉色，运行一个桌面测试。它要求 Playwright 返回非零、报告像素差异并输出 `*-diff.png`，否则命令自身失败。差异图存于 `output/visual-probe`，不会更新基准或修改生产代码。正常测试不启用该探针。

## 发布静态演示

`.github/workflows/demo-pages.yml` 仅支持手动触发。先在仓库 Settings → Pages 将 Source 设为 GitHub Actions，再运行该 workflow。它构建离线演示，跑完单测和两种屏幕的视觉/交互检查后才上传 `web/demo-dist` 并部署到 Pages。构建使用相对资源地址，可部署到仓库子路径。工作流不会携带服务器凭据，也不会创建 GPU 或发送外部通知。本次开发只提供配置，未触发线上部署。
