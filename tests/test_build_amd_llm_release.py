import hashlib
import json
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest

from notebooks.llm_presets import load_templates
from scripts import build_amd_llm_release as release
from scripts.build_amd_test_bundle import FILES


TEMPLATES = {
    'koma-default.template.json': 'qwen4-amd-verified',
    'koma-rp-q5.template.json': 'qwen4-35b-a3b-rp-uncensored-q5',
    'koma-vision.template.json': 'qwen3.5-4b-vision-q4',
}
LICENSES = {'LICENSE', 'docs/THIRD_PARTY_NOTICES.md', 'third_party/prompts/n714/LICENSE', 'third_party/prompts/twri/LICENSE'}
PAYLOAD = {'koma-amd-llm.ipynb', 'koma-amd-llm.zip', 'koma-amd-templates.json', 'README.txt', *TEMPLATES, *LICENSES}


def test_release_cli_reproducible_allowlist_and_hashes(tmp_path, monkeypatch):
    script = release.ROOT / 'scripts/build_amd_llm_release.py'
    target = tmp_path / 'independent upload' / 'first'
    monkeypatch.setenv('KOMA_API_TOKEN', 'private-test-marker')
    (tmp_path / 'node.json').write_text('private-test-marker')
    result = subprocess.check_output([sys.executable, '-X', 'utf8', str(script), '--output-dir', str(target)],
                                     cwd=tmp_path, encoding='utf-8', timeout=30)
    report = json.loads(result)
    share = target / 'koma-amd-share.zip'
    assert {p.relative_to(target).as_posix() for p in target.rglob('*') if p.is_file()} == PAYLOAD | {'SHA256SUMS', share.name}
    assert report['archive'] == str(share)
    assert report['bytes'] == share.stat().st_size
    assert report['sha256'] == hashlib.sha256(share.read_bytes()).hexdigest()

    # Simulate unrelated files left next to the products by a future generator.
    original = release.build_notebook

    def with_extras(path, **kwargs):
        for name in ('node.json', 'node.token', 'access.json', 'private.log', '.env'):
            (path.parent / name).write_text('private-test-marker')
        return original(path, **kwargs)

    monkeypatch.setattr(release, 'build_notebook', with_extras)
    other = release.build_release(tmp_path / 'second')
    assert Path(other['archive']).read_bytes() == share.read_bytes()
    with zipfile.ZipFile(share) as archive:
        assert archive.testzip() is None
        assert archive.namelist() == sorted(PAYLOAD | {'SHA256SUMS'})
        for name in archive.namelist():
            assert archive.read(name) == (target / name).read_bytes()
            assert b'private-test-marker' not in archive.read(name)
    with zipfile.ZipFile(target / 'koma-amd-llm.zip') as runtime:
        assert runtime.namelist() == sorted(FILES)
        for name in LICENSES:
            assert runtime.read(name) == (target / name).read_bytes() == (release.ROOT / name).read_bytes()
    checks = (target / 'SHA256SUMS').read_text(encoding='ascii').splitlines()
    assert checks == [f'{hashlib.sha256((target / name).read_bytes()).hexdigest()}  {name}'
                      for name in sorted(PAYLOAD)]
    assert report['bundle_sha256'] == hashlib.sha256((target / 'koma-amd-llm.zip').read_bytes()).hexdigest()
    assert report['notebook_sha256'] == hashlib.sha256((target / 'koma-amd-llm.ipynb').read_bytes()).hexdigest()
    combined = target / 'koma-amd-templates.json'
    expected = {model_id: json.loads((target / name).read_bytes()) for name, model_id in TEMPLATES.items()}
    assert json.loads(combined.read_bytes()) == {'templates': expected}
    normalized = load_templates(combined, require_sha=True)
    assert set(normalized) == set(TEMPLATES.values())
    for name, model_id in TEMPLATES.items():
        assert load_templates(target / name, require_sha=True) == {model_id: normalized[model_id]}


def test_rejects_existing_output_even_when_empty(tmp_path):
    with pytest.raises(FileExistsError):
        release.build_release(tmp_path)
    assert not list(tmp_path.iterdir())
    marker = tmp_path / 'koma-amd-share.zip'
    marker.write_bytes(b'old release')
    with pytest.raises(FileExistsError):
        release.build_release(tmp_path)
    assert marker.read_bytes() == b'old release'


@pytest.mark.parametrize('corruption', ['digest', 'payload'])
def test_mismatched_notebook_is_not_published(tmp_path, monkeypatch, corruption):
    original = release.build_notebook

    def inconsistent(path, **kwargs):
        report = original(path, **kwargs)
        data = path.read_bytes()
        if corruption == 'digest':
            data = data.replace(report['bundle_sha256'].encode(), b'0' * 64)
        else:
            data = data.replace(b'UEsDB', b'VEsDB', 1)
        path.write_bytes(data)
        return report

    monkeypatch.setattr(release, 'build_notebook', inconsistent)
    with pytest.raises(ValueError, match='不一致'):
        release.build_release(tmp_path / 'bad')
    assert not (tmp_path / 'bad').exists()


def test_uses_same_web_build_in_both_artifacts(tmp_path):
    dist = tmp_path / 'assets'
    dist.mkdir()
    (dist / 'studio-app.js').write_bytes(b'// api/studio/loras')
    (dist / 'studio-app.css').write_bytes(b'.civ-caption{}')
    release.build_release(tmp_path / 'release', web_dist=dist)
    with zipfile.ZipFile(tmp_path / 'release/koma-amd-llm.zip') as archive:
        assert archive.read('panel/studio-app.js') == b'// api/studio/loras'
        assert archive.read('panel/studio-app.css') == b'.civ-caption{}'
