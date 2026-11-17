"""Probe the gRPC-web surface (/api/i/kernels.KernelsService/*) with Basic auth.

The web UI talks to these; if CancelKernelSession exists here we can drive it
from Python directly. Also hunt for a method that RETURNS the session id.
"""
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
s.headers.update({
    "User-Agent": "Mozilla/5.0",
    "content-type": "application/json",
    "Accept": "application/json",
})

# Candidate methods, in the order we'd like them to work.
METHODS = [
    ("GetKernelSessionStatus", {"userName": U, "kernelSlug": SLUG}),
    ("GetKernelSession", {"userName": U, "kernelSlug": SLUG}),
    ("ListKernelSessions", {"userName": U, "kernelSlug": SLUG}),
    ("GetKernelSessionLog", {"userName": U, "kernelSlug": SLUG}),
    ("GetKernel", {"userName": U, "kernelSlug": SLUG}),
    ("CancelKernelSession", {"kernelSessionId": 0}),
]

print("=== /api/i/kernels.KernelsService/<method> ===")
for name, body in METHODS:
    url = f"{BASE}/api/i/kernels.KernelsService/{name}"
    try:
        r = s.post(url, json=body, timeout=25)
    except Exception as e:
        print(f"  {name:26} -> EXC {str(e)[:70]}")
        continue
    ct = r.headers.get("content-type", "")
    body_preview = r.text[:220].replace("\n", " ")
    print(f"  {name:26} -> {r.status_code:3} {ct[:26]:26} {body_preview!r}")
    if r.status_code == 200 and "json" in ct:
        try:
            data = r.json()
            hits = {k: v for k, v in data.items() if "session" in k.lower()}
            print(f"       JSON keys: {sorted(data.keys())[:14]}")
            if hits:
                print(f"       *** session fields: {hits}")
        except Exception:
            pass
