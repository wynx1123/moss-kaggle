# 本地辅助脚本

从项目根目录运行：

```bash
python scripts/build_prompt_catalog.py
python scripts/fetch_models.py
python scripts/fetch_civitai.py
python scripts/cancel_kernel.py owner/kernel --dry-run
```

`build_prompt_catalog.py` 根据已随项目保存的数据重建提示词库，不联网。两个下载脚本将模型保存到 `dataset/moss-models/`；Civitai 下载使用环境变量 `CIVITAI_TOKEN`。`cancel_kernel.py` 是独立的 Kaggle 排查工具，会读取本地 Kaggle 凭据；面板日常开关机请使用面板按钮。

`legacy/` 保留早期挂载模拟、接口探测、上传轮询与镜像扫描脚本，便于追溯原始排查过程。部分脚本包含当时的会话、SDK 路径或日志路径，使用前需要自行检查参数。这些文件不参与面板服务启动；镜像扫描结果位于 `examples/diagnostics/`。

Kaggle notebook 的构建入口继续位于根目录：`python build_batch.py`。Colab 部署脚本位于 `colab/`。
