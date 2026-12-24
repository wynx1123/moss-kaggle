# 项目结构与文档导航

Koma Studio 是一个多部署形态的工作台：共享 Python 运行时服务于自建面板、Docker 和 Colab；Cloudflare Worker 可独立部署；Web 与 Android 客户端位于各自目录。

## 目录地图

| 路径 | 内容 |
|---|---|
| `panel/` | Python 面板、API 路由、图库、工作流、Colab 与 AMD 管理 |
| `web/` | React 前端源码、前端测试与构建配置 |
| `cloudflare/` | 独立 Cloudflare Worker、运行时、部署脚本和测试 |
| `colab/` | Colab 运行时管理、部署工具及独立 LLM Notebook |
| `notebooks/`、`batch/` | 平台启动配置与批处理 Notebook；根目录 `build_batch.py` 生成 Kaggle Notebook |
| `mobile/` | Android / Capacitor 客户端 |
| `scripts/` | 安装、启动、授权、模型下载、诊断和 Notebook 辅助工具 |
| `docker/` | Docker 容器入口和健康检查；构建配置在根目录 `Dockerfile`、`docker-compose.yml` |
| `tests/` | Python 集成与回归测试、共享脚本测试和模拟依赖 |
| `workflows/` | 随项目提供的工作流示例 |
| `examples/` | 示例输入及诊断样例 |
| `third_party/` | 第三方提示词资源 |
| `docs/` | 部署指南、功能说明、验证记录和项目交接材料 |

根目录的 Python 模块是多个部署入口共用的运行时组件：`koma_api.py` 提供 API，`llm_runtime.py` 与 `media_runtime.py` 处理生成运行时，`model_cache.py` 管理模型缓存；`workflow_*.py`、`video_support.py`、`koma_power.py`、`koma_progress.py`、`koma_security.py` 和 `gateway_jobs.py` 承担相应共享能力。

## 常用入口

| 目的 | 入口 |
|---|---|
| 体验分镜、队列与图库 | [离线演示](../README.md#先试离线演示) |
| 参与开发与报告问题 | [贡献指南](../CONTRIBUTING.md)、[安全反馈](../SECURITY.md) |
| 分发与许可 | [MITNC-1.0](../LICENSE)、[第三方声明](THIRD_PARTY_NOTICES.md) |
| 了解项目与选择部署方式 | [根目录 README](../README.md) |
| 自建服务器 | [服务器部署](DEPLOYMENT.md) |
| Docker 部署 | [Docker 指南](DOCKER.md) |
| 独立 Cloudflare 部署 | [Cloudflare 指南](../cloudflare/README.md) |
| Notebook 平台配置 | [Notebook 渠道指南](NOTEBOOK_CHANNELS.md) |
| 工作流与依赖管理 | [工作流指南](WORKFLOWS.md) |
| API 客户端接入 | [API 兼容说明](API_COMPATIBILITY.md) |
| 测试与视觉回归 | [CI 与视觉测试](CI_AND_VISUAL_TESTS.md) |

## `docs/` 内容分类

### 部署和使用

- `DEPLOYMENT.md`、`DOCKER.md`、`NOTEBOOK_CHANNELS.md`：部署与平台连接。
- `AMD_QUICKSTART.md`、`AMD_H3_QUICKSTART.md`：AMD 对话模型和视频工作流的部署。
- `WORKFLOWS.md`、`DATASET.md`、`PROMPT_LIBRARY.md`：工作流、模型数据和提示词资源。
- `API_COMPATIBILITY.md`：客户端 API 与兼容性。
- `THIRD_PARTY_NOTICES.md`：第三方资源声明。

### 开发、验证与交接

- `CI_AND_VISUAL_TESTS.md`：自动化测试和视觉回归说明。
- `HANDOVER_AND_ROADMAP.md`、`IMPLEMENTATION_PROGRESS.md`、`PHASE5_PROGRESS.md`：路线、实现进度和阶段记录。
- `MODEL_DOWNLOAD_DIAGNOSIS.md`、`MODEL_SWITCH_AND_PERSISTENCE_HANDOVER.md`、`QWEN_UNATTENDED.md`：模型部署与持久化排查记录。
- 早期审查与交接材料只保留在开发仓库中，发行包不含这些文件。

### 测量结果和设计材料

- `AMD_QWEN35_BENCHMARK.md`、`AMD_QWEN4_RP_STRATA_BENCHMARK.md`：AMD 模型基准记录。
- `MODEL_DOWNLOAD_*_RETEST.json`、`MODEL_QWEN_AMD_ACCEPTANCE.json`：模型下载复测和验收数据。
- `CIVITAI_LORA_PLAN.md`、`CIVITAI_LORA_DEMO.html`：LoRA 方案与演示。

部署操作优先从对应部署指南进入；进度、交接和测量文件用于补充背景，可能记录特定阶段的状态。新增文档应优先归入上述用途，并从本页或 README 添加入口。
