#!/usr/bin/env python3
"""Container entrypoint for Koma Studio (画格工坊).

Supports three zero-friction deployment flows inside Docker:
  1. Managed multi-provider mode (scripts/run_server.py on port 8765):
     Uses existing /data/server.json, or generates/updates it automatically from
     environment variables + mounted /credentials/{kaggle.json,colab-credentials.json}.
  2. Direct single-panel / observe mode (uvicorn panel.panel:app on port 8765):
     Selected via KOMA_DOCKER_MODE=panel, or automatically when no GPU platform
     credentials/public URL are configured yet so users can boot immediately with
     only KOMA_PANEL_PASSWORD and connect via KOMA_FORCE_URL or browse the gallery.
  3. One-off utility commands:
     Any CLI arguments passed to the container (e.g. `docker compose run --rm koma
     python scripts/setup_server.py --data-dir /data --no-install`) are executed directly.
"""
from __future__ import annotations

import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import setup_server  # noqa: E402

VALID_MODES = {'auto', 'managed', 'panel'}


def _truthy(value: str | None, default: bool = False) -> bool:
    if value is None or not value.strip():
        return default
    return value.strip().lower() in {'1', 'true', 'yes', 'on'}


def _parse_port(raw: str | None) -> int:
    text = (raw or '8765').strip()
    try:
        port = int(text)
    except ValueError:
        raise setup_server.SetupError('KOMA_PORT 必须是 1–65535 的整数') from None
    if not 1 <= port <= 65535:
        raise setup_server.SetupError('KOMA_PORT 必须是 1–65535 的整数')
    return port


def discover_credentials(data_dir: Path, creds_dir: Path, environ: dict[str, str]) -> tuple[Path | None, Path | None]:
    kaggle_candidates = [
        Path(environ['KOMA_KAGGLE_JSON']) if environ.get('KOMA_KAGGLE_JSON', '').strip() else None,
        creds_dir / 'kaggle.json',
        data_dir / 'credentials/kaggle.json',
    ]
    google_candidates = [
        Path(environ['KOMA_GOOGLE_JSON']) if environ.get('KOMA_GOOGLE_JSON', '').strip() else None,
        creds_dir / 'google-authorized-user.json',
        creds_dir / 'colab-credentials.json',
        data_dir / 'credentials/google-authorized-user.json',
    ]
    kaggle_file = next((p for p in kaggle_candidates if p and p.is_file()), None)
    google_file = next((p for p in google_candidates if p and p.is_file()), None)
    return kaggle_file, google_file


def resolve_providers(raw: str | None, *, has_kaggle: bool, has_google: bool, has_public_url: bool) -> tuple[str, ...]:
    text = (raw or 'auto').strip().lower()
    if text in {'', 'auto'}:
        selected: list[str] = []
        if has_kaggle and has_public_url:
            selected.append('kaggle')
        if has_google:
            selected.append('colab')
        return tuple(selected)
    if text == 'both':
        return ('kaggle', 'colab')
    items = [part.strip() for part in text.replace(';', ',').split(',') if part.strip()]
    ordered = tuple(dict.fromkeys(items))
    if not ordered or set(ordered) - {'kaggle', 'colab'}:
        raise setup_server.SetupError('KOMA_PROVIDERS 仅支持 auto / kaggle / colab / both / kaggle,colab')
    return ordered


def _ensure_persistent_secret(secret_file: Path, explicit: str | None = None) -> str:
    if explicit and explicit.strip():
        return explicit.strip()
    if secret_file.is_file():
        saved = secret_file.read_text(encoding='utf-8').strip()
        if saved:
            return saved
    setup_server.private_directory(secret_file.parent)
    value = secrets.token_urlsafe(32)
    secret_file.write_text(value + '\n', encoding='utf-8')
    try:
        secret_file.chmod(0o600)
    except OSError:
        pass
    return value


def _patch_container_executables(
    config: dict,
    data_dir: Path,
    environ: dict[str, str],
    *,
    python_exe: str,
    colab_exe: str | None,
    port: int,
) -> dict:
    updated = dict(config)
    updated['host'] = (environ.get('KOMA_HOST') or '0.0.0.0').strip() or '0.0.0.0'
    updated['port'] = port
    if not Path(updated.get('python', '')).is_file():
        updated['python'] = python_exe
    shared = dict(updated.get('shared', {}))
    shared.setdefault('KOMA_CLOUD_GALLERY_CONFIG', str(data_dir / 'shared/cloud-gallery.json'))
    if environ.get('KOMA_SECRET', '').strip():
        shared['KOMA_SECRET'] = environ['KOMA_SECRET'].strip()
    if environ.get('KOMA_API_KEY', '').strip():
        shared['KOMA_API_KEY'] = environ['KOMA_API_KEY'].strip()
    if environ.get('KOMA_PROXY_TIMEOUT', '').strip():
        shared['KOMA_PROXY_TIMEOUT'] = environ['KOMA_PROXY_TIMEOUT'].strip()
    updated['shared'] = shared

    providers = {}
    explicit_gw = environ.get('KOMA_GATEWAY_KEY', '').strip()
    explicit_secret = environ.get('KOMA_SECRET', '').strip()
    for name, entry in (updated.get('providers') or {}).items():
        env = dict((entry or {}).get('env', {}))
        if explicit_gw:
            env['KOMA_GATEWAY_KEY'] = explicit_gw
        if environ.get('KOMA_FORCE_URL', '').strip():
            env['KOMA_FORCE_URL'] = environ['KOMA_FORCE_URL'].strip()
        if name == 'colab':
            if not Path(env.get('KOMA_COLAB_PYTHON', '')).is_file():
                env['KOMA_COLAB_PYTHON'] = python_exe
            if colab_exe and not Path(env.get('KOMA_COLAB_CLI', '')).is_file():
                env['KOMA_COLAB_CLI'] = colab_exe
            if environ.get('KOMA_COLAB_ACCELERATOR', '').strip():
                env['KOMA_COLAB_ACCELERATOR'] = environ['KOMA_COLAB_ACCELERATOR'].strip()
            access_raw = env.get('KOMA_COLAB_ACCESS_FILE', '')
            if access_raw and (explicit_gw or explicit_secret):
                access_path = Path(access_raw)
                if access_path.is_file():
                    access = setup_server.read_json(access_path)
                    changed = False
                    if explicit_gw and access.get('api_key') != explicit_gw:
                        access['api_key'] = explicit_gw
                        changed = True
                    if explicit_secret and access.get('session_secret') != explicit_secret:
                        access['session_secret'] = explicit_secret
                        changed = True
                    if changed:
                        setup_server.write_json(access_path, access)
        providers[name] = {**(entry or {}), 'env': env}
    updated['providers'] = providers
    return updated


def prepare_managed_config(
    data_dir: Path,
    creds_dir: Path,
    environ: dict[str, str],
    *,
    root: Path = ROOT,
    python_exe: str = sys.executable,
    colab_exe: str | None = None,
    build_batch: bool = True,
) -> tuple[Path, dict]:
    data_dir = data_dir.resolve()
    config_path = data_dir / 'server.json'
    port = _parse_port(environ.get('KOMA_PORT'))
    host = (environ.get('KOMA_HOST') or '0.0.0.0').strip() or '0.0.0.0'
    resolved_colab = colab_exe or shutil.which('colab') or ''
    kaggle_file, google_file = discover_credentials(data_dir, creds_dir, environ)
    public_url = environ.get('KOMA_PUBLIC_URL')
    has_public_url = bool((public_url or '').strip())
    providers = resolve_providers(
        environ.get('KOMA_PROVIDERS'),
        has_kaggle=kaggle_file is not None,
        has_google=google_file is not None,
        has_public_url=has_public_url,
    )

    if config_path.is_file() and not _truthy(environ.get('KOMA_DOCKER_AUTO_CONFIG'), default=True):
        existing = setup_server.read_json(config_path)
        patched = _patch_container_executables(
            existing, data_dir, environ, python_exe=python_exe, colab_exe=resolved_colab, port=port
        )
        setup_server.write_json(config_path, patched)
        return config_path, patched

    if not providers:
        if config_path.is_file():
            existing = setup_server.read_json(config_path)
            patched = _patch_container_executables(
                existing, data_dir, environ, python_exe=python_exe, colab_exe=resolved_colab, port=port
            )
            setup_server.write_json(config_path, patched)
            return config_path, patched
        raise setup_server.SetupError(
            '请挂载 colab-credentials.json，或挂载 kaggle.json 并设置 KOMA_PUBLIC_URL。也可切换到 KOMA_DOCKER_MODE=panel'
        )

    password = environ.get('KOMA_PANEL_PASSWORD')
    if password is not None and not password.strip():
        password = None
    kernel = (environ.get('KOMA_KERNEL') or '').strip() or None
    dataset = (environ.get('KOMA_MODEL_DATASET') or '').strip() or None
    _, config = setup_server.prepare_config(
        data_dir,
        providers,
        password=password,
        kaggle_file=kaggle_file,
        google_file=google_file,
        kernel=kernel,
        dataset=dataset,
        url=public_url.strip() if public_url is not None and public_url.strip() else None,
        host=host,
        port=port,
        root=root,
        build=build_batch,
    )
    patched = _patch_container_executables(
        config, data_dir, environ, python_exe=python_exe, colab_exe=resolved_colab, port=port
    )
    setup_server.write_json(config_path, patched)
    return config_path, patched


def prepare_panel_env(
    data_dir: Path,
    creds_dir: Path,
    environ: dict[str, str],
) -> tuple[dict[str, str], str, int]:
    data_dir = data_dir.resolve()
    port = _parse_port(environ.get('KOMA_PORT'))
    host = (environ.get('KOMA_HOST') or '0.0.0.0').strip() or '0.0.0.0'
    password = (environ.get('KOMA_PANEL_PASSWORD') or '').strip()
    if not password:
        raise setup_server.SetupError('缺少必填环境变量 KOMA_PANEL_PASSWORD；请在 .env 中配置控制台登录密码')

    setup_server.private_directory(data_dir)
    setup_server.private_directory(data_dir / 'shared')
    setup_server.private_directory(data_dir / 'images')

    secret_file = data_dir / 'shared/.secret'
    secret_value = _ensure_persistent_secret(secret_file, environ.get('KOMA_SECRET'))
    gateway_key_file = data_dir / 'shared/.gateway_key'
    gateway_key_value = _ensure_persistent_secret(
        gateway_key_file,
        environ.get('KOMA_GATEWAY_KEY'),
    )

    env = dict(environ)
    env.update(
        PYTHONUTF8='1',
        PYTHONUNBUFFERED='1',
        KOMA_DATA_DIR=str(data_dir),
        KOMA_PANEL_PASSWORD=password,
        KOMA_SECRET=secret_value,
        KOMA_SECRET_FILE=str(secret_file),
        KOMA_GATEWAY_KEY=gateway_key_value,
        KOMA_GALLERY_DB=env.get('KOMA_GALLERY_DB') or str(data_dir / 'shared/gallery.sqlite3'),
        ARTIST_LIBRARY_DB=env.get('ARTIST_LIBRARY_DB') or str(data_dir / 'shared/artist-library.sqlite3'),
        KOMA_CLOUD_GALLERY_CONFIG=env.get('KOMA_CLOUD_GALLERY_CONFIG') or str(data_dir / 'shared/cloud-gallery.json'),
        KOMA_ENGINE_SETUP_FILE=env.get('KOMA_ENGINE_SETUP_FILE') or str(data_dir / 'shared/engine-setup.json'),
        KOMA_IMAGE_CACHE=env.get('KOMA_IMAGE_CACHE') or str(data_dir / 'images'),
        KOMA_WORKFLOW_LIBRARY=env.get('KOMA_WORKFLOW_LIBRARY') or str(data_dir / 'library.json'),
        KOMA_POWER_STATE_FILE=env.get('KOMA_POWER_STATE_FILE') or str(data_dir / 'power.json'),
        KOMA_BATCH_DIR=env.get('KOMA_BATCH_DIR') or str(data_dir / 'batch'),
        KOMA_RUNTIME_PROVIDER=(env.get('KOMA_RUNTIME_PROVIDER') or 'kaggle').strip() or 'kaggle',
        KOMA_COLAB_PYTHON=env.get('KOMA_COLAB_PYTHON') or sys.executable,
    )
    colab_cli = shutil.which('colab')
    if colab_cli and not env.get('KOMA_COLAB_CLI'):
        env['KOMA_COLAB_CLI'] = colab_cli
    kaggle_file, google_file = discover_credentials(data_dir, creds_dir, environ)
    if kaggle_file is not None:
        kaggle_target = data_dir / 'credentials/kaggle.json'
        if kaggle_file.resolve() != kaggle_target.resolve():
            values = setup_server.credential_values(kaggle_file, 'kaggle')
            setup_server.write_json(kaggle_target, values)
        env['KAGGLE_CONFIG_DIR'] = str(kaggle_target.parent)
    if google_file is not None:
        google_target = data_dir / 'credentials/google-authorized-user.json'
        if google_file.resolve() != google_target.resolve():
            values = setup_server.credential_values(google_file, 'google')
            setup_server.write_json(google_target, values)
        env['GOOGLE_APPLICATION_CREDENTIALS'] = str(google_target)
    return env, host, port


def build_launch_plan(
    data_dir: Path,
    creds_dir: Path,
    environ: dict[str, str],
    *,
    root: Path = ROOT,
    python_exe: str = sys.executable,
    colab_exe: str | None = None,
    build_batch: bool = True,
) -> tuple[str, list[str], dict[str, str]]:
    mode = (environ.get('KOMA_DOCKER_MODE') or 'auto').strip().lower()
    if mode not in VALID_MODES:
        raise setup_server.SetupError('KOMA_DOCKER_MODE 仅支持 auto / managed / panel')

    config_path = data_dir.resolve() / 'server.json'
    kaggle_file, google_file = discover_credentials(data_dir, creds_dir, environ)
    has_public_url = bool((environ.get('KOMA_PUBLIC_URL') or '').strip())

    use_managed = False
    if mode == 'managed':
        use_managed = True
    elif mode == 'auto':
        if config_path.is_file():
            use_managed = True
        elif (data_dir.resolve() / 'shared/engine-setup.json').is_file():
            # Workspace was configured via the single-panel web UI (e.g. OAuth saved under
            # /data/credentials/); stay in panel mode instead of silently switching to managed.
            use_managed = False
        else:
            providers = resolve_providers(
                environ.get('KOMA_PROVIDERS'),
                has_kaggle=kaggle_file is not None,
                has_google=google_file is not None,
                has_public_url=has_public_url,
            )
            use_managed = bool(providers)

    if use_managed:
        cfg_path, _ = prepare_managed_config(
            data_dir,
            creds_dir,
            environ,
            root=root,
            python_exe=python_exe,
            colab_exe=colab_exe,
            build_batch=build_batch,
        )
        cmd = [python_exe, str(root / 'scripts/run_server.py'), '--config', str(cfg_path), '--in-venv']
        run_env = {**environ, 'PYTHONUTF8': '1', 'PYTHONUNBUFFERED': '1'}
        return 'managed', cmd, run_env

    panel_env, host, port = prepare_panel_env(data_dir, creds_dir, environ)
    cmd = [
        python_exe,
        '-m',
        'uvicorn',
        'panel.panel:app',
        '--host',
        host,
        '--port',
        str(port),
        '--no-proxy-headers',
    ]
    return 'panel', cmd, panel_env


def _exec(cmd: list[str], env: dict[str, str]) -> int:
    if os.name == 'nt':
        return subprocess.call(cmd, env=env)
    os.execvpe(cmd[0], cmd, env)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args:
        return _exec(args, dict(os.environ))
    data_dir = Path(os.environ.get('KOMA_DATA_DIR', '/data'))
    creds_dir = Path(os.environ.get('KOMA_CREDENTIALS_DIR', '/credentials'))
    try:
        mode, cmd, env = build_launch_plan(data_dir, creds_dir, dict(os.environ))
    except (setup_server.SetupError, OSError, ValueError) as exc:
        print(f'[koma-docker] 启动前配置检查失败：{exc}', file=sys.stderr, flush=True)
        return 2
    print(f'[koma-docker] 启动模式：{mode} · 数据目录：{data_dir}', flush=True)
    return _exec(cmd, env)


if __name__ == '__main__':
    raise SystemExit(main())
