"""Rebuild bundled prompt data from pinned, locally vendored MIT sources; no network."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from urllib.parse import quote

import yaml

ROOT = Path(__file__).resolve().parents[1]
SOURCES = {
    "n714": {"id": "n714-anime-tags", "name": "动漫中文词条 · n714", "license": "MIT",
        "url": "https://github.com/n714/stable-diffusion-prompt-library-zh_CN",
        "commit": "31199613c8ed198eb6fa74b20cc63725d568e62f", "author": "n714"},
    "twri": {"id": "twri-styles", "name": "画面风格 · SDXL Prompt Styler", "license": "MIT",
        "url": "https://github.com/twri/sdxl_prompt_styler",
        "commit": "51068179927f79dce14f38c6b1984390ab242be2", "author": "twri"},
}
STYLE_NAMES = {
    "sai-anime": "动漫关键帧", "sai-cinematic": "电影画面", "sai-comic book": "漫画",
    "sai-digital art": "数字绘画", "sai-fantasy art": "奇幻绘画", "sai-line art": "线稿",
    "sai-pixel art": "像素画", "sai-origami": "折纸", "sai-photographic": "摄影",
    "sai-3d-model": "三维模型", "sai-analog film": "胶片摄影", "sai-isometric": "等距插画",
    "sai-lowpoly": "低多边形", "sai-neonpunk": "霓虹朋克", "sai-craft clay": "黏土手作",
    "sai-texture": "纹理", "sai-enhance": "细节增强",
    "artstyle-anime": "动漫画风", "artstyle-watercolor": "水彩", "artstyle-ink drawing": "墨线画",
    "artstyle-pop art": "波普艺术", "artstyle-impressionist": "印象派",
}
EMBEDDINGS = re.compile(r"easynegative|badhandv4|ng_deepnegative|rev2-badprompt|verybadimagenegative|negative_hand-neg|bad-picture-chill|bad-hands-5", re.I)


def walk_tags(value, parents=()):
    if isinstance(value, dict):
        for name, item in value.items():
            yield from walk_tags(item, parents + (str(name),))
    elif isinstance(value, str) and value.strip():
        yield parents, value.strip()


def build():
    packs, entries = [], []
    for slug, meta in SOURCES.items():
        folder = ROOT / "third_party/prompts" / slug
        packs.append({
            **meta,
            "license_url": meta["url"] + "/blob/" + meta["commit"] + "/LICENSE",
            "license_text": (folder / "LICENSE").read_text(encoding="utf-8"),
        })
        if slug == "n714":
            for path in sorted(folder.glob("tags/*.yml")):
                category = re.sub(r"^[0-9]+ - ", "", path.stem).replace("人物_", "")
                source_url = meta["url"] + "/blob/" + meta["commit"] + "/" + quote(path.relative_to(folder).as_posix())
                for names, prompt in walk_tags(yaml.safe_load(path.read_text(encoding="utf-8-sig"))):
                    if EMBEDDINGS.search(prompt):
                        continue  # Model-specific embeddings need separate installation; don't bundle as generic tags.
                    target = "negative" if "负面" in category else "positive"
                    raw_id = source_url + "/" + "/".join(names) + "/" + prompt
                    entries.append({"id": slug + ":" + hashlib.sha256(raw_id.encode()).hexdigest()[:16],
                        "pack_id": meta["id"], "name": names[-1], "category": category,
                        "keywords": list(names[:-1]), "kind": "tag", "target": target,
                        "prompt": prompt if target == "positive" else "",
                        "negative_prompt": prompt if target == "negative" else "", "source_url": source_url})
        else:
            for path in sorted(folder.glob("*.json")):
                for style in json.loads(path.read_text(encoding="utf-8")):
                    name = style["name"]
                    entries.append({"id": slug + ":" + name, "pack_id": meta["id"],
                        "name": STYLE_NAMES.get(name, name), "category": "画面风格", "keywords": [name],
                        "kind": "style", "target": "positive", "prompt": style["prompt"],
                        "negative_prompt": style.get("negative_prompt", ""),
                        "source_url": meta["url"] + "/blob/" + meta["commit"] + "/" + path.name})
    return {"format": "koma-prompts/v1", "packs": packs, "entries": entries}


if __name__ == "__main__":
    catalog = build()
    target = ROOT / "panel/prompt_catalog.json"
    target.write_text(json.dumps(catalog, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"Built {len(catalog['entries'])} prompts from {len(catalog['packs'])} packs")
