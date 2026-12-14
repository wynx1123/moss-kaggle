"""Exercise bootstrap's AMD cold path with no real model, compiler or network."""
import asyncio
import json
import sys
import threading
from types import SimpleNamespace

import pytest

from colab import start_llm, start_services
from notebooks import bootstrap
from test_notebook_channels import torch_stub


@pytest.fixture
def run_bootstrap(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, 'platform', 'linux')
    monkeypatch.delenv('KOMA_LLAMA_SERVER', raising=False)
    monkeypatch.delenv('KOMA_API_KEY', raising=False)
    monkeypatch.setenv('KOMA_MODEL_CACHE', str(tmp_path / 'shared-cache'))
    monkeypatch.setenv('KOMA_LLAMA_PORT', '8090')
    monkeypatch.setattr(bootstrap.importlib.metadata, 'version', lambda _: '2.10.0')

    class Probe:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def connect_ex(self, address): return 1

    monkeypatch.setattr(bootstrap, 'socket', SimpleNamespace(socket=Probe))
    monkeypatch.setattr(bootstrap, 'activate', lambda *args, **kwargs: [])
    started = []
    monkeypatch.setattr(start_services, 'start', lambda name, cmd, cwd, env, url, **kw: started.append(env))

    def run(provider='amd'):
        monkeypatch.setitem(sys.modules, 'torch', torch_stub('rocm' if provider == 'amd' else 'cpu'))
        bootstrap.main(['--provider', provider, '--instance-type', 'gpu' if provider == 'amd' else 'cpu',
                        '--llm-preset', 'qwen3.5-4b-vision', '--work', str(tmp_path), '--llm-source', 'hf-mirror'])
        return started

    return run


def test_cold_amd_build_and_model_verification_overlap(tmp_path, monkeypatch, run_bootstrap):
    barrier = threading.Barrier(2, timeout=3)
    executable = tmp_path / 'llama-server'

    def build(work, *, backend, env):
        assert work == tmp_path and backend == 'rocm' and env['KOMA_LLAMA_SOURCE'] == 'pypi'
        assert env['KOMA_DOWNLOAD_CONNECTIONS'] == '128' and 'KOMA_API_KEY' not in env
        barrier.wait()
        return executable

    async def download(name, cache_root, work, **kwargs):
        assert name == kwargs['template']['id'] == 'qwen3.5-4b-vision'
        assert kwargs['connections'] == 128 and kwargs['source'] == 'hf-mirror'
        assert cache_root == tmp_path / 'shared-cache'
        barrier.wait()
        return {'model': 'test-model'}

    monkeypatch.setattr(start_llm, 'install', build)
    monkeypatch.setattr(bootstrap, 'prepare', download)
    [env] = run_bootstrap()
    assert env['KOMA_LLAMA_SERVER'] == str(executable)
    assert env['KOMA_MODEL_CACHE'] == str(tmp_path / 'shared-cache')


@pytest.mark.parametrize('mode', ['explicit', 'cached', 'modelscope'])
def test_other_paths_keep_serial_install_and_verify_model(tmp_path, monkeypatch, run_bootstrap, mode):
    executable = tmp_path / 'llama.cpp/build/bin/llama-server'
    if mode != 'modelscope':
        executable.parent.mkdir(parents=True)
        executable.write_bytes(b'cached executable')
    if mode == 'explicit':
        monkeypatch.setenv('KOMA_LLAMA_SERVER', str(executable))
    if mode == 'cached':
        (tmp_path / 'llama.cpp/.koma-revision').write_text(start_llm.LLAMA_PYPI_TAG + '-rocm')
    else:
        def build(*args, **kwargs):
            assert mode == 'modelscope' and threading.current_thread() is threading.main_thread()
            return executable
        monkeypatch.setattr(start_llm, 'install', build)

    async def download(*args, **kwargs):
        return {'model': 'test-model'}

    monkeypatch.setattr(bootstrap, 'prepare', download)
    monkeypatch.setattr(bootstrap, '_prepare_amd_llm_parallel', lambda *a, **kw: pytest.fail('unexpected build thread'))
    [env] = run_bootstrap('modelscope' if mode == 'modelscope' else 'amd')
    assert env['KOMA_LLAMA_SERVER'] == str(executable)


def test_engine_failure_cancels_download_and_records_failure(tmp_path, monkeypatch, run_bootstrap):
    started = threading.Event()
    cancelled = threading.Event()

    def build(*args, **kwargs):
        assert started.wait(3)
        raise RuntimeError('build-failed')

    async def download(*args, **kwargs):
        started.set()
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr(start_llm, 'install', build)
    monkeypatch.setattr(bootstrap, 'prepare', download)
    with pytest.raises(RuntimeError, match='build-failed'):
        run_bootstrap()
    assert cancelled.is_set() and not (tmp_path / 'node.json').exists()
    assert json.loads((tmp_path / 'llm-bootstrap.json').read_text())['phase'] == 'failed'


def test_download_failure_preserved_and_worker_joined_inside_lock(tmp_path, monkeypatch, run_bootstrap):
    finished = threading.Event()
    failed = threading.Event()

    def build(*args, **kwargs):
        assert failed.wait(3)
        with pytest.raises(RuntimeError):
            with bootstrap.startup_lock(tmp_path):
                pytest.fail('workspace released before build stopped')
        finished.set()
        return tmp_path / 'llama-server'

    async def download(*args, **kwargs):
        failed.set()
        raise ValueError('download-error')

    monkeypatch.setattr(start_llm, 'install', build)
    monkeypatch.setattr(bootstrap, 'prepare', download)
    with pytest.raises(ValueError, match='download-error'):
        run_bootstrap()
    assert finished.is_set() and not (tmp_path / 'node.json').exists()
