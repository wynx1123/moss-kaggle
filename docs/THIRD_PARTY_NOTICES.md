# 第三方资源与许可

Koma Studio 的原创部分采用 [MIT + NO CLAUDE（MITNC-1.0）](../LICENSE)。下列第三方资源仍适用各自的上游许可，项目许可中的附加限制不适用于这些资源。再分发时请保留相应的版权和许可全文。

## Web 工作台

[锁文件](../web/package-lock.json)固定依赖版本。[Vite 构建配置](../web/vite.config.js)将项目许可和依赖许可写入各个 JavaScript 文件的开头。依赖声明包含包名、版本和对应的 `LICENSE` 全文，许可全文一致的包共用一段声明。独立演示、服务器面板、Docker 镜像和 Cloudflare 静态资源均保留这些注释。

| 依赖 | 用途 | 许可 |
|---|---|---|
| [React、React DOM、Scheduler](https://github.com/facebook/react) | 网页界面与任务调度 | MIT |
| [fflate](https://github.com/101arrowz/fflate) | 解压图片接口返回的 ZIP | MIT |
| [Lucide React](https://github.com/lucide-icons/lucide/blob/0.475.0/LICENSE) | 界面图标 | ISC，含 Feather 贡献的署名与 MIT 说明 |

[Android 图标](../mobile/src/icons.svg)也保留了 Lucide 的许可。视觉回归测试使用 Noto Sans SC 子集，字体来源和制作方式见[测试字体说明](../web/tests/assets/README.md)。仅供测试的字体随附 [SIL OFL 1.1 全文](../web/tests/assets/OFL.txt)，应用构建不包含该字体。

## Android 客户端

移动端使用 [Capacitor Core 和 Android](https://github.com/ionic-team/capacitor)（MIT）及 [tslib](https://github.com/microsoft/tslib)（0BSD）。[移动端构建配置](../mobile/vite.config.js)将项目许可放入 `dist/LICENSE.txt`，将这些依赖的许可放入 `dist/licenses/`，随 Capacitor 同步到应用资源。

## MiniMax H3 工作流

[文生视频工作流](../workflows/minimax-h3-t2v.json)改编自 Comfy Org 的 [video_minimax_h3_t2v.json](https://github.com/Comfy-Org/workflow_templates/blob/9c8a4c6118b70478780197f17be9685503c6d5c5/templates/video_minimax_h3_t2v.json)。Copyright (c) 2023-present Comfy Org。[固定版本的 MIT 许可](https://github.com/Comfy-Org/workflow_templates/blob/9c8a4c6118b70478780197f17be9685503c6d5c5/LICENSE)全文保存在[模板清单](../workflows/minimax-h3-t2v.manifest.json)的 `derived_from.workflow_license_text`。分发工作流时请同时附上这份清单。Web 构建也会在引入模板预设的脚本中保留许可。

模型权重和自定义节点由使用者按需下载。使用或转发前，请分别核对各模型、LoRA 和节点作者的授权条件。

## 离线提示词库

| 来源 | 固定版本与许可 | 复用内容 |
|---|---|---|
| [n714/stable-diffusion-prompt-library-zh_CN](https://github.com/n714/stable-diffusion-prompt-library-zh_CN/tree/31199613c8ed198eb6fa74b20cc63725d568e62f) | [MIT](../third_party/prompts/n714/LICENSE)，Copyright (c) 2023 n714 | 中文分类与英文词条，选取负面、五官、头发、姿势、服装、表情、场景、艺术风格、视角和灯光 YAML |
| [twri/sdxl_prompt_styler](https://github.com/twri/sdxl_prompt_styler/tree/51068179927f79dce14f38c6b1984390ab242be2) | [MIT](../third_party/prompts/twri/LICENSE)，Copyright (c) 2023 twri | `sdxl_styles_sai.json` 和 `sdxl_styles_twri.json` 中的风格模板，支持 `{prompt}` 插值 |

原始数据和许可保存在 [third_party/prompts](../third_party/prompts/)。转换脚本展平 YAML 分类、统一正负提示词字段、生成条目 ID，并为部分风格补充中文名称。依赖额外 embedding 的负面提示词已排除。

[生成的词库](../panel/prompt_catalog.json)在每个词条中保留来源。每个词库包通过 `license_url` 指向固定版本的授权文件，通过 `license_text` 携带本地副本。用户导入的自定义词库不随项目分发。

## 维护与重建

更新第三方资源时，请核对上游版本、署名和许可。更新提示词库时还要同步 [转换脚本](../scripts/build_prompt_catalog.py) 中的固定提交和本页链接。在仓库根目录安装依赖后，可离线重建词库和静态资源。

```bash
python -m pip install -r requirements-dev.txt
npm --prefix web ci
python scripts/build_prompt_catalog.py
python -m pytest -q tests/test_prompts.py
npm --prefix web run build
npm --prefix cloudflare run build
npm --prefix web run build:demo
```
