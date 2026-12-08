"""Single-panel runtime provider switching and private credential setup store."""
from __future__ import annotations

import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import urllib.parse

from scripts import setup_server

PROVIDERS = ('kaggle', 'colab')
ACCELERATORS = ('', 'T4', 'L4', 'A100', 'V100')
DEFAULT_MODEL_DATASET = 'parklijie/moss-image-6lora-8step-dmd-models'
SLUG_RE = re.compile(r'^[A-Za-z0-9_-]+/[A-Za-z0-9_-]+$')


class EngineSetupError(ValueError):
    """Actionable validation or setup error safe to return to the web UI."""

    def __init__(self, status: int, message: str):
        self.status = status
        self.message = message
        super().__init__(message)


def _validate_text(value: object, label: str, max_len: int = 512) -> str:
    if not isinstance(value, str):
        raise EngineSetupError(400, f'{label} 必须是字符串')
    cleaned = value.strip()
    if len(cleaned) > max_len or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise EngineSetupError(400, f'{label} 格式无效或包含非法字符')
    return cleaned


def validate_slug(value: object, label: str) -> str:
    cleaned = _validate_text(value, label, max_len=160)
    if not SLUG_RE.fullmatch(cleaned):
        raise EngineSetupError(400, f'{label} 必须采用「用户名/名称」格式')
    return cleaned


def validate_kaggle_credentials(raw: object) -> dict[str, str]:
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise EngineSetupError(400, 'kaggle.json 内容不能为空')
        try:
            data = json.loads(text)
        except ValueError:
            raise EngineSetupError(400, 'kaggle.json 不是有效的 JSON 对象') from None
    elif isinstance(raw, dict):
        data = raw
    else:
        raise EngineSetupError(400, 'kaggle.json 必须是 JSON 对象')
    if not isinstance(data, dict):
        raise EngineSetupError(400, 'kaggle.json 必须是 JSON 对象')
    username = _validate_text(data.get('username', ''), 'Kaggle 用户名', max_len=120)
    key = _validate_text(data.get('key', ''), 'Kaggle API Key', max_len=256)
    if not username or not key:
        raise EngineSetupError(400, 'kaggle.json 必须包含非空的 username 与 key 字段')
    return {'username': username, 'key': key}


def validate_colab_credentials(raw: object) -> dict[str, str]:
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise EngineSetupError(400, 'Colab 凭据 JSON 不能为空')
        try:
            data = json.loads(text)
        except ValueError:
            raise EngineSetupError(400, 'Colab 凭据不是有效的 JSON 对象') from None
    elif isinstance(raw, dict):
        data = raw
    else:
        raise EngineSetupError(400, 'Colab 凭据必须是 JSON 对象')
    if not isinstance(data, dict):
        raise EngineSetupError(400, 'Colab 凭据必须是 JSON 对象')
    if data.get('type') != 'authorized_user':
        raise EngineSetupError(400, 'Colab 凭据必须是 authorized_user JSON（请用 python scripts/authorize_colab.py 导出）')
    out: dict[str, str] = {'type': 'authorized_user'}
    for field in ('client_id', 'client_secret', 'refresh_token'):
        val = _validate_text(data.get(field, ''), f'Colab {field}', max_len=512)
        if not val:
            raise EngineSetupError(400, f'Colab 凭据缺少必填字段：{field}')
        out[field] = val
    return out


def validate_public_url(raw: object) -> str:
    cleaned = _validate_text(raw, '公网回连地址', max_len=300)
    if not cleaned:
        return ''
    try:
        return setup_server.public_url(cleaned, required=True)
    except setup_server.SetupError as exc:
        raise EngineSetupError(400, str(exc)) from None


def validate_force_url(raw: object) -> str:
    cleaned = _validate_text(raw, '直连 GPU 网关地址', max_len=512).rstrip('/')
    if not cleaned:
        return ''
    try:
        parsed = urllib.parse.urlsplit(cleaned)
    except ValueError:
        raise EngineSetupError(400, '直连 GPU 网关地址格式无效') from None
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or '').lower()
    if scheme not in ('http', 'https') or not host or parsed.username is not None or parsed.password is not None or '@' in parsed.netloc:
        raise EngineSetupError(400, '直连 GPU 网关地址必须为有效的 http(s):// 地址，且不能包含 URL 凭据')
    if parsed.query or parsed.fragment:
        raise EngineSetupError(400, '直连 GPU 网关地址不能包含查询参数或锚点')
    try:
        _ = parsed.port
    except ValueError:
        raise EngineSetupError(400, '直连 GPU 网关地址端口无效') from None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if ip.is_link_local or ip.is_unspecified or ip.is_multicast:
            raise EngineSetupError(400, '直连 GPU 网关地址不允许指向保留或元数据网段')
    elif host in ('metadata', 'metadata.google.internal'):
        raise EngineSetupError(400, '直连 GPU 网关地址不允许指向元数据主机')
    return cleaned


def _private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        path.chmod(0o700)
    except OSError:
        pass


def _write_private_json(path: Path, payload: dict) -> None:
    _private_dir(path.parent)
    fd, tmp_name = tempfile.mkstemp(prefix='.' + path.name + '-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            Path(tmp_name).chmod(0o600)
        except OSError:
            pass
        os.replace(tmp_name, path)
    finally:
        Path(tmp_name).unlink(missing_ok=True)


def _read_json_safe(path: Path) -> dict:
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding='utf-8-sig'))
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return {}


class EngineSetupStore:
    """Stores single-panel provider choice and credentials with 0600 permissions."""

    def __init__(self, data_dir: Path, config_path: Path | None = None):
        self.data_dir = Path(data_dir).resolve()
        self.config_path = Path(config_path).resolve() if config_path else (self.data_dir / 'shared/engine-setup.json')
        self.creds_dir = self.data_dir / 'credentials'
        self._lock = threading.Lock()

    def load_state(self) -> dict:
        with self._lock:
            return _read_json_safe(self.config_path)

    def save_state(self, patch: dict) -> dict:
        with self._lock:
            current = _read_json_safe(self.config_path)
            updated = {**current, **patch}
            _write_private_json(self.config_path, updated)
            return updated

    def kaggle_json_path(self, cfg_kaggle_dir: str | None = None) -> Path | None:
        candidates: list[Path] = [self.creds_dir / 'kaggle.json']
        if cfg_kaggle_dir:
            candidates.append(Path(cfg_kaggle_dir) / 'kaggle.json')
        candidates.append(Path.home() / '.kaggle' / 'kaggle.json')
        for path in candidates:
            try:
                if path.is_file():
                    return path
            except OSError:
                continue
        return None

    def google_json_path(self) -> Path | None:
        candidates: list[Path] = [self.creds_dir / 'google-authorized-user.json']
        env_path = (os.environ.get('GOOGLE_APPLICATION_CREDENTIALS') or '').strip()
        if env_path:
            candidates.append(Path(env_path))
        for path in candidates:
            try:
                if path.is_file():
                    return path
            except OSError:
                continue
        return None

    def has_kaggle_credentials(self, cfg_kaggle_dir: str | None = None) -> bool:
        if self.kaggle_json_path(cfg_kaggle_dir) is not None:
            return True
        if os.environ.get('KAGGLE_API_TOKEN', '').strip():
            return True
        return bool(os.environ.get('KAGGLE_USERNAME', '').strip() and os.environ.get('KAGGLE_KEY', '').strip())

    def kaggle_username(self, cfg_kaggle_dir: str | None = None) -> str:
        path = self.kaggle_json_path(cfg_kaggle_dir)
        if path is not None:
            data = _read_json_safe(path)
            user = data.get('username')
            if isinstance(user, str) and user.strip():
                return user.strip()
        return (os.environ.get('KAGGLE_USERNAME') or '').strip()

    def save_kaggle_credentials(self, values: dict[str, str]) -> Path:
        target = self.creds_dir / 'kaggle.json'
        with self._lock:
            _write_private_json(target, {'username': values['username'], 'key': values['key']})
        return target

    def clear_kaggle_credentials(self) -> bool:
        target = self.creds_dir / 'kaggle.json'
        with self._lock:
            if target.is_file():
                target.unlink()
                return True
        return False

    def save_colab_credentials(self, values: dict[str, str]) -> Path:
        target = self.creds_dir / 'google-authorized-user.json'
        with self._lock:
            _write_private_json(target, values)
        return target

    def clear_colab_credentials(self) -> bool:
        target = self.creds_dir / 'google-authorized-user.json'
        with self._lock:
            if target.is_file():
                target.unlink()
                return True
        return False

    def find_colab_cli(self) -> str:
        explicit = (os.environ.get('KOMA_COLAB_CLI') or '').strip()
        if explicit and Path(explicit).is_file():
            return explicit
        found = shutil.which('colab')
        if found:
            return found
        fallback = Path.home() / '.local/bin' / ('colab.exe' if os.name == 'nt' else 'colab')
        return str(fallback) if fallback.is_file() else ''

    def find_kaggle_cli(self) -> str:
        return shutil.which('kaggle') or ''

    def rebuild_kaggle_batch(
        self,
        root: Path,
        batch_dir: Path,
        *,
        kernel: str,
        model_dataset: str,
        public_url: str,
        ntfy: str,
    ) -> None:
        try:
            setup_server.prepare_batch(
                root,
                batch_dir,
                kernel,
                model_dataset,
                public_url.rstrip('/'),
                ntfy,
            )
        except setup_server.SetupError as exc:
            raise EngineSetupError(400, str(exc)) from None

    def public_snapshot(self, cfg: dict, *, colab_control: object | None, editable: bool) -> dict:
        saved = self.load_state()
        kaggle_cfg = cfg.get('kaggle_cfg')
        batch_dir = Path(cfg.get('batch_dir') or (self.data_dir / 'batch'))
        batch_ready = (batch_dir / 'kernel-metadata.json').is_file() and (batch_dir / 'koma_batch.ipynb').is_file()
        google_path = self.google_json_path()
        colab_cli = self.find_colab_cli()
        kaggle_cli = self.find_kaggle_cli()
        try:
            from panel.colab_oauth import probe_oauth_client_availability
        except ImportError:
            from colab_oauth import probe_oauth_client_availability
        oauth_avail, oauth_source = probe_oauth_client_availability()
        return {
            'editable': bool(editable),
            'runtime_provider': cfg.get('runtime_provider', 'kaggle'),
            'force_url': cfg.get('force_url', ''),
            'kaggle': {
                'configured': self.has_kaggle_credentials(kaggle_cfg),
                'username': self.kaggle_username(kaggle_cfg),
                'kernel': cfg.get('kernel', ''),
                'model_dataset': saved.get('model_dataset') or os.environ.get('KOMA_MODEL_DATASET') or DEFAULT_MODEL_DATASET,
                'public_url': saved.get('public_url') or os.environ.get('KOMA_PUBLIC_URL') or '',
                'batch_ready': batch_ready,
                'cli_available': bool(kaggle_cli),
            },
            'colab': {
                'configured': google_path is not None,
                'cli_available': bool(colab_cli),
                'accelerator': saved.get('colab_accelerator') or os.environ.get('KOMA_COLAB_ACCELERATOR') or 'T4',
                'managed_ready': bool(colab_control is not None),
                'oauth_client_available': bool(oauth_avail),
                'oauth_client_source': oauth_source,
            },
        }
