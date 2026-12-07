"""Expose only the bearer-authenticated gateway, with a fresh tunnel receipt."""
import json
import os
from pathlib import Path
import re
import subprocess
import time
import urllib.request

WORK = Path('/content/koma-runtime')
binary = WORK/'cloudflared'
if not binary.exists():
    urllib.request.urlretrieve('https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64', binary)
    binary.chmod(0o700)
receipt, pid_file, log_file = WORK/'tunnel.json', WORK/'tunnel.pid', WORK/'tunnel.log'
running = False
if pid_file.exists() and receipt.exists():
    try:
        pid = int(pid_file.read_text())
        running = b'cloudflared' in Path(f'/proc/{pid}/cmdline').read_bytes()
    except (ValueError, OSError): pass
if not running:
    with log_file.open('wb') as log:
        process = subprocess.Popen([str(binary), 'tunnel', '--url', 'http://127.0.0.1:8000',
            '--no-autoupdate', '--protocol', 'http2'], stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    pid_file.write_text(str(process.pid))
    for _ in range(90):
        match = re.search(r'https://[a-z0-9-]+\.trycloudflare\.com', log_file.read_text(errors='replace'))
        if match:
            receipt.write_text(json.dumps({'url':match.group(), 'created_at':time.time()}))
            break
        if process.poll() is not None: raise RuntimeError('Colab HTTPS tunnel exited; see private tunnel.log')
        time.sleep(1)
    else: raise RuntimeError('Colab HTTPS tunnel timed out')
print('COLAB_TUNNEL_READY')
