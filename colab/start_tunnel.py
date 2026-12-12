"""Expose only the bearer-authenticated gateway, with a fresh tunnel receipt."""
import json
import os
from pathlib import Path
import re
import subprocess
import time
import urllib.request

WORK = Path(os.environ.get('KOMA_NOTEBOOK_WORK', '/content/koma-runtime'))


def start_tunnel(work=WORK):
    binary = work / 'cloudflared'
    if not binary.exists():
        urllib.request.urlretrieve('https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64', binary)
        binary.chmod(0o700)
    receipt, pid_file, log_file = work / 'tunnel.json', work / 'tunnel.pid', work / 'tunnel.log'
    if pid_file.exists() and receipt.exists():
        try:
            pid = int(pid_file.read_text())
            command = Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')
            if command[0] == os.fsencode(str(binary)) and b'http://127.0.0.1:8000' in command:
                return None
        except (ValueError, OSError):
            pass
    receipt.unlink(missing_ok=True)
    with log_file.open('wb') as log:
        process = subprocess.Popen([str(binary), 'tunnel', '--url', 'http://127.0.0.1:8000',
            '--no-autoupdate', '--protocol', 'http2'], stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    try:
        pid_file.write_text(str(process.pid))
        for _ in range(90):
            if process.poll() is not None:
                raise RuntimeError('HTTPS tunnel exited; see private tunnel.log')
            match = re.search(r'https://[a-z0-9-]+\.trycloudflare\.com', log_file.read_text(errors='replace'))
            if match:
                receipt.write_text(json.dumps({'url': match.group(), 'created_at': time.time()}))
                return process
            time.sleep(1)
        raise RuntimeError('HTTPS tunnel timed out')
    except BaseException:
        from colab.start_services import stop_process
        stop_process(process)
        if pid_file.exists() and pid_file.read_text() == str(process.pid):
            pid_file.unlink()
        receipt.unlink(missing_ok=True)
        raise


if __name__ == '__main__':
    # Script execution places colab/ on sys.path, while imports use the repository root.
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    start_tunnel()
    print('COLAB_TUNNEL_READY')
