# MOSS 6LoRA 8步DMD 模型数据集

把用户工作流 `MOSS_6LoRA_8步DMD_推荐组合.json` 需要的全部 9 个模型固化到 Kaggle 私有数据集，
**开关机不丢，开机秒级挂载，不再重新下载 16GB**。

```
数据集示例（将 example 替换为自己的 Kaggle 用户名）: https://www.kaggle.com/datasets/example/moss-image-6lora-8step-dmd-models
挂载点: /kaggle/input/moss-image-6lora-8step-dmd-models/moss-models/
```

## 内容（9 个文件 / 16.12 GB）

| 类型 | 文件名 | 大小 | 来源 |
|---|---|---|---|
| UNET | `Moss-大师pornmasterMoss_v1_int8_convrot.safetensors` | 5.04 GB | Civitai 3413227 |
| CLIP | `qwen3.5_9b_int8_convrot.safetensors` | 9.08 GB | HF Comfy-Org/MOSS-Image |
| VAE | `flux2-vae_small.safetensors` | 0.23 GB | HF Comfy-Org/MOSS-Image |
| LoRA① | `MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors` | 1.48 GB | Civitai 3422966 |
| LoRA② | `moss_anima_pure_text_slider_rank16.safetensors` | 0.07 GB | Civitai 3414043 |
| LoRA③ | `MOSS_35mm_film_style_v2_000000552.safetensors` | 0.14 GB | Civitai 3449403 |
| LoRA④ | `细节增强.safetensors` | 0.01 GB | Civitai 3412961 |
| LoRA⑤ | `moss_age_silder_rank2.safetensors` | 0.01 GB | Civitai 3414383 |
| LoRA⑥ | `MOSS_Pretty_AsiaFace_Slider.safetensors` | 0.07 GB | Civitai 3467697 |

全部文件下载后 **SHA256 与发布方清单逐一比对通过**。

### 两处文件名差异（不要改）

1. **`细节增强.safetensors`** 在 Civitai 上叫 `moss_context_detaile_tweaker_20261018_rank2.safetensors`
   （作者拼写 `detaile` 少个 i）。这里按工作流里的名字存放，所以不用改 JSON。
2. **LoRA⑤ 原名就是 `moss_age_silder_rank2`**（`slider` 拼成了 `silder`），不是笔误，照抄即可。

## 在 notebook 里用

> **两个实测踩到的坑（2026-11-15）**
>
> **① 挂载路径不带用户名。** Kaggle 把数据集挂到 `/kaggle/input/<数据集名>/`，
> 而不是 `/kaggle/input/用户名/数据集名/`。写错会静默走联网下载分支，白下 16GB。
> ```python
> # 对
> DS = pathlib.Path("/kaggle/input/moss-image-6lora-8step-dmd-models")
> # 错（会 MISSING）
> DS = pathlib.Path("/kaggle/input/example/moss-image-6lora-8step-dmd-models")
> ```
> 代码里 `DATASET_SLUG`（带用户名，给 metadata 用）和 `DATASET_MOUNT`（不带用户名，给路径用）
> 是两个变量，别混用。
>
> **② 网页端上传会剥离文件名的中文。** 实测两个文件被改名（内容完好，字节数一致）：
>
> | 原名 | Kaggle 上变成 |
> |---|---|
> | `Moss-大师pornmasterMoss_v1_int8_convrot.safetensors` | `Moss-pornmasterMoss_v1_int8_convrot.safetensors` |
> | `细节增强.safetensors` | `.safetensors` |
>
> 注意第二个变成了**纯扩展名**（隐藏文件）。notebook 里的 `# ---------- 1b.` 段
> 按**字节大小**匹配自动还原正确文件名，所以不用重新上传。

数据集是**只读**挂载，用符号链接指进 ComfyUI，不占额外磁盘：

```python
import pathlib
SRC = pathlib.Path("/kaggle/input/moss-image-6lora-8step-dmd-models/moss-models")
MODELS = pathlib.Path("/kaggle/working/ComfyUI/models")

for sub in ("diffusion_models", "text_encoders", "vae", "loras"):
    (MODELS / sub).mkdir(parents=True, exist_ok=True)
    for f in (SRC / sub).iterdir():
        dst = MODELS / sub / f.name
        if not dst.exists():
            dst.symlink_to(f)
```

### ⚠️ LoRA 必须再放一份到 `loras/moss/`

用户工作流里写的是 `moss\MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors`（Windows 反斜杠）。
ComfyUI 会把反斜杠当目录分隔符，所以在 Linux 上必须存在 `models/loras/moss/xxx.safetensors`：

```python
import os, shutil
for f in (SRC / "loras").iterdir():
    dst = MODELS / "loras" / "moss" / f.name
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists():
        try:
            os.link(f, dst)          # 同文件系统用硬链接
        except OSError:
            shutil.copy2(f, dst)     # 只读挂载跨盘时退回复制
```

`koma_api.py` 里已经加了 `_fix_model_paths()`，会把上传工作流里的 `\` 自动换成 `/`，
所以走控制台导入的工作流无需手工改。**只有直接丢给 ComfyUI 原生界面时才需要上面的 `loras/moss/` 副本。**

## 主模型说明

工作流要的 `Moss-大师pornmasterMoss_v1_int8_convrot.safetensors` 是作者 `iamddtla` 的
「PornMaster 色情大師 Moss」SFT_V1 版本，**Civitai 已改为必须登录才能下载**（匿名返回 401）。

本数据集里放的是**原版文件**（用 Civitai API token 下载，SHA256 `1FEF4582C4D0…` 与官方清单一致）。

免登录替代品（效果接近，NSFW 能力弱一些）：

```
https://huggingface.co/Comfy-Org/MOSS-Image/resolve/main/diffusion_models/moss_image_sft_int8_convrot.safetensors
https://huggingface.co/KZZrin/PornMasterMoss/resolve/main/PornMaster_Moss_MIX_V2_int8_convrot.safetensors
```

## 重建 / 增补文件

```powershell
cd C:\projects\moss-kaggle
$env:PYTHONUTF8='1'
$env:CIVITAI_TOKEN='<你的 token>'

python scripts/fetch_models.py            # 从 HF 镜像拉 CLIP/VAE/6个LoRA（免登录）
python scripts/fetch_civitai.py           # 从 Civitai 拉主模型（需 token），带 SHA256 校验
```

上传：**用网页端** https://www.kaggle.com/datasets?new=true → 拖入 `dataset\moss-models` 文件夹。

### 为什么不用 CLI 上传

`kaggle datasets create -p . --dir-mode tar` 会把整个目录打成**一个 16GB 的 tar 再单连接上传**。
实测经代理的长连接中途断流后，CLI 会**从头重传**，形成死循环：

```
tar 实际大小       16.12 GB
进程累计读盘       42+ GB    (= 2.5 遍，重传证据)
进度条数值         26.7 GB   (> tar 总大小，只可能是重试累加)
耗时               82 分钟仍未成功
Kaggle 侧          datasets list --mine 查不到该数据集
```

同时那个 4 字节的探针数据集**秒传成功**，证明认证与通道都正常 —— 问题只出在单文件过大。

网页端上传是**逐文件**传输，每个文件独立重试，稳得多。

### CLI 的其他已知问题

- `kaggle datasets files <ref>` 和 `datasets list` 在 CLI 1.8.4 下对新 API 返回
  `403 Forbidden`（`api.kaggle.com/v1/datasets.DatasetApiService`）。
  这是版本问题，不是权限问题 —— 小数据集创建/列表都正常。
- 要看已上传数据集的文件清单，用 `python -m kaggle.cli datasets files <用户名>/<数据集名>`；
  若返回 403，改用网页端查看。

## 6 个 LoRA 的来源镜像

Civitai 现在所有直链都要登录，但这些 LoRA 在 HF 有人做了完整存档，**匿名可下且哈希一致**：

```
https://huggingface.co/mossloras/moss-image-lora-archive
路径格式: {日期}/MOSS-Image/{modelId}_{slug}/{versionId}/{文件名}
```

主模型不在这个镜像里（该仓库只收 LoRA），所以必须走 Civitai token。
