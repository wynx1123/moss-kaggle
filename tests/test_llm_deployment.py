"""Offline deployment tests exercise the authenticated gateway, cache and engine lifecycle together."""
import asyncio
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import httpx
import pytest

import llm_runtime
import model_cache
from test_regressions import services


OLD, NEW = b'GGUF-old', b'GGUF-new'
REQUEST = {'repo': 'example/chat', 'revision': 'a' * 40, 'source': 'hf-mirror', 'filename': 'chat.gguf',
           'model': 'new-chat', 'sha256': hashlib.sha256(NEW).hexdigest(), 'size': len(NEW)}
Client = httpx.AsyncClient


class Process:
    def __init__(self):
        self.returncode = None

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = 0

    def wait(self, **kwargs):
        return self.returncode


@pytest.fixture
def node(services, tmp_path, monkeypatch):
    gateway, _ = services
    manager = gateway.LLM_MANAGER
    cache = model_cache.ModelCache(tmp_path / 'weights')
    cache.config['min_free_bytes'] = 0
    monkeypatch.setattr(gateway, 'MODEL_CACHE', cache)
    monkeypatch.setenv('KOMA_LLAMA_SERVER', sys.executable)
    monkeypatch.setenv('KOMA_LLM_ONLY', '1')
    monkeypatch.setenv('KOMA_GPU_TOTAL_BYTES', str(48 * 1024**3))
    monkeypatch.setenv('KOMA_LLAMA_PORT', '18090')
    monkeypatch.setattr(model_cache, 'public_https', lambda url: url)
    old_path = cache.root / 'chat.gguf'
    old_path.write_bytes(OLD)
    old = Process()
    old_config = {**manager.config, 'filename': old_path.name, 'source': 'local', 'model': 'old-chat',
                  'size': len(OLD), 'sha256': hashlib.sha256(OLD).hexdigest(), 'speculative_type': 'draft-mtp',
                  'mmproj_filename': '', 'mmproj_sha256': '', 'url': '', 'mode': 'exclusive'}
    for name, value in dict(phase='ready', config=old_config, process=old, model_path=str(old_path),
                            mmproj_path=None, shard_paths=set(), path=cache.root / '_llm.json', active_chats=0,
                            deployment=llm_runtime.ModelDeployment(manager), lock=asyncio.Lock()).items():
        monkeypatch.setattr(manager, name, value)
    manager._save_config()
    cache.protected.add(str(old_path))
    commands = []

    def spawn(command, **kwargs):
        proc = Process()
        commands.append((command, proc))
        return proc

    class Probe:
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def connect_ex(self, address): return 1

    monkeypatch.setattr(llm_runtime, 'socket', SimpleNamespace(socket=Probe))
    monkeypatch.setattr(llm_runtime.subprocess, 'Popen', spawn)
    node = SimpleNamespace(manager=manager, gateway=gateway, cache=cache, old=old, old_path=old_path,
                           commands=commands, payload=NEW, answer='Hello!', requests=[], hold=False,
                           entered=asyncio.Event(), resume=asyncio.Event())

    async def upstream(request):
        if request.url.host == '127.0.0.1':
            if request.url.path == '/health':
                return httpx.Response(200, json=getattr(node, 'health', {}))
            assert request.url.path == '/v1/chat/completions'
            assert json.loads(request.content)['model'] == REQUEST['model']
            assert not manager.status()['running']
            assert json.loads(manager.path.read_text()) == old_config
            assert cache.cleanup(required_bytes=cache.config['max_bytes'])['deleted'] == []
            return httpx.Response(200, json={'choices': [{'message': {'content': node.answer}}]})
        assert request.url.host == 'hf-mirror.com'
        assert request.url.path == f'/example/chat/resolve/{REQUEST["revision"]}/chat.gguf'
        assert not request.headers.get('authorization')
        assert old.poll() is None and manager.status()['running']
        node.requests.append(request)
        node.entered.set()
        if node.hold:
            await node.resume.wait()
        return httpx.Response(200, content=node.payload)

    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: Client(transport=httpx.MockTransport(upstream), **kw))
    return node


@pytest.mark.parametrize('context', [8192, 4096])
def test_strata_switch_only_for_prepared_weight(node, tmp_path, monkeypatch, context):
    root = tmp_path / 'strata'
    monkeypatch.setenv('KOMA_STRATA_RP_DIR', str(root))
    for name in ('terminal/serve/server.py', 'bin/strata', 'rp40.gguf', 'profile.bin',
                 'rp-pack/native_experts.txt', 'rp-pack/tokenizer/vocab.json',
                 'mtp-rt/dense.bin', 'mtp-rt/dense.txt', 'mtp-rt/experts.bin',
                 'mtp-rt/experts.txt', 'mtp-rt/draft_vocab.bin'):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).touch()
    node.health = dict(loaded=True, service='strata', model=REQUEST['model'], max_context=context)

    async def exercise():
        deployment = node.manager.deployment
        request = dict(REQUEST, engine='strata')
        with pytest.raises(llm_runtime.LLMError):
            deployment.submit(request)
        (root / 'profile.json').write_text(json.dumps({'sha256': REQUEST['sha256']}))
        with pytest.raises(llm_runtime.LLMError):
            deployment.submit(dict(request, sha256='f' * 64))
        assert node.old.poll() is None
        deployment.submit(request)
        await deployment.task
        result = deployment.status()
        command, process = node.commands[0]
        assert 'serve.server' in command and command[command.index('--host')+1] == '127.0.0.1'
        args = json.loads((root / 'serve.json').read_text())['args']
        assert '--mtp' in args and args[args.index('--max-context')+1] == '8192'
        if context == 8192:
            assert result['state'] == 'ready' and result['current_engine'] == 'strata'
            await node.manager.stop()
        else:
            assert result['rollback'] == 'restored' and result['current_engine'] == 'llama.cpp'
        assert process.poll() == 0
    asyncio.run(exercise())


def client(node):
    return Client(transport=httpx.ASGITransport(app=node.gateway.app), base_url='http://local.test',
                  headers={'Authorization': 'Bearer ' + node.gateway.API_KEY})


def test_deploy_and_cache_hit(node):
    async def exercise():
        async with client(node) as api:
            status = (await api.get('/llm/deploy')).json()
            assert status['state'] == 'idle' and status['current_model'] == 'old-chat'
            assert status['context_length'] == node.manager.config['context_length']
            assert status['gpu_total_bytes'] == 48 * 1024**3 and status['disk_free_bytes'] > 0
            result = await api.post('/llm/deploy', json=REQUEST)
            assert result.json()['state'] == 'downloading'
            await node.manager.deployment.task
            done = (await api.get('/llm/deploy')).json()
            assert done['state'] == 'ready' and done['current_model'] == REQUEST['model']
            assert done['context_length'] == 8192
            assert done['downloaded'] == done['total'] == len(NEW) and done['answer'] == 'Hello!'
            assert node.old.poll() == 0 and len(node.commands) == 1
            assert '--spec-type' not in node.commands[0][0]
            path = Path(node.manager.model_path)
            assert path.read_bytes() == NEW and node.old_path.read_bytes() == OLD
            assert node.cache.protected == {str(path)} and not node.cache._reserved
            assert json.loads(node.manager.path.read_text())['filename'] == f'gguf/{REQUEST["sha256"]}/chat.gguf'
            with pytest.raises(model_cache.CacheError, match='覆盖'):
                await node.cache.fetch({'source': 'hf', 'repo': 'other/test',
                                        'filename': node.manager.config['filename'], 'sha256': '0' * 64})
            previous = len(node.requests)
            async def smoke(_): return 'Hello again'
            node.manager.deployment._smoke = smoke
            await api.post('/llm/deploy', json=REQUEST)
            await node.manager.deployment.task
            assert len(node.requests) == previous and node.manager.deployment.status()['state'] == 'ready'
            assert node.gateway.ACTIVITY.pending == 0
    asyncio.run(exercise())


@pytest.mark.parametrize('failure', ['digest', 'size', 'gguf', 'smoke', 'in_use', 'capacity'])
def test_failed_deployment_keeps_or_restores_previous_model(node, failure):
    async def exercise():
        request = REQUEST.copy()
        if failure == 'digest':
            node.payload = b'GGUF-bad'
        if failure == 'size':
            request['size'] = len(NEW) + 1
        if failure == 'gguf':
            node.payload = b'not gguf'
            request['sha256'] = hashlib.sha256(node.payload).hexdigest()
        if failure == 'smoke':
            node.answer = '  '
        if failure == 'in_use':
            node.manager.active_chats = 1
        if failure == 'capacity':
            node.cache.config['max_bytes'] = len(OLD)
        node.manager.deployment.submit(request)
        await node.manager.deployment.task
        done = node.manager.deployment.status()
        assert done['state'] == 'failed' and done['error']
        assert node.manager.status()['running'] and done['current_model'] == 'old-chat'
        assert json.loads(node.manager.path.read_text()) == node.manager.config
        assert node.old_path.read_bytes() == OLD
        assert node.cache.protected == {str(node.old_path)} and not node.cache._reserved
        if failure == 'smoke':
            assert done['rollback'] == 'restored' and len(node.commands) == 2
            assert node.commands[0][1].poll() == 0 and node.commands[1][1].poll() is None
            assert '--spec-type' in node.commands[1][0]
        else:
            assert done['rollback'] == 'unchanged' and not node.commands and node.old.poll() is None
        assert node.gateway.ACTIVITY.pending == 0
    asyncio.run(exercise())


def test_cancel_and_exclusion(node):
    async def exercise():
        node.hold = True
        async with client(node) as api:
            job = (await api.post('/llm/deploy', json=REQUEST)).json()
            await asyncio.wait_for(node.entered.wait(), timeout=3)
            assert node.gateway.ACTIVITY.pending == 1
            async with node.manager.chat():
                assert node.manager.active_chats == 1
            for route in ('start', 'config', 'stop', 'switch', 'deploy', 'deploy/cancel'):
                assert (await api.post('/llm/' + route, json={})).status_code == 409
            cancelled = await api.post('/llm/deploy/cancel', json={'id': job['id']})
            assert cancelled.json()['state'] == 'cancelled'
            assert node.manager.status()['running'] and node.old.poll() is None
            assert not node.cache.lock.locked() and node.gateway.ACTIVITY.pending == 0
    asyncio.run(exercise())


def test_require_auth_and_pinned_single_file(node):
    async def exercise():
        async with client(node) as api:
            for bad in ({'filename': 'mmproj-model.gguf'}, {'filename': 'x-00001-of-00002.gguf'},
                        {'sha256': ''}, {'size': True}, {'revision': 'main'}, {'source': 'url'},
                        {'filename': '../invalid.gguf'}, {'repo': '../test'}, {'token': 'private'}):
                assert (await api.post('/llm/deploy', json={**REQUEST, **bad})).status_code in (400, 409)
            api.headers.clear()
            for method, route in [('GET', '/llm/deploy'), ('POST', '/llm/deploy'), ('POST', '/llm/deploy/cancel')]:
                assert (await api.request(method, route, json={})).status_code == 401
            assert not node.commands and not node.requests
    asyncio.run(exercise())


def test_download_does_not_hold_cache_lock_and_still_blocks_same_destination(node):
    async def exercise():
        node.hold = True
        other = node.cache.root / 'other.safetensors'
        other.write_bytes(b'unrelated')
        other_sha = hashlib.sha256(b'unrelated').hexdigest()
        node.manager.deployment.submit(REQUEST)
        await asyncio.wait_for(node.entered.wait(), timeout=3)
        assert not node.cache.lock.locked()
        fetched = await asyncio.wait_for(
            node.cache.fetch({'source': 'local', 'filename': 'other.safetensors', 'sha256': other_sha}),
            timeout=2,
        )
        assert fetched['cached'] is True
        same_dest = f'gguf/{REQUEST["sha256"]}/chat.gguf'
        with pytest.raises(model_cache.CacheError, match='同名模型正在下载'):
            await node.cache.fetch({'source': 'local', 'filename': same_dest, 'sha256': REQUEST['sha256']})
        other.unlink()
        node.resume.set()
        await node.manager.deployment.task
        assert node.manager.deployment.status()['state'] == 'ready'
    asyncio.run(exercise())


def test_rollback_failure_preserves_original_deployment_error(node, monkeypatch):
    async def exercise():
        node.answer = '   '
        original_start = node.manager.start
        calls = 0

        async def flaky_start(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise llm_runtime.LLMError('恢复旧模型失败')
            return await original_start(*args, **kwargs)

        monkeypatch.setattr(node.manager, 'start', flaky_start)
        node.manager.deployment.submit(REQUEST)
        await node.manager.deployment.task
        done = node.manager.deployment.status()
        assert done['state'] == 'failed'
        assert done['rollback'] == 'failed'
        assert '自检' in done['error']
        assert '恢复旧模型失败' not in done['error']
    asyncio.run(exercise())
