import json
import hashlib
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from colab.deployment_profile import (
    IMAGE_LITE_PATHS,
    IMAGE_LITE_HUGGINGFACE_PATHS,
    selected_manifest_entries,
)
from colab import start_llm
from colab import start_services


MANIFEST = json.loads(Path('colab/model-manifest.json').read_text(encoding='utf-8'))


def test_profile_selection_skips_default_dataset_for_llm_and_video():
    assert selected_manifest_entries(MANIFEST, 'llm-only', {}) == []
    assert selected_manifest_entries(MANIFEST, 'video', {}) == []
    assert selected_manifest_entries(MANIFEST, 'on-demand', {}) == []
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


def test_huggingface_image_profile_uses_the_public_manifest():
    hf_manifest = json.loads(Path('colab/model-manifest-huggingface.json').read_text(encoding='utf-8'))
    selected = selected_manifest_entries(hf_manifest, 'image-lite', {'KOMA_MODEL_SOURCE': 'huggingface'})
    assert [entry['path'] for entry in selected] == list(IMAGE_LITE_HUGGINGFACE_PATHS)


def test_private_models_require_an_explicit_dataset_before_reading_credentials(monkeypatch, tmp_path):
    from colab import runtime_setup

    monkeypatch.setenv('KOMA_MODEL_SOURCE', 'kaggle')
    monkeypatch.delenv('KOMA_COLAB_MODEL_DATASET', raising=False)
    monkeypatch.setattr(runtime_setup, 'PROFILE', 'image-lite')
    monkeypatch.setattr(runtime_setup, 'WORK', tmp_path)
    monkeypatch.setattr(runtime_setup, 'ROOT', Path.cwd())
    monkeypatch.setattr(Path, 'home', staticmethod(lambda: pytest.fail('No credential lookup expected')))
    with pytest.raises(RuntimeError, match='KOMA_COLAB_MODEL_DATASET'):
        runtime_setup.weights()


def test_huggingface_manifest_download_falls_back_and_verifies(monkeypatch, tmp_path):
    from colab import runtime_setup

    monkeypatch.setenv('HF_ENDPOINT', 'https://hf-mirror.com/')
    monkeypatch.setenv('KOMA_MODEL_SOURCE', 'huggingface')
    monkeypatch.setenv('KOMA_DEPLOY_PROFILE', 'image-lite')
    monkeypatch.setattr(runtime_setup, 'PROFILE', 'image-lite')
    monkeypatch.setattr(runtime_setup, 'WORK', tmp_path / 'work')
    root = tmp_path / 'project'
    (root / 'colab').mkdir(parents=True)
    (root / 'ComfyUI' / 'models').mkdir(parents=True)
    content = b'verified test model'
    entries = []
    for index, path in enumerate(IMAGE_LITE_HUGGINGFACE_PATHS):
        entries.append({
            'path': path,
            'bytes': len(content),
            'sha256': hashlib.sha256(content).hexdigest(),
            'url': f'https://huggingface.co/owner/repo/resolve/main/model-{index}.safetensors',
        })
    (root / 'colab' / 'model-manifest-huggingface.json').write_text(json.dumps(entries), encoding='utf-8')
    monkeypatch.setattr(runtime_setup, 'ROOT', root)
    monkeypatch.setattr(type(tmp_path), 'symlink_to',
                        lambda destination, target, **_: shutil.copyfile(target, destination))
    calls = []

    def download(url, destination, size, sha):
        calls.append(url)
        if 'hf-mirror.com' in url:
            raise OSError('mirror stalled')
        assert url.startswith('https://huggingface.co/')
        assert size == len(content) and sha == hashlib.sha256(content).hexdigest()
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)

    monkeypatch.setattr('download_utils.download', download)
    runtime_setup.weights()
    assert len(calls) == 8
    assert sum('hf-mirror.com' in url for url in calls) == 4
    assert sum('huggingface.co' in url for url in calls) == 4
    marker = json.loads((tmp_path / 'work' / 'models' / '.verified.json').read_text())
    assert marker['source'] == 'huggingface'
    assert set(marker['models']) == set(IMAGE_LITE_HUGGINGFACE_PATHS)
    for entry in entries:
        staged = tmp_path / 'work' / 'ComfyUI' / 'models' / entry['path']
        assert staged.read_bytes() == content
    calls.clear()
    runtime_setup.weights()
    assert not calls
    corrupted = tmp_path / 'work' / 'models' / entries[0]['path']
    corrupted.write_bytes(b'X' * len(content))
    runtime_setup.weights()
    assert len(calls) == 2 and corrupted.read_bytes() == content
    staged.write_bytes(b'X' * len(content))
    with pytest.raises(RuntimeError, match='different contents'):
        runtime_setup.weights()


def test_setup_resets_previous_attempt_and_completes_clone_before_download(tmp_path, monkeypatch):
    from colab import runtime_setup

    state = tmp_path / 'setup-state.json'
    state.write_text('{"status":"error","error":"previous failure"}', encoding='utf-8')
    monkeypatch.setattr(runtime_setup, 'WORK', tmp_path)
    monkeypatch.setattr(runtime_setup, 'PROFILE', 'image-lite')
    stages = []

    def clone():
        assert json.loads(state.read_text(encoding='utf-8'))['status'] == 'preparing'
        stages.append('cloned')

    monkeypatch.setattr(runtime_setup, 'ensure_comfy_source', clone)
    monkeypatch.setattr(runtime_setup, 'environment', lambda: stages.append('pip'))
    monkeypatch.setattr(runtime_setup, 'weights', lambda: stages.append('weights'))
    runtime_setup.main()
    assert stages[0] == 'cloned' and set(stages[1:]) == {'weights', 'pip'}
    updated = json.loads(state.read_text(encoding='utf-8'))
    assert updated['status'] == 'ready' and 'error' not in updated


@pytest.mark.parametrize('source,paths', [('huggingface', IMAGE_LITE_HUGGINGFACE_PATHS), ('kaggle', IMAGE_LITE_PATHS)])
def test_gateway_uses_the_installed_image_model(tmp_path, monkeypatch, source, paths):
    (tmp_path / 'setup-state.json').write_text('{"status":"ready"}', encoding='utf-8')
    monkeypatch.setattr(start_services, 'WORK', tmp_path)
    monkeypatch.setattr(start_services, 'COMFY', tmp_path / 'ComfyUI')
    for key in ('KOMA_UNET', 'KOMA_DUAL_PORT', 'KOMA_DEPLOY_ASSETS'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('KOMA_DEPLOY_PROFILE', 'image-lite')
    monkeypatch.setenv('KOMA_MODEL_SOURCE', source)
    monkeypatch.setattr('koma_cleanup_guard.apply_easy_cleanup_guard', lambda _: None)
    calls = {}
    monkeypatch.setattr(start_services, 'start', lambda name, cmd, cwd, env, url: calls.update({name: (env.copy(), url)}))
    start_services.main()
    assert calls['gateway'][0]['KOMA_UNET'] == Path(paths[0]).name
    assert calls['gateway'][0]['KOMA_KERNEL'] == calls['panel'][0]['KOMA_KERNEL']
    assert calls['panel'][1].endswith('/healthz')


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


@pytest.mark.parametrize('fail_panel', [True, False])
def test_llm_panel_waits_for_health_and_cleans_up_failure(tmp_path, monkeypatch, fail_panel):
    import io
    import socket

    class Probe:
        def __enter__(self): return SimpleNamespace(connect_ex=lambda _: 1)
        def __exit__(self, *args): pass

    calls, stopped = [], []

    def start(name, cmd, cwd, env, url, **options):
        assert env['KOMA_KERNEL'] == start_services.KERNEL
        calls.append((name, url))
        if name == 'panel' and fail_panel:
            raise RuntimeError('panel failed')
        return SimpleNamespace(pid=len(calls))

    config = tmp_path / 'config.json'
    config.write_text('{}', encoding='utf-8')
    monkeypatch.setattr(socket, 'socket', Probe)
    monkeypatch.setattr(start_llm, 'install', lambda *a, **kw: tmp_path / 'llama-server')
    monkeypatch.setattr(start_llm.subprocess, 'run', lambda *a, **kw: None)
    monkeypatch.setattr(start_llm.urllib.request, 'urlopen', lambda *a, **kw: io.BytesIO(b'{}'))
    monkeypatch.setattr(start_services, 'start', start)
    monkeypatch.setattr(start_services, 'stop_process', lambda p: stopped.append(p.pid))
    argv = ['--work', str(tmp_path), '--config', str(config)]
    if fail_panel:
        with pytest.raises(RuntimeError, match='panel failed'):
            start_llm.main(argv)
        assert stopped == [1] and not (tmp_path / 'pids.json').exists()
    else:
        start_llm.main(argv)
        assert not stopped and (tmp_path / 'pids.json').exists()
    assert calls == [('gateway', 'http://127.0.0.1:8000/health'), ('panel', 'http://127.0.0.1:8081/healthz')]
