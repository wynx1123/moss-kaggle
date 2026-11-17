"""Reload only this project's gateway after accepted generations finish."""
import json
import os
from pathlib import Path
import signal
import time
import requests

work=Path('/content/moss-runtime')
pid_path=work/'gateway.pid'
if pid_path.exists():
    access=json.loads((work/'access.json').read_text())
    for _ in range(1800):
        try:
            info=requests.get('http://127.0.0.1:8000/activity', headers={'Authorization':'Bearer '+access['api_key']}, timeout=5).json()
            if info.get('pending',0)==0: break
        except requests.RequestException: break
        time.sleep(1)
    else: raise RuntimeError('Accepted generation did not finish before gateway reload')
    pid=int(pid_path.read_text())
    try:
        if b'moss_api:app' in Path(f'/proc/{pid}/cmdline').read_bytes():
            os.kill(pid,signal.SIGTERM)
            for _ in range(30):
                if not Path(f'/proc/{pid}').exists():break
                time.sleep(1)
    except ProcessLookupError: pass
print('GATEWAY_RELOAD_READY')
