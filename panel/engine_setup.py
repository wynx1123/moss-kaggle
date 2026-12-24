"""Single-panel runtime provider switching and private credential setup store."""
from __future__ import annotations

import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import tempfile
import threading
import time
import urllib.parse

from scripts import setup_server

PROVIDERS = ('kaggle', 'colab')
ACCELERATORS = ('', 'T4', 'L4', 'A100', 'H100', 'G4', 'V100')
ACCELERATOR_VRAM_GB: dict[str, float] = {
    'T4': 15.0,
    'V100': 16.0,
    'L4': 22.5,
    'G4': 24.0,
    'A100': 40.0,
    'H100': 80.0,
}
HIGH_MEM_ONLY_ACCELERATORS = frozenset({'L4'})
MAX_COLAB_ACCOUNTS = 12
DEFAULT_MODEL_DATASET = setup_server.PUBLIC_MODELS
SLUG_RE = re.compile(r'^[A-Za-z0-9_-]+/[A-Za-z0-9_-]+$')
ACCOUNT_ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')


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


def validate_account_label(raw: object, fallback: str = '') -> str:
    if raw is None:
        return fallback
    cleaned = _validate_text(raw, 'Colab 账号备注', max_len=60)
    return cleaned or fallback


def validate_min_vram_gb(raw: object) -> int:
    if raw is None or raw == '':
        return 0
    if isinstance(raw, bool):
        raise EngineSetupError(400, '显存下限必须为 0–160 的整数（GB）')
    try:
        val = int(raw)
    except (TypeError, ValueError):
        raise EngineSetupError(400, '显存下限必须为 0–160 的整数（GB）') from None
    if val < 0 or val > 160:
        raise EngineSetupError(400, '显存下限必须为 0–160 的整数（GB）')
    return val


def _parse_bool_env(name: str, default: bool = False) -> bool:
    raw = (os.environ.get(name) or '').strip().lower()
    if raw in ('1', 'true', 'yes', 'on'):
        return True
    if raw in ('0', 'false', 'no', 'off'):
        return False
    return default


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

    def prepare_colab_access(self, gateway_key: str) -> Path:
        """Prepare the VM's private access file before requesting compute."""
        path = self.data_dir / 'colab/access.json'
        with self._lock:
            current = _read_json_safe(path)
            if (current.get('api_key') != gateway_key or not current.get('password')
                    or not current.get('session_secret')):
                _write_private_json(path, {'api_key': gateway_key, 'password': secrets.token_urlsafe(24),
                                           'session_secret': secrets.token_urlsafe(32)})
        return path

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

    @property
    def colab_vault_path(self) -> Path:
        return self.creds_dir / 'colab-accounts.json'

    def _public_account_item(self, acc: dict, active_id: str) -> dict:
        return {
            'id': acc['id'],
            'label': acc.get('label') or acc.get('email') or '默认账号',
            'email': acc.get('email') or '',
            'created_at': acc.get('created_at', 0),
            'updated_at': acc.get('updated_at', 0),
            'active': acc['id'] == active_id,
        }

    def _load_colab_vault_unlocked(self) -> dict:
        raw = _read_json_safe(self.colab_vault_path)
        accounts = raw.get('accounts') if isinstance(raw.get('accounts'), list) else []
        cleaned: list[dict] = []
        seen: set[str] = set()
        for entry in accounts:
            if not isinstance(entry, dict):
                continue
            aid = str(entry.get('id') or '').strip()
            if not aid or aid in seen or not ACCOUNT_ID_RE.fullmatch(aid):
                continue
            try:
                creds = validate_colab_credentials(entry.get('credentials'))
            except EngineSetupError:
                continue
            seen.add(aid)
            cleaned.append({
                'id': aid,
                'label': str(entry.get('label') or '').strip()[:60] or str(entry.get('email') or '').strip()[:60] or 'Colab 账号',
                'email': str(entry.get('email') or '').strip()[:160],
                'credentials': creds,
                'created_at': int(entry.get('created_at') or 0),
                'updated_at': int(entry.get('updated_at') or 0),
            })

        # Seamless migration: adopt existing single-file google-authorized-user.json if vault is empty.
        legacy_file = self.creds_dir / 'google-authorized-user.json'
        if not cleaned and legacy_file.is_file():
            try:
                creds = validate_colab_credentials(legacy_file.read_text(encoding='utf-8-sig'))
                now_ms = int(time.time() * 1000)
                cleaned.append({
                    'id': 'default',
                    'label': '默认账号',
                    'email': '',
                    'credentials': creds,
                    'created_at': now_ms,
                    'updated_at': now_ms,
                })
            except (OSError, EngineSetupError):
                pass

        active_id = str(raw.get('active_id') or '').strip()
        if cleaned and not any(a['id'] == active_id for a in cleaned):
            active_id = cleaned[0]['id']
        elif not cleaned:
            active_id = ''
        return {'active_id': active_id, 'accounts': cleaned}

    def _save_colab_vault_unlocked(self, vault: dict) -> None:
        _write_private_json(self.colab_vault_path, vault)
        active_id = vault.get('active_id') or ''
        active = next((a for a in vault.get('accounts', []) if a['id'] == active_id), None)
        target = self.creds_dir / 'google-authorized-user.json'
        if active is not None:
            _write_private_json(target, active['credentials'])
        elif target.is_file():
            target.unlink()

    def list_colab_accounts(self) -> dict:
        with self._lock:
            vault = self._load_colab_vault_unlocked()
            active_id = vault['active_id']
            return {
                'active_id': active_id,
                'accounts': [self._public_account_item(a, active_id) for a in vault['accounts']],
            }

    def upsert_colab_account(
        self,
        values: dict[str, str],
        *,
        label: str = '',
        email: str = '',
        account_id: str | None = None,
        activate: bool = True,
    ) -> dict:
        creds = validate_colab_credentials(values)
        clean_email = _validate_text(email or '', 'Colab 邮箱', max_len=160)
        clean_label = validate_account_label(label, fallback='')
        now_ms = int(time.time() * 1000)

        with self._lock:
            vault = self._load_colab_vault_unlocked()
            accounts: list[dict] = vault['accounts']
            target = None
            if account_id:
                aid = _validate_text(account_id, 'Colab 账号 ID', max_len=64)
                if not ACCOUNT_ID_RE.fullmatch(aid):
                    raise EngineSetupError(400, 'Colab 账号 ID 格式无效')
                target = next((a for a in accounts if a['id'] == aid), None)
            if target is None and clean_email:
                target = next((a for a in accounts if (a.get('email') or '').lower() == clean_email.lower()), None)
            if target is None:
                target = next(
                    (a for a in accounts if a['credentials'].get('refresh_token') == creds['refresh_token']),
                    None,
                )

            if target is not None:
                target['credentials'] = creds
                if clean_email:
                    target['email'] = clean_email
                if clean_label:
                    target['label'] = clean_label
                elif not target.get('label') or target['label'] == '默认账号':
                    target['label'] = clean_email or target.get('label') or '默认账号'
                target['updated_at'] = now_ms
            else:
                if len(accounts) >= MAX_COLAB_ACCOUNTS:
                    raise EngineSetupError(400, f'最多支持保存 {MAX_COLAB_ACCOUNTS} 个 Colab 账号，请先删除不需要的账号')
                new_id = f'acc_{secrets.token_hex(5)}'
                default_name = clean_label or clean_email or f'Colab 账号 {len(accounts) + 1}'
                target = {
                    'id': new_id,
                    'label': default_name,
                    'email': clean_email,
                    'credentials': creds,
                    'created_at': now_ms,
                    'updated_at': now_ms,
                }
                accounts.append(target)

            if activate or not vault['active_id']:
                vault['active_id'] = target['id']
            self._save_colab_vault_unlocked(vault)
            active_id = vault['active_id']
            return {
                'account': self._public_account_item(target, active_id),
                'active_id': active_id,
                'accounts': [self._public_account_item(a, active_id) for a in accounts],
            }

    def activate_colab_account(self, account_id: str) -> dict:
        aid = _validate_text(account_id, 'Colab 账号 ID', max_len=64)
        with self._lock:
            vault = self._load_colab_vault_unlocked()
            target = next((a for a in vault['accounts'] if a['id'] == aid), None)
            if target is None:
                raise EngineSetupError(404, '未找到指定的 Colab 账号')
            vault['active_id'] = target['id']
            self._save_colab_vault_unlocked(vault)
            return {
                'account': self._public_account_item(target, aid),
                'active_id': aid,
                'accounts': [self._public_account_item(a, aid) for a in vault['accounts']],
            }

    def rename_colab_account(self, account_id: str, label: str) -> dict:
        aid = _validate_text(account_id, 'Colab 账号 ID', max_len=64)
        clean_label = validate_account_label(label)
        if not clean_label:
            raise EngineSetupError(400, '账号备注不能为空')
        with self._lock:
            vault = self._load_colab_vault_unlocked()
            target = next((a for a in vault['accounts'] if a['id'] == aid), None)
            if target is None:
                raise EngineSetupError(404, '未找到指定的 Colab 账号')
            target['label'] = clean_label
            target['updated_at'] = int(time.time() * 1000)
            self._save_colab_vault_unlocked(vault)
            active_id = vault['active_id']
            return {
                'account': self._public_account_item(target, active_id),
                'active_id': active_id,
                'accounts': [self._public_account_item(a, active_id) for a in vault['accounts']],
            }

    def delete_colab_account(self, account_id: str) -> dict:
        aid = _validate_text(account_id, 'Colab 账号 ID', max_len=64)
        with self._lock:
            vault = self._load_colab_vault_unlocked()
            accounts = vault['accounts']
            idx = next((i for i, a in enumerate(accounts) if a['id'] == aid), None)
            if idx is None:
                raise EngineSetupError(404, '未找到指定的 Colab 账号')
            accounts.pop(idx)
            if vault['active_id'] == aid:
                vault['active_id'] = accounts[0]['id'] if accounts else ''
            self._save_colab_vault_unlocked(vault)
            active_id = vault['active_id']
            return {
                'deleted_id': aid,
                'active_id': active_id,
                'accounts': [self._public_account_item(a, active_id) for a in accounts],
            }

    def get_colab_account_credentials(self, account_id: str | None = None) -> dict[str, str] | None:
        with self._lock:
            vault = self._load_colab_vault_unlocked()
            if account_id:
                aid = _validate_text(account_id, 'Colab 账号 ID', max_len=64)
                found = next((a for a in vault['accounts'] if a['id'] == aid), None)
                if found is None:
                    raise EngineSetupError(404, '未找到指定的 Colab 账号')
                return dict(found['credentials'])
            active_id = vault['active_id']
            active = next((a for a in vault['accounts'] if a['id'] == active_id), None)
            if active is not None:
                return dict(active['credentials'])
        google_path = self.google_json_path()
        if google_path is None:
            return None
        return validate_colab_credentials(google_path.read_text(encoding='utf-8-sig'))

    def save_colab_credentials(self, values: dict[str, str], *, label: str = '', email: str = '') -> Path:
        self.upsert_colab_account(values, label=label, email=email, activate=True)
        return self.creds_dir / 'google-authorized-user.json'

    def clear_colab_credentials(self) -> bool:
        target = self.creds_dir / 'google-authorized-user.json'
        removed = False
        with self._lock:
            if self.colab_vault_path.is_file():
                vault = self._load_colab_vault_unlocked()
                active_id = vault['active_id']
                if active_id:
                    vault['accounts'] = [a for a in vault['accounts'] if a['id'] != active_id]
                    vault['active_id'] = vault['accounts'][0]['id'] if vault['accounts'] else ''
                    self._save_colab_vault_unlocked(vault)
                    removed = True
            if not removed and target.is_file():
                target.unlink()
                removed = True
        return removed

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

    def public_snapshot(self, cfg: dict, *, colab_control: object | None, editable: bool,
                        callback_tunnel: object | None = None) -> dict:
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
        vault_info = self.list_colab_accounts()
        high_ram = bool(saved['colab_high_ram']) if 'colab_high_ram' in saved else _parse_bool_env('KOMA_COLAB_HIGH_RAM', False)
        auto_queue = bool(saved['colab_auto_queue']) if 'colab_auto_queue' in saved else _parse_bool_env('KOMA_COLAB_AUTO_QUEUE', False)
        dual_port = bool(saved['colab_dual_port']) if 'colab_dual_port' in saved else _parse_bool_env('KOMA_DUAL_PORT', False)
        skip_default_models = (
            bool(saved['colab_skip_default_models'])
            if 'colab_skip_default_models' in saved
            else _parse_bool_env('KOMA_COLAB_SKIP_DEFAULT_MODELS', True)
        )
        try:
            min_vram_gb = int(saved.get('colab_min_vram_gb', os.environ.get('KOMA_COLAB_MIN_VRAM_GB', 0)) or 0)
        except (TypeError, ValueError):
            min_vram_gb = 0
        tunnel_status = (callback_tunnel.status() if callback_tunnel is not None else
                         {'active': False, 'url': '', 'port': 0, 'started_at': 0.0, 'error': '', 'binary_available': False})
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
                'callback_tunnel': tunnel_status,
                'auto_tunnel_ready': bool(editable),
            },
            'colab': {
                'configured': google_path is not None,
                'cli_available': bool(colab_cli),
                'accelerator': saved.get('colab_accelerator') or os.environ.get('KOMA_COLAB_ACCELERATOR') or 'T4',
                'high_ram': high_ram,
                'auto_queue': auto_queue,
                'min_vram_gb': max(0, min(160, min_vram_gb)),
                'dual_port': dual_port,
                'skip_default_models': skip_default_models,
                'managed_ready': bool(colab_control is not None),
                'oauth_client_available': bool(oauth_avail),
                'oauth_client_source': oauth_source,
                'active_account_id': vault_info['active_id'],
                'accounts': vault_info['accounts'],
            },
        }
