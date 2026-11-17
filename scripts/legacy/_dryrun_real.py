"""Dry-run the mount cell against the REAL Kaggle filenames (Chinese chars stripped)."""
import json
import pathlib
import shutil
import tempfile

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[2]
NB = PROJECT_ROOT / "batch/moss_batch.ipynb"
nb = json.loads(NB.read_text(encoding="utf-8"))
cells = ["".join(c["source"]) for c in nb["cells"] if c["cell_type"] == "code"]
dl = next(c for c in cells if "USED_DATASET" in c)

root = pathlib.Path(tempfile.mkdtemp(prefix="kagglesim_"))
# Kaggle mounts datasets at /kaggle/input/<dataset-name> — WITHOUT the username prefix
SRC = root / "input" / "moss-image-6lora-8step-dmd-models" / "moss-models"
REAL = PROJECT_ROOT / "dataset/moss-models"
# Exact filenames as they came back from the Kaggle API, with real sizes
KAGGLE_FILES = {
    "diffusion_models": [
        ("Moss-pornmasterMoss_v1_int8_convrot.safetensors", 5413723432),   # 大师 stripped
    ],
    "text_encoders": [
        ("qwen3.5_9b_int8_convrot.safetensors", 9748121532),
    ],
    "vae": [
        ("flux2-vae_small.safetensors", 249521340),
    ],
    "loras": [
        (".safetensors", 9371960),                                          # 细节增强 -> ".safetensors"
        ("MOSS_35mm_film_style_v2_000000552.safetensors", 145157248),
        ("MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors", 1585509272),
        ("MOSS_Pretty_AsiaFace_Slider.safetensors", 74400928),
        ("moss_age_silder_rank2.safetensors", 9372000),
        ("moss_anima_pure_text_slider_rank16.safetensors", 74401176),
    ],
}

print("=== simulating Kaggle's sanitized filenames ===")
for sub, files in KAGGLE_FILES.items():
    (SRC / sub).mkdir(parents=True, exist_ok=True)
    for name, size in files:
        p = SRC / sub / name
        # sparse file of the exact byte size (no disk cost)
        with open(p, "wb") as f:
            f.truncate(size)
        print(f"  {sub}/{name}  {size}")

work = root / "working"
(work / "ComfyUI" / "models").mkdir(parents=True, exist_ok=True)

patched = dl.replace("/kaggle/input", (root / "input").as_posix())
patched = "WORK = %r\nCOMFY_DIR = %r\n" % (work.as_posix(), (work / "ComfyUI").as_posix()) + patched
header = 'DATASET_SLUG = "parklijie/moss-image-6lora-8step-dmd-models"\n'
header += 'DATASET_MOUNT = "moss-image-6lora-8step-dmd-models"\n'
header += 'MOSS_LORAS = ["MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors","moss_anima_pure_text_slider_rank16.safetensors","MOSS_35mm_film_style_v2_000000552.safetensors","细节增强.safetensors","moss_age_silder_rank2.safetensors","MOSS_Pretty_AsiaFace_Slider.safetensors"]\n'
header += 'UNET_FILE="Moss-大师pornmasterMoss_v1_int8_convrot.safetensors"\nCLIP_FILE="qwen3.5_9b_int8_convrot.safetensors"\nVAE_FILE="flux2-vae_small.safetensors"\nLORA_FILE="MOSS-Image-Anime-LoRA-ComfyUI.safetensors"\nUPSCALE_MODEL="RealESRGAN_x2plus.pth"\n'
header += (
    "import urllib.request as _u\n"
    "def _fake_urlretrieve(url, dst):\n"
    "    import pathlib as _p; _p.Path(dst).write_bytes(b'x'*4)\n"
    "    print('  [stub] urlretrieve ->', dst)\n"
    "_u.urlretrieve = _fake_urlretrieve\n"
    "import sys as _s, types as _t\n"
    "_m = _t.ModuleType('huggingface_hub')\n"
    "_m.hf_hub_download = lambda **kw: (_ for _ in ()).throw(RuntimeError('offline dry run'))\n"
    "_s.modules['huggingface_hub'] = _m\n"
)

print("\n=== running mount cell ===")
try:
    exec(compile(header + patched, "download_cell", "exec"), {"__name__": "__main__"})
except Exception as e:
    import traceback
    traceback.print_exc()

MODELS = work / "ComfyUI" / "models"
EXPECT_MOSS = {
    "MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors",
    "moss_anima_pure_text_slider_rank16.safetensors",
    "MOSS_35mm_film_style_v2_000000552.safetensors",
    "细节增强.safetensors",
    "moss_age_silder_rank2.safetensors",
    "MOSS_Pretty_AsiaFace_Slider.safetensors",
}
print("\n=== 工作流需要的文件名是否全部就位 ===")
ok = True
for label, rel in [
    ("UNET 主模型", f"diffusion_models/Moss-大师pornmasterMoss_v1_int8_convrot.safetensors"),
    ("CLIP", "text_encoders/qwen3.5_9b_int8_convrot.safetensors"),
    ("VAE", "vae/flux2-vae_small.safetensors"),
]:
    p = MODELS / rel
    good = p.exists() and p.stat().st_size > 0
    ok &= good
    print(f"  {'OK  ' if good else 'FAIL'} {label}: {rel}")
for n in sorted(EXPECT_MOSS):
    p = MODELS / "loras" / "moss" / n
    good = p.exists() and p.stat().st_size > 0
    ok &= good
    print(f"  {'OK  ' if good else 'FAIL'} loras/moss/{n}")

print(f"\n{'ALL GREEN' if ok else 'PROBLEMS FOUND'}")
shutil.rmtree(root, ignore_errors=True)
