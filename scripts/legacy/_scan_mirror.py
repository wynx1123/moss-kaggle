import json, os, pathlib

tree = json.load(open(os.path.expandvars(r"%TEMP%\mossmirror.json"), encoding="utf-8"))
paths = [e["path"] for e in tree if e.get("type") == "file"]
print("total files:", len(paths))

targets = {
    "MOSS_DMD_8STEP_QKV_FORGE_FIX": "DMD 8step QKV forge fix (lora1)",
    "moss_anima_pure_text_slider_rank16": "anima pure text slider rank16 (lora2)",
    "MOSS_35mm_film_style_v2": "35mm film style v2 (lora3)",
    "moss_context_detaile_tweaker": "detail tweaker rank2 = 细节增强 (lora4)",
    "moss_age_silder_rank2": "age slider rank2 (lora5)",
    "MOSS_Pretty_AsiaFace_Slider": "Pretty AsiaFace slider (lora6)",
}

for key, desc in targets.items():
    hits = [p for p in paths if key.lower() in p.lower()]
    print(f"\n[{key}] {desc}")
    for h in hits:
        print("   ", h)
    if not hits:
        print("    ** NOT FOUND **")

# root dirs overview
roots = {}
for p in paths:
    roots.setdefault(p.split("/")[0], 0)
    roots[p.split("/")[0]] += 1
print("\n--- top level dirs ---")
for k, v in sorted(roots.items(), key=lambda x: -x[1])[:40]:
    print(f"  {v:5d}  {k}")
