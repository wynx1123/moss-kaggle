import asyncio
import hashlib
import json
from pathlib import Path
import re

import httpx
import pytest

import model_cache
from notebooks import bootstrap, llm_presets
from test_regressions import services


PAYLOAD = bytes(range(256)) * 4096


@pytest.mark.parametrize('name,ctx', [
    ('qwen4-35b-a3b-official-mtp-q4xl', 524288),
    ('qwen4-35b-a3b-official-mtp-1m', 1048576),
    ('qwen4-35b-a3b-coder-uncensored-mtp-q4', 524288),
    ('qwen4-35b-a3b-coder-uncensored-mtp-q5', 262144),
])
def test_qwen4_amd_presets_round_trip_without_connection_data(tmp_path, name, ctx):
    tpl = llm_presets.get_template(name)
    assert len(tpl['revision']) == 40
    assert tpl['context_length'] == ctx and tpl['gpu_layers'] == 999
    assert tpl['speculative_type'] == 'draft-mtp' and tpl['draft_tokens'] == 3
    assert tpl['smoke_tests'] == ['chinese', 'math', 'coding']
    path = llm_presets.export_template(name, tmp_path / 'model.json')
    assert llm_presets.get_template(path) == tpl
    assert 'api_key' not in path.read_text(encoding='utf-8')
    platforms = json.loads((llm_presets.TEMPLATES_PATH.parent / 'platform_templates.json').read_text(encoding='utf-8'))
    amd = next(p for p in platforms['platforms'] if p['id'] == 'amd:gpu')
    recipe = next(r for r in amd['recipes'] if r['id'] == 'amd-qwen4-official-mtp')
    options = recipe['default_options']
    assert amd['default_options']['llmPreset'] == 'qwen4-amd-verified'
    assert recipe['default_preset'] == options['llmPreset'] == 'qwen4-35b-a3b-official-mtp-q4xl'
    assert options['llmOnly'] and options['tunnel'] and options['downloadConnections'] == 128


def test_verified_amd_template_uses_512k_and_mtp():
    template = llm_presets.get_template(Path(__file__).parents[1] / 'notebooks/qwen4_amd_verified.json')
    assert template['context_length'] == 524288
    assert template['speculative_type'] == 'draft-mtp' and template['draft_tokens'] == 3
    # File entry and catalog entry must launch the exact same verified model/config.
    assert llm_presets.get_template('qwen4-amd-verified') == template
    assert template['platforms'] == ['amd:gpu']


@pytest.mark.parametrize('context', [512, 262144, 524288, 1048576, 1048577, 511, True])
def test_context_limits_agree_between_gateway_and_panel(services, context):
    from llm_runtime import LLMError
    from panel.studio import StudioError, validate_settings
    gateway, _ = services
    manager = gateway.LLM_MANAGER
    if type(context) is int and 512 <= context <= 1048576:
        configured = manager.configure({'context_length': context})
        assert configured['config']['context_length'] == context
        assert validate_settings({'llm': {'context_length': context}})['llm']['context_length'] == context
    else:
        with pytest.raises(LLMError):
            manager.configure({'context_length': context})
        with pytest.raises(StudioError):
            validate_settings({'llm': {'context_length': context}})


@pytest.mark.parametrize('value', [{'speculative_type': 'draft-simple'}, {'draft_tokens': 0}, {'draft_tokens': 9}, {'draft_tokens': True}])
def test_speculative_validation_agrees_with_panel(services, value):
    from llm_runtime import LLMError
    from panel.studio import StudioError, validate_settings
    with pytest.raises(LLMError):
        services[0].LLM_MANAGER.configure(value)
    with pytest.raises(StudioError):
        validate_settings({'llm': value})


def test_model_switch_disables_inherited_mtp(services):
    manager = services[0].LLM_MANAGER
    manager.configure({'filename': 'first.gguf', 'trust_on_first_use': True, 'speculative_type': 'draft-mtp', 'draft_tokens': 3})
    assert manager.configure({'filename': 'second.gguf'})['config']['speculative_type'] == 'none'


def setup_cache(tmp_path, monkeypatch, handler):
    cache = model_cache.ModelCache(tmp_path / 'cache')
    cache.config['min_free_bytes'] = 0
    monkeypatch.setattr(model_cache, 'public_https', lambda url: url)
    monkeypatch.setattr(model_cache._ModelTransfer, 'parallel_min_bytes', 1)
    monkeypatch.setattr(model_cache._ModelTransfer, 'block_bytes', 4096)
    monkeypatch.setattr(model_cache._ModelTransfer, 'retry_delays', (0, 0))
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    return cache


def ranged(request, *, content=None, etag='"model-v1"'):
    first, last = map(int, re.fullmatch(r'bytes=(\d+)-(\d+)', request.headers['range']).groups())
    return httpx.Response(
        206,
        headers={'Content-Range': f'bytes {first}-{last}/{len(PAYLOAD)}', 'ETag': etag},
        content=PAYLOAD[first:last + 1] if content is None else content,
    )


def small_preset(monkeypatch):
    files = [{'filename': f'model-{i:05d}-of-00002.gguf', 'size': len(PAYLOAD),
              'sha256': hashlib.sha256(PAYLOAD).hexdigest()} for i in (1, 2)]
    value = {'repo': 'demo/model', 'revision': 'abc123', 'model': 'test-model', 'files': files}
    monkeypatch.setitem(llm_presets.PRESETS, 'fixture', value)
    return value


@pytest.mark.parametrize('options, expected_connections', [({}, 128), ({'connections': 4}, 4)])
def test_preset_fetches_both_shards_and_reuses_only_verified_bytes(tmp_path, monkeypatch, options, expected_connections):
    preset = small_preset(monkeypatch)
    requests = []
    def handler(request):
        requests.append(request)
        assert '/resolve/abc123/' in request.url.path
        return ranged(request)
    cache = setup_cache(tmp_path, monkeypatch, handler)
    monkeypatch.setattr(model_cache, 'ModelCache', lambda _: cache)
    work = tmp_path / 'work'
    first = cache.root / preset['files'][0]['filename']
    first.write_bytes(b'x' * len(PAYLOAD))  # Same size is not a cache hit.
    config = asyncio.run(llm_presets.prepare('fixture', cache.root, work, **options))
    assert config['source'] == 'local' and config['filename'] == first.name
    assert all((cache.root / f['filename']).read_bytes() == PAYLOAD for f in preset['files'])
    assert len(requests) == 2 * (1 + expected_connections)  # Probe plus ranges per shard.
    requests.clear()
    asyncio.run(llm_presets.prepare('fixture', cache.root, work, **options))
    assert requests == []
    state = json.loads((work / 'llm-download.json').read_text(encoding='utf-8'))
    assert state['phase'] == 'verified'
    assert all(f['status'] == 'verified-existing' for f in state['completed'])


def test_preset_never_publishes_config_after_bad_sha(tmp_path, monkeypatch):
    small_preset(monkeypatch)['files'][1]['sha256'] = '0' * 64
    cache = setup_cache(tmp_path, monkeypatch, ranged)
    monkeypatch.setattr(model_cache, 'ModelCache', lambda _: cache)
    original_sleep = asyncio.sleep
    monkeypatch.setattr(llm_presets.asyncio, 'sleep', lambda _: original_sleep(0))
    work = tmp_path / 'work'
    with pytest.raises(RuntimeError, match='重试耗尽'):
        asyncio.run(llm_presets.prepare('fixture', cache.root, work, connections=4))
    assert not (work / 'llm-config.json').exists()
    assert not (cache.root / 'model-00002-of-00002.gguf').exists()
    assert json.loads((work / 'llm-download.json').read_text(encoding='utf-8'))['attempt'] == 5


@pytest.mark.parametrize('bad_math,reuse,mtp', [(False, False, False), (False, True, False), (True, False, False), (False, False, True)])
def test_smoke_checks_gateway_correctness_before_ready(tmp_path, monkeypatch, bad_math, reuse, mtp):
    calls = []
    config = {'source': 'local', 'filename': 'a.gguf', 'model': 'test-model'}
    if mtp:
        config['speculative_type'] = 'draft-mtp'
    def handler(request):
        assert request.headers['authorization'] == 'Bearer test-secret'
        calls.append(request.url.path)
        if request.url.path == '/llm/status':
            return httpx.Response(200, json={'running': reuse, 'config': config})
        if request.url.path.startswith('/llm/'):
            return httpx.Response(200, json={})
        body = json.loads(request.content)
        prompt = body['messages'][0]['content']
        content = ('390' if bad_math else '391') if '17×23' in prompt else (
            'def sum_odd_squares(n): return sum(i*i for i in range(1,n+1,2))' if 'Python' in prompt else '你好。')
        return httpx.Response(200, json={'choices': [{'message': {'content': content}}], 'timings': {'draft_n_accepted': 8 if mtp else 0}})
    original = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    if bad_math:
        with pytest.raises(RuntimeError, match='math'):
            llm_presets.activate('fixture', config, tmp_path, 'http://127.0.0.1:8000', 'test-secret')
    else:
        assert len(llm_presets.activate('fixture', config, tmp_path, 'http://127.0.0.1:8000', 'test-secret')) == 3
    state = json.loads((tmp_path / 'llm-smoke.json').read_text(encoding='utf-8'))
    assert state['phase'] == ('failed' if bad_math else 'ready')
    assert ('/llm/config' in calls) is not reuse
    assert 'test-secret' not in (tmp_path / 'llm-smoke.json').read_text(encoding='utf-8')


def test_mtp_smoke_rejects_engine_without_acceptance_counters(tmp_path, monkeypatch):
    def handler(request):
        if request.url.path == '/llm/status':
            return httpx.Response(200,json={'running':False})
        if request.url.path.startswith('/llm/'):
            return httpx.Response(200,json={})
        return httpx.Response(200,json={'choices':[{'message':{'content':'你好'}}]})
    original = httpx.Client
    monkeypatch.setattr(httpx,'Client',lambda **kw: original(transport=httpx.MockTransport(handler),**kw))
    with pytest.raises(RuntimeError,match='未检测到'):
        llm_presets.activate('fixture',{'model':'test','speculative_type':'draft-mtp'},tmp_path,'http://localhost','test-secret',smoke_tests=['chinese'])
    assert json.loads((tmp_path/'llm-smoke.json').read_text(encoding='utf-8'))['phase']=='failed'


@pytest.mark.parametrize('label,reply', [('chinese', 'Hello'), ('vision', 'blue'), ('math', None)])
def test_invalid_llm_reply_or_http_failure_cannot_leave_ready_receipt(tmp_path, monkeypatch, label, reply):
    def handler(request):
        if request.url.path == '/llm/status':
            return httpx.Response(200, json={'running': True, 'config': {'model': 'test'}})
        if reply is None:
            return httpx.Response(503)
        return httpx.Response(200, json={'choices': [{'message': {'content': reply}}]})

    original = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    with pytest.raises(httpx.HTTPStatusError if reply is None else RuntimeError):
        llm_presets.activate('demo', {'model': 'test'}, tmp_path, 'http://localhost', 'test-secret', smoke_tests=[label])
    receipt = (tmp_path / 'llm-smoke.json').read_text(encoding='utf-8')
    assert json.loads(receipt)['phase'] == 'failed' and 'test-secret' not in receipt


def test_explicit_panel_password_replaces_persisted_value_on_restart(tmp_path):
    for password in ('first-password', 'changed-password', None):
        source = {'KOMA_PANEL_PASSWORD': password} if password else {}
        env, actual = llm_presets.panel_env_for(tmp_path, 'http://localhost', 'test-key', base_env=source)
        assert actual == env['KOMA_PANEL_PASSWORD'] == (password or 'changed-password')
        assert json.loads((tmp_path / 'panel-access.json').read_text(encoding='utf-8')) == {'password': actual}


@pytest.mark.parametrize('override', [{'context_length': 511}, {'gpu_layers': 1000}, {'source': 'invalid'}])
def test_explicit_template_cannot_override_gateway_limits(tmp_path, override):
    tpl = llm_presets.get_template('qwen4-amd-verified')
    with pytest.raises(ValueError):
        asyncio.run(llm_presets.prepare('qwen4-amd-verified', tmp_path / 'cache', tmp_path, template=tpl, **override))
    assert not (tmp_path / 'cache').exists()


def test_bootstrap_preset_forces_llm_only_and_reports_failure(tmp_path, monkeypatch):
    from contextlib import nullcontext
    import sys
    monkeypatch.setattr(sys, 'platform', 'linux')
    monkeypatch.setattr(llm_presets, 'startup_lock', lambda _: nullcontext())
    def run(args):
        assert args.llm_only and args.download_connections == 128
        raise RuntimeError('fixture failure')
    monkeypatch.setattr(bootstrap, '_run', run)
    with pytest.raises(RuntimeError, match='fixture failure'):
        bootstrap.main(['--provider', 'amd', '--llm-preset', 'qwen4-uncensored', '--work', str(tmp_path)])
    assert json.loads((tmp_path / 'llm-bootstrap.json').read_text(encoding='utf-8'))['phase'] == 'failed'


@pytest.mark.parametrize('missing', [False, True])
@pytest.mark.parametrize('speculative_type', ['none', 'draft-mtp'])
def test_split_models_protect_every_shard_and_release_after_stop(services, tmp_path, monkeypatch, missing, speculative_type):
    import sys
    from llm_runtime import LLMError
    import llm_runtime
    gateway, _ = services
    manager = gateway.LLM_MANAGER
    paths = [tmp_path / f'model-{i:05d}-of-00002.gguf' for i in (1, 2)]
    paths[0].write_bytes(b'GGUF')
    if not missing:
        paths[1].write_bytes(b'GGUF')
    manager.configure({'filename': paths[0].name, 'trust_on_first_use': True, 'mode': 'coexist', 'speculative_type': speculative_type, 'draft_tokens': 3})
    async def fetch(_):
        return {'path': str(paths[0])}
    monkeypatch.setattr(gateway.MODEL_CACHE, 'fetch', fetch)
    monkeypatch.setenv('KOMA_LLAMA_SERVER', sys.executable)
    class Probe:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def connect_ex(self, _): return 1
    from types import SimpleNamespace
    monkeypatch.setattr(llm_runtime, 'socket', SimpleNamespace(socket=lambda: Probe()))
    class Process:
        returncode = None
        def poll(self): return self.returncode
        def terminate(self): self.returncode = 0
        def wait(self, **kw): return 0
    commands = []
    def spawn(command, **kwargs):
        commands.append(command)
        return Process()
    monkeypatch.setattr(llm_runtime.subprocess, 'Popen', spawn)
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: original(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={})), **kw))
    async def run():
        if missing:
            with pytest.raises(LLMError, match='分片缺失'):
                await manager.start()
        else:
            await manager.start()
            command = commands[0]
            assert ('--spec-type' in command) is (speculative_type == 'draft-mtp')
            if speculative_type == 'draft-mtp':
                assert command[command.index('--spec-type') + 1] == 'draft-mtp'
                assert command[command.index('--spec-draft-n-max') + 1] == '3'
                assert command[command.index('--spec-draft-type-k') + 1] == 'q8_0'
            assert {str(p.resolve()) for p in paths} <= gateway.MODEL_CACHE.protected
            await manager.stop()
        assert not manager.shard_paths
        assert not ({str(p.resolve()) for p in paths} & gateway.MODEL_CACHE.protected)
    asyncio.run(run())


def test_template_catalog_hashes_and_platform_templates_are_valid():
    catalog = llm_presets.load_templates(require_sha=True)
    assert {'qwen4-amd-verified', 'qwen4-35b-a3b-official-mtp-q4xl', 'qwen4-35b-a3b-official-mtp-1m',
            'qwen4-35b-a3b-coder-uncensored-mtp-q4', 'qwen4-35b-a3b-coder-uncensored-mtp-q5',
            'qwen4-35b-a3b-abliterated-mtp-q4xl', 'qwen4-35b-a3b-uncensored-mtp-q5',
            'qwen4-35b-a3b-rp-uncensored-q5', 'qwen4-35b-a3b-rp-uncensored-q5-strata', 'qwen4-uncensored',
            'qwen3.5-9b-vision-q4', 'qwen3.5-4b-vision-q4', 'qwen3.5-27b-vision-q4',
            'qwen3.5-35b-a3b-vision-q4', 'qwen3-next-80b-a3b-q3', 'qwen3-coder-next-q3'} <= set(catalog)
    assert not any(tid.startswith('gemma4') for tid in catalog)
    assert 'qwen4-uncen-cpu' not in catalog and 'qwen4-uncen-q4' not in catalog
    for tid, tpl in catalog.items():
        assert tpl['id'] == tid
        assert tpl['total_bytes'] > 0
        assert all(len(item['sha256']) == 64 for item in tpl['files'])
        if tpl['mmproj']:
            assert len(tpl['mmproj']['sha256']) == 64
    platforms_doc = json.loads((Path(__file__).resolve().parents[1] / 'notebooks' / 'platform_templates.json').read_text(encoding='utf-8'))
    platform_ids = {p['id'] for p in platforms_doc['platforms']}
    assert {'amd:gpu', 'colab:gpu', 'kaggle:gpu', 'local:any'} <= platform_ids
    assert not any(pid.startswith('modelscope:') for pid in platform_ids)
    amd = next(p for p in platforms_doc['platforms'] if p['id'] == 'amd:gpu')
    recipe = next(r for r in amd['recipes'] if r['id'] == 'amd-qwen4-512k-mtp')
    assert recipe['default_preset'] == 'qwen4-amd-verified'
    assert recipe['default_options']['withPanel'] is True
    assert recipe['default_options']['tunnel'] is False
    assert recipe['default_options']['downloadConnections'] == 128


def test_custom_template_export_load_and_validation_rejects_bad_inputs(tmp_path):
    out = llm_presets.export_template('qwen3.5-9b-vision-q4', tmp_path / 'exported.json')
    exported = json.loads(out.read_text(encoding='utf-8'))
    assert 'total_bytes' not in exported
    assert '_custom' not in exported and 'api_key' not in exported
    source_payload = {**exported, 'total_bytes': 123, '_custom': True,
                      'api_key': 'must-not-share', 'node_token': 'also-private'}
    source_file = tmp_path / 'source-with-runtime-fields.json'
    source_file.write_text(json.dumps(source_payload), encoding='utf-8')
    shared_file = llm_presets.export_template(source_file, tmp_path / 'shared-template.json')
    shared_payload = json.loads(shared_file.read_text(encoding='utf-8'))
    assert not {'total_bytes', '_custom', 'api_key', 'node_token'} & shared_payload.keys()
    loaded = llm_presets.get_template(out, source='hf-mirror', gpu_layers=0, context_length=4096)
    assert loaded['source'] == 'hf-mirror'
    assert loaded['sources'][0] == 'hf-mirror'
    assert loaded['gpu_layers'] == 0 and loaded['context_length'] == 4096
    with pytest.raises(FileExistsError):
        llm_presets.export_template('qwen3.5-9b-vision-q4', out)
    llm_presets.export_template('qwen3.5-9b-vision-q4', out, force=True)

    for bad in (
        {'id': 'bad-path', 'repo': 'a/b', 'files': [{'filename': '../evil.gguf', 'size': 10}]},
        {'id': 'bad-path', 'repo': 'a/b', 'files': [{'filename': 'shards/../evil.gguf', 'size': 10}]},
        {'id': 'bad-path', 'repo': 'a/b', 'files': [{'filename': 'C:/weights.gguf', 'size': 10}]},
        {'id': 'bad-path', 'repo': 'a/b', 'files': [{'filename': 'shards//weights.gguf', 'size': 10}]},
        {'id': 'bad-ext', 'repo': 'a/b', 'files': [{'filename': 'weights.safetensors', 'size': 10}]},
        {'id': 'bad-sha', 'repo': 'a/b', 'files': [{'filename': 'm.gguf', 'size': 10, 'sha256': 'xyz'}]},
        {'id': 'bad-size', 'repo': 'a/b', 'files': [{'filename': 'm.gguf', 'size': 0}]},
        {'id': 'bad-url', 'repo': 'a/b', 'sources': ['url'], 'files': [
            {'filename': 'm.gguf', 'size': 10, 'url': 'https://example.com/model.gguf?token=private'}]},
        {'id': 'bad-url', 'repo': 'a/b', 'sources': ['url'], 'files': [
            {'filename': 'm.gguf', 'size': 10, 'url': 'https://user:password@example.com/model.gguf'}]},
    ):
        with pytest.raises(ValueError):
            llm_presets.validate_template(bad)

    nested = {
        'id': 'nested-shards', 'repo': 'owner/model', 'sources': ['hf-mirror'],
        'files': [{'filename': 'shards/model-00001-of-00002.gguf', 'size': 10, 'sha256': 'a' * 64}],
    }
    assert llm_presets.validate_template(nested)['files'][0]['filename'] == nested['files'][0]['filename']


def test_startup_lock_prevents_concurrent_runs_cross_platform(tmp_path):
    with llm_presets.startup_lock(tmp_path):
        with pytest.raises(RuntimeError, match='请勿重复启动'):
            with llm_presets.startup_lock(tmp_path):
                pass
    with llm_presets.startup_lock(tmp_path):
        pass


def test_prepare_downloads_mmproj_and_falls_back_across_sources(tmp_path, monkeypatch):
    mm_payload = b'MMPROJ' + PAYLOAD[6:]
    mm_sha = hashlib.sha256(mm_payload).hexdigest()
    model_sha = hashlib.sha256(PAYLOAD).hexdigest()
    custom = {
        'id': 'vision-failover',
        'repo': 'demo/vision-model',
        'sources': ['modelscope', 'hf-mirror'],
        'revisions': {'modelscope': 'master', 'hf-mirror': 'main'},
        'model': 'demo-vl',
        'context_length': 8192,
        'gpu_layers': 99,
        'files': [{'filename': 'demo-q4.gguf', 'size': len(PAYLOAD), 'sha256': model_sha}],
        'mmproj': {'filename': 'mmproj-demo-f16.gguf', 'size': len(mm_payload), 'sha256': mm_sha},
    }
    monkeypatch.setitem(llm_presets.PRESETS, 'vision-failover', custom)
    hosts_seen = []

    def handler(request):
        hosts_seen.append(request.url.host)
        if request.url.host == 'modelscope.cn':
            return httpx.Response(404)
        blob = mm_payload if 'mmproj-demo-f16.gguf' in request.url.path else PAYLOAD
        if 'range' in request.headers:
            first, last = map(int, request.headers['range'].removeprefix('bytes=').split('-'))
            return httpx.Response(206, content=blob[first:last + 1], headers={
                'accept-ranges': 'bytes',
                'content-range': f'bytes {first}-{last}/{len(blob)}',
                'content-length': str(last - first + 1),
                'etag': '"demo-etag"',
            })
        return httpx.Response(200, content=blob)

    cache = setup_cache(tmp_path, monkeypatch, handler)
    monkeypatch.setattr(model_cache, 'ModelCache', lambda _: cache)
    original_sleep = asyncio.sleep
    monkeypatch.setattr(llm_presets.asyncio, 'sleep', lambda _: original_sleep(0))
    work = tmp_path / 'work'
    config = asyncio.run(llm_presets.prepare('vision-failover', cache.root, work, connections=4))
    assert 'modelscope.cn' in hosts_seen and 'hf-mirror.com' in hosts_seen
    assert config['filename'] == 'demo-q4.gguf'
    assert config['mmproj_filename'] == 'mmproj-demo-f16.gguf'
    assert config['mmproj_sha256'] == mm_sha
    assert config['mmproj_size'] == len(mm_payload)
    assert (cache.root / 'mmproj-demo-f16.gguf').read_bytes() == mm_payload


def test_activate_runs_vision_smoke_when_mmproj_configured(tmp_path, monkeypatch):
    seen_messages = []
    config = {
        'source': 'local', 'filename': 'a.gguf', 'model': 'demo-vl',
        'mmproj_filename': 'mmproj-f16.gguf', 'mmproj_sha256': 'a' * 64, 'mmproj_size': 1024,
    }

    def handler(request):
        if request.url.path == '/llm/status':
            return httpx.Response(200, json={'running': True, 'config': config})
        if request.url.path == '/v1/chat/completions':
            body = json.loads(request.content)
            msg = body['messages'][0]['content']
            seen_messages.append(msg)
            if isinstance(msg, list):
                text = 'This image is solid crimson red.'
            elif '17×23' in msg:
                text = '391'
            elif 'Python' in msg:
                text = 'def sum_odd_squares(n):\n    return sum(i*i for i in range(1, n+1, 2))'
            else:
                text = '你好，我是本地多模态助手。'
            return httpx.Response(200, json={'choices': [{'message': {'content': text}}]})
        return httpx.Response(200, json={})

    original = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    results = llm_presets.activate('vision-demo', config, tmp_path, 'http://127.0.0.1:8000', 'secret-token-xyz')
    assert [r['test'] for r in results] == ['chinese', 'math', 'coding', 'vision']
    assert isinstance(seen_messages[3], list)
    assert seen_messages[3][1]['image_url']['url'].startswith('data:image/png;base64,')
    smoke = json.loads((tmp_path / 'llm-smoke.json').read_text(encoding='utf-8'))
    assert smoke['phase'] == 'ready'
    assert 'secret-token-xyz' not in (tmp_path / 'llm-smoke.json').read_text(encoding='utf-8')


def test_panel_env_isolates_storage_and_bootstrap_supports_template_file_and_with_panel(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    from colab import start_services
    from test_notebook_channels import torch_stub

    tpl_path = llm_presets.export_template('qwen3.5-9b-vision-q4', tmp_path / 'custom-qwen.json')
    monkeypatch.setattr(sys, 'platform', 'linux')
    monkeypatch.setitem(sys.modules, 'torch', torch_stub('cpu'))
    probe = SimpleNamespace(connect_ex=lambda _: 1)

    class Probe:
        def __enter__(self): return probe
        def __exit__(self, *args): pass

    real_socket = bootstrap.socket.socket
    monkeypatch.setattr(
        bootstrap.socket, 'socket',
        lambda *a, **kw: real_socket(*a, **kw) if (a or kw) else Probe(),
    )
    monkeypatch.setattr(bootstrap.importlib.metadata, 'version', lambda _: '2.10.0')
    monkeypatch.setenv('KOMA_LLAMA_SERVER', sys.executable)

    async def fake_prepare(name, cache_root, work, **kwargs):
        tpl = kwargs['template']
        assert tpl['gpu_layers'] == 0
        return {'source': 'local', 'filename': 'Qwen3.5-4B-IQ4_NL.gguf', 'model': tpl['model'],
                'mmproj_filename': 'mmproj-F16.gguf', 'gpu_layers': 0, 'context_length': 8192}

    monkeypatch.setattr(bootstrap, 'prepare', fake_prepare)
    started = []
    monkeypatch.setattr(start_services, 'start', lambda name, cmd, cwd, env, url, **kw: started.append((name, cmd, env)))
    monkeypatch.setattr(bootstrap, 'activate', lambda *a, **kw: [])

    work = tmp_path / 'work'
    bootstrap.main([
        '--provider', 'modelscope', '--instance-type', 'cpu',
        '--template-file', str(tpl_path), '--with-panel', '--panel-port', '8081',
        '--no-smoke', '--work', str(work),
    ])
    names = [item[0] for item in started]
    assert names == ['gateway', 'panel']
    panel_env = dict(started[1][2])
    assert panel_env['KOMA_DATA_DIR'] == str((work / 'panel-data').resolve())
    assert panel_env['KOMA_FORCE_URL'] == 'http://127.0.0.1:8000'
    boot_state = json.loads((work / 'llm-bootstrap.json').read_text(encoding='utf-8'))
    assert boot_state['phase'] == 'ready'
    assert boot_state['mmproj'] == 'mmproj-F16.gguf'
    assert boot_state['panel_url'] == 'http://127.0.0.1:8081'
    assert panel_env['KOMA_PANEL_PASSWORD'] not in json.dumps(boot_state)


def test_cli_list_show_and_export(tmp_path, capsys):
    assert llm_presets.main(['list', '--json']) == 0
    listed = json.loads(capsys.readouterr().out)
    assert 'qwen4-35b-a3b-official-mtp-q4xl' in listed and 'qwen4-uncen-cpu' not in listed
    assert llm_presets.main(['show', 'qwen3.5-9b-vision-q4']) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown['mmproj']['filename'] == 'mmproj-F16.gguf'
    target = tmp_path / 'out.json'
    assert llm_presets.main(['export', 'qwen3.5-9b-vision-q4', str(target)]) == 0
    assert Path(capsys.readouterr().out.strip()).is_file()


def test_strata_template_preserves_engine_and_rejects_llama_speculative(tmp_path):
    tpl = llm_presets.get_template('qwen4-35b-a3b-rp-uncensored-q5-strata')
    assert tpl['engine'] == 'strata'
    assert tpl['speculative_type'] == 'none'
    exported = llm_presets.export_template('qwen4-35b-a3b-rp-uncensored-q5-strata', tmp_path / 'strata.json')
    assert llm_presets.get_template(exported) == tpl
    with pytest.raises(ValueError, match='Strata'):
        llm_presets.validate_template({**tpl, 'speculative_type': 'draft-mtp'})
    with pytest.raises(ValueError, match='引擎'):
        llm_presets.validate_template({**tpl, 'engine': 'unknown'})

