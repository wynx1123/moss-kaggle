"""Run the real ZIP entrypoint against a local argument recorder, without a GPU or network."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import zipfile

import pytest


ENTRY = Path(__file__).resolve().parents[1] / 'scripts/amd_zip_main.py'
RECORDER = '''
import json, sys
from pathlib import Path
runtime = Path('koma-notebook-runtime')
runtime.mkdir(exist_ok=True)
with (runtime / 'calls.jsonl').open('a') as stream:
    print(json.dumps([sys.executable, *sys.argv[1:]]), file=stream)
'''


def package(directory, extra=None, recorder=RECORDER):
    path = directory / 'AMD 生图.zip'
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.write(ENTRY, '__main__.py')
        if recorder:
            archive.writestr('notebooks/bootstrap.py', recorder)
        if extra:
            archive.writestr(extra, 'invalid')
    return path, directory / ('koma-amd-' + hashlib.sha256(path.read_bytes()).hexdigest()[:12])


def run(path, *args, expected=0):
    result = subprocess.run([sys.executable, '-X', 'utf8', path.name, *args], cwd=path.parent,
                            env={**os.environ, 'PYTHONUTF8': '1'}, capture_output=True, timeout=10)
    assert result.returncode == expected, (result.stdout, result.stderr)


def test_defaults_and_opt_in_connection_reuse_same_runtime(tmp_path):
    path, root = package(tmp_path)
    run(path)
    calls = root / 'koma-notebook-runtime/calls.jsonl'
    if os.name == 'posix':
        assert stat.S_IMODE(root.stat().st_mode) == 0o700
        assert stat.S_IMODE(calls.stat().st_mode) == 0o600
    run(path, '--connect', '--download-connections', '1')
    first, second = [json.loads(row) for row in calls.read_text().splitlines()]
    assert first == [sys.executable, '--provider', 'amd', '--instance-type', 'gpu', '--with-panel',
                     '--builtin-models', '--model-source', 'huggingface', '--download-connections', '128', '--smoke-image']
    assert second == [*first[:-2], '1', '--smoke-image', '--tunnel', '--print-token']


@pytest.mark.parametrize('args', [('--download-connections', '0'), ('--download-connections', '129'),
                                  ('--con',), ('--print-token',), ('--work', 'other')])
def test_invalid_settings_are_rejected_before_extraction(tmp_path, args):
    path, root = package(tmp_path)
    run(path, *args, expected=2)
    assert not root.exists()


@pytest.mark.parametrize('name', ['../unexpected', '/outside', 'notebooks/../other', 'notebooks//other',
                                  'NOTEBOOKS/BOOTSTRAP.PY', 'D:/drive', 'koma-notebook-runtime/node.json'])
def test_rejects_unsafe_members_before_creating_workspace(tmp_path, name):
    path, root = package(tmp_path, name)
    run(path, expected=2)
    assert not root.exists()


def test_missing_bootstrap_and_symlink_entry_are_rejected(tmp_path):
    path, root = package(tmp_path, recorder=None)
    run(path, expected=2)
    assert not root.exists()
    link = zipfile.ZipInfo('fake_link')
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    path, root = package(tmp_path, link)
    run(path, expected=2)
    assert not root.exists()


def test_existing_workspace_without_receipt_is_never_overwritten(tmp_path):
    path, root = package(tmp_path)
    root.mkdir(mode=0o700)
    existing = root / 'user_data'
    existing.write_text('keep')
    run(path, expected=2)
    assert list(root.iterdir()) == [existing] and existing.read_text() == 'keep'


def test_modified_bootstrap_is_neither_executed_nor_replaced(tmp_path):
    path, root = package(tmp_path)
    run(path)
    source = root / 'notebooks/bootstrap.py'
    source.write_text('raise SystemExit(99)')
    run(path, expected=2)
    assert source.read_text() == 'raise SystemExit(99)'


def test_local_only_rerun_preserves_previous_tunnel(tmp_path):
    path, root = package(tmp_path)
    run(path, '--connect')
    receipt = root / 'koma-notebook-runtime/tunnel.json'
    receipt.write_text('keep')
    run(path, expected=2)
    assert receipt.read_text() == 'keep'
    assert len(receipt.with_name('calls.jsonl').read_text().splitlines()) == 1


def test_bootstrap_failure_propagates_and_changed_package_is_isolated(tmp_path):
    path, root = package(tmp_path, recorder='raise SystemExit(17)')
    run(path, expected=17)
    new_path, new_root = package(tmp_path)
    run(new_path)
    assert root != new_root
    assert (root / 'notebooks/bootstrap.py').read_text() == 'raise SystemExit(17)'
