"""Hunt for the kernel_session_id, now that we know www.kaggle.com + Basic auth works."""
from __future__ import annotations

import json
import os
import pathlib

import requests

CONFIG = pathlib.Path(os.environ.get("KAGGLE_CONFIG_DIR", r"D:\杂活文件\.kaggle")) / "kaggle.json"
d = json.loads(CONFIG.read_text(encoding="utf-8"))
U, K = d["username"], d["key"]
SLUG = "moss-anime-api2"
BASE = "https://www.kaggle.com"

s = requests.Session()
s.auth = (U, K)
s.headers.update({"User-Agent": "kaggle/1.8.4", "Accept": "application/json"})

# Endpoints that plausibly return a session id, as GET with query params
PROBES = [
    "/api/v1/kernels/status",
    "/api/v1/kernels/session",
    "/api/v1/kernels/sessions",
    "/api/v1/kernels/output",
    "/api/v1/kernels/logs",
    "/api/v1/kernels/pull",
]
PARAM_SETS = [
    {"userName": U, "kernelSlug": SLUG},
    {"user_name": U, "kernel_slug": SLUG},
    {"ownerSlug": U, "kernelSlug": SLUG},
]

print("=== GET probes (looking for any int *session*Id field) ===")
seen_keys: set[str] = set()
for path in PROBES:
    for params in PARAM_SETS:
        try:
            r = s.get(BASE + path, params=params, timeout=25)
        except Exception as e:
            print(f"  {path:36} -> EXC {str(e)[:60]}")
            continue
        ct = r.headers.get("content-type", "")
        if r.status_code == 200 and "json" in ct:
            try:
                data = r.json()
            except Exception:
                continue
            if isinstance(data, dict):
                seen_keys.update(data.keys())
                hit = {k: v for k, v in data.items() if "session" in k.lower() or "Session" in k}
                print(f"  {path:36} {str(params)[:44]:46} -> 200  session-ish: {hit}")
            elif isinstance(data, list) and data and isinstance(data[0], dict):
                seen_keys.update(data[0].keys())
                print(f"  {path:36} -> 200 list[{len(data)}]")
        else:
            print(f"  {path:36} {str(params)[:44]:46} -> {r.status_code}")

print("\n=== all JSON keys observed ===")
print(" ", sorted(seen_keys))

print("\n=== does the HTML page embed a session id? ===")
for url in (f"{BASE}/code/{U}/{SLUG}", f"{BASE}/code/{U}/{SLUG}/log"):
    r = s.get(url, timeout=30)
    t = r.text
    import re
    hits = re.findall(r'kernelSessionId["\']?\s*[:=]\s*(\d+)', t)
    hits += re.findall(r'"sessionId"\s*:\s*(\d+)', t)
    print(f"  {url}  len={len(t)}  sessionId matches={hits[:5]}")
