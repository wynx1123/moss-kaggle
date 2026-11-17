"""Fetch the FULL recursive file list of the HF mirror repo (paginated) and locate targets."""
import json, re, time, urllib.request, urllib.error

from pathlib import Path

OUTPUT = Path(__file__).resolve().parents[2] / "examples/diagnostics"
OUTPUT.mkdir(parents=True, exist_ok=True)

REPO = "mossloras/moss-image-lora-archive"
OUT = OUTPUT / "mirror_files.json"


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=90) as r:
        return json.loads(r.read()), dict(r.headers)


all_files = []
url = f"https://huggingface.co/api/models/{REPO}/tree/main?recursive=true&expand=true"
page = 0
while url:
    page += 1
    for attempt in range(4):
        try:
            data, hdrs = fetch(url)
            break
        except Exception as e:
            print("retry", page, e)
            time.sleep(3)
    else:
        break
    files = [e for e in data if e.get("type") == "file"]
    all_files += files
    print(f"page {page}: {len(data)} entries ({len(files)} files), total files {len(all_files)}", flush=True)
    link = hdrs.get("Link") or hdrs.get("link") or ""
    m = re.search(r"<([^>]+)>;\s*rel=\"next\"", link)
    url = m.group(1) if m else None

print("TOTAL FILES:", len(all_files))
json.dump([{"path": f["path"], "size": f.get("size", 0)} for f in all_files],
          open(OUT, "w", encoding="utf-8"), indent=1)

TARGETS = {
    "MOSS_DMD_8STEP_QKV_FORGE_FIX": "LoRA1 DMD 8STEP QKV FORGE FIX",
    "moss_anima_pure_text_slider_rank16": "LoRA2 anima pure text slider rank16",
    "MOSS_35mm_film_style_v2": "LoRA3 35mm film style v2",
    "moss_context_detaile_tweaker": "LoRA4 detail tweaker (细节增强)",
    "moss_age_silder_rank2": "LoRA5 age slider rank2",
    "MOSS_Pretty_AsiaFace_Slider": "LoRA6 Pretty AsiaFace Slider",
    "PornMaster_Moss": "UNET PornMaster Moss series",
}

hits = {}
for f in all_files:
    p = f["path"]
    for k, desc in TARGETS.items():
        if k.lower() in p.lower():
            hits.setdefault(k, []).append((p, f.get("size", 0)))

print("\n=== RESULTS ===")
for k, desc in TARGETS.items():
    print(f"\n[{desc}]")
    if k in hits:
        for p, s in hits[k]:
            print(f"   {s/1e6:9.2f} MB  {p}")
    else:
        print("   ** NOT IN MIRROR **")
