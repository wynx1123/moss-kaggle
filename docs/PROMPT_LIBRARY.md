# 动漫提示词与画面风格库

首页提示词下方的「动漫词条 / 画面风格库」提供 954 个随项目分发的词条和风格模板，不需要 GPU 或额外插件，也不会在使用时从 GitHub 下载数据。

[服务器部署](DEPLOYMENT.md) 与 [独立 Cloudflare 部署](../cloudflare/README.md) 使用同一份词库与导入格式。打开自己的控制台地址即可使用，默认平台入口为 `/moss/` 和 `/moss-colab/`。

- 搜索中文名称、英文提示词或分类；可切换词库、分类，翻页浏览。
- 「插入正向词」「插入负面词」追加到对应输入；重复插入同一个单词条时去重，不拆散带括号的组合提示词。
- 「应用风格模板」用当前正向描述替换 `{prompt}`，同时追加该模板的负面词。原始风格主要面向 SDXL，MOSS 或其他微调模型可以使用这些描述，但效果需要自行调试。
- 「撤销上次插入」恢复最近一次插入前的正向、负向内容。插入后仍可直接编辑。
- 点星标收藏，勾选「只看收藏」筛选。收藏和自定义词库保存在当前浏览器，换设备时可导出、导入自定义库。

来源为 n714 中文词库与 SDXL Prompt Styler，固定版本和原始 MIT 许可见 [第三方说明](THIRD_PARTY_NOTICES.md)。页面显示来源与授权链接。

## 导入自己的库

支持 SDXL Prompt Styler 风格 JSON 数组：

```json
[
  {
    "name": "我的水彩风格",
    "prompt": "watercolor illustration of {prompt}, soft pastel colors",
    "negative_prompt": "blurry, watermark"
  }
]
```

也支持带来源和分类的标准词库包：

```json
{
  "format": "moss-prompts/v1",
  "name": "我的动漫词库",
  "url": "https://example.com/my-library",
  "license": "MIT",
  "author": "作者名",
  "entries": [
    {"name": "银发", "category": "头发", "prompt": "silver hair"},
    {"name": "避免模糊", "category": "负面", "negative_prompt": "blurry"},
    {
      "name": "动漫关键帧",
      "category": "画面风格",
      "kind": "style",
      "prompt": "anime key visual of {prompt}, vibrant colors",
      "negative_prompt": "photorealistic"
    }
  ]
}
```

同样支持导出的 `packs` / `entries` 包，可保留多个来源。自定义库最多 5000 条、单次上传文件最多 2 MB；只有 JSON 数据，不执行脚本，不自动访问其中的链接。重复导入按内容合并。删除前可点「导出自定义库」备份。

## 画师串与词库的区别

「画师串」支持 TXT、JSON 和粘贴导入，可保留组合权重并自由切换当前画师。它保存在服务器 SQLite 或独立 Cloudflare 的 D1，同一部署的 Kaggle 与 Colab 共用；另一套部署需要单独导入。上面的动漫词条自定义库和收藏仍保存在当前浏览器，需要通过导出迁移设备。画师串的选择在生成时追加到正向提示词，不下载模型或 LoRA。

## 部署与构建

服务器需要同时部署 `panel/prompt_library.js` 和 `panel/prompt_catalog.json`；平铺部署时与 `panel.py`、`index.html` 放在同一目录。独立 Cloudflare 的 `npm run build` 自动把脚本与词库复制到 ASSETS。两种部署都提供登录后的 `/prompt-library.js` 和 `/api/prompt-library`；客户端生图 Bearer 不开放词库管理。

维护者运行 `python scripts/build_prompt_catalog.py`，即可从固定的本地第三方源文件重建词库，不影响 notebook 或模型下载。PyYAML 仅为构建依赖，不是控制台运行依赖。
