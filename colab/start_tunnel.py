"""Expose only the bearer-authenticated gateway, with a fresh tunnel receipt.

Preference order:
1. AMD Radeon Cloud's built-in `rc-tunnel` (no download, public HTTPS URL printed by the tool).
2. `cloudflared` quick tunnel, downloaded via KOMA_GITHUB_PROXY when set, with retries.
"""
import hashlib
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
RC_URL_RE = re.compile(r'https://[a-z0-9][a-z0-9.-]*\.radeon\.firstdg\.ai(?![\w.:-])', re.IGNORECASE)
RC_STATUS_ACTIVE_RE = re.compile(r'\bStatus\s*:\s*(?:active|running|online)\b', re.IGNORECASE)
RC_STATUS_INACTIVE_RE = re.compile(
    r'^\s*(?:rc-tunnel:\s*)?(?:(?:tunnel\s+)?status\s*:\s*(?:inactive|stopped|not running)|'
    r'(?:tunnel (?:is )?)?not running|no (?:active |running )?tunnel(?: is running| running| found)?)'
    r'[.!]?\s*$',
    re.IGNORECASE | re.MULTILINE,
)
RC_LOCAL_PORT_RE = re.compile(r'(?:Local\s+port\s*:\s*|127\.0\.0\.1:|localhost:)(\d+)\b', re.IGNORECASE)
RC_PID_RE = re.compile(r'(?:FRPC\s+PID|PID(?:\s+of\s+frpc)?)\s*(?:is|=|:)?\s*(\d+)', re.IGNORECASE)
RC_EXPIRED_RE = re.compile(
    r'Local FRPC is running with PID ([1-9][0-9]{0,8}), but the broker has no active tunnel\.\r?\n'
    r'rc-tunnel: not_found: this Pod has no active tunnel'
)


def _strip_ansi(text: str) -> str:
    return ANSI_ESCAPE_RE.sub('', text or '')


def _parse_rc_tunnel_output(output: str):
    clean = _strip_ansi(output)
    urls = set(RC_URL_RE.findall(clean))
    pids = {int(pid) for pid in RC_PID_RE.findall(clean)}
    ports = {int(port) for port in RC_LOCAL_PORT_RE.findall(clean)}
    return {
        'active': bool(RC_STATUS_ACTIVE_RE.search(clean)),
        'inactive': bool(RC_STATUS_INACTIVE_RE.search(clean)),
        'ambiguous': len(ports) > 1 or len(urls) > 1 or len(pids) > 1,
        'local_port': next(iter(ports)) if len(ports) == 1 else None,
        'url': next(iter(urls)) if len(urls) == 1 else None,
        'pid': next(iter(pids)) if len(pids) == 1 else None,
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
            code, _, _ = _run_rc_command(cmd, work / 'rc-tunnel-install.log', timeout=60.0)
            found = _find_rc_tunnel()
            if found:
                return found
            raise RuntimeError(f'rc-tunnel installer failed (code {code}); see private rc-tunnel-install.log')
    return None


def _read_pid1_rc_env() -> dict[str, str]:
    """Recover container-level rc-tunnel env vars stripped by sshd in RCC SSH sessions."""
    found: dict[str, str] = {}
    environ_path = Path('/proc/1/environ')
    try:
        raw = environ_path.read_bytes()
    except OSError:
        return found
    for entry in raw.split(b'\0'):
        if b'=' not in entry:
            continue
        key_b, val_b = entry.split(b'=', 1)
        try:
            key = key_b.decode('utf-8')
            val = val_b.decode('utf-8')
        except UnicodeDecodeError:
            continue
        if val and (key in ('FRP_BROKER_URL', 'FRP_BROKER_TLS_SERVER_NAME', 'RC_TUNNEL_CA_FILE')
                    or key.startswith(('FRP_BROKER_', 'RC_TUNNEL_'))):
            found[key] = val
    return found


def _rc_command_env(cmd: list[str]) -> dict[str, str]:
    env = dict(os.environ)
    for key, val in _read_pid1_rc_env().items():
        if not env.get(key):
            env[key] = val
    # Both the in-cluster broker (.svc.cluster.local) and frpc direct TCP must bypass egress HTTP proxies.
    for proxy_key in ('http_proxy', 'HTTP_PROXY', 'https_proxy', 'HTTPS_PROXY', 'all_proxy', 'ALL_PROXY'):
        env.pop(proxy_key, None)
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


def _frpc_identity(pid):
    # PID alone can be recycled, including across notebook restarts.
    try:
        stat = Path(f'/proc/{pid}/stat').read_text()
        if not stat.startswith(f'{pid} (frpc) '):
            return None
        ticks = int(stat.rsplit(')', 1)[1].split()[19])  # /proc stat field 22
        return [Path('/proc/sys/kernel/random/boot_id').read_text().strip(), ticks]
    except (OSError, IndexError, ValueError):
        return None


def _save_rc_receipt(receipt: Path, pid_file: Path, parsed: dict, *, exposed_output=None) -> None:
    record = {'url': parsed['url'], 'created_at': time.time()}
    if exposed_output and parsed['local_port'] == 8000 and parsed['pid']:
        process = _frpc_identity(parsed['pid'])
        if process:
            record['expose'] = {'pid': parsed['pid'], 'port': 8000, 'process': process,
                                'log_sha256': hashlib.sha256(exposed_output.encode()).hexdigest()}
    receipt.write_text(json.dumps(record), encoding='utf-8')
    if parsed.get('pid'):
        pid_file.write_text(str(parsed['pid']), encoding='utf-8')
    else:
        pid_file.unlink(missing_ok=True)


def _owns_rc_tunnel(work, pid, *, active_url=None):
    """Match a direct expose receipt. Only active status also supplies a URL."""
    if not pid:
        return False
    receipt, log, pid_file = (work / name for name in ('tunnel.json', 'tunnel.log', 'tunnel.pid'))
    try:
        if any(p.is_symlink() or not p.is_file() or p.stat().st_size > 65536 for p in (receipt, log, pid_file)):
            return False
        record = json.loads(receipt.read_text(encoding='utf-8'))
        output = log.read_text(encoding='utf-8').strip()
        parsed = _parse_rc_tunnel_output(output)
        process = _frpc_identity(pid)
        return (bool(process) and pid_file.read_text().strip() == str(pid)
                and not parsed['ambiguous'] and not parsed['inactive'] and parsed['pid'] == pid
                and parsed['local_port'] == 8000 and parsed['url'] and parsed['url'] == record['url']
                and (active_url is None or active_url == parsed['url'])
                and record['expose'] == {'pid': pid, 'port': 8000, 'process': process,
                                          'log_sha256': hashlib.sha256(output.encode()).hexdigest()})
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return False


def _rc_status(work: Path, rc_binary: str, *, recover=False):
    code, output, _ = _run_rc_command([rc_binary, 'status'], work / 'rc-tunnel-status.log', timeout=20.0)
    expired = RC_EXPIRED_RE.fullmatch(output) if code == 1 else None
    if expired:
        pid = int(expired[1])
        error = (f'AMD 公网隧道已过期，本地 FRPC PID {pid} 仍在运行。已保留原隧道。'
                 '请用 rc-tunnel status 核实归属，确认仅供本工作区使用后再手动执行 rc-tunnel stop 并重新生成公网链接。无需删除机器。')
        if not recover or not _owns_rc_tunnel(work, pid):
            raise RuntimeError(error)
        again, check, _ = _run_rc_command([rc_binary, 'status'], work / 'rc-tunnel-status.log', timeout=20.0)
        if again != 1 or check != output or not _owns_rc_tunnel(work, pid):
            raise RuntimeError('rc-tunnel 状态或归属已变化，已保留原隧道。请重新检查 rc-tunnel status。')
        stopped, _, _ = _run_rc_command([rc_binary, 'stop'], work / 'rc-tunnel-stop.log', timeout=20.0)
        if stopped != 0:
            raise RuntimeError('过期隧道清理未确认成功，已停止重试。请检查 rc-tunnel status。')
        return _rc_status(work, rc_binary)  # Require explicit idle before exposing again.
    parsed = _parse_rc_tunnel_output(output)
    if not parsed['ambiguous']:
        if (code == 0 and parsed['active'] and not parsed['inactive']
                and parsed['local_port'] == 8000 and parsed['url']):
            return parsed
        # Some rc-tunnel versions use exit status 1 when no tunnel is running.
        if (code in (0, 1) and parsed['inactive'] and not parsed['active']
                and not parsed['url'] and parsed['local_port'] is None and not parsed['pid']):
            return None
    port = parsed['local_port']
    if port is not None and port != 8000:
        raise RuntimeError(f'rc-tunnel 正在转发其他端口 {port}，已保留原隧道。请使用独立实例或平台提供的 8000 端口转发。')
    raise RuntimeError('无法确认 rc-tunnel 状态或 8000 端口映射，已保留原隧道。请检查 rc-tunnel status。')


def _start_rc_tunnel(work: Path, rc_binary: str):
    receipt, pid_file, log_file = work / 'tunnel.json', work / 'tunnel.pid', work / 'tunnel.log'
    print('Starting tunnel (rc-tunnel)...', flush=True)
    current = _rc_status(work, rc_binary, recover=True)
    if current:
        # _rc_status accepts only active mappings to 8000 with one URL. Leave
        # original proof intact on a match, never grant ownership from status.
        if not _owns_rc_tunnel(work, current['pid'], active_url=current['url']):
            _save_rc_receipt(receipt, pid_file, current)
        print(f"tunnel ready (reused): {current['url']}", flush=True)
        return None

    # Expose once only after an explicit idle status. Another notebook may win
    # the race, so never reset the instance-wide tunnel on a failed attempt.
    receipt.unlink(missing_ok=True)
    pid_file.unlink(missing_ok=True)
    code, output, live_proc = _run_rc_command(
        [rc_binary, 'expose', '--port', '8000'], log_file, timeout=45.0, wait_for_url=True
    )
    parsed = _parse_rc_tunnel_output(output)
    if parsed['ambiguous'] or parsed['local_port'] not in (None, 8000):
        raise RuntimeError('rc-tunnel 返回的端口或地址与 8000 端口转发不符，已保留原隧道。')
    exposed_output = output
    if code != 0 or not parsed['url'] or parsed['inactive'] or 'already running' in output.lower():
        exposed_output = None  # Reuse after a race never grants ownership.
        # A detached child may become ready after expose exits. Only reuse a
        # port-confirmed active tunnel, including after an already-running race.
        for attempt in range(5 if code in (None, 0) else 1):
            if attempt:
                time.sleep(0.5)
            parsed = _rc_status(work, rc_binary)
            if parsed:
                break
        else:
            raise RuntimeError(f'rc-tunnel failed (code {code}); see private tunnel.log')
    _save_rc_receipt(receipt, pid_file, parsed, exposed_output=exposed_output)
    print(f"tunnel ready: {parsed['url']}", flush=True)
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
