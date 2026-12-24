# 参与 Koma Studio

欢迎提交能复现的问题、改进文档或贡献代码。先读[项目地图](docs/PROJECT_MAP.md)找到相应模块。提交原创内容前，请确认你有权按本项目的 [MITNC-1.0 许可](LICENSE)提供该内容。引入第三方资源时请保留上游许可、来源和版本。

## 先试一个最小场景

在根目录运行 `npm --prefix web ci` 和 `npm --prefix web run demo`，打开 [本地演示](http://127.0.0.1:5189/)。在创作台解析示例分镜，加入队列，再检查图库。演示使用本地样片，不需要 GPU 和账号。

提交问题时，请说明部署方式、系统、版本、操作步骤、期望结果与实际结果。说明是否能在演示中复现。涉及凭据或私有数据时，请按[安全反馈说明](SECURITY.md)处理。

## 验证改动

使用 Python 3.12 和 Node.js 22 或 24。先在虚拟环境里安装 `requirements-dev.txt`，再分别执行 `npm --prefix web ci` 和 `npm --prefix cloudflare ci`。Python 集成测试会用到 JavaScript SDK。

| 修改范围 | 在根目录运行 |
|---|---|
| 面板、网关、安装和运行时 | `python -m pytest -q` |
| React 工作台 | `npm --prefix web test`、`npm --prefix web run build` |
| Cloudflare 或共用网页 | `npm --prefix cloudflare run check`，包含本地测试和部署预演 |
| 演示或界面 | 按[视觉测试说明](docs/CI_AND_VISUAL_TESTS.md)验证桌面和移动端，检查差异图后再更新基线 |
| Kaggle 内嵌的 Python 模块 | `python build_batch.py`，然后运行 `python -m pytest -q tests/test_batch_runtime.py` |
| Android | 按 [Android 构建指南](mobile/README.md)验证 |

改动前端时，先构建 Web 再同步 Cloudflare。仓库随附预构建前端和 Kaggle Notebook，方便未安装 Node.js 的用户启动。请修改对应源码，检查再生成的文件中没有本机配置。测试时优先使用临时目录、示例账号和模拟服务。

## 提交变更

每个 PR 尽量解决一个问题，写清使用场景和验证结果。界面改动可附脱敏截图。涉及平台开机、费用、存储迁移或默认配置时，请说明影响和兼容方式。无法验证的真实平台行为请单独注明。
