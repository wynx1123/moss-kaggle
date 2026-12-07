#!/usr/bin/env python3
"""Container healthcheck for Koma Studio (supports both direct and multi-provider routing)."""
from __future__ import annotations

import os
import sys
import urllib.error
import urllib.request


def check(port: int, base_path: str = '') -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    candidates: list[str] = []
    cleaned = base_path.strip().rstrip('/')
    if cleaned:
        candidates.append(f'{cleaned}/healthz')
    candidates.extend(['/healthz', '/koma/healthz', '/koma-colab/healthz'])
    seen: set[str] = set()
    for path in candidates:
        if path in seen:
            continue
        seen.add(path)
        url = f'http://127.0.0.1:{port}{path}'
        try:
            with opener.open(url, timeout=3) as resp:
                if resp.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            continue
    return False


def main() -> int:
    try:
        port = int((os.environ.get('KOMA_PORT') or '8765').strip())
    except ValueError:
        port = 8765
    base_path = os.environ.get('KOMA_BASE_PATH', '')
    return 0 if check(port, base_path) else 1


if __name__ == '__main__':
    raise SystemExit(main())
