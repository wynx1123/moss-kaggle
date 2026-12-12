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
    raw_proxies = os.environ.get('KOMA_GITHUB_PROXY', '')
    prefixes = list(dict.fromkeys(p.strip().rstrip('/') for p in raw_proxies.split(',') if p.strip()))
    urls = [f'{prefix}/{CLOUDFLARED_URL}' for prefix in prefixes] + [CLOUDFLARED_URL]
    total_attempts = max(attempts, len(urls))
    last_error = None
    partial = binary.with_suffix('.part')
    for attempt in range(1, total_attempts + 1):
        url = urls[min(attempt - 1, len(urls) - 1)]
        try:
            print(f'Downloading cloudflared (attempt {attempt}/{total_attempts})...', flush=True)
            request = urllib.request.Request(url, headers={'User-Agent': 'koma-bootstrap/1.0'})
            with urllib.request.urlopen(request, timeout=15) as response, partial.open('wb') as out:
                shutil.copyfileobj(response, out, length=256 * 1024)
            partial.replace(binary)
            binary.chmod(0o700)
            return
        except Exception as error:  # network resets / timeouts are retried
            last_error = error
            partial.unlink(missing_ok=True)
            binary.unlink(missing_ok=True)
            time.sleep(min(2 * attempt, 6))
    raise RuntimeError(f'cloudflared download failed after {total_attempts} attempts: {last_error}')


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
        for attempt in range(90):
            if process.poll() is not None:
                raise RuntimeError(f'{name} exited; see private tunnel.log')
            match = pattern.search(log_file.read_text(errors='replace'))
            if match:
                _write_receipt(receipt, match.group())
                print(f'tunnel ready: {match.group()}', flush=True)
                return process
            if attempt % 5 == 0:
                print(f'Waiting for {name}', flush=True)
            time.sleep(1)
        raise RuntimeError(f'{name} timed out without printing a URL')
    except BaseException:
        from colab.start_services import stop_process
        stop_process(process)
        pid_file.unlink(missing_ok=True)
        receipt.unlink(missing_ok=True)
        raise


ANSI_ESCAPE_RE = re.compile(r'\x1b\[[0-9;?]*[ -/]*[@-~]')
RC_URL_RE = re.compile(r'https://[a-z0-9][a-z0-9.-]*\.radeon\.firstdg\.ai', re.IGNORECASE)
RC_STATUS_ACTIVE_RE = re.compile(r'Status\s*:\s*(?:active|running|online)', re.IGNORECASE)
RC_LOCAL_PORT_RE = re.compile(r'(?:Local\s+port\s*:\s*|127\.0\.0\.1:|localhost:)(\d+)', re.IGNORECASE)
RC_PID_RE = re.compile(r'(?:FRPC\s+PID|PID(?:\s+of\s+frpc)?)\s*(?:is|=|:)?\s*(\d+)', re.IGNORECASE)


def _strip_ansi(text: str) -> str:
    return ANSI_ESCAPE_RE.sub('', text or '')


def _parse_rc_tunnel_output(output: str):
    clean = _strip_ansi(output)
    url_match = RC_URL_RE.search(clean)
    pid_match = RC_PID_RE.search(clean)
    port_match = RC_LOCAL_PORT_RE.search(clean)
    active = bool(RC_STATUS_ACTIVE_RE.search(clean))
    return {
        'active': active,
        'local_port': int(port_match.group(1)) if port_match else None,
        'url': url_match.group(0) if url_match else None,
        'pid': int(pid_match.group(1)) if pid_match else None,
    }


RC_TUNNEL_INSTALLERS = (
    Path('/var/run/secrets/frp-self-service/install'),
    Path('/run/secrets/frp-self-service/install'),
)


def _find_rc_tunnel() -> str | None:
    found = shutil.which('rc-tunnel')
    if found:
        return found
    for candidate in (
        Path.home() / '.local/bin/rc-tunnel',
        Path('/usr/local/bin/rc-tunnel'),
        Path('/usr/bin/rc-tunnel'),
        Path('/opt/rc-tunnel/rc-tunnel'),
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _ensure_rc_tunnel(work: Path) -> str | None:
    found = _find_rc_tunnel()
    if found:
        return found
    for installer in RC_TUNNEL_INSTALLERS:
        if installer.is_file():
            print('Installing AMD Radeon Cloud rc-tunnel...', flush=True)
            cmd = [str(installer)] if os.access(installer, os.X_OK) else ['/bin/sh', str(installer)]
            code, output, _ = _run_rc_command(cmd, work / 'rc-tunnel-install.log', timeout=60.0)
            found = _find_rc_tunnel()
            if found:
                return found
            snippet = _strip_ansi(output)[-400:]
            detail = f' ({snippet})' if snippet else ''
            raise RuntimeError(f'rc-tunnel installer exited with code {code} without installing rc-tunnel{detail}')
    return None


def _rc_command_env(cmd: list[str]) -> dict[str, str]:
    env = dict(os.environ)
    extra_dirs = [str(Path.home() / '.local/bin')]
    if cmd:
        parent = Path(cmd[0]).parent
        if str(parent) not in ('', '.'):
            extra_dirs.insert(0, str(parent))
    current_path = env.get('PATH', '')
    parts = [p for p in current_path.split(os.pathsep) if p]
    for directory in reversed(extra_dirs):
        if directory not in parts:
            parts.insert(0, directory)
    env['PATH'] = os.pathsep.join(parts)
    return env


def _run_rc_command(cmd: list[str], output_path: Path, *, timeout: float = 30.0, wait_for_url: bool = False):
    """Run an rc-tunnel subcommand writing to a regular file instead of pipes.

    rc-tunnel spawns a background frpc daemon that may inherit stdout/stderr.
    Using subprocess.run(..., capture_output=True) attaches OS pipes and blocks
    until EOF (which never arrives while frpc is alive), deadlocking until timeout.
    Writing to a regular file and polling process.poll() returns immediately when
    rc-tunnel exits (or once a URL appears if it runs in the foreground).
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open('wb') as out:
        process = subprocess.Popen(
            cmd,
            env=_rc_command_env(cmd),
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=(os.name == 'posix'),
        )
    deadline = time.monotonic() + timeout
    url_seen_at = None
    while True:
        returncode = process.poll()
        if returncode is not None:
            output = output_path.read_text(encoding='utf-8', errors='replace').strip()
            return returncode, output, None
        if wait_for_url:
            output = output_path.read_text(encoding='utf-8', errors='replace')
            if _parse_rc_tunnel_output(output)['url']:
                if url_seen_at is None:
                    url_seen_at = time.monotonic()
                elif time.monotonic() - url_seen_at >= 1.5:
                    return 0, output.strip(), process
        if time.monotonic() >= deadline:
            output = output_path.read_text(encoding='utf-8', errors='replace').strip()
            from colab.start_services import stop_process
            stop_process(process)
            return None, output, None
        time.sleep(0.25)


def _save_rc_receipt(receipt: Path, pid_file: Path, parsed: dict) -> None:
    _write_receipt(receipt, parsed['url'])
    if parsed.get('pid'):
        pid_file.write_text(str(parsed['pid']), encoding='utf-8')
    else:
        pid_file.unlink(missing_ok=True)


def _poll_rc_status_url(work: Path, rc_binary: str, attempts: int = 5):
    status_log = work / 'rc-tunnel-status.log'
    last_output = ''
    for idx in range(attempts):
        _, last_output, _ = _run_rc_command([rc_binary, 'status'], status_log, timeout=20.0)
        parsed = _parse_rc_tunnel_output(last_output)
        if parsed['url'] and (parsed['local_port'] in (None, 8000)):
            return parsed, last_output
        if idx + 1 < attempts:
            time.sleep(0.5)
    return _parse_rc_tunnel_output(last_output), last_output


def _start_rc_tunnel(work: Path, rc_binary: str):
    receipt, pid_file, log_file = work / 'tunnel.json', work / 'tunnel.pid', work / 'tunnel.log'
    status_log, stop_log = work / 'rc-tunnel-status.log', work / 'rc-tunnel-stop.log'
    print('Starting tunnel (rc-tunnel)...', flush=True)
    _, status_output, _ = _run_rc_command([rc_binary, 'status'], status_log, timeout=20.0)
    parsed_status = _parse_rc_tunnel_output(status_output)
    if parsed_status['active'] and parsed_status['local_port'] == 8000 and parsed_status['url']:
        log_file.write_text(status_output + '\n', encoding='utf-8')
        _save_rc_receipt(receipt, pid_file, parsed_status)
        print(f"tunnel ready (reused): {parsed_status['url']}", flush=True)
        return None
    if parsed_status['active'] and parsed_status['local_port'] not in (None, 8000):
        _run_rc_command([rc_binary, 'stop'], stop_log, timeout=20.0)

    receipt.unlink(missing_ok=True)
    expose_code, expose_output, live_proc = _run_rc_command(
        [rc_binary, 'expose', '--port', '8000'], log_file, timeout=45.0, wait_for_url=True
    )
    parsed_expose = _parse_rc_tunnel_output(expose_output)

    if expose_code != 0 and 'already running' in expose_output.lower():
        _, recheck_output, _ = _run_rc_command([rc_binary, 'status'], status_log, timeout=20.0)
        parsed_recheck = _parse_rc_tunnel_output(recheck_output)
        if parsed_recheck['active'] and parsed_recheck['local_port'] in (None, 8000) and parsed_recheck['url']:
            log_file.write_text(recheck_output + '\n', encoding='utf-8')
            _save_rc_receipt(receipt, pid_file, parsed_recheck)
            print(f"tunnel ready (reused): {parsed_recheck['url']}", flush=True)
            return None
        _run_rc_command([rc_binary, 'stop'], stop_log, timeout=20.0)
        time.sleep(0.5)
        expose_code, expose_output, live_proc = _run_rc_command(
            [rc_binary, 'expose', '--port', '8000'], log_file, timeout=45.0, wait_for_url=True
        )
        parsed_expose = _parse_rc_tunnel_output(expose_output)

    if (expose_code == 0 or expose_code is None) and not parsed_expose['url']:
        parsed_fallback, fallback_output = _poll_rc_status_url(work, rc_binary)
        if parsed_fallback['url']:
            parsed_expose = parsed_fallback
            expose_code = 0
            if fallback_output:
                log_file.write_text((expose_output + '\n' + fallback_output).strip() + '\n', encoding='utf-8')

    if expose_code != 0 and not parsed_expose['url'] and 'already running' not in expose_output.lower():
        # One clean reset & retry in case a stale rc-tunnel/frpc state caused a transient error.
        _run_rc_command([rc_binary, 'stop'], stop_log, timeout=20.0)
        time.sleep(0.5)
        expose_code, expose_output, live_proc = _run_rc_command(
            [rc_binary, 'expose', '--port', '8000'], log_file, timeout=45.0, wait_for_url=True
        )
        parsed_expose = _parse_rc_tunnel_output(expose_output)
        if expose_code == 0 and not parsed_expose['url']:
            parsed_fallback, fallback_output = _poll_rc_status_url(work, rc_binary)
            if parsed_fallback['url']:
                parsed_expose = parsed_fallback
                if fallback_output:
                    log_file.write_text((expose_output + '\n' + fallback_output).strip() + '\n', encoding='utf-8')

    if expose_code != 0 or not parsed_expose['url']:
        if live_proc is not None:
            from colab.start_services import stop_process
            stop_process(live_proc)
        pid_file.unlink(missing_ok=True)
        receipt.unlink(missing_ok=True)
        snippet = _strip_ansi(expose_output)[-400:]
        detail = f' ({snippet})' if snippet else ''
        raise RuntimeError(f'rc-tunnel failed (code {expose_code}); see private tunnel.log{detail}')

    _save_rc_receipt(receipt, pid_file, parsed_expose)
    print(f"tunnel ready: {parsed_expose['url']}", flush=True)
    return live_proc


def _start_cloudflared(work: Path):
    binary = work / 'cloudflared'
    if not binary.exists():
        _download_cloudflared(binary)
    receipt, pid_file, log_file = work / 'tunnel.json', work / 'tunnel.pid', work / 'tunnel.log'
    receipt.unlink(missing_ok=True)
    with log_file.open('wb') as log:
        process = subprocess.Popen([str(binary), 'tunnel', '--url', LOCAL_URL,
                                    '--no-autoupdate', '--protocol', 'http2'],
                                   stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                   start_new_session=True)
    return _wait_for_url(process, log_file, receipt, pid_file,
                         re.compile(r'https://[a-z0-9-]+\.trycloudflare\.com'), 'HTTPS tunnel')


def start_tunnel(work=WORK):
    """Return a Popen handle for a new tunnel, or None if a live one already exists."""
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    rc_binary = _ensure_rc_tunnel(work)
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
