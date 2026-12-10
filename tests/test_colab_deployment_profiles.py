import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from colab.deployment_profile import (
    IMAGE_LITE_PATHS,
    selected_manifest_entries,
)
from colab import start_llm
from colab import start_services


MANIFEST = json.loads(Path('colab/model-manifest.json').read_text(encoding='utf-8'))


def test_profile_selection_skips_default_dataset_for_llm_and_video():
    assert selected_manifest_entries(MANIFEST, 'llm-only', {}) == []
    assert selected_manifest_entries(MANIFEST, 'video', {}) == []
    selected = selected_manifest_entries(MANIFEST, 'image-lite', {})
    assert [entry['path'] for entry in selected] == [
        entry['path'] for entry in MANIFEST if entry['path'] in IMAGE_LITE_PATHS]
    assert len(selected_manifest_entries(MANIFEST, 'hybrid', {})) == len(MANIFEST)


def test_profile_selection_accepts_explicit_manifest_paths_and_rejects_unknown():
    environ = {'KOMA_DEPLOY_MODELS': json.dumps([MANIFEST[0]['path'], MANIFEST[-1]['path']])}
    selected = selected_manifest_entries(MANIFEST, 'image-lite', environ)
    assert [entry['path'] for entry in selected] == [MANIFEST[0]['path'], MANIFEST[-1]['path']]
    with pytest.raises(ValueError, match='unsafe path'):
        selected_manifest_entries(MANIFEST, 'video', {'KOMA_DEPLOY_MODELS': '../outside.safetensors'})


def test_drive_runtime_cache_copies_shared_libraries(tmp_path):
    source = tmp_path / 'drive' / 'bin' / 'revision-cuda'
    destination = tmp_path / 'work' / 'build' / 'bin'
    source.mkdir(parents=True)
    (source / 'llama-server').write_bytes(b'executable')
    (source / 'libggml.so').write_bytes(b'shared-library')
    (source / '.runtime-files.json').write_text(json.dumps(['libggml.so', 'llama-server']))

    assert start_llm._copy_runtime(source, destination)
    assert (destination / 'llama-server').read_bytes() == b'executable'
    assert (destination / 'libggml.so').read_bytes() == b'shared-library'
    assert json.loads((destination / '.runtime-files.json').read_text()) == ['libggml.so', 'llama-server']


def test_drive_runtime_cache_rejects_executable_only_cache(tmp_path):
    source = tmp_path / 'drive' / 'bin' / 'revision-cuda'
    destination = tmp_path / 'work' / 'build' / 'bin'
    source.mkdir(parents=True)
    (source / 'llama-server').write_bytes(b'executable')

    assert not start_llm._copy_runtime(source, destination)
    assert not destination.exists()


def test_rebuilt_runtime_refreshes_stale_shared_library_manifest(tmp_path):
    source = tmp_path / 'build' / 'bin'
    cache = tmp_path / 'drive' / 'bin' / 'revision-cuda'
    source.mkdir(parents=True)
    cache.mkdir(parents=True)
    (source / 'llama-server').write_bytes(b'executable')
    (source / 'lib-old.so').write_bytes(b'old')
    (source / '.runtime-files.json').write_text(json.dumps(['llama-server', 'lib-old.so']))
    (cache / 'llama-server').write_bytes(b'old executable')
    (cache / 'lib-old.so').write_bytes(b'old')
    (cache / '.runtime-files.json').write_text(json.dumps(['llama-server', 'lib-old.so']))

    (source / 'lib-cuda.so').write_bytes(b'cuda')
    assert start_llm._copy_runtime(source, cache, require_manifest=False)
    assert json.loads((cache / '.runtime-files.json').read_text()) == [
        'lib-cuda.so', 'lib-old.so', 'llama-server']
    assert (cache / 'lib-cuda.so').read_bytes() == b'cuda'


def test_llm_only_service_path_starts_llm_without_comfy(tmp_path, monkeypatch):
    state = tmp_path / 'setup-state.json'
    state.write_text(json.dumps({'status': 'ready'}))
    monkeypatch.setattr(start_services, 'WORK', tmp_path)
    monkeypatch.setattr(start_services, 'COMFY', tmp_path / 'ComfyUI')
    monkeypatch.setenv('KOMA_DEPLOY_PROFILE', 'llm-only')
    called = []
    monkeypatch.setattr(start_services, 'deployment_profile', lambda: 'llm-only')
    monkeypatch.setattr(start_llm, 'main', lambda argv: called.append(argv))
    config = tmp_path / 'llm-config.json'
    config.write_text('{}')
    start_services.main()
    assert called == [['--config', str(config), '--work', str(tmp_path)]]
    assert not (tmp_path / 'ComfyUI').exists()
