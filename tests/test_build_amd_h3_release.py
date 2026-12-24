"""Check the H3 ZIP and Notebook locally without a GPU or model downloads."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch
import zipfile

import pytest

from scripts import build_amd_h3_release as release
from scripts.build_amd_test_bundle import FILES as BASE_FILES


def source_tree(root):
    source_root = release.ROOT
    for name in BASE_FILES:
        source = source_root / ('scripts/amd_zip_main.py' if name == '__main__.py' else name)
        target = root / ('scripts/amd_zip_main.py' if name == '__main__.py' else name)
        target.parent.mkdir(parents=True, exist_ok=True)
        if name == '__main__.py':
            target.write_bytes(source.read_bytes())
        elif name == 'panel/studio-app.js':
            target.write_bytes(b'// api/studio/loras')
        elif name == 'panel/studio-app.css':
            target.write_bytes(b'.civ-caption{}')
        else:
            target.write_bytes(('fixture ' + name).encode())

    runtime = root / release.H3_RUNTIME
    runtime.parent.mkdir(parents=True, exist_ok=True)
    runtime.write_text('''import json, sys\nfrom pathlib import Path\nwork = Path("koma-notebook-runtime")\nwork.mkdir(exist_ok=True)\n(work / "arguments.json").write_text(json.dumps(sys.argv[1:]))\nif "--print-token" in sys.argv:\n    print("koma-node://fixture-secret")\n''', encoding='utf-8')
    for name in (release.WORKFLOW, release.MANIFEST, *release.CONNECTORS):
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((source_root / name).read_bytes())
    return root


@pytest.fixture
def source_root(tmp_path):
    return source_tree(tmp_path / 'source')


def read_cell(path):
    notebook = json.loads(path.read_text(encoding='utf-8'))
    assert notebook['nbformat'] == 4
    instructions, cell = notebook['cells']
    assert 'node.json' in ''.join(instructions['source'])
    assert cell['cell_type'] == 'code' and cell['outputs'] == [] and cell['execution_count'] is None
    return ''.join(cell['source'])


def test_h3_bundle_is_safe_reproducible_and_runs_with_128_connections(tmp_path, source_root):
    external = tmp_path / 'custom' / 'my.template.json'
    external.parent.mkdir()
    external.write_text('{"fixture":true}', encoding='utf-8')
    first_path = tmp_path / 'koma-amd-h3.zip'
    first = release.build_h3_bundle(first_path, root=source_root)
    second_path = tmp_path / 'second.zip'
    second = release.build_h3_bundle(second_path, root=source_root)
    assert first_path.read_bytes() == second_path.read_bytes()
    assert first['sha256'] == second['sha256'] == hashlib.sha256(first_path.read_bytes()).hexdigest()
    with zipfile.ZipFile(first_path) as archive:
        assert archive.testzip() is None
        names = set(archive.namelist())
        assert {'__main__.py', 'scripts/__init__.py', 'notebooks/__init__.py', 'colab/__init__.py',
                'LICENSE', 'docs/THIRD_PARTY_NOTICES.md', 'third_party/prompts/n714/LICENSE', 'third_party/prompts/twri/LICENSE',
                release.ZIP_CORE, release.LAUNCHER, release.H3_RUNTIME,
                release.WORKFLOW, release.MANIFEST} <= names
        assert 'koma-notebook-runtime/node.json' not in names
        assert all('secret-marker' not in archive.read(name).decode('utf-8', errors='ignore')
                   for name in names)

    result = subprocess.run([sys.executable, first_path.name, '--download-connections', '128', '--tunnel',
                             '--template-file', str(external.relative_to(tmp_path)), '--work=custom'],
                            cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    workspace = tmp_path / ('koma-amd-' + first['sha256'][:12])
    arguments = json.loads((workspace / 'koma-notebook-runtime/arguments.json').read_text())
    assert arguments == ['--download-connections', '128', '--tunnel', '--template-file', str(external.resolve()),
                         '--work=' + str(external.parent.resolve())]
    assert external.read_text(encoding='utf-8') == '{"fixture":true}'
    assert result.stdout == ''

    token_result = subprocess.run([sys.executable, first_path.name, '--download-connections', '128', '--tunnel',
                                    '--print-token'], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert token_result.returncode == 0, token_result.stderr
    assert token_result.stdout.strip() == 'koma-node://fixture-secret'
    with pytest.raises(FileExistsError):
        release.build_h3_bundle(first_path, root=source_root)


def test_release_hashes_payload_config_and_never_copies_secrets(tmp_path, source_root, monkeypatch):
    monkeypatch.setenv('KOMA_API_TOKEN', 'secret-marker')
    (source_root / 'node.json').write_text('secret-marker', encoding='utf-8')
    (source_root / '.env').write_text('secret-marker', encoding='utf-8')
    destination = tmp_path / 'release-one'
    report = release.build_release(destination, root=source_root)
    manifest = json.loads((source_root / release.MANIFEST).read_text(encoding='utf-8'))
    assert report['manifest_status'] == manifest['status']
    assert report['sha256'] == hashlib.sha256(Path(report['archive']).read_bytes()).hexdigest()
    assert report['bundle_sha256'] == hashlib.sha256((destination / release.ZIP_NAME).read_bytes()).hexdigest()
    assert report['notebook_sha256'] == hashlib.sha256((destination / release.NOTEBOOK).read_bytes()).hexdigest()
    config = json.loads((destination / 'koma-minimax-h3.video.json').read_text(encoding='utf-8'))
    expected = {key: manifest['default_parameters'][key] for key in ('width', 'height', 'frames', 'fps', 'steps')}
    assert config == {'format': 'koma-video-config', 'version': 1,
                      'settings': {**expected, 'profile': 'minimax-h3', 'mode': 't2v'}}
    preview = json.loads((destination / 'koma-minimax-h3-preview.video.json').read_text(encoding='utf-8'))
    assert preview == {**config, 'settings': {**config['settings'], 'height': 640, 'frames': 73, 'steps': 12}}
    payload_files = {release.ZIP_NAME, release.NOTEBOOK, release.WORKFLOW, release.MANIFEST,
                     'koma-minimax-h3.video.json', 'koma-minimax-h3-preview.video.json', 'README.txt', *release.CONNECTORS,
                     'scripts/__init__.py', 'notebooks/__init__.py', 'colab/__init__.py'}
    payload_files.update(name for name in BASE_FILES if name != '__main__.py' and not name.startswith('tests/'))
    sums = (destination / 'SHA256SUMS').read_text(encoding='ascii').splitlines()
    assert sums == [f'{hashlib.sha256((destination / name).read_bytes()).hexdigest()}  {name}'
                    for name in sorted(payload_files)]
    with zipfile.ZipFile(report['archive']) as archive:
        assert archive.testzip() is None
        assert set(archive.namelist()) == payload_files | {'SHA256SUMS'}
        assert all(b'secret-marker' not in archive.read(name) for name in archive.namelist())

    second = tmp_path / 'release-two'
    second_report = release.build_release(second, root=source_root)
    assert Path(second_report['archive']).read_bytes() == Path(report['archive']).read_bytes()
    guide = (destination / 'README.txt').read_text(encoding='utf-8')
    assert 'MiniMax H3 FL2VA' in guide and manifest['status'] in guide
    assert 'scripts/connect_amd_h3.cmd' in guide and '127.0.0.1:8767' in guide
    with pytest.raises(FileExistsError):
        release.build_release(destination, root=source_root)


def test_notebook_embeds_checked_zip_and_prints_token_only_on_opt_in(tmp_path, source_root, monkeypatch, capsys):
    path = tmp_path / release.NOTEBOOK
    report = release.build_notebook(path, root=source_root)
    cell = read_cell(path)
    assert report['sha256'] == hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.chdir(tmp_path)
    archive = tmp_path / release.ZIP_NAME

    def run(command, *, stdout, stderr, check, text):
        assert command[:5] == [sys.executable, str(archive), '--download-connections', '128', '--tunnel']
        assert check and text and stderr is not None and stdout == subprocess.PIPE
        assert hashlib.sha256(archive.read_bytes()).hexdigest() == report['bundle_sha256']
        return subprocess.CompletedProcess(command, 0, stdout='')

    with patch('subprocess.run', side_effect=run) as invoke:
        exec(cell, {})
        assert invoke.call_count == 1
    output = capsys.readouterr().out
    assert str(Path('/workspace/koma-h3/node.json').resolve()) in output and 'koma-node://' not in output
    assert len(list(tmp_path.glob('koma-amd-h3-*.log'))) == 1

    token_cell = (cell.replace('PRINT_TOKEN = False', 'PRINT_TOKEN = True')
                  .replace('WORK = "/workspace/koma-h3"', 'WORK = "custom"')
                  .replace('TEMPLATE_FILE = None', 'TEMPLATE_FILE = "video.json"'))
    (tmp_path / 'custom').mkdir()
    (tmp_path / 'custom/h3-bootstrap.json').write_text('{"public_verified":false}')
    def run_with_token(command, **kwargs):
        run(command, **kwargs)
        assert command[5:] == ['--work', str(tmp_path / 'custom'), '--template-file', str(tmp_path / 'video.json'), '--print-token']
        return subprocess.CompletedProcess(command, 0, stdout='private-log\nkoma-node://private-token\nmore-log')
    with patch('subprocess.run', side_effect=run_with_token):
        exec(token_cell, {})
    visible = capsys.readouterr().out
    assert 'koma-node://private-token' in visible and 'private-log' not in visible and 'more-log' not in visible
    assert str(tmp_path / 'custom/node.json') in visible and '待本机' in visible


def test_notebook_never_overwrites_an_unrelated_upload(tmp_path, source_root, monkeypatch):
    path = tmp_path / release.NOTEBOOK
    release.build_notebook(path, root=source_root)
    cell = read_cell(path)
    monkeypatch.chdir(tmp_path)
    archive = tmp_path / release.ZIP_NAME
    archive.write_bytes(b'keep original')
    with patch('subprocess.run') as invoke, pytest.raises(FileExistsError):
        exec(cell, {})
    assert not invoke.called and archive.read_bytes() == b'keep original'


def test_notebook_cleans_partial_upload_if_linkless_write_fails(tmp_path, source_root, monkeypatch):
    path = tmp_path / release.NOTEBOOK
    release.build_notebook(path, root=source_root)
    cell = read_cell(path)
    monkeypatch.chdir(tmp_path)
    fdopen = os.fdopen

    def fail_write(descriptor, *args, **kwargs):
        fdopen(descriptor, *args, **kwargs).close()
        raise OSError('disk full')

    with patch('os.link', side_effect=OSError('unsupported')), patch('os.fdopen', side_effect=fail_write), \
            pytest.raises(OSError, match='disk full'):
        exec(cell, {})
    assert not (tmp_path / release.ZIP_NAME).exists()


def test_rejects_missing_h3_runtime_and_corrupted_notebook(tmp_path, source_root):
    runtime = source_root / release.H3_RUNTIME
    runtime.unlink()
    with pytest.raises(ValueError, match='amd_h3.py'):
        release.build_h3_bundle(tmp_path / 'missing.zip', root=source_root)
    assert not (tmp_path / 'missing.zip').exists()

    notebook = tmp_path / 'broken.ipynb'
    notebook_bytes = json.dumps(release._document(b'fixture bundle', '0' * 64)).encode()
    with pytest.raises(ValueError, match='不一致'):
        release._verify_notebook(notebook_bytes, b'not a bundle')
    assert not notebook.exists()
