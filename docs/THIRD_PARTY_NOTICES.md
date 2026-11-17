# 第三方提示词数据与许可

提示词库用于当前 FastAPI / 原生 JavaScript 生图面板，提供中文词条检索、提示词插入和 `{prompt}` 风格模板。复用的是数据，不依赖第三方插件运行，也不导入第三方界面代码。

## 已采用的来源

| 来源 | Stars / Forks（2026-11-15） | 许可 / 最近推送 | 复用内容 |
|---|---|---|---|
| [n714/stable-diffusion-prompt-library-zh_CN](https://github.com/n714/stable-diffusion-prompt-library-zh_CN) | 12 / 1 | MIT / 2024-01-24 | 中文分类与英文词条；选取负面、五官、头发、姿势、服装、表情、场景、艺术风格、视角和灯光 YAML |
| [twri/sdxl_prompt_styler](https://github.com/twri/sdxl_prompt_styler) | 916 / 80 | MIT / 2024-05-22 | Python / ComfyUI 节点项目的 `sdxl_styles_sai.json`、`sdxl_styles_twri.json` 风格数据；兼容 `{prompt}` 插值 |

选择依据：用 GitHub 的 prompt library / anime tags / SDXL styles 查询发现候选，再读取仓库元数据、LICENSE、README 和实际数据格式。这两套数据直接适配“中文标签 + 英文提示词”和“包裹当前描述的风格模板”，转换成本低；仓库更新时间较早，因此固定版本，后续更新需要重新核对数据和许可。

另检查了 [siamiko/anime-prompt-studio](https://github.com/siamiko/anime-prompt-studio)（HTML、MIT、0 Stars / 0 Forks、最近推送 2026-03-26）；其主要是完整界面，项目不需要引入另一套 UI，未采用。未验证其演示站点。

## 固定版本与原始授权文件

- n714：`31199613c8ed198eb6fa74b20cc63725d568e62f`，Copyright (c) 2023 n714。原始全文保存在 [third_party/prompts/n714/LICENSE](../third_party/prompts/n714/LICENSE)。[固定版本许可](https://github.com/n714/stable-diffusion-prompt-library-zh_CN/blob/31199613c8ed198eb6fa74b20cc63725d568e62f/LICENSE)。
- twri：`51068179927f79dce14f38c6b1984390ab242be2`，Copyright (c) 2023 twri。原始全文保存在 [third_party/prompts/twri/LICENSE](../third_party/prompts/twri/LICENSE)。[固定版本许可](https://github.com/twri/sdxl_prompt_styler/blob/51068179927f79dce14f38c6b1984390ab242be2/LICENSE)。

原始数据保存在 `third_party/prompts/`，打包到 GitHub 或分发项目时保留这些 LICENSE 和本文件。`panel/prompt_catalog.json` 的每个词条保留来源，页面展示词库与许可链接。

本地转换：展平 YAML 分类；标准化正向 / 负向输入；为条目生成 ID；给部分常用英文风格增加中文名称。未复制图片或原界面；负面提示词中要求额外 embedding 的条目未纳入通用词条库。词库效果仍由用户选择的模型和工作流决定。

重建（不联网）：

```bash
python -m pip install -r requirements-dev.txt
python scripts/build_prompt_catalog.py
```

仅构建时需要 PyYAML，控制台运行时只读取生成的 JSON。更新来源时应先更新原始数据、许可证和固定 commit，再重建并执行测试。

## 用户导入

用户可在页面导入自己的 JSON 词库。导入数据、收藏保存在当前浏览器；导出的自定义库包含提供的来源与许可字段。未提供许可时显示“未提供”。这些数据不会自动加入项目分发的第三方目录。
