"""Run the generated cell offline and intercept the actual deployment command."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from unittest.mock import patch
import zipfile

import pytest

from scripts import build_amd_llm_notebook as builder
from scripts.build_amd_test_bundle import FILES


def read_cell(path):
    notebook = json.loads(path.read_text(encoding='utf-8'))
    assert notebook['nbformat'] == 4
    instructions, cell = notebook['cells']
    assert 'node.json' in ''.join(instructions['source'])
    assert cell['cell_type'] == 'code' and cell['outputs'] == [] and cell['execution_count'] is None
    return ''.join(cell['source'])


@pytest.fixture(scope='module')
def upload(tmp_path_factory):
    output = tmp_path_factory.mktemp('build') / 'first.ipynb'
    return output, builder.build_notebook(output), read_cell(output)


def test_rp_notebook_selects_matching_preset_and_local_workspace(tmp_path):
    notebook = tmp_path / 'rp.ipynb'
    preset = 'qwen4-35b-a3b-rp-uncensored-q5'
    builder.build_notebook(notebook, preset=preset)
    assert read_cell(notebook).startswith(f'PRESET = {preset!r}\n')
    guide = ''.join(json.loads(notebook.read_bytes())['cells'][0]['source'])
    assert 'connect_amd_rp.cmd' in guide and '搜索换模型' in guide


def test_reproducible_private_notebook(upload, tmp_path, monkeypatch):
    first, report, cell = upload
    monkeypatch.setenv('KOMA_API_TOKEN', 'private-test-marker')
    (tmp_path / 'node.json').write_text('private-test-marker')
    monkeypatch.chdir(tmp_path)
    second = tmp_path / 'second.ipynb'
    builder.build_notebook(second)
    assert first.read_bytes() == second.read_bytes()
    assert report['sha256'] == hashlib.sha256(second.read_bytes()).hexdigest()
    assert report['bytes'] == first.stat().st_size
    assert all(value not in cell for value in ('private-test-marker', 'https://', '--connect', 'koma-node://'))
    assert not list(tmp_path.glob('*.zip'))
    with pytest.raises(FileExistsError):
        builder.build_notebook(second)
    assert first.read_bytes() == second.read_bytes()


def test_notebook_deploy_and_rerun(upload, tmp_path, monkeypatch, capsys):
    _, report, cell = upload
    monkeypatch.chdir(tmp_path)
    archive = Path.cwd() / 'koma-amd-llm.zip'

    def run(command, *, stdout, stderr, check):
        assert command == [sys.executable, str(archive), '--llm-preset', 'qwen4-amd-verified',
                           '--download-connections', '128', '--tunnel']
        assert check and stderr == subprocess.STDOUT
        assert hashlib.sha256(archive.read_bytes()).hexdigest() == report['bundle_sha256']
        with zipfile.ZipFile(archive) as bundle:
            assert bundle.namelist() == sorted(FILES)
            assert bundle.testzip() is None
        stdout.write(b'private gateway response')

    with patch('subprocess.run', side_effect=run) as invoke:
        exec(cell, {})
        old = archive.stat()
        exec(cell, {})
        assert invoke.call_count == 2
        assert os.path.samestat(old, archive.stat()) and old.st_mtime_ns == archive.stat().st_mtime_ns
    output = capsys.readouterr().out
    assert 'private gateway response' not in output
    assert f"koma-amd-{report['bundle_sha256'][:12]}/koma-notebook-runtime/node.json" in output
    logs = list(tmp_path.glob('*.log'))
    assert len(logs) == 2 and all(log.read_bytes() == b'private gateway response' for log in logs)
    if os.name == 'posix':
        assert all(path.stat().st_mode & 0o077 == 0 for path in [archive, *logs])


def test_cli_alternate_preset(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cmd = [sys.executable, '-X', 'utf8', str(builder.ROOT / 'scripts/build_amd_llm_notebook.py'),
           '--output', 'vision.ipynb', '--llm-preset', 'qwen3.5-4b-vision-q4']
    report = json.loads(subprocess.check_output(cmd, encoding='utf-8', timeout=30))
    assert report['llm_preset'] == 'qwen3.5-4b-vision-q4'
    with patch('subprocess.run') as run:
        exec(read_cell(Path(report['notebook'])), {})
        assert run.call_args.args[0][2:4] == ['--llm-preset', report['llm_preset']]
    with pytest.raises(ValueError, match='AMD'):
        builder.build_notebook('other.ipynb', preset='./external.json')
    assert not Path('other.ipynb').exists()
    with pytest.raises(ValueError, match='ipynb'):
        builder.build_notebook('invalid.zip')


def test_damaged_payload_or_unknown_preset_never_starts(upload, tmp_path, monkeypatch):
    _, report, cell = upload
    monkeypatch.chdir(tmp_path)
    with patch('subprocess.run') as run:
        with pytest.raises(ValueError, match='SHA256'):
            exec(cell.replace(report['bundle_sha256'], '0' * 64), {})
        with pytest.raises(ValueError, match='AMD'):
            exec(cell.replace(builder.DEFAULT_PRESET, './untrusted.json', 1), {})
        run.assert_not_called()
    assert not list(tmp_path.iterdir())


def test_failed_launch_does_not_advertise_node(upload, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    with patch('subprocess.run', side_effect=subprocess.CalledProcessError(1, ['fixture'])):
        with pytest.raises(subprocess.CalledProcessError):
            exec(upload[2], {})
    assert 'node.json' not in capsys.readouterr().out


@pytest.mark.parametrize('kind', ['different', 'directory', 'hardlink', 'symlink', 'race'])
def test_same_name_conflicts_preserved(upload, tmp_path, monkeypatch, kind):
    _, _, cell = upload
    monkeypatch.chdir(tmp_path)
    archive = tmp_path / builder.ZIP_NAME
    if kind == 'different':
        archive.write_bytes(b'other bundle')
    elif kind == 'directory':
        archive.mkdir()
    elif kind == 'race':
        def other_upload(source, destination):
            assert Path(source).is_file() and Path(destination) == archive
            archive.write_bytes(b'other bundle')
            raise FileExistsError
        monkeypatch.setattr(os, 'link', other_upload)
    else:
        original = tmp_path / 'original.zip'
        builder.build_bundle(original)
        if kind == 'hardlink':
            archive.hardlink_to(original)
        else:
            try:
                archive.symlink_to(original)
            except OSError as exc:
                if getattr(exc, 'winerror', None) != 1314:
                    raise
                # Windows can require an elevated token to create a real symlink.
                archive.write_bytes(original.read_bytes())
                lstat = Path.lstat

                def symlink_stat(path):
                    info = lstat(path)
                    if path == archive:
                        return os.stat_result((stat.S_IFLNK, *info[1:]))
                    return info

                monkeypatch.setattr(Path, 'lstat', symlink_stat)
    with patch('subprocess.run') as run, pytest.raises(FileExistsError, match='同名'):
        exec(cell, {})
    run.assert_not_called()
    assert not list(tmp_path.glob('*.log'))
    if kind == 'directory':
        assert archive.is_dir()
    elif kind in ('hardlink', 'symlink'):
        assert archive.read_bytes() == original.read_bytes()
    else:
        assert archive.read_bytes() == b'other bundle' and list(tmp_path.iterdir()) == [archive]


def test_linkless_filesystem_atomically_publishes_archive(upload, tmp_path, monkeypatch):
    _, report, cell = upload
    monkeypatch.chdir(tmp_path)
    def unsupported_link(source, destination):
        raise OSError(95, 'hard links are not supported')
    monkeypatch.setattr(os, 'link', unsupported_link)
    with patch('subprocess.run') as launch:
        exec(cell, {})
    assert launch.call_count == 1
    archive = tmp_path / builder.ZIP_NAME
    assert archive.is_file()
    assert archive.stat().st_nlink == 1
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == report['bundle_sha256']
    assert not list(tmp_path.glob('*.tmp'))


def test_linkless_publication_race_preserves_other_writer(upload, tmp_path, monkeypatch):
    _, _, cell = upload
    monkeypatch.chdir(tmp_path)
    archive = tmp_path / builder.ZIP_NAME
    def raced_link(source, destination):
        raise OSError(95, 'hard links are not supported')
    real_open = os.open
    def raced_open(path, flags, *args, **kwargs):
        if Path(path) == archive and flags & os.O_EXCL:
            archive.write_bytes(b'other concurrent upload')
            raise FileExistsError
        return real_open(path, flags, *args, **kwargs)
    monkeypatch.setattr(os, 'link', raced_link)
    monkeypatch.setattr(os, 'open', raced_open)
    with patch('subprocess.run') as launch, pytest.raises(FileExistsError, match='同名'):
        exec(cell, {})
    launch.assert_not_called()
    assert archive.read_bytes() == b'other concurrent upload'


def test_launch_failure_hides_traceback_from_saved_notebook(upload, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    with patch('subprocess.run', side_effect=subprocess.CalledProcessError(1, ['private', 'command'])):
        with pytest.raises(subprocess.CalledProcessError):
            exec(upload[2], {})
    visible = capsys.readouterr().out
    assert '部署未完成' in visible
    assert '部署就绪' not in visible
    assert 'node.json' not in visible
    assert len(list(tmp_path.glob('*.log'))) == 1
