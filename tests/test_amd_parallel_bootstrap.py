"""Exercise bootstrap's AMD cold path with no real model, compiler or network."""
import asyncio
import builtins
import json
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from colab import start_llm, start_services
from llm_runtime import _server_tuning_args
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

    def run(provider='amd', vram=31.5):
        monkeypatch.setitem(sys.modules, 'torch', torch_stub('rocm' if provider == 'amd' else 'cpu', vram=vram))
        bootstrap.main(['--provider', provider, '--instance-type', 'gpu' if provider == 'amd' else 'cpu',
                        '--llm-preset', 'qwen3.5-9b-vision-q4', '--work', str(tmp_path), '--llm-source', 'hf-mirror'])
        return started

    return run


def _stub_bootstrap_llm_runtime(monkeypatch, tmp_path):
    monkeypatch.setattr(start_llm, 'install', lambda *args, **kwargs: tmp_path / 'llama-server')

    async def download(*args, **kwargs):
        return {'model': 'test-model'}

    monkeypatch.setattr(bootstrap, 'prepare', download)


def test_bootstrap_reuses_prepared_local_strata_without_affecting_other_nodes(tmp_path):
    cache = tmp_path / 'model-cache'
    cache.mkdir()
    strata = tmp_path / 'strata'
    strata.mkdir()
    (strata / 'profile.json').write_text('{"sha256":"' + 'a' * 64 + '"}')
    env = {'KOMA_MODEL_CACHE': str(cache)}
    bootstrap.configure_local_strata(env)
    assert env['KOMA_STRATA_RP_DIR'] == str(strata)
    ordinary = {'KOMA_MODEL_CACHE': str(tmp_path / 'other' / 'model-cache')}
    bootstrap.configure_local_strata(ordinary)
    assert 'KOMA_STRATA_RP_DIR' not in ordinary


def test_llm_only_installs_requirements_when_gateway_pydantic_api_is_missing(
        monkeypatch, run_bootstrap, tmp_path):
    import fastapi, httpx, pydantic, uvicorn  # noqa: F401

    pip_calls = []
    monkeypatch.setattr(bootstrap.subprocess, 'run',
                        lambda command, **kwargs: pip_calls.append((command, kwargs)))
    original_import = builtins.__import__

    def missing_gateway_api(name, globals=None, locals=None, fromlist=(), level=0):
        if name == 'pydantic' and 'model_validator' in fromlist:
            raise ImportError("cannot import name 'model_validator' from 'pydantic'")
        return original_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, '__import__', missing_gateway_api)
    _stub_bootstrap_llm_runtime(monkeypatch, tmp_path)

    run_bootstrap()

    assert len(pip_calls) == 1
    command, options = pip_calls[0]
    assert command == [sys.executable, '-m', 'pip', 'install', '-r',
                       str(bootstrap.ROOT / 'requirements.txt'), '-c',
                       str(tmp_path / 'torch-constraints.txt')]
    assert options['check'] is True
    assert options['env']['KOMA_LLM_ONLY'] == '1'


def test_llm_only_skips_install_when_gateway_dependencies_are_ready(
        monkeypatch, run_bootstrap, tmp_path):
    try:
        import fastapi, httpx, multipart, PIL, requests, imageio_ffmpeg, websockets, uvicorn  # noqa: F401
        from pydantic import (BeforeValidator, ConfigDict, StrictBool, StrictStr,
                              ValidationError, model_validator)  # noqa: F401
    except ImportError:
        pytest.skip('LLM gateway dependencies are not installed in this test environment')

    pip_calls = []
    monkeypatch.setattr(bootstrap.subprocess, 'run',
                        lambda command, **kwargs: pip_calls.append((command, kwargs)))
    _stub_bootstrap_llm_runtime(monkeypatch, tmp_path)

    run_bootstrap()

    assert pip_calls == []


@pytest.mark.parametrize('vram', [46, 47, 47.98])
def test_tuning_follows_loaded_weight_and_vram(monkeypatch, run_bootstrap, tmp_path, vram):
    for key in ('AMD_Q5_SHA256', 'PARALLEL', 'KV_Q8', 'BATCH_SIZE', 'UBATCH_SIZE', 'THREADS'):
        monkeypatch.delenv('KOMA_LLAMA_' + key, raising=False)
    monkeypatch.setattr(start_llm, 'install', lambda *a, **kw: tmp_path / 'llama-server')

    async def download(*args, **kwargs):
        return {'model': 'test-model'}

    monkeypatch.setattr(bootstrap, 'prepare', download)
    [env] = run_bootstrap(vram=vram)
    config = dict(sha256='f015f2041f3a832cf0dff966a4aaecb6c8f4957f313012e6daa6ad3dea84d752', context_length=65536, gpu_layers=99)

    def flags(**changes):
        args = _server_tuning_args({**config, **changes}, env)
        return dict(zip(args[::2], args[1::2]))

    base = {'--parallel': '1', '--batch-size': '256', '--ubatch-size': '128',
            '--flash-attn': 'on', '--cache-type-k': 'q8_0', '--cache-type-v': 'q8_0',
            **({'--cache-reuse': '256', '--cache-ram': '32768'} if vram >= 47 else {})}
    fast = {**base, '--threads': '8', '--batch-size': '4096', '--ubatch-size': '1024',
            '--cache-type-k': 'f16', '--cache-type-v': 'f16'}
    long_ctx = {**base, '--threads': '8', '--batch-size': '4096', '--ubatch-size': '1024',
                '--cache-type-k': 'q8_0', '--cache-type-v': 'q8_0'}
    vision_gpu = {**base, '--threads': '8', '--batch-size': '2048', '--ubatch-size': '512',
                  '--cache-type-k': 'q8_0', '--cache-type-v': 'q8_0'}
    assert flags(sha256='b' * 64) == (long_ctx if vram >= 47 else base)
    assert flags(gpu_layers=0) == base
    assert flags(mmproj_filename='mm.gguf') == (vision_gpu if vram >= 47 else base)
    assert flags(model='custom-import') == (fast if vram >= 47 else base)
    assert flags(context_length=262144) == (long_ctx if vram >= 47 else base)
    assert flags(context_length=1048576) == (long_ctx if vram >= 47 else base)
    env['KOMA_LLAMA_PARALLEL'] = '2'
    assert flags() == {**base, '--parallel': '2'}
    env.update(KOMA_LLAMA_PARALLEL='1', KOMA_LLAMA_BATCH_SIZE='384', KOMA_LLAMA_UBATCH_SIZE='192',
               KOMA_LLAMA_THREADS='4', KOMA_LLAMA_KV_Q8='1')
    assert flags() == {**base, '--threads': '4', '--batch-size': '384', '--ubatch-size': '192'}
    env['KOMA_LLAMA_KV_Q8'] = '0'
    assert '--cache-type-k' not in flags()


def test_unprofiled_llama_keeps_existing_defaults():
    assert _server_tuning_args({}, {}) == []
    assert _server_tuning_args({}, {'KOMA_LLAMA_THREADS': '0', 'KOMA_LLAMA_PARALLEL': 'bad'}) == ['--threads', '0']


def test_cold_amd_build_and_model_verification_overlap(tmp_path, monkeypatch, run_bootstrap):
    barrier = threading.Barrier(2, timeout=3)
    executable = tmp_path / 'llama-server'

    def build(work, *, backend, env):
        assert work == tmp_path and backend == 'rocm' and env['KOMA_LLAMA_SOURCE'] == 'pypi'
        assert env['KOMA_DOWNLOAD_CONNECTIONS'] == '128' and 'KOMA_API_KEY' not in env
        barrier.wait()
        return executable

    async def download(name, cache_root, work, **kwargs):
        assert name == kwargs['template']['id'] == 'qwen3.5-9b-vision-q4'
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


@pytest.mark.parametrize('failure', ['prepare', 'activate', 'token', 'ready', None])
def test_live_gateway_retry_keeps_connection_until_success(tmp_path, monkeypatch, run_bootstrap, capsys, failure):
    key = bootstrap.access_for(tmp_path)['api_key']
    previous = {'url': 'https://previous.example', 'api_key': key}
    node, token = tmp_path / 'node.json', tmp_path / 'node.token'
    bootstrap.private_json(node, previous)
    token.write_text(bootstrap.encode_connection_token(previous) + '\n', encoding='utf-8')
    original = node.read_bytes(), token.read_bytes()
    (tmp_path / 'gateway.pid').write_text(str(os.getpid()), encoding='ascii')
    monkeypatch.setattr(bootstrap.socket.socket, 'connect_ex', lambda self, address: 0)
    monkeypatch.setattr(start_services, 'healthy', lambda url: url == 'http://127.0.0.1:8000/health')
    monkeypatch.setattr(start_services, 'stop_process', lambda proc: pytest.fail('stopped a reused gateway'))
    monkeypatch.setattr(start_llm, 'install', lambda *args, **kwargs: tmp_path / 'llama-server')

    async def prepare(*args, **kwargs):
        assert (node.read_bytes(), token.read_bytes()) == original
        if failure == 'prepare':
            raise RuntimeError('prepare')
        return {'model': 'test-model'}

    def activate(*args, **kwargs):
        assert (node.read_bytes(), token.read_bytes()) == original
        if failure == 'activate':
            raise RuntimeError('activate')

    monkeypatch.setattr(bootstrap, 'prepare', prepare)
    monkeypatch.setattr(bootstrap, 'activate', activate)
    if failure == 'token':
        replace = Path.replace

        def fail_token(path, target):
            if target == token:
                monkeypatch.setattr(Path, 'replace', replace)
                raise OSError('token')
            return replace(path, target)

        monkeypatch.setattr(Path, 'replace', fail_token)
    if failure == 'ready':
        def fail_output(*args, **kwargs):
            raise BrokenPipeError('ready')
        monkeypatch.setattr(bootstrap, 'print', fail_output, raising=False)
    if failure:
        with pytest.raises((RuntimeError, OSError), match=failure):
            run_bootstrap()
        assert (node.read_bytes(), token.read_bytes()) == original
    else:
        run_bootstrap()
        receipt = json.loads(node.read_text(encoding='utf-8'))
        assert receipt['url'] == 'http://127.0.0.1:8000' and receipt['api_key'] == key
        assert token.read_text(encoding='utf-8').strip() == bootstrap.encode_connection_token(receipt)
        if os.name == 'posix':
            assert all(path.stat().st_mode & 0o777 == 0o600 for path in (node, token))
    assert not list(tmp_path.glob('.node*'))
    out = capsys.readouterr().out
    assert key not in out and 'koma-node://' not in out


def test_cold_publication_failure_removes_credentials_and_stops_new_gateway(tmp_path, monkeypatch, run_bootstrap):
    node, token = tmp_path / 'node.json', tmp_path / 'node.token'
    node.write_text('{}')
    token.write_text('stale credentials')
    stopped = []

    async def prepare(*args, **kwargs):
        assert not node.exists() and not token.exists()
        return {'model': 'test-model'}

    def fail_output(*args, **kwargs):
        assert node.is_file() and token.is_file()
        raise BrokenPipeError('ready')

    monkeypatch.setattr(bootstrap, 'prepare', prepare)
    monkeypatch.setattr(bootstrap, 'print', fail_output, raising=False)
    monkeypatch.setattr(start_llm, 'install', lambda *args, **kwargs: tmp_path / 'llama-server')
    monkeypatch.setattr(start_services, 'start', lambda name, *args, **kwargs: name)
    monkeypatch.setattr(start_services, 'stop_process', stopped.append)
    with pytest.raises(BrokenPipeError, match='ready'):
        run_bootstrap()
    assert stopped == ['gateway']
    assert not node.exists() and not token.exists() and not list(tmp_path.glob('.node*'))
