# 本地辅助脚本

从项目根目录运行：

```bash
python scripts/build_prompt_catalog.py
python scripts/fetch_models.py
python scripts/fetch_civitai.py
```

`build_prompt_catalog.py` 根据已随项目保存的数据重建提示词库，不联网。两个下载脚本将模型保存到 `dataset/moss-models/`，Civitai 下载使用环境变量 `CIVITAI_TOKEN`。请先核实模型许可与所需磁盘空间。

日常开关机请使用面板按钮并在对应平台确认释放。历史诊断脚本不随发布包分发。

Kaggle notebook 的构建入口继续位于根目录：`python build_batch.py`。Colab 部署脚本位于 `colab/`。
