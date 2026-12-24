"""Download all MOSS workflow models into a ComfyUI-shaped dataset folder.

Anonymous sources only (HF). Resumable, multi-threaded, verifies size.
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import os
import pathlib
import sys
import time
import urllib.request
PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
from download_utils import download

ROOT = PROJECT_ROOT / "dataset" / "moss-models"
MIRROR = "https://huggingface.co/mossloras/moss-image-lora-archive/resolve/main/"
COMFY = "https://huggingface.co/Comfy-Org/MOSS-Image/resolve/main/"

# (url, relative dest, expected bytes or 0)
JOBS: list[tuple[str, str, int]] = [
    # text encoder (9.08 GB)
    (COMFY + "text_encoders/qwen3.5_9b_int8_convrot.safetensors",
     "text_encoders/qwen3.5_9b_int8_convrot.safetensors", 9_749_000_000),
    # vae (238 MB)
    (COMFY + "vae/flux2-vae_small.safetensors",
     "vae/flux2-vae_small.safetensors", 249_500_000),
    # LoRA 1
    (MIRROR + "2026-10-22/MOSS-Image/3015496_MOSS-DMD-8-Step---QKV-Forge-Neo-Fix/3422966/MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors",
     "loras/MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors", 0),
    # LoRA 2
    (MIRROR + "2026-10-18/MOSS-Image/3008688_Moss-Quality-Enhance-Textslider/3414043/moss_anima_pure_text_slider_rank16.safetensors",
     "loras/moss_anima_pure_text_slider_rank16.safetensors", 0),
    # LoRA 3
    (MIRROR + "2026-11-03/MOSS-Image/3035672_MOSS-35mm/3449403/MOSS_35mm_film_style_v2_000000552.safetensors",
     "loras/MOSS_35mm_film_style_v2_000000552.safetensors", 0),
    # LoRA 4  -> shipped under the name the workflow expects (细节增强)
    (MIRROR + "2026-10-18/MOSS-Image/3007815_Moss-detail-tweaker/3412961/moss_context_detaile_tweaker_20261018_rank2.safetensors",
     "loras/细节增强.safetensors", 0),
    # LoRA 5
    (MIRROR + "2026-10-18/MOSS-Image/3008912_Moss-base-age-slider/3414383/moss_age_silder_rank2.safetensors",
     "loras/moss_age_silder_rank2.safetensors", 0),
    # LoRA 6
    (MIRROR + "2026-11-13/MOSS-Image/3049507_MOSS_Pretty_AsiaFace_Slider/3467697/MOSS_Pretty_AsiaFace_Slider.safetensors",
     "loras/MOSS_Pretty_AsiaFace_Slider.safetensors", 0),
]


def remote_size(url: str) -> int:
    req = urllib.request.Request(url, method="HEAD")
    with urllib.request.urlopen(req, timeout=60) as r:
        return int(r.headers.get("Content-Length") or 0)


def get(url: str, dest: pathlib.Path) -> str:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tag = dest.name
    try:
        total = remote_size(url)
    except Exception as e:
        return f"FAIL {tag}: head {e}"
    if dest.exists() and total and dest.stat().st_size == total:
        return f"SKIP {tag} ({total/1e9:.2f} GB already complete)"
    t0 = time.time()
    try:
        download(url, dest, total, headers={"User-Agent": "Mozilla/5.0"})
    except Exception as e:
        return f"FAIL {tag}: {e}"
    size = dest.stat().st_size
    dt = max(time.time() - t0, 0.001)
    return f"OK   {tag}  {size/1e9:.2f} GB  {dt/60:.1f} min  {size/dt/1e6:.1f} MB/s"


def main() -> None:
    only = sys.argv[1:] or None
    jobs = [j for j in JOBS if not only or any(o in j[1] for o in only)]
    print(f"{len(jobs)} job(s)\n", flush=True)
    with cf.ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(get, u, ROOT / d): d for u, d, _ in jobs}
        for f in cf.as_completed(futs):
            print(f.result(), flush=True)
    print("\n--- inventory ---")
    for p in sorted(ROOT.rglob("*")):
        if p.is_file():
            print(f"  {p.stat().st_size/1e9:7.2f} GB  {p.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
