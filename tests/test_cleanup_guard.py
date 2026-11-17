"""Protect scarce Colab RAM without altering the workflow node graph."""
import asyncio
from types import SimpleNamespace

from fastapi.testclient import TestClient
from starlette.requests import Request

from test_regressions import services, KEY

import moss_cleanup_guard as guard


class Manager:
    def __init__(self, models):
        self.current_loaded_models = models
        self.unloaded = False

    def unload_all_models(self):
        self.unloaded = True


def model(memory, device='cuda'):
    return SimpleNamespace(model=object(), device=SimpleNamespace(type=device),
                           model_loaded_memory=lambda: memory)


def test_tight_ram_retains_gpu_weights():
    manager = Manager([model(9 * guard.GIB), model(5 * guard.GIB)])
    assert not guard.unload_models_if_ram_allows(manager, available=8 * guard.GIB)
    assert not manager.unloaded


def test_sufficient_ram_preserves_original_cleanup():
    manager = Manager([model(guard.GIB)])
    assert guard.unload_models_if_ram_allows(manager, available=4 * guard.GIB)
    assert manager.unloaded


def test_cpu_weights_are_already_in_host_ram():
    manager = Manager([model(20 * guard.GIB, 'cpu'), model(guard.GIB)])
    assert guard.unload_models_if_ram_allows(manager, available=4 * guard.GIB)


def test_unknown_memory_fails_closed():
    manager = Manager([object()])
    assert not guard.unload_models_if_ram_allows(manager, available=40 * guard.GIB)
    assert not manager.unloaded


def test_available_memory_respects_container_limit(monkeypatch):
    data = {'/proc/meminfo': 'MemAvailable: 20000000 kB\n',
            '/proc/self/cgroup': '0::/colab\n',
            '/sys/fs/cgroup/colab/memory.max': str(12 * guard.GIB),
            '/sys/fs/cgroup/colab/memory.current': str(9 * guard.GIB)}
    def read(path, *args, **kwargs):
        if path.as_posix() in data:
            return data[path.as_posix()]
        raise FileNotFoundError(path)
    monkeypatch.setattr(guard.Path, 'read_text', read)
    assert guard.available_ram_bytes() == 3 * guard.GIB


def test_guard_only_changes_cleanup_helper_and_keeps_backup(tmp_path):
    source = tmp_path / 'custom_nodes/easy/py/libs/utils.py'
    source.parent.mkdir(parents=True)
    original = ('def unrelated():\n    mm.unload_all_models()\n\n'
                'def cleanGPUUsedForce():\n    remove_cache("*")\n'
                '    mm.unload_all_models()\n    mm.soft_empty_cache()\n\n'
                'def other():\n    mm.unload_all_models()\n')
    source.write_text(original)
    assert guard.apply_easy_cleanup_guard(tmp_path) == ['easy']
    patched = source.read_text()
    assert patched.count('mm.unload_all_models()') == 2
    assert 'remove_cache("*")' in patched and 'mm.soft_empty_cache()' in patched
    assert source.with_name('utils.py.moss-original').read_text() == original
    assert guard.apply_easy_cleanup_guard(tmp_path) == []
    assert source.read_text() == patched


def test_engine_reload_requires_auth_and_colab_configuration(services, monkeypatch):
    gateway, _ = services
    with TestClient(gateway.app) as client:
        assert client.post('/engine/reload').status_code == 401
        monkeypatch.delenv('MOSS_CLEANUP_RAM_GUARD', raising=False)
        assert client.post('/engine/reload', headers={'Authorization': 'Bearer ' + KEY}).status_code == 409


def test_engine_reload_waits_generation_lock_and_refuses_external_queue(services, monkeypatch):
    gateway, _ = services
    monkeypatch.setenv('MOSS_CLEANUP_RAM_GUARD', '1')
    called = []
    monkeypatch.setattr(guard, 'apply_easy_cleanup_guard', lambda root: called.append('patched'))

    async def queue():
        return 1
    monkeypatch.setattr(gateway, 'comfy_queue_size', queue)
    request = Request({'type': 'http', 'headers': [(b'authorization', ('Bearer '+KEY).encode())]})

    async def scenario():
        await gateway.GPU_LOCK.acquire()
        task = asyncio.create_task(gateway.reload_engine(request))
        await asyncio.sleep(0)
        assert gateway.ACTIVITY.pending == 1 and not task.done()
        assert gateway.ACTIVITY.accepting
        gateway.GPU_LOCK.release()
        result = await task
        assert result.status_code == 409
        assert gateway.ACTIVITY.pending == 0 and gateway.ACTIVITY.accepting
    asyncio.run(scenario())
    assert called == []
