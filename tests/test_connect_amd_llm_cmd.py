"""Windows launcher smoke checks use a harmless recording stub, never a live panel."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys

import pytest


LAUNCHER = Path(__file__).resolve().parents[1] / 'scripts' / 'connect_amd_llm.cmd'


def test_launcher_has_no_embedded_credentials_or_automatic_browser():
    script = LAUNCHER.read_text(encoding='utf-8').lower()
    assert 'set "port=8766"' in script
    assert r'output\amd-q35\private\node.json' in script
    assert r'output\amd-q35\private\studio' in script
    for forbidden in ('api_key', 'bearer ', 'password', 'http://', 'https://', '%*', 'taskkill'):
        assert forbidden not in script


@pytest.mark.skipif(os.name != 'nt', reason='Requires the Windows command interpreter')
@pytest.mark.parametrize('h3', [False, True])
@pytest.mark.parametrize('case', ['default', 'dropped', 'relative', 'missing', 'multiple', 'busy', 'failure'])
def test_windows_launcher(tmp_path, case, h3):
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
    private = root / 'output' / ('amd-h3' if h3 else 'amd-q35') / 'private'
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
        if h3:
            launcher = scripts / 'connect_amd_h3.cmd'
            launcher.write_bytes(LAUNCHER.with_name(launcher.name).read_bytes())
        if case != 'busy':
            port_guard.close()
        else:
            port_guard.listen()
        env = dict(os.environ, PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ['PATH'])
        cmd = f'cmd.exe /d /v:off /s /c ""{launcher}"{args}"'
        result = subprocess.run(cmd, cwd=tmp_path, env=env, input=b'\n', capture_output=True, timeout=15)
    output = (result.stdout + result.stderr).decode('utf-8', errors='replace')
    assert 'test-secret-never-printed' not in output
    assert result.returncode == {'missing': 1, 'multiple': 1, 'busy': 2, 'failure': 9}.get(case, 0), output
    if case in ('missing', 'multiple', 'busy'):
        assert not record.exists()
        if not (h3 and case == 'multiple'):
            assert ('跳过启动' if case == 'busy' else '请拖入') in output
    else:
        assert json.loads(record.read_text()) == [
            *(['--h3'] if h3 else []),
            '--node-file', str(node), '--work', str(private / 'studio'), '--port', str(port)]
