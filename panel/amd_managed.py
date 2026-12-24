"""Managed AMD Radeon Cloud lifecycle & SSH auto-deployment controller via official `rcc` CLI."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import threading
import time
from typing import Any, Callable


class AmdManagedError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


_URL_RE = re.compile(r'https://[^\s"\'<>]+', re.IGNORECASE)
_SECRET_LINE_RE = re.compile(r'(koma-node://\S+|(?:api_key|token|Authorization)["\s:=]+[^\s",}]+)', re.IGNORECASE)
_SAFE_ID_RE = re.compile(r'^[A-Za-z0-9_.:/@\-]{1,160}$')
_SAFE_HOST_RE = re.compile(r'^[A-Za-z0-9.\-]{1,200}$')

# Runtime files synced directly over SSH so AMD deployment never depends on GitHub reachability.
_SYNC_ROOT_FILES = (
    'LICENSE',
    'requirements.txt',
    'build_batch.py',
    'download_utils.py',
    'gateway_jobs.py',
    'koma_api.py',
    'koma_cleanup_guard.py',
    'koma_power.py',
    'koma_progress.py',
    'koma_security.py',
    'llm_runtime.py',
    'media_runtime.py',
    'model_cache.py',
    'notebook_channels.py',
    'video_support.py',
    'workflow_forms.py',
    'workflow_install.py',
    'workflow_support.py',
)
_SYNC_DIRS = (
    'notebooks',
    'colab',
    'workflows',
    'scripts',
    'panel',
)

DEFAULT_CONFIG = {
    'site': 'china',
    'env': '',
    'pod_type': '',
    'resource_template': '',
    'use_pvc': True,
    'mode': 'ondemand',
    'llm_preset': 'qwen4-amd-verified',
    'node_id': '',
}


def _sanitize_log(line: str) -> str:
    cleaned = _SECRET_LINE_RE.sub('[REDACTED]', line.strip())
    return cleaned[:240]


def _parse_json_output(raw: str) -> Any:
    text = (raw or '').strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        pass
    # Fallback: find the last JSON object/array block in stdout
    for idx in range(len(text) - 1, -1, -1):
        if text[idx] in '{[':
            try:
                return json.loads(text[idx:])
            except ValueError:
                continue
    return None


def _build_runtime_tarball(repo_root: Path) -> bytes:
    # Apply the same private-file policy even when the SSH source has no .git directory.
    from colab.build_bundle import source_path

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz', format=tarfile.PAX_FORMAT) as tar:
        def _add(file_path: Path):
            rel = file_path.relative_to(repo_root)
            if source_path(repo_root, rel.as_posix()) != rel.as_posix():
                return
            info = tar.gettarinfo(str(file_path), arcname=rel.as_posix())
            info.uid = 0
            info.gid = 0
            info.uname = 'root'
            info.gname = 'root'
            with file_path.open('rb') as handle:
                tar.addfile(info, handle)

        for filename in _SYNC_ROOT_FILES:
            _add(repo_root / filename)
        for dirname in _SYNC_DIRS:
            base = repo_root / dirname
            if base.is_dir():
                for path in sorted(base.rglob('*')):
                    _add(path)
    return buf.getvalue()


def _pick_catalog_defaults(catalog: dict) -> dict:
    """Choose sensible approved GPU defaults (prefer Base/PyTorch image with built-in sshd)."""
    envs = catalog.get('environments') or []
    pools = catalog.get('resource_pools') or []
    templates = catalog.get('resource_templates') or []

    def _id_of(item: dict) -> str:
        return str(item.get('id') or item.get('name') or '').strip()

    chosen_env = ''
    for item in envs:
        text = ' '.join(str(item.get(k) or '') for k in ('id', 'name', 'display_name', 'image')).lower()
        if any(tok in text for tok in ('pytorch', 'base', 'rocm')):
            chosen_env = _id_of(item)
            break
    if not chosen_env and envs:
        chosen_env = _id_of(envs[0])

    chosen_pool = ''
    for item in pools:
        text = ' '.join(str(item.get(k) or '') for k in ('id', 'name', 'display_name')).lower()
        if 'one-click' in text or 'notebook' in text or 'gpu' in text:
            chosen_pool = _id_of(item)
            break
    if not chosen_pool and pools:
        chosen_pool = _id_of(pools[0])

    chosen_tpl = ''
    for item in templates:
        gpus = item.get('gpu_count') or item.get('gpus') or item.get('gpu') or 0
        if isinstance(gpus, (int, float)) and gpus >= 1:
            chosen_tpl = _id_of(item)
            break
    if not chosen_tpl and templates:
        chosen_tpl = _id_of(templates[0])

    return {
        'env': chosen_env,
        'pod_type': chosen_pool,
        'resource_template': chosen_tpl,
    }


def _normalize_catalog(raw: Any) -> dict:
    items = []
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict):
        if isinstance(raw.get('items'), list):
            items = raw['items']
        else:
            for kind_key, kind_name in (
                ('environments', 'environment'),
                ('resource_pools', 'resource_pool'),
                ('resource_templates', 'resource_template'),
            ):
                entries = raw.get(kind_key)
                if isinstance(entries, list):
                    for entry in entries:
                        if isinstance(entry, dict):
                            items.append({**entry, 'kind': entry.get('kind') or kind_name})

    envs, pools, templates = [], [], []
    for item in items:
        if not isinstance(item, dict):
            continue
        kind = str(item.get('kind') or item.get('type') or '').strip().lower()
        entry = {
            'id': str(item.get('id') or item.get('name') or '').strip(),
            'name': str(item.get('display_name') or item.get('name') or item.get('id') or '').strip(),
            'description': str(item.get('description') or '')[:160],
            'image': str(item.get('image') or ''),
            'gpu_count': item.get('gpu_count') or item.get('gpus') or item.get('default_gpu'),
        }
        if not entry['id']:
            continue
        if 'env' in kind:
            envs.append(entry)
        elif 'pool' in kind:
            pools.append(entry)
        elif 'template' in kind:
            templates.append(entry)
    result = {
        'environments': envs,
        'resource_pools': pools,
        'resource_templates': templates,
    }
    result['defaults'] = _pick_catalog_defaults(result)
    return result


class AmdManagedManager:
    """Manages AMD Radeon Cloud login, SSH key registration, GPU instance creation, SSH deployment, and teardown."""

    def __init__(self, data_dir: Path, repo_root: Path):
        self.data_dir = Path(data_dir)
        self.repo_root = Path(repo_root)
        self.config_path = self.data_dir / 'amd-managed.json'
        self.cred_dir = self.data_dir / 'credentials'
        self.ssh_key_path = self.cred_dir / 'amd_ed25519'
        self.known_hosts_path = self.data_dir / 'amd_known_hosts'

        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._config = self._load_config()
        self._status_cache: dict[str, Any] = {}
        self._status_at = 0.0
        self._catalog_cache: dict[str, Any] = {}
        self._catalog_at = 0.0
        self._login_proc: subprocess.Popen | None = None
        self._login_flow: dict[str, Any] = {
            'active': False, 'url': '', 'status': 'idle', 'error': '', 'started_at': 0.0,
        }
        self._deploy: dict[str, Any] = {
            'active': False, 'phase': 'idle', 'detail': '', 'error': '',
            'node_id': self._config.get('node_id', ''), 'started_at': 0.0, 'logs': [],
        }

    def _load_config(self) -> dict:
        cfg = dict(DEFAULT_CONFIG)
        if self.config_path.is_file():
            try:
                saved = json.loads(self.config_path.read_text(encoding='utf-8'))
                if isinstance(saved, dict):
                    for key in DEFAULT_CONFIG:
                        if key in saved:
                            cfg[key] = saved[key]
            except (OSError, ValueError):
                pass
        return cfg

    def _save_config_locked(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.config_path.with_suffix('.tmp')
        tmp.write_text(json.dumps(self._config, ensure_ascii=False, indent=2), encoding='utf-8')
        tmp.replace(self.config_path)

    def _append_log(self, message: str) -> None:
        line = _sanitize_log(message)
        if not line:
            return
        with self._lock:
            logs = self._deploy['logs']
            logs.append({'t': int(time.time() * 1000), 'msg': line})
            if len(logs) > 60:
                del logs[:-60]

    def _set_deploy(self, **patch: Any) -> None:
        with self._lock:
            self._deploy.update(patch)

    def _rcc_binary(self) -> list[str] | None:
        found = shutil.which('rcc')
        if found:
            return [found]
        exe_dir = Path(sys.executable).resolve().parent
        for directory in (exe_dir, exe_dir / 'Scripts'):
            for name in ('rcc.exe', 'rcc'):
                cand = directory / name
                if cand.is_file():
                    return [str(cand)]
        user_scripts = Path.home() / 'AppData/Roaming/Python' / f'Python{sys.version_info.major}{sys.version_info.minor}' / 'Scripts'
        for name in ('rcc.exe', 'rcc'):
            cand = user_scripts / name
            if cand.is_file():
                return [str(cand)]
        try:
            import amd_oneclick_sdk  # noqa: F401
            return [sys.executable, '-m', 'amd_oneclick_sdk.cli']
        except Exception:
            return None

    def install_cli(self) -> dict[str, Any]:
        if self._rcc_binary() is not None:
            return self.get_status(refresh=True)
        cmd = [sys.executable, '-m', 'pip', 'install', '--no-input', 'amd-oneclick-sdk>=1.1,<2']
        env = dict(os.environ, PYTHONUTF8='1', PYTHONUNBUFFERED='1')
        creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, encoding='utf-8', errors='replace',
                timeout=180, env=env, creationflags=creationflags,
            )
        except subprocess.TimeoutExpired:
            raise AmdManagedError(504, '自动安装 amd-oneclick-sdk 超时，请稍后重试或手动执行 pip install amd-oneclick-sdk') from None
        except OSError as exc:
            raise AmdManagedError(500, f'无法调用 pip 自动安装：{exc}') from None
        if proc.returncode != 0:
            err = _sanitize_log(proc.stderr or proc.stdout or '')[:240]
            raise AmdManagedError(500, f'自动安装 amd-oneclick-sdk 失败：{err or "请检查网络后重试"}')
        if self._rcc_binary() is None:
            raise AmdManagedError(500, '安装命令已完成但未找到 rcc 可执行文件，请重启服务后再试')
        return self.get_status(refresh=True)

    def _rcc_env(self) -> dict[str, str]:
        env = dict(os.environ, PYTHONUTF8='1', PYTHONUNBUFFERED='1')
        rcc_dir = str(env.get('RCC_CONFIG_DIR') or '').strip()
        if rcc_dir:
            Path(rcc_dir).mkdir(parents=True, exist_ok=True)
        return env

    def _run_rcc(self, args: list[str], *, timeout: float = 45.0, expect_json: bool = True) -> tuple[int, Any, str]:
        cmd = self._rcc_binary()
        if not cmd:
            raise AmdManagedError(503, '未安装 AMD 官方 CLI（amd-oneclick-sdk / rcc），请先运行 pip install amd-oneclick-sdk')
        full = list(cmd) + (['--output', 'json'] if expect_json and '--output' not in args and '--json' not in args else []) + list(args)
        env = self._rcc_env()
        creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0
        try:
            proc = subprocess.run(
                full, capture_output=True, text=True, encoding='utf-8', errors='replace',
                timeout=timeout, env=env, creationflags=creationflags,
            )
        except subprocess.TimeoutExpired:
            raise AmdManagedError(504, f'执行 rcc {" ".join(args[:2])} 超时') from None
        except OSError as exc:
            raise AmdManagedError(500, f'无法启动 rcc CLI：{exc}') from None
        parsed = _parse_json_output(proc.stdout) if expect_json else proc.stdout
        err_text = _sanitize_log(proc.stderr or proc.stdout or '')
        return proc.returncode, parsed, err_text

    def _ensure_local_keypair(self) -> Path:
        self.cred_dir.mkdir(parents=True, exist_ok=True)
        pub_path = self.ssh_key_path.with_suffix('.pub')
        if self.ssh_key_path.is_file() and pub_path.is_file():
            return self.ssh_key_path
        ssh_keygen = shutil.which('ssh-keygen')
        if not ssh_keygen:
            raise AmdManagedError(500, '本机未找到 ssh-keygen，请先安装 OpenSSH 客户端')
        self.ssh_key_path.unlink(missing_ok=True)
        pub_path.unlink(missing_ok=True)
        creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0
        proc = subprocess.run(
            [ssh_keygen, '-t', 'ed25519', '-N', '', '-C', 'koma-studio-amd', '-f', str(self.ssh_key_path)],
            capture_output=True, text=True, timeout=20, creationflags=creationflags,
        )
        if proc.returncode != 0 or not self.ssh_key_path.is_file() or not pub_path.is_file():
            raise AmdManagedError(500, f'生成 SSH 密钥失败：{_sanitize_log(proc.stderr or proc.stdout)}')
        if os.name != 'nt':
            self.ssh_key_path.chmod(0o600)
        return self.ssh_key_path

    def ensure_ssh_key(self) -> dict:
        key_path = self._ensure_local_keypair()
        rc, data, err = self._run_rcc(['instance', 'add-key', '--identity-file', str(key_path)], timeout=35)
        if rc != 0:
            raise AmdManagedError(502, f'向 AMD Radeon Cloud 注册 SSH 公钥失败：{err or "请确认已完成 AMD 账号授权"}')
        return {'ok': True, 'key_path': str(key_path), 'result': data}

    def import_ssh_key(self, private_key_text: str) -> dict:
        raw = str(private_key_text or '').replace('\r\n', '\n').strip() + '\n'
        if 'PRIVATE KEY-----' not in raw or len(raw) > 32768:
            raise AmdManagedError(400, '请提供有效的 OpenSSH 私钥文件内容（例如 amd_ed25519 或 id_ed25519）')
        ssh_keygen = shutil.which('ssh-keygen')
        if not ssh_keygen:
            raise AmdManagedError(500, '本机未找到 ssh-keygen，请先安装 OpenSSH 客户端')
        self.cred_dir.mkdir(parents=True, exist_ok=True)
        tmp_key = self.cred_dir / f'.amd_key_import_{os.getpid()}.tmp'
        try:
            tmp_key.write_text(raw, encoding='utf-8')
            if os.name != 'nt':
                tmp_key.chmod(0o600)
            creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0
            proc = subprocess.run(
                [ssh_keygen, '-y', '-P', '', '-f', str(tmp_key)],
                capture_output=True, text=True, timeout=15, creationflags=creationflags,
            )
            if proc.returncode != 0 or not proc.stdout.strip().startswith('ssh-'):
                raise AmdManagedError(400, '私钥格式无效或带有密码短语，请导入无口令的 OpenSSH 私钥')
            pub_text = proc.stdout.strip() + '\n'
            tmp_key.replace(self.ssh_key_path)
            if os.name != 'nt':
                self.ssh_key_path.chmod(0o600)
            pub_path = self.ssh_key_path.with_suffix('.pub')
            pub_path.write_text(pub_text, encoding='utf-8')
            if os.name != 'nt':
                pub_path.chmod(0o644)
        finally:
            tmp_key.unlink(missing_ok=True)
        # Best-effort sync public key to AMD account as well
        try:
            self._run_rcc(['instance', 'add-key', '--identity-file', str(self.ssh_key_path)], timeout=35)
        except Exception:
            pass
        return {'ok': True, 'key_path': str(self.ssh_key_path)}

    def save_config(self, patch: dict) -> dict:
        if not isinstance(patch, dict):
            raise AmdManagedError(400, '配置格式无效')
        with self._lock:
            next_cfg = dict(self._config)
            if 'site' in patch:
                site = str(patch['site'] or 'china').strip().lower()
                if site not in ('china', 'global'):
                    raise AmdManagedError(400, '站点仅支持 china 或 global')
                next_cfg['site'] = site
            if 'mode' in patch:
                mode = str(patch['mode'] or 'ondemand').strip().lower()
                if mode not in ('ondemand', 'chat', 'image'):
                    raise AmdManagedError(400, '部署模式仅支持 ondemand、chat 或 image')
                next_cfg['mode'] = mode
            if 'use_pvc' in patch:
                next_cfg['use_pvc'] = bool(patch['use_pvc'])
            for field in ('env', 'pod_type', 'resource_template', 'llm_preset'):
                if field in patch:
                    val = str(patch[field] or '').strip()
                    if val and not _SAFE_ID_RE.fullmatch(val):
                        raise AmdManagedError(400, f'{field} 参数格式无效')
                    next_cfg[field] = val
            self._config = next_cfg
            self._save_config_locked()
            return dict(self._config)

    def get_catalog(self, refresh: bool = False) -> dict:
        now = time.time()
        with self._lock:
            if not refresh and self._catalog_cache and now - self._catalog_at < 60:
                return dict(self._catalog_cache)
        rc, data, err = self._run_rcc(['catalog', 'list'], timeout=35)
        if rc != 0 or data is None:
            raise AmdManagedError(502, f'读取 AMD 可用资源目录失败：{err or "请先授权 AMD 账号"}')
        normalized = _normalize_catalog(data)
        with self._lock:
            self._catalog_cache = normalized
            self._catalog_at = time.time()
        return normalized

    def _fetch_remote_status(self) -> dict:
        if not self._rcc_binary():
            return {'rcc_installed': False, 'authenticated': False, 'account': None, 'credits': None, 'instance': None, 'error': ''}
        rc, data, err = self._run_rcc(['status'], timeout=25)
        if rc != 0 or not isinstance(data, dict):
            unauth = any(tok in err.lower() for tok in ('not logged in', 'no account', 'login', 'unauthenticated', 'unauthorized', 'token', 'configuration'))
            return {
                'rcc_installed': True,
                'authenticated': False,
                'account': None,
                'credits': None,
                'instance': None,
                'error': '' if unauth else err,
            }
        account = data.get('account') if isinstance(data.get('account'), dict) else {}
        credits = data.get('credits') if isinstance(data.get('credits'), dict) else None
        raw_inst = data.get('instance') if isinstance(data.get('instance'), dict) else None
        inst = None
        if raw_inst and (raw_inst.get('instance_id') or raw_inst.get('status') not in (None, '', 'none', 'deleted', 'terminated')):
            ssh_host = str(raw_inst.get('ssh_host') or '').strip()
            ssh_port = raw_inst.get('ssh_port')
            inst = {
                'exists': True,
                'instance_id': str(raw_inst.get('instance_id') or ''),
                'status': str(raw_inst.get('status') or ''),
                'ready': bool(raw_inst.get('ready')),
                'message': str(raw_inst.get('message') or ''),
                'url': str(raw_inst.get('url') or ''),
                'ssh_host': ssh_host,
                'ssh_port': int(ssh_port) if isinstance(ssh_port, (int, float)) and int(ssh_port) > 0 else 0,
                'ssh_username': str(raw_inst.get('ssh_username') or 'root'),
                'ssh_ready': bool(ssh_host and isinstance(ssh_port, (int, float)) and int(ssh_port) > 0),
            }
        errors = data.get('errors') if isinstance(data.get('errors'), dict) else {}
        return {
            'rcc_installed': True,
            'authenticated': bool(account.get('email') or account.get('name') or credits is not None),
            'account': account or None,
            'credits': credits,
            'instance': inst,
            'error': str(errors.get('account') or errors.get('instance') or ''),
        }

    def get_status(self, refresh: bool = False) -> dict:
        now = time.time()
        with self._lock:
            cached = dict(self._status_cache) if (not refresh and self._status_cache and now - self._status_at < 8) else None
        if cached is None:
            cached = self._fetch_remote_status()
            with self._lock:
                self._status_cache = cached
                self._status_at = time.time()
        pub_path = self.ssh_key_path.with_suffix('.pub')
        pub_key = ''
        if pub_path.is_file():
            try:
                raw_pub = pub_path.read_text(encoding='utf-8').strip()
                if raw_pub.startswith('ssh-'):
                    pub_key = raw_pub
            except OSError:
                pass
        with self._lock:
            return {
                'ok': True,
                **cached,
                'ssh_key_ready': self.ssh_key_path.is_file() and pub_path.is_file(),
                'ssh_public_key': pub_key,
                'login_flow': dict(self._login_flow),
                'deploy': {**self._deploy, 'logs': list(self._deploy['logs'])},
                'config': dict(self._config),
            }

    def start_login(self, site: str = 'china') -> dict:
        cmd = self._rcc_binary()
        if not cmd:
            raise AmdManagedError(503, '未安装 AMD 官方 CLI（amd-oneclick-sdk），请先安装后再授权')
        site = 'global' if str(site or '').strip().lower() == 'global' else 'china'
        self.save_config({'site': site})
        with self._lock:
            if self._login_flow['active'] and self._login_flow.get('url'):
                return {'ok': True, 'login_flow': dict(self._login_flow)}
            if self._login_proc and self._login_proc.poll() is None:
                try:
                    self._login_proc.terminate()
                except Exception:
                    pass
            self._login_flow = {
                'active': True, 'url': '', 'status': 'starting', 'error': '', 'started_at': time.time(),
            }
        url_ready = threading.Event()

        def _worker():
            env = self._rcc_env()
            creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0
            try:
                proc = subprocess.Popen(
                    list(cmd) + ['auth', 'login', '--site', site, '--no-browser', '--device-name', 'Koma Studio', '--timeout', '300'],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding='utf-8', errors='replace', env=env, creationflags=creationflags,
                )
                with self._lock:
                    self._login_proc = proc
                lines = []
                assert proc.stdout is not None
                for raw in proc.stdout:
                    line = raw.strip()
                    if not line:
                        continue
                    lines.append(line)
                    match = _URL_RE.search(line)
                    if match:
                        found_url = match.group(0).rstrip('.,;)')
                        with self._lock:
                            if not self._login_flow['url']:
                                self._login_flow['url'] = found_url
                                self._login_flow['status'] = 'awaiting_approval'
                        url_ready.set()
                rc = proc.wait(timeout=30)
                if rc == 0:
                    ssh_err = ''
                    try:
                        self.ensure_ssh_key()
                    except Exception as exc:
                        ssh_err = _sanitize_log(str(exc))
                    with self._lock:
                        self._login_flow.update(active=False, status='authorized', error=ssh_err)
                        self._status_at = 0.0
                        self._catalog_at = 0.0
                else:
                    msg = _sanitize_log(lines[-1] if lines else f'授权未完成（退出码 {rc}）')
                    with self._lock:
                        self._login_flow.update(active=False, status='failed', error=msg)
            except Exception as exc:
                with self._lock:
                    self._login_flow.update(active=False, status='failed', error=_sanitize_log(str(exc)))
            finally:
                url_ready.set()

        threading.Thread(target=_worker, name='amd-rcc-login', daemon=True).start()
        url_ready.wait(timeout=15.0)
        with self._lock:
            flow = dict(self._login_flow)
        if flow['status'] == 'failed':
            raise AmdManagedError(502, flow['error'] or '启动 AMD 浏览器授权失败')
        return {'ok': True, 'login_flow': flow}

    def logout(self) -> dict:
        with self._lock:
            if self._login_proc and self._login_proc.poll() is None:
                try:
                    self._login_proc.terminate()
                except Exception:
                    pass
            self._login_flow = {'active': False, 'url': '', 'status': 'idle', 'error': '', 'started_at': 0.0}
        rc, _, err = self._run_rcc(['auth', 'logout'], timeout=20, expect_json=False)
        with self._lock:
            self._status_at = 0.0
            self._catalog_at = 0.0
        if rc != 0 and 'not logged in' not in err.lower():
            raise AmdManagedError(502, f'退出 AMD 授权失败：{err}')
        return {'ok': True}

    def _ssh_base_cmd(self, host: str, port: int, user: str = 'root') -> list[str]:
        if not _SAFE_HOST_RE.fullmatch(host) or not (1 <= int(port) <= 65535):
            raise AmdManagedError(502, 'AMD 实例 SSH 地址无效')
        ssh_bin = shutil.which('ssh')
        if not ssh_bin:
            raise AmdManagedError(500, '本机未找到 ssh 客户端，请确认 Windows OpenSSH 已安装')
        return [
            ssh_bin,
            '-i', str(self.ssh_key_path),
            '-p', str(int(port)),
            '-o', 'StrictHostKeyChecking=accept-new',
            '-o', f'UserKnownHostsFile={self.known_hosts_path}',
            '-o', 'BatchMode=yes',
            '-o', 'ConnectTimeout=15',
            '-o', 'ServerAliveInterval=20',
            '-o', 'ServerAliveCountMax=3',
            f'{user}@{host}',
        ]

    def _clear_known_host(self, host: str, port: int) -> None:
        ssh_keygen = shutil.which('ssh-keygen')
        if not ssh_keygen or not self.known_hosts_path.is_file():
            return
        creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0
        subprocess.run(
            [ssh_keygen, '-f', str(self.known_hosts_path), '-R', f'[{host}]:{int(port)}'],
            capture_output=True, text=True, timeout=10, creationflags=creationflags,
        )

    def _ssh_exec(self, host: str, port: int, remote_cmd: str, *, user: str = 'root',
                  stdin_bytes: bytes | None = None, timeout: float = 120.0) -> tuple[int, str, str]:
        creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0
        for attempt in range(2):
            cmd = self._ssh_base_cmd(host, port, user) + [remote_cmd]
            proc = subprocess.run(
                cmd, input=stdin_bytes, capture_output=True, timeout=timeout, creationflags=creationflags,
            )
            out = (proc.stdout or b'').decode('utf-8', errors='replace')
            err = (proc.stderr or b'').decode('utf-8', errors='replace')
            if proc.returncode != 0 and attempt == 0 and 'remote host identification has changed' in err.lower():
                self._clear_known_host(host, port)
                continue
            return proc.returncode, out, err
        return 1, '', 'SSH 执行失败'

    def _wait_ssh_ready(self, host: str, port: int, user: str = 'root', timeout: float = 120.0, *, reused_instance: bool = False) -> None:
        deadline = time.time() + timeout
        last_err = ''
        auth_denied_count = 0
        auth_limit = 2 if reused_instance else 4
        while time.time() < deadline:
            if self._cancel.is_set():
                raise AmdManagedError(499, '已取消部署')
            rc, out, err = self._ssh_exec(host, port, 'echo koma-ssh-ready', user=user, timeout=20)
            if rc == 0 and 'koma-ssh-ready' in out:
                return
            last_err = _sanitize_log(err or out)
            if 'permission denied' in (err or '').lower() and 'publickey' in (err or '').lower():
                auth_denied_count += 1
                if auth_denied_count >= auth_limit:
                    raise AmdManagedError(
                        403,
                        'SSH 公钥鉴权失败（Permission denied）：当前已开机的实例是用其他电脑/旧密钥创建的。无需销毁重排队：点上方「导入已有 SSH 私钥」导入对应密钥（如 amd_ed25519 / id_ed25519）即可直接连上；如果没有旧私钥，再点「销毁实例」重建。',
                    )
            else:
                auth_denied_count = 0
            time.sleep(3)
        raise AmdManagedError(504, f'等待 AMD 实例 SSH 就绪超时：{last_err or "端口暂不可达"}')

    def cancel_deploy(self) -> dict:
        self._cancel.set()
        self._set_deploy(detail='正在取消部署…')
        return {'ok': True}

    def start_deploy(self, options: dict, on_connect_node: Callable[[dict], dict]) -> dict:
        if options:
            self.save_config(options)
        with self._lock:
            if self._deploy['active']:
                return {'ok': True, 'deploy': {**self._deploy, 'logs': list(self._deploy['logs'])}, 'msg': '部署正在进行中'}
            self._cancel.clear()
            self._deploy = {
                'active': True, 'phase': 'checking', 'detail': '正在核查 AMD 授权与 SSH 公钥…',
                'error': '', 'node_id': self._config.get('node_id', ''), 'started_at': time.time(), 'logs': [],
            }
            cfg = dict(self._config)

        def _worker():
            try:
                self._run_deploy_pipeline(cfg, on_connect_node)
            except AmdManagedError as exc:
                self._append_log(f'部署失败：{exc.message}')
                self._set_deploy(active=False, phase='error', detail=exc.message, error=exc.message)
            except Exception as exc:
                msg = _sanitize_log(str(exc)) or 'AMD 自动部署失败'
                self._append_log(f'部署异常：{msg}')
                self._set_deploy(active=False, phase='error', detail=msg, error=msg)
            finally:
                with self._lock:
                    self._status_at = 0.0

        threading.Thread(target=_worker, name='amd-managed-deploy', daemon=True).start()
        return {'ok': True, 'msg': '已启动 AMD 自动托管部署'}

    def _run_deploy_pipeline(self, cfg: dict, on_connect_node: Callable[[dict], dict]) -> None:
        self._append_log('1/5 检查 AMD 登录态并注册 SSH 公钥…')
        st = self._fetch_remote_status()
        if not st.get('rcc_installed'):
            raise AmdManagedError(503, '未安装 AMD 官方 CLI（amd-oneclick-sdk）')
        if not st.get('authenticated'):
            raise AmdManagedError(401, '请先点击「一键授权 AMD 账号」完成登录')

        self.ensure_ssh_key()
        inst = st.get('instance')

        reused_instance = False
        if inst and inst.get('exists'):
            reused_instance = True
            self._append_log(f'检测到已有实例：{inst.get("instance_id") or inst.get("status")}')
            if inst.get('ready') and not inst.get('ssh_ready'):
                raise AmdManagedError(
                    409,
                    '当前运行中的 AMD 实例是在添加 SSH 公钥前创建的，未开启 SSH。请先点击「销毁实例释放算力」，再点「一键开机并部署」，新实例将自动开启 SSH 并保留持久化工作区。',
                )
        else:
            self._set_deploy(phase='creating', detail='正在向 AMD Radeon Cloud 申请 GPU 实例…')
            self._append_log('2/5 读取可用 GPU 规格并创建实例…')
            env_id, pool_id, tpl_id = cfg.get('env', ''), cfg.get('pod_type', ''), cfg.get('resource_template', '')
            if not (env_id and pool_id and tpl_id):
                cat = self.get_catalog(refresh=True)
                defaults = cat.get('defaults') or {}
                env_id = env_id or defaults.get('env', '')
                pool_id = pool_id or defaults.get('pod_type', '')
                tpl_id = tpl_id or defaults.get('resource_template', '')
            create_args = ['instance', 'create', '--no-wait']
            if env_id:
                create_args.extend(['--env', env_id])
            if pool_id:
                create_args.extend(['--pod-type', pool_id])
            if tpl_id:
                create_args.extend(['--resource-template', tpl_id])
            create_args.append('--use-pvc' if cfg.get('use_pvc', True) else '--no-pvc')
            rc, _, err = self._run_rcc(create_args, timeout=60)
            if rc != 0:
                raise AmdManagedError(502, f'创建 AMD GPU 实例失败：{err}')
            self._append_log('已提交 AMD 实例创建请求，等待 GPU 分配与 SSH 启动…')

        # Wait until instance is ready AND ssh_host/ssh_port exist
        self._set_deploy(phase='creating', detail='等待 AMD 实例就绪并分配 SSH 端口…')
        deadline = time.time() + 480
        while time.time() < deadline:
            if self._cancel.is_set():
                raise AmdManagedError(499, '已取消部署')
            st = self._fetch_remote_status()
            with self._lock:
                self._status_cache = st
                self._status_at = time.time()
            inst = st.get('instance')
            if inst and str(inst.get('status') or '').lower() in ('failed', 'error'):
                raise AmdManagedError(502, f'AMD 实例创建失败：{inst.get("message") or inst.get("status")}')
            if inst and inst.get('ready') and inst.get('ssh_ready'):
                break
            if inst and inst.get('ready') and not inst.get('ssh_ready'):
                self._set_deploy(detail='实例已就绪，正在等待平台配置 SSH 服务…')
            time.sleep(4)
        else:
            raise AmdManagedError(504, '等待 AMD 实例就绪超时（8 分钟）')

        host = inst['ssh_host']
        port = inst['ssh_port']
        user = inst.get('ssh_username') or 'root'
        self._append_log(f'3/5 实例已就绪，正在建立 SSH 连接（{host}:{port}）…')
        self._set_deploy(phase='deploying', detail=f'正在通过 SSH 连接实例（{host}:{port}）…')
        self._wait_ssh_ready(host, port, user=user, timeout=120, reused_instance=reused_instance)

        # Sync runtime source directly over SSH (zero GitHub dependency!)
        self._append_log('4/5 正在通过 SSH 直接同步 Koma 运行时代码（无需访问 GitHub）…')
        self._set_deploy(phase='deploying', detail='正在通过 SSH 同步 Koma 运行时代码…')
        tar_bytes = _build_runtime_tarball(self.repo_root)
        rc, _, err = self._ssh_exec(
            host, port,
            'mkdir -p /workspace/moss-kaggle && tar -xzf - -C /workspace/moss-kaggle',
            user=user, stdin_bytes=tar_bytes, timeout=90,
        )
        if rc != 0:
            raise AmdManagedError(502, f'SSH 同步代码失败：{_sanitize_log(err)}')
        self._append_log(f'代码同步完成（{len(tar_bytes) // 1024} KiB），正在清理旧进程并启动模型服务…')

        # Stop any old services before starting bootstrap
        self._ssh_exec(
            host, port,
            "pkill -f '[n]otebooks/bootstrap\\.py|llama-server|koma_api|panel/panel\\.py|rc-tunnel|cloudflared' || true",
            user=user, timeout=20,
        )

        # Run bootstrap.py over SSH streaming progress
        mode = cfg.get('mode', 'ondemand')
        preset = cfg.get('llm_preset') or 'qwen4-amd-verified'
        if mode == 'ondemand':
            boot_args = '--provider amd --instance-type gpu --tunnel --with-panel --with-llm --download-connections 128'
            self._set_deploy(phase='deploying', detail='正在 AMD GPU 上快速启动网关与公网隧道（不预下大模型）…')
        elif mode == 'image':
            boot_args = '--provider amd --instance-type gpu --tunnel --with-panel --builtin-models --model-source hf-mirror --download-connections 128'
            self._set_deploy(phase='deploying', detail='正在 AMD GPU 上部署 MOSS 生图引擎与公网隧道…')
        else:
            boot_args = f'--provider amd --instance-type gpu --tunnel --with-panel --llm-preset {shlex.quote(preset)} --download-connections 128'
            self._set_deploy(phase='deploying', detail=f'正在 AMD GPU 上部署对话模型（{preset}）与公网隧道…')

        remote_boot = f'cd /workspace/moss-kaggle && python3 -u notebooks/bootstrap.py {boot_args}'
        creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0
        proc = subprocess.Popen(
            self._ssh_base_cmd(host, port, user) + [remote_boot],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding='utf-8', errors='replace', creationflags=creationflags,
        )
        assert proc.stdout is not None
        last_line = ''
        for raw in proc.stdout:
            if self._cancel.is_set():
                proc.terminate()
                raise AmdManagedError(499, '已取消部署')
            clean = _sanitize_log(raw)
            if clean:
                last_line = clean
                self._append_log(clean)
        rc = proc.wait(timeout=30)
        if rc != 0:
            raise AmdManagedError(502, f'AMD 实例启动脚本退出（码 {rc}）：{last_line or "请查看实例日志"}')

        # Fetch private node.json over SSH and auto-connect to Koma Studio NodePool
        self._append_log('5/5 正在读取网关凭据并自动接入 Koma Studio 算力池…')
        self._set_deploy(phase='connecting', detail='正在自动接入 AMD 节点并验证网关健康…')
        rc, raw_node, err = self._ssh_exec(
            host, port, 'cat /workspace/moss-kaggle/koma-notebook-runtime/node.json', user=user, timeout=20,
        )
        if rc != 0 or not raw_node.strip():
            raise AmdManagedError(502, f'未能读取 AMD 实例生成的 node.json：{_sanitize_log(err)}')
        try:
            receipt = json.loads(raw_node)
        except ValueError as exc:
            raise AmdManagedError(502, f'解析 node.json 失败：{exc}') from None
        if not isinstance(receipt, dict) or not receipt.get('url') or not receipt.get('api_key'):
            raise AmdManagedError(502, 'AMD 实例返回的 node.json 缺少网关地址或密钥')

        connected = on_connect_node(receipt)
        node_id = str((connected or {}).get('id') or '')
        with self._lock:
            self._config['node_id'] = node_id
            self._save_config_locked()
        self._append_log('AMD 节点已自动接入并验证在线，可直接对话、生图或外部 API 调用！')
        self._set_deploy(active=False, phase='ready', detail='AMD 自动托管实例已就绪并接入工作台', error='', node_id=node_id)

    def destroy_instance(self, on_disconnect_node: Callable[[str], None] | None = None) -> dict:
        self._cancel.set()
        rc, data, err = self._run_rcc(['instance', 'delete', '--yes'], timeout=45)
        if rc != 0 and 'no running' not in err.lower() and 'not found' not in err.lower() and 'no instance' not in err.lower():
            raise AmdManagedError(502, f'销毁 AMD 实例失败：{err}')
        with self._lock:
            self._status_at = 0.0
            node_id = self._config.get('node_id', '')
            self._deploy.update(active=False, phase='idle', detail='已发起销毁 AMD 实例，算力积分已停止计费', error='')
        if on_disconnect_node and node_id:
            try:
                on_disconnect_node(node_id)
            except Exception:
                pass
        return {'ok': True, 'msg': '已销毁 AMD GPU 实例并释放算力', 'result': data}
