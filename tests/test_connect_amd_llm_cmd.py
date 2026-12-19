"""Windows launcher smoke checks use a harmless recording stub, never a live panel."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import zipfile

import pytest


LAUNCHER = Path(__file__).resolve().parents[1] / 'scripts' / 'connect_amd_llm.cmd'
DEPENDENCIES = ('httpx', 'uvicorn', 'fastapi', 'multipart', 'PIL', 'anyio', 'websockets',
                'requests', 'imageio_ffmpeg', 'pydantic')


def test_launcher_has_no_embedded_credentials_or_automatic_browser():
    script = LAUNCHER.read_text(encoding='utf-8').lower()
    assert 'set "port=8766"' in script
    assert r'output\amd-q35\private\node.json' in script
    assert r'output\amd-q35\private\studio' in script
    for forbidden in ('api_key', 'bearer ', 'password', 'http://', 'https://', '%*', 'taskkill'):
        assert forbidden not in script


@pytest.mark.skipif(os.name != 'nt', reason='Requires the Windows command interpreter')
@pytest.mark.parametrize('profile', ['q35', 'h3', 'rp'])
@pytest.mark.parametrize('case', ['default', 'dropped', 'relative', 'missing', 'multiple', 'busy', 'failure'])
def test_windows_launcher(tmp_path, case, profile):
    h3 = profile == 'h3'
    root = tmp_path / '项目 空格 & 感叹!'
    scripts = root / 'scripts'
    scripts.mkdir(parents=True)
    launcher = scripts / LAUNCHER.name
    record = root / 'argv.json'
    (scripts / 'connect_amd_llm.py').write_text(
        'import json, sys\n'
        'from pathlib import Path\n'
        'Path("argv.json").write_text(json.dumps(sys.argv[1:]))\n'
        f'raise SystemExit({9 if case == "failure" else 0})\n', encoding='utf-8')
    private = root / 'output' / ('amd-' + profile) / 'private'
    private.mkdir(parents=True)
    node = private / 'node.json'
    args = ''
    if case in ('dropped', 'relative', 'multiple'):
        node = tmp_path / '拖入文件 ! & (模型).json'
        args = f' "{node.name if case == "relative" else node}"'
        if case == 'multiple':
            args *= 2
    if case != 'missing':
        node.write_text('{"api_key":"test-secret-never-printed"}', encoding='utf-8')
    with socket.socket() as port_guard:
        port_guard.bind(('127.0.0.1', 0))
        port = port_guard.getsockname()[1]
        original = LAUNCHER.read_text(encoding='utf-8')
        launcher.write_text(original.replace('PORT=8767' if h3 else 'PORT=8766', f'PORT={port}'), encoding='utf-8')
        if profile != 'q35':
            launcher = scripts / f'connect_amd_{profile}.cmd'
            launcher.write_bytes(LAUNCHER.with_name(launcher.name).read_bytes())
        if case != 'busy':
            port_guard.close()
        else:
            port_guard.listen()
        env = dict(os.environ, PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ['PATH'])
        if h3:
            env['PYTHONPATH'] = str(_offline_dependencies(root))
        cmd = f'cmd.exe /d /v:off /s /c ""{launcher}"{args}"'
        result = subprocess.run(cmd, cwd=tmp_path, env=env, input=b'\n', capture_output=True, timeout=15)
    output = (result.stdout + result.stderr).decode('utf-8', errors='replace')
    assert 'test-secret-never-printed' not in output
    assert not (root / 'output' / 'amd-h3' / 'private' / 'venv').exists()
    assert result.returncode == {'missing': 1, 'multiple': 1, 'busy': 2, 'failure': 9}.get(case, 0), output
    if case in ('missing', 'multiple', 'busy'):
        assert not record.exists()
        if not (profile != 'q35' and case == 'multiple'):
            assert ('跳过启动' if case == 'busy' else '请拖入') in output
    else:
        assert json.loads(record.read_text()) == [
            *(['--h3'] if h3 else []),
            '--node-file', str(node), '--work', str(private / 'studio'), '--port', str(port)]


def _offline_dependencies(root):
    """Give real pip a self-contained test wheel without using a package index."""
    wheel = root / 'panel_stubs-1.0-py3-none-any.whl'
    info = 'panel_stubs-1.0.dist-info/'
    with zipfile.ZipFile(wheel, 'w') as package:
        for module in DEPENDENCIES:
            package.writestr(f'{module}.py', 'model_validator = None\n')
        package.writestr(info + 'METADATA', 'Metadata-Version: 2.1\nName: panel-stubs\nVersion: 1.0\n')
        package.writestr(info + 'WHEEL', 'Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n')
        package.writestr(info + 'RECORD', ''.join(f'{name},,\n' for name in package.namelist()))
    return wheel


@pytest.mark.skipif(os.name != 'nt', reason='Requires the Windows command interpreter')
def test_h3_installs_only_in_private_venv_and_reuses_it(tmp_path):
    root = tmp_path / '项目 & 空格!'
    scripts = root / 'scripts'
    scripts.mkdir(parents=True)
    launcher = scripts / 'connect_amd_h3.cmd'
    launcher.write_bytes(LAUNCHER.with_name(launcher.name).read_bytes())
    base = root / '.venv'
    subprocess.run([sys.executable, '-I', '-m', 'venv', '--without-pip', base], check=True, timeout=30)
    venv = root / 'output' / 'amd-h3' / 'private' / 'venv'
    requirements = root / 'requirements.txt'
    requirements.write_text('--no-index\nmissing-panel-package\n', encoding='utf-8')
    node = tmp_path / '拖入 ! & (H3).json'
    node.write_text('test-secret-never-printed', encoding='utf-8')
    record = root / 'prefix.txt'
    (scripts / 'connect_amd_llm.py').write_text(
        'import sys\nfrom pathlib import Path\nPath("prefix.txt").write_text(sys.prefix, encoding="utf-8")\n',
        encoding='utf-8')
    outside = tmp_path / 'outside'
    env = dict(os.environ, PIP_TARGET=str(outside), PYTHONPATH='')

    def run(entry, code):
        result = subprocess.run(f'cmd.exe /d /v:off /s /c ""{entry}" "{node}""', cwd=tmp_path, env=env,
                                input=b'\n', capture_output=True, timeout=60)
        output = (result.stdout + result.stderr).decode('utf-8', errors='replace')
        assert 'test-secret-never-printed' not in output
        assert result.returncode == code, output
        return output

    with socket.socket() as guard:
        guard.bind(('127.0.0.1', 0))
        guard.listen()
        port = guard.getsockname()[1]
        source = LAUNCHER.read_text(encoding='utf-8')
        common = scripts / LAUNCHER.name
        common.write_text(source.replace('PORT=8767', f'PORT={port}').replace('PORT=8766', f'PORT={port}'),
                          encoding='utf-8')
        run(launcher, 2)
        assert not venv.exists() and not record.exists()

    run(common, 0)
    assert Path(record.read_text(encoding='utf-8')) == base and not venv.exists()
    record.unlink()
    assert '安装失败' in run(launcher, 1)
    assert not record.exists()
    wheel = _offline_dependencies(root)
    requirements.write_text(f'--no-index\n./{wheel.name}\n', encoding='utf-8')
    run(launcher, 0)
    assert Path(record.read_text(encoding='utf-8')) == venv
    assert (venv / 'Lib/site-packages/httpx.py').is_file()
    assert not (base / 'Lib/site-packages/httpx.py').exists() and not outside.exists()
    record.unlink()
    requirements.unlink()  # A ready environment must start without another install.
    run(launcher, 0)
    assert Path(record.read_text(encoding='utf-8')) == venv
