"""Nail the exact request shape for /api/v1/kernels/status and session discovery."""
from __future__ import annotations

import json
import os
import pathlib

import requests

CONFIG = pathlib.Path(os.environ.get("KAGGLE_CONFIG_DIR", r"D:\杂活文件\.kaggle")) / "kaggle.json"
d = json.loads(CONFIG.read_text(encoding="utf-8"))
U, K = d["username"], d["key"]

s = requests.Session()
s.auth = (U, K)
s.headers.update({"User-Agent": "kaggle/1.8.4", "Accept": "application/json"})
BASE = "https://www.kaggle.com"

print("=== A. /api/v1/kernels/status variants ===")
variants = [
    ("GET", "/api/v1/kernels/status", {"userName": U, "kernelSlug": "moss-anime-api2"}),
    ("GET", "/api/v1/kernels/status", {"user_name": U, "kernel_slug": "moss-anime-api2"}),
    ("POST", "/api/v1/kernels/status", {"userName": U, "kernelSlug": "moss-anime-api2"}),
    ("GET", f"/api/v1/kernels/status/{U}/moss-anime-api2", None),
]
for method, path, params in variants:
    try:
        if method == "GET":
            r = s.get(BASE + path, params=params, timeout=25)
        else:
            r = s.post(BASE + path, json=params, timeout=25)
        print(f"  {method:4} {path:46} -> {r.status_code} {r.text[:160]!r}")
    except Exception as e:
        print(f"  {method:4} {path:46} -> EXC {e}")

print("\n=== B. does /api/v1/kernels/list expose a session id? ===")
r = s.get(BASE + "/api/v1/kernels/list", params={"user": U, "pageSize": 5}, timeout=30)
print("  status:", r.status_code)
try:
    data = r.json()
    mine = [x for x in data if x.get("ref", "").startswith(U + "/")]
    for x in (mine or data)[:4]:
        print("   ref:", x.get("ref"))
        print("     keys:", sorted(x.keys()))
        break
except Exception as e:
    print("  parse:", e, r.text[:200])
