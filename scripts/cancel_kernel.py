"""Cancel a Kaggle kernel session directly over HTTP.

The CLI (1.8.4 and current main) has no cancel command, but the SDK schema
defines POST /api/v1/kernels/cancel-session/{kernel_session_id}.
We discover the session id from the page/session APIs, then cancel.

Usage:
    python scripts/cancel_kernel.py <owner/slug> [--session-id N] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys

import requests

CONFIG = pathlib.Path(os.environ.get("KAGGLE_CONFIG_DIR", r"D:\杂活文件\.kaggle")) / "kaggle.json"
BASE = "https://www.kaggle.com"


def creds() -> tuple[str, str]:
    d = json.loads(CONFIG.read_text(encoding="utf-8"))
    return d["username"], d["key"]


def basic_auth(u: str, k: str) -> tuple[str, str]:
    return (u, k)


def probe_session_id(sess: requests.Session, owner: str, slug: str, verbose: bool = True) -> int | None:
    """Try every plausible way to learn the current session id."""
    candidates = [
        ("GET", f"{BASE}/api/v1/kernels/sessions/{owner}/{slug}", None),
        ("GET", f"{BASE}/api/v1/kernels/session/{owner}/{slug}", None),
        ("GET", f"{BASE}/api/v1/kernels/status/{owner}/{slug}", None),
        ("POST", f"{BASE}/api/v1/kernels/status", {"userName": owner, "kernelSlug": slug}),
        ("POST", f"{BASE}/api/v1/kernels/pull", {"userName": owner, "kernelSlug": slug}),
    ]
    for method, url, body in candidates:
        try:
            r = sess.request(method, url, json=body, timeout=30)
        except Exception as e:
            if verbose:
                print(f"  {method} {url} -> EXC {e}")
            continue
        text = r.text[:400]
        if verbose:
            print(f"  {method} {url.replace(BASE,'')} -> {r.status_code} {text[:150]!r}")
        if r.status_code == 200:
            try:
                data = r.json()
            except Exception:
                continue
            for key in ("kernelSessionId", "kernel_session_id", "sessionId", "session_id"):
                if isinstance(data, dict) and isinstance(data.get(key), int) and data[key]:
                    return int(data[key])
    return None


def cancel(sess: requests.Session, session_id: int) -> requests.Response:
    return sess.post(f"{BASE}/api/v1/kernels/cancel-session/{session_id}", timeout=60)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("kernel", help="owner/slug")
    ap.add_argument("--session-id", type=int, default=None)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    owner, _, slug = a.kernel.partition("/")
    if not slug:
        print("kernel must be owner/slug", file=sys.stderr)
        return 2

    u, k = creds()
    sess = requests.Session()
    sess.auth = basic_auth(u, k)
    sess.headers.update({"User-Agent": "kaggle-cancel/1.0"})

    sid = a.session_id
    if sid is None:
        print(f"probing session id for {owner}/{slug} ...")
        sid = probe_session_id(sess, owner, slug)
    if not sid:
        print("could not determine kernel_session_id", file=sys.stderr)
        return 3

    print(f"kernel_session_id = {sid}")
    if a.dry_run:
        print("(dry run, not cancelling)")
        return 0

    r = cancel(sess, sid)
    print(f"POST /api/v1/kernels/cancel-session/{sid} -> {r.status_code}")
    print("body:", r.text[:500])
    return 0 if r.status_code == 200 else 1


if __name__ == "__main__":
    raise SystemExit(main())
