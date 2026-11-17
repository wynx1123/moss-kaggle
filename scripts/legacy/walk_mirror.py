import json, os, time, urllib.request

from pathlib import Path

OUTPUT = Path(__file__).resolve().parents[2] / "examples/diagnostics"
OUTPUT.mkdir(parents=True, exist_ok=True)

REPO = "mossloras/moss-image-lora-archive"
API = f"https://huggingface.co/api/models/{REPO}/tree/main"

TARGETS = {
    "3422966": "LoRA1 MOSS_DMD_8STEP_QKV_FORGE_FIX",
    "3414043": "LoRA2 moss_anima_pure_text_slider_rank16",
    "3449403": "LoRA3 MOSS_35mm_film_style_v2_000000552",
    "3412961": "LoRA4 moss_context_detaile_tweaker (细节增强)",
    "3414383": "LoRA5 moss_age_silder_rank2",
    "3467697": "LoRA6 MOSS_Pretty_AsiaFace_Slider",
    "3413227": "UNET PornMaster_Moss_SFT_V1_int8_convrot",
    "3435059": "UNET PornMaster_Moss_SFT_V2_int8_convrot",
    "3443533": "UNET PornMaster_Moss_Base_V2_int8_convrot",
    "3456657": "UNET PornMaster_Moss_MIX_V2_int8_convrot",
    "3472414": "UNET PornMaster_Moss_Base_Turbo_V2",
    "3033269": "checkpoint flat chest",
}


def ls(path=""):
    url = f"{API}/{path}" if path else API
    for attempt in range(4):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                return json.loads(r.read())
        except Exception as e:
            if attempt == 3:
                print("  !! fail", path, e)
                return []
            time.sleep(2)
    return []


def walk(path="", depth=0):
    """Yield file paths, recursing into directories."""
    for e in ls(path):
        p = e["path"]
        if e["type"] == "directory":
            # prune: we only care about date dirs -> MOSS-Image -> model dirs
            yield from walk(p, depth + 1)
        else:
            yield p


found = {}
dates = [e["path"] for e in ls() if e["type"] == "directory"]
print("date dirs:", len(dates))

for d in dates:
    subs = ls(d)
    for s in subs:
        if s["type"] != "directory":
            continue
        model_dirs = ls(s["path"])
        for md in model_dirs:
            name = md["path"].split("/")[-1]
            mid = name.split("_")[0]
            if mid in TARGETS:
                for f in ls(md["path"]):
                    if f["type"] == "file":
                        found.setdefault(mid, []).append(f["path"])
                        print(f"  HIT {TARGETS[mid]}\n      {f['path']}  {f.get('size',0)/1e6:.1f} MB")

print("\n=== SUMMARY ===")
for mid, desc in TARGETS.items():
    print(f"{'OK ' if mid in found else 'MISS'} {desc}: {found.get(mid, [])}")
json.dump(found, open(OUTPUT / "mirror_hits.json", "w", encoding="utf-8"), indent=2)
