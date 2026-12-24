"""Managed local callback tunnel (cloudflared with localhost.run SSH fallback)."""
from __future__ import annotations

import atexit
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import threading
import time
import urllib.request


CLOUDFLARED_URL_RE = re.compile(r'https://[a-z0-9][a-z0-9-]*\.trycloudflare\.com\b', re.IGNORECASE)
LHR_URL_RE = re.compile(r'https://[a-z0-9][a-z0-9.-]*\.lhr\.life\b', re.IGNORECASE)
QUICK_TUNNEL_RE = re.compile(
    r'https://(?:[a-z0-9][a-z0-9-]*\.trycloudflare\.com|[a-z0-9][a-z0-9.-]*\.lhr\.life)\b',
    re.IGNORECASE,
)
_CLOUDFLARED_RELEASE_BASE = 'https://github.com/cloudflare/cloudflared/releases/latest/download'


class CallbackTunnelError(RuntimeError):
    """Actionable error surfaced to the panel UI when managing the callback tunnel."""


def is_quick_tunnel_url(url: str) -> bool:
    cleaned = (url or '').strip().rstrip('/')
    return bool(cleaned and QUICK_TUNNEL_RE.fullmatch(cleaned))


def _cloudflared_asset_name() -> str:
    system = platform.system().lower()
    machine = platform.machine().lower()
    is_arm64 = machine in ('arm64', 'aarch64')
    if system == 'windows':
        return 'cloudflared-windows-amd64.exe'
    if system == 'linux':
        return 'cloudflared-linux-arm64' if is_arm64 else 'cloudflared-linux-amd64'
    if system == 'darwin':
        return 'cloudflared-darwin-arm64.tgz' if is_arm64 else 'cloudflared-darwin-amd64.tgz'
    raise CallbackTunnelError(f'暂不支持在 {system} 上自动下载 cloudflared，请手动安装后重试')


def _download_cloudflared(destination: Path, attempts: int = 3) -> Path:
    asset = _cloudflared_asset_name()
    if asset.endswith('.tgz'):
        raise CallbackTunnelError('macOS 请先安装 cloudflared（例如 brew install cloudflared）后再一键开启回连隧道')
    raw_proxies = os.environ.get('KOMA_GITHUB_PROXY', '')
    prefixes = list(dict.fromkeys(p.strip().rstrip('/') for p in raw_proxies.split(',') if p.strip()))
    upstream = f'{_CLOUDFLARED_RELEASE_BASE}/{asset}'
    urls = [f'{prefix}/{upstream}' for prefix in prefixes] + [upstream]
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_suffix(destination.suffix + '.part')
    last_error: Exception | None = None
    total_attempts = max(attempts, len(urls))
    for attempt in range(1, total_attempts + 1):
        url = urls[min(attempt - 1, len(urls) - 1)]
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'koma-studio/1.0'})
            with urllib.request.urlopen(req, timeout=20) as resp, partial.open('wb') as out:
                shutil.copyfileobj(resp, out, length=256 * 1024)
            partial.replace(destination)
            if os.name != 'nt':
                destination.chmod(0o700)
            return destination
        except Exception as exc:
            last_error = exc
            partial.unlink(missing_ok=True)
            time.sleep(min(2 * attempt, 5))
    raise CallbackTunnelError(f'自动下载 cloudflared 失败：{last_error}')


def _diagnose_cloudflared_log(text: str) -> str:
    if '429 Too Many Requests' in text or 'error code: 1015' in text:
        return 'Cloudflare 临时隧道当前出口限流（HTTP 429 / 1015）'
    if 'context deadline exceeded' in text.lower() or 'i/o timeout' in text.lower():
        return '连接 Cloudflare 隧道超时'
    return 'cloudflared 隧道提前退出'


def _terminate_proc(proc: subprocess.Popen | None, log_handle=None) -> None:
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=3)
            except Exception:
                pass
    if log_handle is not None:
        try:
            log_handle.close()
        except Exception:
            pass


class CallbackTunnelManager:
    """Own a single loopback quick tunnel for the local Koma Studio panel."""

    def __init__(self, data_dir: Path | str):
        self.data_dir = Path(data_dir)
        self._lock = threading.Lock()
        self._process: subprocess.Popen | None = None
        self._url: str = ''
        self._provider: str = ''
        self._port: int = 0
        self._started_at: float = 0.0
        self._last_error: str = ''
        self._log_file = None
        atexit.register(self._atexit_stop)

    def _atexit_stop(self) -> None:
        try:
            self.stop()
        except Exception:
            pass

    def find_binary(self) -> Path | None:
        env_bin = (os.environ.get('KOMA_CLOUDFLARED') or '').strip()
        if env_bin:
            candidate = Path(env_bin).expanduser()
            if candidate.is_file():
                return candidate
        found = shutil.which('cloudflared')
        if found:
            return Path(found)
        exe = 'cloudflared.exe' if os.name == 'nt' else 'cloudflared'
        cached = self.data_dir / 'bin' / exe
        if cached.is_file():
            return cached
        return None

    def find_ssh(self) -> Path | None:
        found = shutil.which('ssh')
        return Path(found) if found else None

    def _ensure_binary(self) -> Path:
        existing = self.find_binary()
        if existing is not None:
            return existing
        exe = 'cloudflared.exe' if os.name == 'nt' else 'cloudflared'
        return _download_cloudflared(self.data_dir / 'bin' / exe)

    def _alive_locked(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def _cleanup_locked(self) -> None:
        proc = self._process
        log_handle = self._log_file
        self._process = None
        self._log_file = None
        self._url = ''
        self._provider = ''
        self._port = 0
        self._started_at = 0.0
        _terminate_proc(proc, log_handle)

    def is_live_url(self, url: str) -> bool:
        cleaned = (url or '').strip().rstrip('/')
        with self._lock:
            if not self._alive_locked():
                return False
            return bool(self._url and self._url == cleaned)

    def status(self) -> dict:
        with self._lock:
            if self._process is not None and self._process.poll() is not None:
                self._cleanup_locked()
            return {
                'active': self._alive_locked() and bool(self._url),
                'url': self._url if self._alive_locked() else '',
                'provider': self._provider if self._alive_locked() else '',
                'port': self._port if self._alive_locked() else 0,
                'started_at': self._started_at if self._alive_locked() else 0.0,
                'error': self._last_error,
                'binary_available': self.find_binary() is not None or self.find_ssh() is not None,
            }

    def stop(self) -> dict:
        with self._lock:
            previous_url = self._url
            self._last_error = ''
            self._cleanup_locked()
        return {**self.status(), 'stopped_url': previous_url}

    def _spawn_and_wait(
        self,
        cmd: list[str],
        log_path: Path,
        pattern: re.Pattern[str],
        *,
        timeout_seconds: float,
        diagnose,
    ) -> tuple[subprocess.Popen, object, str]:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        log_handle = log_path.open('wb')
        options = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {'start_new_session': True}
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                **options,
            )
        except Exception as exc:
            log_handle.close()
            raise CallbackTunnelError(f'启动隧道进程失败：{exc}') from None

        deadline = time.monotonic() + timeout_seconds
        url = ''
        try:
            while time.monotonic() < deadline:
                exited = proc.poll() is not None
                try:
                    text = log_path.read_text(encoding='utf-8', errors='replace')
                except OSError:
                    text = ''
                match = pattern.search(text)
                if match:
                    url = match.group(0).rstrip('/').lower()
                    if not exited:
                        return proc, log_handle, url
                if exited:
                    raise CallbackTunnelError(diagnose(text))
                time.sleep(0.35)
            try:
                text = log_path.read_text(encoding='utf-8', errors='replace')
            except OSError:
                text = ''
            raise CallbackTunnelError(diagnose(text) or '等待隧道分配公网地址超时')
        except BaseException:
            _terminate_proc(proc, log_handle)
            raise

    def _start_cloudflared(self, port: int, timeout_seconds: float) -> tuple[subprocess.Popen, object, str]:
        binary = self._ensure_binary()
        cmd = [
            str(binary),
            'tunnel',
            '--url', f'http://127.0.0.1:{port}',
            '--no-autoupdate',
        ]
        return self._spawn_and_wait(
            cmd,
            self.data_dir / 'callback-tunnel.log',
            CLOUDFLARED_URL_RE,
            timeout_seconds=min(timeout_seconds, 20.0),
            diagnose=_diagnose_cloudflared_log,
        )

    def _start_localhost_run(self, port: int, timeout_seconds: float) -> tuple[subprocess.Popen, object, str]:
        ssh_bin = self.find_ssh()
        if ssh_bin is None:
            raise CallbackTunnelError('本机未检测到 ssh 命令，无法启用 localhost.run 备用隧道')
        known_hosts = self.data_dir / 'tunnel_known_hosts'
        cmd = [
            str(ssh_bin),
            '-o', 'StrictHostKeyChecking=accept-new',
            '-o', f'UserKnownHostsFile={known_hosts}',
            '-o', 'ServerAliveInterval=30',
            '-o', 'ServerAliveCountMax=3',
            '-o', 'ExitOnForwardFailure=yes',
            '-o', 'ConnectTimeout=12',
            '-T',
            '-R', f'80:127.0.0.1:{port}',
            'nokey@localhost.run',
        ]
        return self._spawn_and_wait(
            cmd,
            self.data_dir / 'callback-tunnel-lhr.log',
            LHR_URL_RE,
            timeout_seconds=min(timeout_seconds, 20.0),
            diagnose=lambda text: 'localhost.run 备用 SSH 隧道未能连通',
        )

    def _is_throttled_locked(self) -> bool:
        if self._provider != 'localhost.run':
            return False
        if self._started_at and (time.time() - self._started_at) > 300:
            return True
        log_path = self.data_dir / 'callback-tunnel-lhr.log'
        try:
            tail = log_path.read_text(encoding='utf-8', errors='replace')[-2000:].lower()
        except OSError:
            return False
        return 'slowed by' in tail or 'is being slowed' in tail

    @staticmethod
    def _probe_healthz(url: str, timeout: float = 4.0) -> bool:
        try:
            req = urllib.request.Request(
                url.rstrip('/') + '/healthz',
                headers={'User-Agent': 'koma-studio/1.0', 'Cache-Control': 'no-cache'},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status == 200
        except Exception:
            return False

    def ensure(self, port: int, *, timeout_seconds: float = 35.0, force_rotate: bool = False) -> dict:
        if type(port) is not int or not 1 <= port <= 65535:
            raise CallbackTunnelError('本地面板端口无效，无法创建回连隧道')
        reuse_candidate = None
        with self._lock:
            if not force_rotate and self._alive_locked() and self._url and self._port == port and not self._is_throttled_locked():
                reuse_candidate = {
                    'active': True,
                    'url': self._url,
                    'provider': self._provider,
                    'port': self._port,
                    'started_at': self._started_at,
                    'error': '',
                    'binary_available': True,
                    'reused': True,
                }
        if reuse_candidate is not None and self._probe_healthz(reuse_candidate['url']):
            return reuse_candidate
        with self._lock:
            self._cleanup_locked()
            self._last_error = ''

        errors: list[str] = []
        proc = None
        log_handle = None
        url = ''
        provider = ''
        for name, starter in (('cloudflared', self._start_cloudflared), ('localhost.run', self._start_localhost_run)):
            try:
                proc, log_handle, url = starter(port, timeout_seconds)
                provider = name
                break
            except CallbackTunnelError as exc:
                errors.append(str(exc))

        if not url or proc is None:
            message = '；'.join(errors) + '。可切换代理节点后重试，或手动填写自有公网域名。'
            with self._lock:
                self._last_error = message
            raise CallbackTunnelError(message)

        with self._lock:
            if self._alive_locked():
                self._cleanup_locked()
            self._process = proc
            self._log_file = log_handle
            self._url = url
            self._provider = provider
            self._port = port
            self._started_at = time.time()
            self._last_error = ''
            return {
                'active': True,
                'url': self._url,
                'provider': self._provider,
                'port': self._port,
                'started_at': self._started_at,
                'error': '',
                'binary_available': True,
                'reused': False,
            }
