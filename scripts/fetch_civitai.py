"""Download the Civitai-only assets (authenticated) with resume + SHA256 verify."""
from __future__ import annotations

import concurrent.futures as cf
import hashlib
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
TOKEN = os.environ.get("CIVITAI_TOKEN", "")
UA = {"User-Agent": "Mozilla/5.0"}

# versionId -> (relative dest, civitai model name)
JOBS = {
    3413227: ("diffusion_models/Moss-大师pornmasterMoss_v1_int8_convrot.safetensors",
              "PornMaster_Moss_SFT_V1_int8_convrot.safetensors"),
    3422966: ("loras/MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors", None),
    3414043: ("loras/moss_anima_pure_text_slider_rank16.safetensors", None),
    3449403: ("loras/MOSS_35mm_film_style_v2_000000552.safetensors", None),
    3412961: ("loras/细节增强.safetensors", None),
    3414383: ("loras/moss_age_silder_rank2.safetensors", None),
    3467697: ("loras/MOSS_Pretty_AsiaFace_Slider.safetensors", None),
}


def meta(vid: int) -> dict:
    req = urllib.request.Request(f"https://civitai.com/api/v1/model-versions/{vid}",
                                 headers={**UA, "Authorization": f"Bearer {TOKEN}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 24), b""):
            h.update(b)
    return h.hexdigest().upper()


def get(vid: int, dest_rel: str, expect_sha: str, expect_size: int) -> str:
    dest = ROOT / dest_rel
    tag = dest.name
    if dest.exists() and expect_size and dest.stat().st_size == expect_size:
        if not expect_sha or sha256(dest) == expect_sha:
            return f"SKIP {tag} (verified {expect_size/1e9:.2f} GB)"
        return f"BAD  {tag} sha mismatch on existing file"
    dest.parent.mkdir(parents=True, exist_ok=True)
    url = f"https://civitai.com/api/download/models/{vid}?token={TOKEN}"
    t0 = time.time()
    try:
        download(url, dest, expect_size, expect_sha, headers=UA, timeout=180)
    except Exception as e:
        return f"FAIL {tag}: {e}"
    size = dest.stat().st_size
    digest = sha256(dest)
    dt = max(time.time() - t0, 0.001)
    return f"OK   {tag}  {size/1e9:.2f} GB  {dt/60:.1f} min  {size/dt/1e6:.1f} MB/s  sha={digest[:12]}"


def main() -> None:
    only = sys.argv[1:]
    tasks = []
    for vid, (rel, _) in JOBS.items():
        if only and not any(o in rel for o in only):
            continue
        try:
            m = meta(vid)
            f = m["files"][0]
            tasks.append((vid, rel, f["hashes"]["SHA256"].upper(), f["sizeKB"] and int(f["sizeKB"] * 1024)))
        except Exception as e:
            print(f"meta fail {vid}: {e}", flush=True)
    print(f"{len(tasks)} authenticated job(s)\n", flush=True)
    with cf.ThreadPoolExecutor(max_workers=3) as ex:
        futs = [ex.submit(get, *t) for t in tasks]
        for f in cf.as_completed(futs):
            print(f.result(), flush=True)


if __name__ == "__main__":
    main()
