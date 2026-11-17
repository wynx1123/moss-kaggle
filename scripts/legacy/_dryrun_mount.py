"""Dry-run the notebook's dataset-mount cell against a fake /kaggle/input tree.

Finds bugs without burning a Kaggle GPU run.
"""
import pathlib
import re
import shutil
import sys
import tempfile

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[2]
NB = PROJECT_ROOT / "batch/moss_batch.ipynb"
import json

nb = json.loads(NB.read_text(encoding="utf-8"))
cells = ["".join(c["source"]) for c in nb["cells"] if c["cell_type"] == "code"]
dl = next(c for c in cells if "USED_DATASET" in c)

# Fake a Kaggle sandbox: /kaggle/input/<slug>/moss-models + a writable working dir
root = pathlib.Path(tempfile.mkdtemp(prefix="kagglesim_"))
SRC = root / "input" / "parklijie" / "moss-image-6lora-8step-dmd-models" / "moss-models"
REAL = PROJECT_ROOT / "dataset/moss-models"
for sub in ("diffusion_models", "text_encoders", "vae", "loras"):
    (SRC / sub).mkdir(parents=True, exist_ok=True)
    for f in (REAL / sub).iterdir():
        if f.is_file():
            (SRC / sub / f.name).write_bytes(b"x" * 4)   # tiny stand-ins

work = root / "working"
(work / "ComfyUI" / "models").mkdir(parents=True, exist_ok=True)

# Rewrite absolute Kaggle paths in the cell to our sandbox, and skip RealESRGAN download
patched = dl.replace("/kaggle/input", (root / "input").as_posix())
patched = "WORK = %r\nCOMFY_DIR = %r\n" % (work.as_posix(), (work / "ComfyUI").as_posix()) + patched
# constants the cell expects from the config cell
header = 'DATASET_SLUG = "parklijie/moss-image-6lora-8step-dmd-models"\n'
header += 'MOSS_LORAS = ["MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors","moss_anima_pure_text_slider_rank16.safetensors","MOSS_35mm_film_style_v2_000000552.safetensors","细节增强.safetensors","moss_age_silder_rank2.safetensors","MOSS_Pretty_AsiaFace_Slider.safetensors"]\n'
header += 'UNET_FILE="Moss-大师pornmasterMoss_v1_int8_convrot.safetensors"\nCLIP_FILE="qwen3.5_9b_int8_convrot.safetensors"\nVAE_FILE="flux2-vae_small.safetensors"\nLORA_FILE="MOSS-Image-Anime-LoRA-ComfyUI.safetensors"\nUPSCALE_MODEL="RealESRGAN_x2plus.pth"\n'
# stub the RealESRGAN network fetch so the dry run stays offline
header += (
    "import urllib.request as _u\n"
    "def _fake_urlretrieve(url, dst):\n"
    "    import pathlib as _p; _p.Path(dst).write_bytes(b'x'*4)\n"
    "    print('  [stub] urlretrieve ->', dst)\n"
    "_u.urlretrieve = _fake_urlretrieve\n"
)
# stub huggingface_hub so the fallback branch can't abort before section 4
header += (
    "import sys as _s, types as _t\n"
    "_m = _t.ModuleType('huggingface_hub')\n"
    "def _fake_hf(**kw):\n"
    "    raise RuntimeError('offline dry run')\n"
    "_m.hf_hub_download = _fake_hf\n"
    "_s.modules['huggingface_hub'] = _m\n"
)

print("=" * 60)
try:
    exec(compile(header + patched, "download_cell", "exec"), {"__name__": "__main__"})
except SystemExit as e:
    print("SystemExit:", e)
except Exception as e:
    import traceback
    traceback.print_exc()
    print("!!! CELL FAILED:", e)

print("=" * 60)
MODELS = work / "ComfyUI" / "models"
print("\n--- resulting tree ---")
ok = True
for sub in ("diffusion_models", "text_encoders", "vae", "loras", "loras/moss"):
    d = MODELS / sub
    if not d.is_dir():
        print(f"  MISSING DIR {sub}")
        ok = False
        continue
    for f in sorted(d.iterdir()):
        tag = "symlink" if f.is_symlink() else ("hardlink" if f.stat().st_nlink > 1 else "file")
        print(f"  {sub}/{f.name}  [{tag}]")

print("\n--- assertions ---")
expect_moss = {
    "MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors",
    "moss_anima_pure_text_slider_rank16.safetensors",
    "MOSS_35mm_film_style_v2_000000552.safetensors",
    "细节增强.safetensors",
    "moss_age_silder_rank2.safetensors",
    "MOSS_Pretty_AsiaFace_Slider.safetensors",
}
moss_dir = MODELS / "loras" / "moss"
got_moss = {f.name for f in moss_dir.iterdir()} if moss_dir.is_dir() else set()
print(f"  loras/moss: {len(got_moss)}/6 ->", "OK" if got_moss == expect_moss else f"MISMATCH {got_moss ^ expect_moss}")

checks = [
    ("主模型", MODELS / "diffusion_models" / "Moss-大师pornmasterMoss_v1_int8_convrot.safetensors"),
    ("CLIP", MODELS / "text_encoders" / "qwen3.5_9b_int8_convrot.safetensors"),
    ("VAE", MODELS / "vae" / "flux2-vae_small.safetensors"),
    ("放大模型", MODELS / "upscale_models" / "RealESRGAN_x2plus.pth"),
]
for label, p in checks:
    print(f"  {label}: {'OK' if p.exists() else 'FAIL'}")

# 工作流里 "moss\\xxx.safetensors" 解析后必须存在
print("\n--- 用户工作流 6 个 LoRA 路径解析（moss\\xxx -> loras/moss/xxx） ---")
for n in sorted(expect_moss):
    p = MODELS / "loras" / "moss" / n
    print(f"  {'OK ' if p.exists() else 'MISS'} loras/moss/{n}")

shutil.rmtree(root, ignore_errors=True)
