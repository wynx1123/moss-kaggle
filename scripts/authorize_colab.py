"""Export refreshable Colab credentials without allocating a GPU or printing keys.

Supports two modes:
  1. Keyring-free headless OAuth2 PKCE (`--no-keyring`, default fallback on headless hosts):
     Generates an official Google OAuth2 PKCE URL, accepts the pasted authorization
     code (or full redirect URL), exchanges it for a minimal 4-field authorized_user
     JSON, and writes it with 0600 permissions. Works identically on Windows, macOS,
     headless Linux VPS, and Docker containers — zero OS keyring required.
  2. Existing `colab-cli` keyring / ADC export (`--from-cli` or `--auth=adc`):
     Reuses an already signed-in `google-colab-cli` session or ADC credentials.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def write_credentials_file(output: Path, values: dict[str, str], *, force: bool = False) -> None:
    clean = {
        'type': 'authorized_user',
        'client_id': str(values.get('client_id') or '').strip(),
        'client_secret': str(values.get('client_secret') or '').strip(),
        'refresh_token': str(values.get('refresh_token') or '').strip(),
    }
    if not all(clean.values()):
        raise ValueError('当前登录没有可刷新凭据，请重新完成 Google 授权后导出')
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists() and not force:
        raise FileExistsError(output)
    fd, tmp_name = tempfile.mkstemp(prefix='.' + output.name + '-', dir=output.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(clean, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            Path(tmp_name).chmod(0o600)
        except OSError:
            pass
        os.replace(tmp_name, output)
    finally:
        Path(tmp_name).unlink(missing_ok=True)
    print('已导出便携 Colab 凭据（0600）：', output.resolve())
    print('可直接导入至本地 / VPS / Docker（「GPU 引擎 → Colab 配置」）或 Cloudflare（「配置引擎」）；未申请或关闭 GPU。')


def export_headless_pkce(
    output: Path,
    *,
    client_config: Path | None = None,
    force: bool = False,
    input_fn=input,
    http_post=None,
) -> dict[str, str]:
    from panel.colab_oauth import ColabOAuthFlowStore

    if output.exists() and not force:
        raise FileExistsError(output)
    override = client_config.read_text(encoding='utf-8-sig') if client_config else None
    store = ColabOAuthFlowStore()
    started = store.start(override)
    print('\n请在任意设备浏览器打开以下 Google 官方授权链接：\n', file=sys.stderr)
    print('  ' + started['auth_url'] + '\n', file=sys.stderr)
    print('登录并同意权限后，完整复制页面显示的授权码（或整个跳转链接）：', file=sys.stderr)
    raw_code = input_fn('请粘贴授权码: ').strip()
    values = store.exchange(started['flow_id'], raw_code, http_post=http_post)
    write_credentials_file(output, values, force=force)
    return values


def export_credentials(output: Path, provider: str = 'oauth2', *, force: bool = False) -> None:
    from colab_cli.auth import AuthProvider, get_credentials

    credentials = get_credentials('', AuthProvider(provider))
    values = {
        'type': 'authorized_user',
        'client_id': credentials.client_id,
        'client_secret': credentials.client_secret,
        'refresh_token': credentials.refresh_token,
    }
    write_credentials_file(output, values, force=force)


def _delegate_to_uv_tool_if_needed() -> None:
    try:
        import colab_cli.auth  # noqa: F401
        return
    except ImportError:
        pass
    try:
        tool_dir = Path(subprocess.check_output(['uv', 'tool', 'dir'], text=True).strip()) / 'google-colab-cli'
        interpreter = tool_dir / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
        if interpreter.is_file() and interpreter.resolve() != Path(sys.executable).resolve():
            raise SystemExit(subprocess.call([str(interpreter), str(Path(__file__).resolve()), *sys.argv[1:]]))
    except (FileNotFoundError, subprocess.CalledProcessError):
        pass


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path('output/colab-credentials.json'))
    parser.add_argument('--auth', choices=['oauth2', 'adc'], default='oauth2')
    parser.add_argument('--no-keyring', action='store_true', help='使用无 keyring 纯 PKCE 模式（推荐用于 VPS / SSH / Docker）')
    parser.add_argument('--from-cli', action='store_true', help='从已登录的 google-colab-cli keyring 导出')
    parser.add_argument('--client-config', type=Path, default=None, help='可选：自定义 Google OAuth Client JSON 路径')
    parser.add_argument('--force', action='store_true', help='覆盖已存在的导出文件')
    args = parser.parse_args()

    try:
        use_headless = args.no_keyring or (args.auth == 'oauth2' and not args.from_cli and args.client_config is not None)
        if use_headless:
            export_headless_pkce(args.output, client_config=args.client_config, force=args.force)
            return

        if args.auth == 'oauth2' and not args.from_cli:
            # Default: try keyless PKCE cleanly without blocking on headless OS keyrings!
            export_headless_pkce(args.output, client_config=args.client_config, force=args.force)
            return

        _delegate_to_uv_tool_if_needed()
        try:
            import colab_cli.auth  # noqa: F401
        except ImportError:
            raise SystemExit('请先安装：uv tool install google-colab-cli==0.8.0；或使用默认 --no-keyring 模式配合 --client-config')
        export_credentials(args.output, args.auth, force=args.force)
    except FileExistsError:
        raise SystemExit('导出文件已存在，请加 --force 覆盖或使用 --output 指定新文件名；原凭据未覆盖') from None
    except ValueError as error:
        raise SystemExit(str(error)) from None


if __name__ == '__main__':
    raise SystemExit(main())
