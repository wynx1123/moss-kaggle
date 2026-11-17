"""Export refreshable Colab credentials without allocating a GPU or printing keys."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys


def export_credentials(output: Path, provider: str = 'oauth2') -> None:
    from colab_cli.auth import AuthProvider, get_credentials
    credentials = get_credentials('', AuthProvider(provider))
    # Explicit allowlist strips short-lived tokens and account metadata.
    values = {'type': 'authorized_user', 'client_id': credentials.client_id,
              'client_secret': credentials.client_secret, 'refresh_token': credentials.refresh_token}
    if not all(values.values()):
        raise ValueError('当前登录没有可刷新凭据，请重新登录 Colab CLI 后导出')
    output.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
        json.dump(values, stream, ensure_ascii=False, indent=2)
    output.chmod(0o600)
    print('已导出凭据：', output.resolve())
    print('在部署后的“配置引擎”页面导入此文件；没有申请或关闭 GPU。')


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path('output/colab-credentials.json'))
    parser.add_argument('--auth', choices=['oauth2', 'adc'], default='oauth2')
    args = parser.parse_args()
    try:
        import colab_cli.auth  # noqa: F401
    except ImportError:
        try:
            tool_dir = Path(subprocess.check_output(['uv', 'tool', 'dir'], text=True).strip()) / 'google-colab-cli'
            interpreter = tool_dir / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
            if interpreter.is_file() and interpreter.resolve() != Path(sys.executable).resolve():
                raise SystemExit(subprocess.call([str(interpreter), str(Path(__file__).resolve()), *sys.argv[1:]]))
        except (FileNotFoundError, subprocess.CalledProcessError):
            pass
        raise SystemExit('请先安装：uv tool install google-colab-cli==0.8.0；或 python -m pip install google-colab-cli==0.8.0')
    try:
        export_credentials(args.output, args.auth)
    except FileExistsError:
        raise SystemExit('导出文件已存在，请使用 --output 指定新文件名；原凭据未覆盖') from None
    except ValueError as error:
        raise SystemExit(str(error)) from None


if __name__ == '__main__':
    main()
