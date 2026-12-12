"""Expose only the bearer-authenticated gateway, with a fresh tunnel receipt.

Preference order:
1. AMD Radeon Cloud's built-in `rc-tunnel` (no download, public HTTPS URL printed by the tool).
2. `cloudflared` quick tunnel, downloaded via KOMA_GITHUB_PROXY when set, with retries.
"""
import json
import os
import re
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path

WORK = Path(os.environ.get('KOMA_NOTEBOOK_WORK', '/content/koma-runtime'))
LOCAL_URL = 'http://127.0.0.1:8000'
HTTPS_RE = re.compile(r'https://[a-z0-9][a-z0-9.-]*\.(?:trycloudflare\.com|radeon\.firstdg\.ai)')
CLOUDFLARED_URL = 'https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64'


def _download_cloudflared(binary: Path, attempts: int = 3) -> None:
    prefix = os.environ.get('KOMA_GITHUB_PROXY', '').rstrip('/')
    url = f'{prefix}/{CLOUDFLARED_URL}' if prefix else CLOUDFLARED_URL
    last_error = None
    for attempt in range(1, attempts + 1):
        try:
            urllib.request.urlretrieve(url, binary)
            binary.chmod(0o700)
            return
        except Exception as error:  # network resets are retried
            last_error = error
            binary.unlink(missing_ok=True)
            time.sleep(2 * attempt)
    raise RuntimeError(f'cloudflared download failed after {attempts} attempts: {last_error}')


def _receipt_is_live(pid_file: Path, receipt: Path, binary: Path) -> bool:
    if not (pid_file.exists() and receipt.exists()):
        return False
    try:
        pid = int(pid_file.read_text())
        command = Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')
        return command[0] == os.fsencode(str(binary)) and LOCAL_URL.encode() in command
    except (ValueError, OSError, IndexError):
        return False


def _write_receipt(receipt: Path, url: str) -> None:
    receipt.write_text(json.dumps({'url': url, 'created_at': time.time()}))


def _wait_for_url(process, log_file: Path, receipt: Path, pid_file: Path, pattern, name: str):
    try:
        pid_file.write_text(str(process.pid))
        for _ in range(90):
            if process.poll() is not None:
                raise RuntimeError(f'{name} exited; see private tunnel.log')
            match = pattern.search(log_file.read_text(errors='replace'))
            if match:
                _write_receipt(receipt, match.group())
                return process
            time.sleep(1)
        raise RuntimeError(f'{name} timed out without printing a URL')
    except BaseException:
        from colab.start_services import stop_process
        stop_process(process)
        pid_file.unlink(missing_ok=True)
        receipt.unlink(missing_ok=True)
        raise


RC_URL_RE = re.compile(r'https://[a-z0-9][a-z0-9.-]*\.radeon\.firstdg\.ai', re.IGNORECASE)
RC_STATUS_ACTIVE_RE = re.compile(r'Status\s*:\s*active', re.IGNORECASE)
RC_LOCAL_PORT_RE = re.compile(r'Local\s+port\s*:\s*(\d+)', re.IGNORECASE)
RC_PID_RE = re.compile(r'(?:FRPC\s+PID|PID(?:\s+of\s+frpc)?)\s*(?:is|=|:)?\s*(\d+)', re.IGNORECASE)


def _parse_rc_tunnel_output(output: str):
    url_match = RC_URL_RE.search(output or '')
    pid_match = RC_PID_RE.search(output or '')
    port_match = RC_LOCAL_PORT_RE.search(output or '')
    active = bool(RC_STATUS_ACTIVE_RE.search(output or ''))
    return {
        'active': active,
        'local_port': int(port_match.group(1)) if port_match else None,
        'url': url_match.group(0) if url_match else None,
        'pid': int(pid_match.group(1)) if pid_match else None,
    }


def _combine_output(proc) -> str:
    return chr(10).join(part for part in (proc.stdout, proc.stderr) if part).strip()


def _start_rc_tunnel(work: Path, rc_binary: str):
    receipt, pid_file, log_file = work / 'tunnel.json', work / 'tunnel.pid', work / 'tunnel.log'
    status_proc = subprocess.run([rc_binary, 'status'], capture_output=True, text=True, timeout=30)
    status_output = _combine_output(status_proc)
    parsed_status = _parse_rc_tunnel_output(status_output)
    if parsed_status['active'] and parsed_status['local_port'] == 8000 and parsed_status['url']:
        log_file.write_text(status_output + '\n', encoding='utf-8')
        _write_receipt(receipt, parsed_status['url'])
        if parsed_status['pid']:
            pid_file.write_text(str(parsed_status['pid']), encoding='utf-8')
        return None
    if parsed_status['active'] and parsed_status['local_port'] not in (None, 8000):
        subprocess.run([rc_binary, 'stop'], capture_output=True, text=True, timeout=30)

    receipt.unlink(missing_ok=True)
    expose_proc = subprocess.run([rc_binary, 'expose', '--port', '8000'], capture_output=True, text=True, timeout=60)
    expose_output = _combine_output(expose_proc)
    log_file.write_text(expose_output + '\n', encoding='utf-8')
    parsed_expose = _parse_rc_tunnel_output(expose_output)
    if expose_proc.returncode != 0 and 'already running' in expose_output.lower():
        recheck = subprocess.run([rc_binary, 'status'], capture_output=True, text=True, timeout=30)
        recheck_output = _combine_output(recheck)
        parsed_recheck = _parse_rc_tunnel_output(recheck_output)
        if parsed_recheck['active'] and parsed_recheck['local_port'] in (None, 8000) and parsed_recheck['url']:
            log_file.write_text(recheck_output + '\n', encoding='utf-8')
            _write_receipt(receipt, parsed_recheck['url'])
            if parsed_recheck['pid']:
                pid_file.write_text(str(parsed_recheck['pid']), encoding='utf-8')
            return None
        subprocess.run([rc_binary, 'stop'], capture_output=True, text=True, timeout=30)
        expose_proc = subprocess.run([rc_binary, 'expose', '--port', '8000'], capture_output=True, text=True, timeout=60)
        expose_output = _combine_output(expose_proc)
        log_file.write_text(expose_output + '\n', encoding='utf-8')
        parsed_expose = _parse_rc_tunnel_output(expose_output)

    if expose_proc.returncode == 0 and not parsed_expose['url']:
        fallback = subprocess.run([rc_binary, 'status'], capture_output=True, text=True, timeout=30)
        fallback_output = _combine_output(fallback)
        parsed_fallback = _parse_rc_tunnel_output(fallback_output)
        if parsed_fallback['url']:
            parsed_expose = parsed_fallback
            log_file.write_text(expose_output + '\n' + fallback_output + '\n', encoding='utf-8')

    if expose_proc.returncode != 0 or not parsed_expose['url']:
        pid_file.unlink(missing_ok=True)
        receipt.unlink(missing_ok=True)
        raise RuntimeError(f'rc-tunnel failed (code {expose_proc.returncode}); see private tunnel.log')

    _write_receipt(receipt, parsed_expose['url'])
    if parsed_expose['pid']:
        pid_file.write_text(str(parsed_expose['pid']), encoding='utf-8')
    else:
        pid_file.unlink(missing_ok=True)
    return None


def _start_cloudflared(work: Path):
    binary = work / 'cloudflared'
    if not binary.exists():
        _download_cloudflared(binary)
    receipt, pid_file, log_file = work / 'tunnel.json', work / 'tunnel.pid', work / 'tunnel.log'
    receipt.unlink(missing_ok=True)
    with log_file.open('wb') as log:
        process = subprocess.Popen([str(binary), 'tunnel', '--url', LOCAL_URL,
                                    '--no-autoupdate', '--protocol', 'http2'],
                                   stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    return _wait_for_url(process, log_file, receipt, pid_file,
                         re.compile(r'https://[a-z0-9-]+\.trycloudflare\.com'), 'HTTPS tunnel')


def start_tunnel(work=WORK):
    """Return a Popen handle for a new tunnel, or None if a live one already exists."""
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    rc_binary = shutil.which('rc-tunnel')
    if rc_binary:
        return _start_rc_tunnel(work, rc_binary)
    receipt, pid_file = work / 'tunnel.json', work / 'tunnel.pid'
    if _receipt_is_live(pid_file, receipt, work / 'cloudflared'):
        return None
    return _start_cloudflared(work)


if __name__ == '__main__':
    # Script execution places colab/ on sys.path, while imports use the repository root.
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    start_tunnel()
    print('COLAB_TUNNEL_READY')
