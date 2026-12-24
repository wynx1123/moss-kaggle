"""Offline studio persistence, cost protection and actual dispatch boundaries."""
from __future__ import annotations

import json
import io
import zipfile
import threading
import os
from pathlib import Path

from fastapi.testclient import TestClient
import httpx
import pytest

from panel.studio import StudioError, StudioStore, validate_settings
from panel.queue_store import QueueError, validate_snapshot
from test_regressions import services  # noqa: F401


@pytest.fixture
def studio_env(services, tmp_path, monkeypatch):
    _, panel = services
    monkeypatch.setattr(panel.STUDIO, 'store', StudioStore(tmp_path / 'studio.sqlite3'))
    monkeypatch.setattr(panel.STUDIO, 'budget_tripped', False)
    monkeypatch.setattr(panel.STUDIO, 'failure_count', 0)
    monkeypatch.setattr(panel.STUDIO, 'llm_active', 0)
    monkeypatch.setattr(panel.STUDIO, 'node_jobs', {})
    monkeypatch.setattr(panel.STUDIO, 'active_modes', {})
    monkeypatch.setattr(panel.STUDIO, 'last_kaggle_sample', 0)
    monkeypatch.setattr(panel.STUDIO, 'last_sample', 0)
    monkeypatch.setattr(panel.STUDIO, 'last_phase', None)
    from panel.studio_nodes import StudioNodes
    monkeypatch.setattr(panel.STUDIO, 'nodes', StudioNodes(panel.STUDIO))
    client = TestClient(panel.app)
    client.cookies.set('koma_session', panel.make_session_token())
    client.headers['Origin'] = 'http://testserver'
    return panel, client


@pytest.mark.parametrize('kind,protocol,path,header', [
    ('chat', 'openai', '/v1/chat/completions', 'authorization'),
    ('chat', 'claude', '/v1/messages', 'x-api-key'),
    ('chat', 'gemini', '/v1beta/models/example:streamGenerateContent', 'x-goog-api-key'),
    ('image', 'nai', '/ai/generate-image', 'authorization'),
    ('image', 'openai', '/v1/images/generations', 'authorization'),
])
def test_external_protocols(studio_env, monkeypatch, kind, protocol, path, header):
    import asyncio
    import socket
    panel, client = studio_env
    endpoint = '/api/studio/external/' + kind
    config = {'base_url': 'https://service.example', 'protocol': protocol, 'model': 'example'}
    saved = client.put(endpoint, json={**config, 'api_key': 'test-private'})
    assert saved.status_code == 200 and 'test-private' not in saved.text
    previous = saved.json()['item']
    assert client.get('/api/studio/external').json()[kind] == previous
    assert client.put(endpoint, json={**config, 'base_url': 'https://other.example'}).status_code == 400
    assert client.put(endpoint, json={**config, 'base_url': 'https://other.example?key=1', 'api_key': 'unused'}).status_code == 400
    current = client.put(endpoint, json=config).json()['item']
    assert client.post(endpoint, json=previous).status_code == 409
    received = []

    async def resolve(*args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, '', ('1.1.1.1', 443))]

    def handler(request):
        received.append(request)
        if len(received) > 1:
            return httpx.Response(403, json={'error': 'test-private'})
        return httpx.Response(201, content=b'result', headers={'content-type': 'application/zip' if kind == 'image' else 'text/event-stream'})

    original = httpx.AsyncClient
    monkeypatch.setattr(asyncio.BaseEventLoop, 'getaddrinfo', resolve)
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))
    body = {'revision': current['revision'], 'payload': {'model': 'ignored', 'messages': [], 'parameters': {}, 'contents': []}}
    response = client.post(endpoint, json=body)
    assert response.content == b'result', response.text
    request = received[0]
    assert request.headers['host'] == request.extensions['sni_hostname'] == 'service.example'
    assert request.url.path == path and request.headers[header] == ('Bearer ' if header == 'authorization' else '') + 'test-private'
    assert 'ignored' not in request.content.decode()
    rejected = client.post(endpoint, json=body)
    assert rejected.status_code == 502 and 'test-private' not in rejected.text
    assert client.delete(endpoint).json()['item'] is None
    assert not panel.STUDIO.store.private('external', kind)


def node(store, **patch):
    return store.upsert('nodes', {'name': 'local node', 'provider': 'external', 'url': 'http://gpu.example',
        'enabled': True, 'vram_gb': 24, 'load': 0, 'cost_per_hour': 1,
        'capabilities': ['image', 'video', 'llm'], 'api_key': 'private-test-key', **patch})


def mock_sync(monkeypatch, handler):
    original = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda *args, **kwargs: original(transport=httpx.MockTransport(handler)))

def test_p1_2_health_node_reads_actual_vram(studio_env,monkeypatch):
    panel,_=studio_env
    item=node(panel.STUDIO.store)
    def handler(request):
        assert request.url.path == '/health'
        return httpx.Response(200, json={'status':'ok','comfy_ready':True,'capabilities':['image','video'],'vram_total_gb':22.5})
    mock_sync(monkeypatch, handler)
    health = panel.STUDIO.health_node(item)['health']
    assert health['vram_gb'] == 22.5 and 'auth_status' not in health


@pytest.mark.parametrize('provider,instance', [('modelscope','cpu'), ('modelscope','gpu'), ('modelscope','amd'), ('amd','gpu')])
def test_notebook_channel_routing_and_private_key_isolation(studio_env, monkeypatch, provider, instance):
    panel, client = studio_env
    result = client.post('/api/studio/nodes', json={'provider': provider, 'instance_type': instance,
        'name': 'Notebook', 'url': 'https://notebook.example', 'api_key': 'notebook-private-key',
        'capabilities': ['image', 'video'], 'enabled': True})
    assert result.status_code == 200, result.text
    item = result.json()['item']
    assert item['instance_type'] == instance and item['configured'] is True
    assert 'notebook-private-key' not in result.text
    calls = []
    def handler(request):
        calls.append(request)
        assert request.url.host == 'notebook.example'
        assert request.headers['authorization'] == 'Bearer notebook-private-key'
        if request.url.path == '/v1/models':
            return httpx.Response(200, json={'data': [{'id': 'moss-image'}]})
        return httpx.Response(200, json={'status': 'ok', 'comfy_ready': True,
            'vram_total_gb': 31.5, 'capabilities': ['image', 'video']})
    mock_sync(monkeypatch, handler)
    monkeypatch.setitem(panel.STATE, 'url', 'https://primary.example')
    health = panel.STUDIO.health_node(item)['health']
    assert health['vram_gb'] == 31.5 and health['auth_status'] == 'verified'
    assert [r.url.path for r in calls] == ['/health', '/v1/models']
    url, headers, selected = panel.STUDIO.reserve_gateway({'min_vram': 30, 'mode': 'image'}, 'notebook-test')
    assert url == 'https://notebook.example' and selected['id'] == item['id']
    assert headers['Authorization'] == 'Bearer notebook-private-key'
    panel.STUDIO.release_node('notebook-test')
    assert client.get('/api/studio/cache/status?node_id=' + item['id']).status_code == 200
    assert len(calls) >= 2
    assert client.post('/api/studio/nodes/' + item['id'] + '/power', json={'action': 'on'}).status_code == 400
    backup = panel.STUDIO.store.export()
    assert 'notebook-private-key' not in json.dumps(backup)
    saved = next(row['value'] for row in backup['records'] if row['kind'] == 'nodes')
    assert saved['instance_type'] == instance and not saved['enabled'] and 'url' not in saved


@pytest.mark.parametrize('provider', ['modelscope', 'amd'])
@pytest.mark.parametrize('status,expected', [(401, 'rejected'), (403, 'rejected'), (502, 'unverified'), (200, 'unverified')])
def test_notebook_public_health_alone_never_enables_routing(studio_env, monkeypatch, provider, status, expected):
    panel, client = studio_env
    item = node(panel.STUDIO.store, provider=provider)
    def handler(request):
        assert request.headers['authorization'] == 'Bearer private-test-key'
        if request.url.path == '/health':
            return httpx.Response(200, json={'status': 'ok', 'capabilities': ['image']})
        assert request.url.path == '/v1/models'
        return httpx.Response(status, json={'error': 'private-test-key'})
    mock_sync(monkeypatch, handler)
    result = client.post('/api/studio/nodes/' + item['id'] + '/health', json={})
    assert result.status_code == 200 and 'private-test-key' not in result.text
    health = result.json()['item']['health']
    assert health['auth_status'] == expected
    assert health['online'] is False and health['capabilities'] == []
    with pytest.raises(StudioError):
        panel.STUDIO.select_node({'mode': 'image'})


def test_notebook_channel_validation_and_missing_url_never_inherits_primary(studio_env, monkeypatch):
    panel, client = studio_env
    for patch in ({'provider':'amd', 'instance_type':'cpu'}, {'provider':'modelscope', 'instance_type':'wrong'},
                  {'provider':'amd', 'managed':True}):
        assert client.post('/api/studio/nodes', json={'name':'bad', **patch}).status_code == 400
    item = panel.STUDIO.store.upsert('nodes', {'provider':'amd', 'name':'incomplete', 'api_key':'private-key'})
    monkeypatch.setitem(panel.STATE, 'url', 'https://primary.example')
    monkeypatch.setitem(panel.STATE, 'phase', 'ready')
    mock_sync(monkeypatch, lambda request: pytest.fail('incomplete Notebook must not contact primary'))
    assert not panel.STUDIO.health_node(item)['health']['online']
    with pytest.raises(StudioError):
        panel.STUDIO.node_gateway(item)
    assert item['enabled'] is False and item['configured'] is False

@pytest.mark.parametrize('kind', ['image','video'])
def test_p1_1_llm_only_node_does_not_intercept_primary(studio_env, monkeypatch, kind):
    panel, _ = studio_env
    node(panel.STUDIO.store, capabilities=['llm'])
    monkeypatch.setitem(panel.STATE,'url','http://primary.example')
    monkeypatch.setattr(panel.STUDIO,'reserve_gateway',lambda *a: pytest.fail('LLM node intercepted media'))
    job=panel.QUEUE_STORE.enqueue([{'prompt':'test'}],provider='kaggle')[0]
    if kind=='video':
        job['snapshot']['job_type']='video'
        monkeypatch.setattr(panel,'_execute_media_queue_job',lambda *a: None)
    mock_sync(monkeypatch,lambda req:httpx.Response(404) if req.url.path.endswith('-stream') else httpx.Response(200,json={'data':[{'name':'koma_1_aaaaaaaa.png'}]}))
    panel._execute_queue_job_sync(job,threading.Event())
    if kind=='image': assert panel.QUEUE_STORE.get_job(job['id'])['status']=='done', panel.QUEUE_STORE.get_job(job['id'])


def test_fixed_workflow_queue_shows_actual_png_dimensions(studio_env, monkeypatch, tmp_path):
    from PIL import Image
    panel, _ = studio_env
    path = tmp_path / 'koma_1_aaaaaaaa.png'
    Image.new('RGB', (512, 512)).save(path)
    monkeypatch.setitem(panel.STATE, 'url', 'http://primary.example')
    monkeypatch.setattr(panel, '_fetch_gallery_image', lambda *args: path)
    mock_sync(monkeypatch, lambda req: httpx.Response(404) if req.url.path.endswith('-stream')
              else httpx.Response(200, json={'data': [{'name': path.name}]}))
    panel.QUEUE_STORE.enqueue([{'prompt': 'rain', 'width': 896, 'height': 1280}], provider='kaggle')
    job = panel.QUEUE_STORE.claim_next()
    panel._execute_queue_job_sync(job, threading.Event())
    record = panel.QUEUE_STORE.get_job(job['id'])
    assert record['result']['size'] == '512x512'
    assert record['snapshot']['width'] == 896 and record['snapshot']['height'] == 1280


def test_studio_cookie_origin_boundary(studio_env):
    panel, client = studio_env
    client.cookies.clear()
    assert client.get('/api/studio/settings', headers={'Authorization': 'Bearer client-key'}).status_code == 401
    client.cookies.set('koma_session', panel.make_session_token())
    for origin in ('https://evil.example', 'null', 'http://testserver/path'):
        assert client.put('/api/studio/settings', json={}, headers={'Origin': origin}).status_code == 403
    client.headers.pop('Origin')
    assert client.put('/api/studio/settings', json={}).status_code == 403
    assert client.get('/api/studio/settings').headers['cache-control'] == 'no-store'
    assert client.put('/api/studio/settings', json={}, headers={'Host': 'studio.example', 'Origin': 'https://studio.example'}).status_code == 200


def test_settings_persistence_and_validation(studio_env):
    panel, client = studio_env
    result = client.put('/api/studio/settings', json={'llm': {'repo': 'owner/model', 'filename': 'a.gguf', 'sha256': 'a' * 64},
        'budgets': {'enabled': True, 'daily_cu': 12}, 'cache': {'max_gb': 25, 'low_watermark_gb': 20}})
    assert result.status_code == 200, result.text
    assert StudioStore(panel.STUDIO.store.path).settings()['budgets']['daily_cu'] == 12
    for patch in ({'llm': {'sha256': 'invalid'}}, {'llm': {'mode': 'other'}},
                  {'cache': {'max_gb': 1, 'low_watermark_gb': 2}}, {'budgets': {'daily_cu': True}}, {'secret': 'no'}):
        assert client.put('/api/studio/settings', json=patch).status_code == 400


def test_cache_prefetch_target_validation_and_forwarding(studio_env, monkeypatch):
    panel, client = studio_env
    monkeypatch.setitem(panel.STATE, 'url', 'http://gpu.example')
    calls = []
    def handler(request):
        calls.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={'ok': True})
    mock_sync(monkeypatch, handler)
    config = {'prefetch': False, 'sources': [{'name': 'hero.safetensors', 'source': 'hf',
        'repo': 'owner/model', 'filename': 'hero.safetensors', 'sha256': 'a' * 64,
        'target': 'loras/hero.safetensors'}]}
    assert client.put('/api/studio/cache/config', json=config).status_code == 200
    assert calls[-1][1]['prefetch'] is False
    assert calls[-1][1]['sources'][0]['target'] == 'loras/hero.safetensors'
    assert client.post('/api/studio/cache/fetch', json={'all': True}).status_code == 200
    assert calls[-1] == ('/cache/fetch', {'all': True})
    for patch in ({'prefetch': 'true'}, {'sources': [{**config['sources'][0], 'target': '../bad.safetensors'}]},
                  {'sources': [{**config['sources'][0], 'target': 'custom_nodes/bad.py'}]}):
        assert client.put('/api/studio/settings', json={'cache': patch}).status_code == 400
    for name in ('style', '../bad.safetensors', 'a//b.safetensors', 'a/./b.safetensors', 'C:/bad.safetensors', 'a\\b.safetensors'):
        assert client.put('/api/studio/settings', json={'cache': {'sources': [{**config['sources'][0], 'name': name}]}}).status_code == 400
    assert client.put('/api/studio/settings', json={'cache': {'sources': [{**config['sources'][0], 'sha256': ''}]}}).status_code == 400


def test_studio_control_routes_to_selected_node_and_preserves_busy_status(studio_env, monkeypatch):
    panel, client = studio_env
    selected = node(panel.STUDIO.store, url='https://selected.example')
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(503 if request.url.path == '/llm/start' else 200, json={'ok': True})
    mock_sync(monkeypatch, handler)
    assert client.get('/api/studio/cache/status?node_id=' + selected['id']).status_code == 200
    assert calls[-1].url.host == 'selected.example'
    assert calls[-1].headers['authorization'] == 'Bearer private-test-key'
    result = client.post('/api/studio/llm/start', json={'node_id': selected['id']})
    assert result.status_code == 503
    assert calls[-1].url.host == 'selected.example' and 'node_id' not in json.loads(calls[-1].content)
    assert client.get('/api/studio/cache/status?node_id=missing').status_code == 404


def test_conversation_card_crud(studio_env):
    panel, client = studio_env
    created = client.post('/api/studio/conversations', json={'title': '分镜', 'messages': []}).json()['item']
    assert created['title'] == '分镜'
    ident = created['id']
    assert client.put('/api/studio/conversations/' + ident, json={'title': '改名', 'messages': [{'role': 'user', 'content': 'hello'}]}).status_code == 200
    assert client.get('/api/studio/conversations/' + ident).json()['item']['title'] == '改名'
    card = client.post('/api/studio/cards', json={'name': 'hero', 'prompt': 'coat', 'negative_prompt': '', 'reference_images': [], 'loras': [{'name': 'hero.safetensors', 'strength': .8}]}).json()['item']
    assert card['loras'][0]['strength'] == .8
    assert client.get('/api/studio/cards').json()['items'][0]['name'] == 'hero'
    assert client.delete('/api/studio/conversations/' + ident).status_code == 200
    assert client.get('/api/studio/conversations/' + ident).status_code == 404


def test_node_private_storage_routing_and_key_isolation(studio_env, monkeypatch):
    panel, client = studio_env
    store = panel.STUDIO.store
    a = node(store)
    b = node(store, name='busy', url='http://other.example', load=.8, cost_per_hour=.1)
    assert store.route({'min_vram': 24, 'needs_video': True})['id'] == a['id']
    assert store.route({'mode': 'cheapest'})['id'] == b['id']
    assert 'api_key' not in json.dumps(client.get('/api/studio/nodes').json())
    assert 'private-test-key' not in store.path.read_bytes().decode('utf-8', 'ignore')
    assert store.private('nodes', a['id'])['api_key'] == 'private-test-key'
    with pytest.raises(StudioError):
        store.route({'min_vram': 80})
    store.upsert('nodes', {'name': 'renamed'}, a['id'])
    assert store.private('nodes', a['id'])['api_key'] == 'private-test-key'
    mock_sync(monkeypatch, lambda request: httpx.Response(200, json={'status': 'ok', 'vram_gb': 24}))
    assert client.post('/api/studio/nodes/route', json={'min_vram': 20}).json()['item']['name'] == 'renamed'


def test_notification_real_delivery_hidden_credentials(studio_env, monkeypatch):
    panel, client = studio_env
    result = client.post('/api/studio/notifications', json={'name': 'ntfy', 'type': 'ntfy', 'url': 'https://ntfy.example/private-topic', 'token': 'notification-private-test', 'enabled': True, 'events': ['queue_complete']})
    assert result.status_code == 200, result.text
    channel = result.json()['item']
    assert 'private-topic' not in result.text and 'notification-private-test' not in result.text
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={'ok': True})
    mock_sync(monkeypatch, handler)
    assert client.post('/api/studio/notifications/' + channel['id'] + '/test', json={}).status_code == 200
    assert str(calls[0].url) == 'https://ntfy.example/private-topic'
    assert calls[0].headers['authorization'] == 'Bearer notification-private-test'
    assert 'Koma Studio' in calls[0].content.decode()
    monkeypatch.setattr(panel.STUDIO, 'emit', lambda *args: None)


@pytest.mark.parametrize('channel_type', ['telegram', 'discord', 'ntfy'])
def test_queue_notification_uploads_local_thumbnail_without_private_url(studio_env, monkeypatch, channel_type):
    panel, client = studio_env
    from test_image_cache import PNG
    from test_phase5_media import PNG_NAME
    channel = {'name': 'attachment', 'type': channel_type, 'enabled': True, 'events': ['queue_complete']}
    channel.update({'token': '123:fake-test-token', 'chat_id': 'test-chat'} if channel_type == 'telegram' else {'url': 'https://notify.example/test'})
    panel.STUDIO.store.upsert('notifications', channel)
    panel.IMAGE_CACHE.store_png(PNG_NAME, PNG)
    panel._remember_image(panel.IMAGE_CACHE.path / PNG_NAME, {})
    item = client.post('/api/queue', json={'prompt': 'test'}).json()['items'][0]
    panel.QUEUE_STORE.mark_done(item['id'], {'provider': 'kaggle', 'name': PNG_NAME, 'url': 'https://private.example/files/secret?token=hidden'})
    requests = []
    mock_sync(monkeypatch, lambda request: requests.append(request) or httpx.Response(200, json={'ok': True}))
    monkeypatch.setattr(threading.Thread, 'start', lambda self: self.run())
    panel.STUDIO.job_finished(item['id'])
    assert len(requests) == 1
    sent = requests[0]
    assert b'private.example' not in sent.content and b'hidden' not in sent.content
    assert b'\xff\xd8' in sent.content
    if channel_type == 'telegram':
        assert sent.url.path.endswith('/sendPhoto') and b'name="photo"' in sent.content
    elif channel_type == 'discord':
        assert b'name="files[0]"' in sent.content and b'payload_json' in sent.content
    else:
        assert sent.headers['filename'] == 'thumbnail.jpg'
    assert panel.STUDIO.store.listing('events')[0]['event'] == 'queue_complete'


def test_kaggle_quota_low_uses_official_available_balance_and_dedupes(studio_env, monkeypatch):
    panel, _ = studio_env
    panel.STUDIO.store.save_settings({'budgets': {'enabled': True, 'low_remaining_kaggle_hours': 2}})
    quota_calls = []
    monkeypatch.setattr(panel, 'kaggle_quota', lambda: quota_calls.append(True) or
        {'total_time_allowed': 30 * 3600, 'time_used': 27 * 3600, 'time_reserved': 2 * 3600})
    notices = []
    stop_calls = []
    monkeypatch.setattr(panel, 'request_stop', lambda *args: stop_calls.append(args))
    monkeypatch.setattr(panel.STUDIO, 'emit', lambda *args: notices.append(args))
    panel.STUDIO.tick()
    assert len(quota_calls) == 1 and notices[0][0] == 'quota_low' and '1.00' in notices[0][1]
    panel.STUDIO.tick()
    assert len(quota_calls) == 1
    panel.STUDIO.last_kaggle_sample = 0
    panel.STUDIO.tick()
    assert len(quota_calls) == 2 and len(notices) == 1
    assert not stop_calls


def test_usage_per_account_and_budget_owned_stop(studio_env, monkeypatch):
    panel, client = studio_env
    store = panel.STUDIO.store
    now = __import__('time').time_ns() // 1000000
    store.sample('account-a', 'idle', 100, 2, now - 2000)
    store.sample('account-b', 'llm', 200, 5, now - 1000)
    item = store.sample('account-a', 'video', 97, 3, now)
    usage = client.get('/api/studio/usage?period=week').json()
    assert usage['summary']['consumed'] == 3
    assert usage['summary']['by_account'] == {'account-a': 3, 'account-b': 0}
    assert usage['summary']['by_mode']['idle'] == 3
    store.save_settings({'budgets': {'enabled': True, 'daily_cu': 2}})
    stops, events = [], []
    monkeypatch.setattr(panel, 'request_stop', lambda reason: stops.append(reason))
    monkeypatch.setattr(panel.STUDIO, 'emit', lambda *args: events.append(args))
    assert panel.STUDIO.enforce_budget(item)
    assert len(stops) == 1 and events[0][0] == 'budget_exceeded'
    assert panel.STATE['phase'] == 'off'  # unchanged; no optimistic state mutation
    panel.STUDIO.enforce_budget(item)
    assert len(stops) == 1
    assert client.post('/api/studio/usage/sample', json={'remaining': 1000}).status_code == 400


def test_late_or_same_time_samples_cannot_rewind_balance_or_mode(studio_env):
    panel, _ = studio_env
    store = panel.STUDIO.store
    first = store.sample('account-a', 'video', 100, 2, 1000)
    for stamp in (1000, 999):
        ignored = store.sample('account-a', 'llm', 90, 5, stamp)
        assert ignored['ignored'] and ignored['id'] == first['id']
    assert len(store.usage(since=0)['items']) == 1
    charged = store.sample('account-a', 'idle', 98, 0, 1001)
    assert charged['consumed'] == 2 and charged['mode'] == 'video'
    assert store.usage(since=0)['total_consumed'] == 2


def test_session_budget_is_account_scoped_and_guard_survives_restart(studio_env, monkeypatch):
    from panel.studio import StudioService
    panel, client = studio_env
    store = panel.STUDIO.store
    now = __import__('time').time_ns() // 1000000
    monkeypatch.setattr(panel.STUDIO, 'session_started', now - 10000)
    store.sample('account-a', 'video', 100, 2, now - 2000)
    store.sample('account-b', 'llm', 200, 3, now - 2000)
    store.sample('account-b', 'llm', 190, 3, now - 1000)
    item = store.sample('account-a', 'video', 99, 2, now)
    store.save_settings({'budgets': {'enabled': True, 'session_cu': 2}})
    stops = []
    monkeypatch.setattr(panel, 'request_stop', lambda reason: stops.append(reason))
    monkeypatch.setattr(panel.STUDIO, 'emit', lambda *args: None)
    assert not panel.STUDIO.enforce_budget(item)  # other account's 10 CU is excluded
    item = store.sample('account-a', 'video', 98, 2, now + 1)
    assert panel.STUDIO.enforce_budget(item)
    assert len(stops) == 1 and store.get('guards', 'budget')['tripped']
    assert StudioService(panel, store).budget_tripped
    assert client.post('/api/power', json={'action': 'on'}).status_code == 409
    selected = node(store)
    assert client.post('/api/studio/nodes/' + selected['id'] + '/power', json={'action': 'on'}).status_code == 409
    assert client.post('/api/studio/nodes/route', json={'mode': 'image'}).status_code == 409
    assert client.post('/api/studio/llm/start', json={}).status_code == 409
    assert client.post('/v1/images/generations', json={'prompt': 'hello'}).status_code == 409
    assert client.post('/api/studio/chat', json={'messages': [{'role': 'user', 'content': 'hi'}]}).status_code == 409
    # Saving unrelated model/cache fields must not unlock dispatch after a trip.
    assert client.put('/api/studio/settings', json={'cache': {'prefetch': False}}).status_code == 200
    assert panel.STUDIO.budget_tripped and store.get('guards', 'budget')['tripped']
    assert client.put('/api/studio/settings', json={'budgets': {'session_cu': 3}}).status_code == 200
    assert not panel.STUDIO.budget_tripped and not StudioService(panel, store).budget_tripped


def test_p1_9_budget_edit_rechecks_usage_before_releasing_guard(studio_env, monkeypatch):
    panel, client = studio_env
    store = panel.STUDIO.store
    now = __import__('time').time_ns() // 1_000_000
    store.sample('account-a', 'idle', 100, timestamp=now - 2)
    item = store.sample('account-a', 'idle', 88, timestamp=now - 1)
    store.save_settings({'budgets': {'enabled': True, 'daily_cu': 10}})
    monkeypatch.setattr(panel, 'request_stop', lambda reason: None)
    monkeypatch.setattr(panel.STUDIO, 'emit', lambda *args: None)
    assert panel.STUDIO.enforce_budget(item)
    assert store.get('guards', 'budget')['tripped'] is True

    assert client.put('/api/studio/settings', json={'budgets': {'enabled': True, 'daily_cu': 5}}).status_code == 200
    assert panel.STUDIO.budget_tripped is True
    assert store.get('guards', 'budget')['tripped'] is True
    assert client.put('/api/studio/settings', json={'budgets': {'enabled': True, 'daily_cu': 20}}).status_code == 200
    assert panel.STUDIO.budget_tripped is False
    assert store.get('guards', 'budget') is None
    assert client.put('/api/studio/settings', json={'budgets': {'enabled': True, 'daily_cu': 10}}).status_code == 200
    assert panel.STUDIO.enforce_budget(item)
    assert client.put('/api/studio/settings', json={'budgets': {'enabled': False, 'daily_cu': 5}}).status_code == 200
    assert panel.STUDIO.budget_tripped is False
    assert store.get('guards', 'budget') is None


def test_p1_9_confirmed_colab_release_clears_boot_timestamp(tmp_path):
    from koma_power import PowerStore
    from panel.colab_control import ColabControl
    state = tmp_path / 'state.json'; power_path = tmp_path / 'power.json'
    state.write_text(json.dumps({'phase': 'off', 'confirmed_at': 123.0, 'updated_at': __import__('time').time()}), encoding='utf-8')
    power = PowerStore(power_path, 'fixture')
    power.update(desired='off', boot_at=999.0)
    control = ColabControl(state, 'python', tmp_path, power)
    launches = []
    control.ensure_worker = lambda: launches.append(True)
    assert control.snapshot()['phase'] == 'off'
    assert power.snapshot()['boot_at'] == 0.0
    assert launches == []


@pytest.mark.parametrize('desired', ['off', 'on'])
def test_p1_9_off_node_leaves_polling_until_new_durable_intent(studio_env, monkeypatch, desired):
    panel, _ = studio_env
    service = panel.STUDIO
    item = node(service.store, provider='colab', managed=True, account_id='fixture-account')
    service.store.put('nodes', item['id'], {**item, 'runtime_phase': 'off'})
    directory = service.nodes.directory(item)
    (directory / 'power.json').write_text(json.dumps({'desired': desired}), encoding='utf-8')
    (directory / 'state.json').write_text(json.dumps({
        'phase': 'off', 'confirmed_at': 123, 'endpoint': '', 'pending_allocation': ''}), encoding='utf-8')
    sampled = []
    monkeypatch.setattr(service.nodes, 'snapshot', lambda value: sampled.append(value['id']) or {'phase': 'booting'})
    service.nodes.tick()
    assert sampled == ([item['id']] if desired == 'on' else [])


def test_official_cu_fields_from_installed_sdk(studio_env, monkeypatch):
    panel, client = studio_env
    class Setup:
        _lock = threading.Lock()
        def list_colab_accounts(self): return {'active_id': 'account-a'}
        def _load_colab_vault_unlocked(self): return {'accounts': [{'id': 'account-a', 'credentials': {'client_id': 'test-id', 'client_secret': 'test-secret', 'refresh_token': 'test-refresh'}}]}
    monkeypatch.setattr(panel, 'ENGINE_SETUP', Setup())
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'colab')
    requests = []
    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={'access_token': 'private-access-token'} if request.url.host == 'oauth2.googleapis.com' else {'currentBalance': 24.5, 'consumptionRateHourly': 3.2, 'assignmentsCount': 1})
    mock_sync(monkeypatch, handler)
    result = client.post('/api/studio/usage/sample', json={})
    assert result.status_code == 200, result.text
    assert result.json()['item']['remaining'] == 24.5
    assert result.json()['item']['burn_rate'] == 3.2
    assert requests[1].headers['authorization'] == 'Bearer private-access-token'
    assert 'private-access-token' not in result.text


def test_two_account_cu_sampling_keeps_video_and_llm_modes_isolated(studio_env, monkeypatch, tmp_path):
    panel, _ = studio_env
    _, accounts = managed_setup(panel, monkeypatch, tmp_path)
    first = node(panel.STUDIO.store, provider='colab', account_id=accounts[0])
    second = node(panel.STUDIO.store, provider='colab', account_id=accounts[1])
    panel.STUDIO.begin_job('video-job', 'video', first)
    panel.STUDIO.begin_job('chat-job', 'llm', second)
    assert panel.STUDIO.mode_for(account_id=accounts[0]) == 'video'
    assert panel.STUDIO.mode_for(account_id=accounts[1]) == 'llm'
    assert panel.STUDIO.mode_for(account_id='unrelated') == 'idle'
    balances = {'test-client-1': 100, 'test-client-2': 200}
    def handler(request):
        if request.url.host == 'oauth2.googleapis.com':
            fields = __import__('urllib.parse', fromlist=['parse_qs']).parse_qs(request.content.decode())
            return httpx.Response(200, json={'access_token': fields['client_id'][0]})
        ident = request.headers['authorization'][7:]
        value = balances[ident]
        balances[ident] -= 2
        return httpx.Response(200, json={'currentBalance': value, 'consumptionRateHourly': 2})
    mock_sync(monkeypatch, handler)
    for account_id in accounts:
        panel.STUDIO.sample_official(account_id)
    # Make the second sample deterministically later than the first without
    # relying on the host clock's millisecond resolution.
    with panel.STUDIO.store.connect() as db:
        db.execute('UPDATE usage_ledger SET timestamp=timestamp-1000')
    for account_id in accounts:
        panel.STUDIO.sample_official(account_id)
    usage = panel.STUDIO.store.usage(since=0)
    charged = {item['account_id']: item for item in usage['items'] if item['consumed']}
    assert charged[accounts[0]]['mode'] == 'video' and charged[accounts[0]]['consumed'] == 2
    assert charged[accounts[1]]['mode'] == 'llm' and charged[accounts[1]]['consumed'] == 2
    # One account with concurrent jobs uses the documented fixed priority.
    panel.STUDIO.begin_job('same-account-llm', 'llm', first)
    assert panel.STUDIO.mode_for(account_id=accounts[0]) == 'video'
    panel.STUDIO.begin_job('same-account-image', 'image', first)
    panel.STUDIO.release_node('video-job')
    assert panel.STUDIO.mode_for(account_id=accounts[0]) == 'image'
    panel.STUDIO.release_node('same-account-image')
    assert panel.STUDIO.mode_for(account_id=accounts[0]) == 'llm'
    panel.STUDIO.begin_job('video-job', 'video', first)
    panel.STUDIO.release_node('same-account-llm')
    panel.STUDIO.release_node('chat-job')
    assert panel.STUDIO.mode_for(account_id=accounts[0]) == 'video'
    assert panel.STUDIO.mode_for(account_id=accounts[1]) == 'idle'
    panel.STUDIO.release_node('video-job')


@pytest.mark.parametrize('stream', [False, True])
def test_chat_protocol_relay_and_persistence(studio_env, monkeypatch, stream):
    panel, client = studio_env
    monkeypatch.setitem(panel.STATE, 'url', 'http://gpu.example')
    ident = client.post('/api/studio/conversations', json={'title': 'chat'}).json()['item']['id']
    original = httpx.AsyncClient
    def handler(request):
        assert request.url.path == '/v1/chat/completions'
        assert request.headers['authorization'] == 'Bearer regression-gateway-key'
        if stream:
            return httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=b'data: {"choices":[{"delta":{"content":"hello"}}]}\n\ndata: [DONE]\n\n')
        return httpx.Response(200, json={'choices': [{'message': {'role': 'assistant', 'content': 'hello'}}]})
    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: original(transport=httpx.MockTransport(handler)))
    result = client.post('/api/studio/chat', json={'conversation_id': ident, 'messages': [{'role': 'user', 'content': 'hi'}], 'stream': stream})
    assert result.status_code == 200, result.text
    assert 'hello' in result.text
    assert client.get('/api/studio/conversations/' + ident).json()['item']['messages'][-1] == {'role': 'assistant', 'content': 'hello'}
    assert panel.STUDIO.llm_active == 0


@pytest.mark.parametrize('path', ['/api/studio/chat', '/v1/chat/completions'])
@pytest.mark.parametrize('options,expected', [
    ({}, {}),
    ({'chat_template_kwargs': {'unknown': True}}, {}),
    ({'chat_template_kwargs': {'enable_thinking': False, 'other': 1}},
     {'chat_template_kwargs': {'enable_thinking': False}}),
    ({'chat_template_kwargs': {'enable_thinking': True}},
     {'chat_template_kwargs': {'enable_thinking': True}}),
])
def test_chat_forwards_only_thinking_option(studio_env, monkeypatch, path, options, expected):
    panel, client = studio_env
    monkeypatch.setitem(panel.STATE, 'url', 'http://gpu.example')
    original = httpx.AsyncClient
    messages = [{'role': 'user', 'content': 'hi'}]

    def handler(request):
        assert json.loads(request.content) == {'messages': messages, 'model': 'qwen', 'stream': False, **expected}
        return httpx.Response(200, json={'choices': [{'message': {'content': 'hello'}}]})

    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))
    result = client.post(path, json={'messages': messages, 'model': 'qwen', 'unknown': True, **options})
    assert result.status_code == 200, result.text


@pytest.mark.parametrize('options', [None, [], False, {'enable_thinking': None}, {'enable_thinking': 0},
                                     {'enable_thinking': 'false'}])
def test_chat_rejects_invalid_thinking_option_before_routing(studio_env, monkeypatch, options):
    panel, client = studio_env
    monkeypatch.setattr(panel.STUDIO, 'gateway', lambda: pytest.fail('invalid chat reached gateway'))
    result = client.post('/v1/chat/completions', json={
        'messages': [{'role': 'user', 'content': 'hi'}], 'chat_template_kwargs': options,
    })
    assert result.status_code == 400
    assert 'chat_template_kwargs' in result.json()['error']['message']


def test_llm_controls_proxy_settings(studio_env, monkeypatch):
    panel, client = studio_env
    monkeypatch.setitem(panel.STATE, 'url', 'http://gpu.example')
    client.put('/api/studio/settings', json={'llm': {'repo': 'owner/model', 'filename': 'a.gguf', 'sha256': 'a' * 64}})
    calls = []
    def handler(request):
        calls.append((request.url.path, json.loads(request.content) if request.content else {}))
        return httpx.Response(200, json={'ok': True, 'running': True})
    mock_sync(monkeypatch, handler)
    assert client.post('/api/studio/llm/start', json={'mode': 'coexist'}).status_code == 200
    assert calls[0][0] == '/llm/config' and calls[0][1]['sha256'] == 'a' * 64
    assert calls[0][1]['mode'] == 'coexist' and calls[1][0] == '/llm/start'


def test_backup_cross_deployment_shape_and_no_secrets(studio_env, monkeypatch, tmp_path):
    panel, client = studio_env
    from panel.artist_library import ArtistLibrary
    monkeypatch.setattr(panel, 'ARTIST_LIBRARY', ArtistLibrary(tmp_path / 'artists.sqlite3'))
    panel.WORKFLOW_LIBRARY.upload({'name': 'test', 'workflow': {'1': {'class_type': 'SaveImage', 'inputs': {'filename_prefix': 'test'}}}})
    channel = panel.STUDIO.store.upsert('notifications', {'name': 'discord', 'type': 'discord', 'url': 'https://discord.example/private-hook', 'enabled': True})
    n = node(panel.STUDIO.store)
    result = client.get('/api/studio/backup')
    assert result.status_code == 200, result.text
    snapshot = result.json()
    assert isinstance(snapshot['records'], list)
    assert snapshot['workflows'][0]['name'] == 'test' and 'workflow' in snapshot['workflows'][0]['bundle']
    assert all(secret not in result.text for secret in ('private-hook', 'private-test-key', 'api_key', 'refresh_token'))
    assert client.post('/api/studio/backup', json={'snapshot': snapshot}).status_code == 200
    other = StudioStore(tmp_path / 'other.sqlite3')
    other.restore(snapshot)
    assert not other.get('notifications', channel['id'])['configured']
    assert not other.get('nodes', n['id'])['configured']
    assert not other.get('nodes', n['id'])['enabled']


def test_p1_8_notification_backup_keeps_explicit_unconfigured_contract(studio_env, tmp_path):
    panel, _ = studio_env
    channel = panel.STUDIO.store.upsert('notifications', {
        'name': 'fixture', 'type': 'webhook', 'enabled': True,
        'url': 'https://fixture.invalid/never-send'})
    snapshot = panel.STUDIO.store.export()
    exported = next(row['value'] for row in snapshot['records'] if row['id'] == channel['id'])
    assert exported['configured'] is False
    assert exported['enabled'] is False
    assert 'url' not in exported
    restored = StudioStore(tmp_path / 'restored.sqlite3')
    restored.restore(snapshot)
    assert restored.get('notifications', channel['id'])['configured'] is False


def test_usage_backup_restore_is_validated_and_idempotent(studio_env):
    panel, client = studio_env
    store = panel.STUDIO.store
    store.sample('account-a', 'video', 10, 2, 1)
    store.sample('account-a', 'idle', 8, 0, 2)
    snapshot = client.get('/api/studio/backup').json()
    assert len(snapshot['usage']) == 2  # historical usage is portable too
    for _ in range(2):
        assert client.post('/api/studio/backup', json=snapshot).status_code == 200
    assert store.usage(since=0)['total_consumed'] == 2
    invalid = {**snapshot, 'usage': [{**snapshot['usage'][0], 'consumed': -1}]}
    assert client.post('/api/studio/backup', json=invalid).status_code == 400
    assert len(store.usage(since=0)['items']) == 2


def test_streamed_archive_roundtrip_and_media_digest(studio_env, monkeypatch, tmp_path):
    panel, client = studio_env
    from panel.artist_library import ArtistLibrary
    from panel.gallery_library import GalleryLibrary
    from panel.image_cache import ImageCache
    from test_image_cache import PNG
    from test_phase5_media import MP4, MP4_NAME, PNG_NAME
    from video_support import probe
    monkeypatch.setattr(panel, 'ARTIST_LIBRARY', ArtistLibrary(tmp_path / 'artists.sqlite3'))
    panel.IMAGE_CACHE.store_png(PNG_NAME, PNG)
    # Real gateway results cache posters without indexing them as standalone art.
    mock_sync(monkeypatch, lambda req: httpx.Response(200,content=PNG if req.url.path.endswith('.png') else MP4,headers={'content-type':'image/png' if req.url.path.endswith('.png') else 'video/mp4'}))
    panel._cache_media_results({'images':[{'name':MP4_NAME,'poster_name':PNG_NAME,'parent_id':'kaggle:'+PNG_NAME}]},'https://fixture.invalid')
    assert probe(panel.IMAGE_CACHE.path / MP4_NAME)['frame_count'] == 5
    assert panel.GALLERY_LIBRARY.get_item('kaggle',PNG_NAME) is None
    panel.STUDIO.store.sample('account-a', 'video', 10, 2, 1)
    panel.STUDIO.store.sample('account-a', 'idle', 8, 0, 2)
    panel.GALLERY_LIBRARY.create_project('ArchiveProject')
    panel.STUDIO.store.upsert('cards', {'name': 'Archive character', 'prompt': 'green coat',
        'reference_images': [{'provider': 'kaggle', 'name': PNG_NAME}]}, 'archive-card')
    panel.WORKFLOW_LIBRARY.upload({'name': 'ArchiveWorkflow', 'workflow': {
        '1': {'class_type': 'CLIPTextEncode', 'inputs': {'text': 'archive'}}}})
    panel.ARTIST_LIBRARY.save([{'id': 'archive-artist', 'name': 'Archive Artist', 'prompt': 'clean lineart'}], 0)
    response = client.get('/api/studio/backup?format=zip')
    assert response.status_code == 200, response.text[:300]
    assert response.headers['content-type'] == 'application/zip'
    content = response.content
    if os.environ.get('KOMA_EXPORT_PY_BACKUP'):
        Path(os.environ['KOMA_EXPORT_PY_BACKUP']).write_bytes(content)
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        assert archive.read('media/kaggle/' + PNG_NAME) == PNG
        assert archive.read('media/kaggle/' + MP4_NAME) == MP4
        manifest = json.loads(archive.read('manifest.json'))
        assert manifest['media_included'] and len(manifest['media_files']) == 2
    monkeypatch.setattr(panel, 'GALLERY_LIBRARY', GalleryLibrary(tmp_path / 'restored-gallery.sqlite3'))
    monkeypatch.setattr(panel, 'IMAGE_CACHE', ImageCache(tmp_path / 'restored-images'))
    result = client.post('/api/studio/backup/archive', content=content, headers={'Content-Type': 'application/zip'})
    assert result.status_code == 200, result.text
    assert result.json()['media_imported'] == 2
    assert client.get('/files/' + MP4_NAME, headers={'Range': 'bytes=5-8'}).content == MP4[5:9]
    assert panel.GALLERY_LIBRARY.get_item('kaggle', MP4_NAME)['parent_id'] == 'kaggle:' + PNG_NAME


def test_cloudflare_exported_archive_restores_in_python(studio_env,tmp_path):
    filename = os.environ.get('KOMA_IMPORT_CF_BACKUP')
    if not filename:
        import subprocess
        filename=str(tmp_path/'cloudflare.zip')
        subprocess.run(['node','--test','--test-name-pattern=Python exported ZIP','cloudflare/tests/studio-phases6-8.test.mjs'],env={**os.environ,'KOMA_EXPORT_CF_BACKUP':filename},check=True,capture_output=True,timeout=90)
    panel, client = studio_env
    content = Path(filename).read_bytes()
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        media = [(item, archive.read(item['path'])) for item in manifest['media_files']]
    response = client.post('/api/studio/backup/archive', content=content, headers={'Content-Type': 'application/zip'})
    assert response.status_code == 200, response.text
    assert response.json()['media_imported'] == len(media) == 2
    for item, payload in media:
        assert (panel.IMAGE_CACHE.path / item['name']).read_bytes() == payload
    from video_support import probe
    restored_video = next(item for item in manifest['media_files'] if item['name'].endswith('.mp4'))
    assert probe(panel.IMAGE_CACHE.path / restored_video['name'])['frame_count'] == 5
    assert all(not item.get('enabled') for item in panel.STUDIO.store.listing('nodes'))
    assert 'ArchiveProject' in {item['name'] for item in panel.GALLERY_LIBRARY.list_projects()}
    assert panel.STUDIO.store.get('cards', 'archive-card')['prompt'] == 'green coat'
    assert 'ArchiveWorkflow' in panel.WORKFLOW_LIBRARY.listing()['names']
    assert panel.ARTIST_LIBRARY.snapshot()['entries'][0]['name'] == 'Archive Artist'
    video = next(row for row in manifest['gallery'] if row['name'].endswith('.mp4'))
    restored = panel.GALLERY_LIBRARY.get_item(video['provider'], video['name'])
    assert restored['parent_id'] == video['metadata']['parent_id']
    assert restored['poster_name'] == video['metadata']['poster_name']


@pytest.mark.parametrize('bad', ['traversal', 'digest', 'extra'])
def test_archive_rejects_untrusted_paths_digest_and_extras(studio_env, bad):
    panel, client = studio_env
    from test_image_cache import PNG
    import hashlib
    name = 'koma_1700000000_a1b2c3d4.png'
    entry = 'media/kaggle/' + name
    manifest = {'version': 1, 'archive_version': 1, 'media_included': True, 'records': [], 'gallery': [],
                'media_files': [{'provider': 'kaggle', 'name': name, 'path': entry, 'size': len(PNG), 'sha256': hashlib.sha256(PNG).hexdigest()}]}
    if bad == 'traversal': manifest['media_files'][0]['path'] = '../' + name
    if bad == 'digest': manifest['media_files'][0]['sha256'] = '0' * 64
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as archive:
        archive.writestr('manifest.json', json.dumps(manifest))
        archive.writestr(entry, PNG)
        if bad == 'extra': archive.writestr('../private.txt', 'bad')
    response = client.post('/api/studio/backup/archive', content=output.getvalue(), headers={'Content-Type': 'application/zip'})
    assert response.status_code == 400, response.text
    assert not (panel.IMAGE_CACHE.path / name).exists()


@pytest.mark.parametrize('conflict', ['deleted', 'existing', 'deflated'])
def test_archive_conflicts_preserve_http_status_and_live_media(studio_env, monkeypatch, tmp_path, conflict):
    panel, client = studio_env
    from panel.artist_library import ArtistLibrary
    from panel.gallery_library import GalleryLibrary
    from panel.image_cache import ImageCache
    from test_image_cache import PNG
    from test_phase5_media import PNG_NAME
    monkeypatch.setattr(panel, 'ARTIST_LIBRARY', ArtistLibrary(tmp_path / 'artists.sqlite3'))
    panel.IMAGE_CACHE.store_png(PNG_NAME, PNG)
    panel._remember_image(panel.IMAGE_CACHE.path / PNG_NAME, {})
    content = client.get('/api/studio/backup?format=zip').content
    monkeypatch.setattr(panel, 'GALLERY_LIBRARY', GalleryLibrary(tmp_path / 'import-gallery.sqlite3'))
    monkeypatch.setattr(panel, 'IMAGE_CACHE', ImageCache(tmp_path / 'import-images'))
    if conflict == 'deleted':
        panel.GALLERY_LIBRARY.delete('kaggle', PNG_NAME)
    if conflict == 'existing':
        (panel.IMAGE_CACHE.path / PNG_NAME).write_bytes(b'keep-existing')
    if conflict == 'deflated':
        output = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(content)) as original, zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as compressed:
            for name in original.namelist():
                compressed.writestr(name, original.read(name))
        content = output.getvalue()
    response = client.post('/api/studio/backup/archive', content=content, headers={'Content-Type': 'application/zip'})
    assert response.status_code == (400 if conflict == 'deflated' else 409), response.text
    if conflict == 'existing':
        assert (panel.IMAGE_CACHE.path / PNG_NAME).read_bytes() == b'keep-existing'
    else:
        assert not (panel.IMAGE_CACHE.path / PNG_NAME).exists()


@pytest.mark.parametrize('provider', ['external', 'modelscope', 'amd'])
def test_queue_workflow_values_frozen_and_routed(studio_env, monkeypatch, provider):
    panel, client = studio_env
    panel.WORKFLOW_LIBRARY.upload({'name': 'form-test', 'workflow': {'1': {'class_type': 'CLIPTextEncode', 'inputs': {'text': 'original'}}}})
    values = {'1.text': 'changed'}
    result = client.post('/api/queue', json={'prompt': 'hello', 'wf': 'form-test', 'workflow_values': values, 'route_requirements': {'min_vram': 24}})
    assert result.status_code == 200, result.text
    job = result.json()['items'][0]
    assert job['snapshot']['workflow_values'] == values and job['snapshot']['workflow_bundle']['workflow']['1']['inputs']['text'] == 'original'
    node(panel.STUDIO.store, provider=provider)
    calls = []
    def handler(request):
        calls.append(request)
        assert request.headers['authorization'] == 'Bearer private-test-key'
        if request.url.path == '/health':
            return httpx.Response(200, json={'status': 'ok', 'vram_gb': 24})
        if request.url.path == '/v1/models':
            return httpx.Response(200, json={'data': [{'id': 'moss-image'}]})
        if request.url.path == '/generate-stream':
            body = json.loads(request.content)
            assert body['workflow_values'] == values
            return httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=b'event: final\ndata: {"data":[{"name":"koma_1700000000_a1b2c3d4.png"}]}\n\n')
        from test_image_cache import PNG
        return httpx.Response(200, headers={'content-type': 'image/png'}, content=PNG)
    mock_sync(monkeypatch, handler)
    monkeypatch.setattr(panel.STUDIO, 'emit', lambda *args: None)
    claimed = panel.QUEUE_STORE.claim_next()
    panel._execute_queue_job_sync(claimed, threading.Event())
    assert panel.QUEUE_STORE.get_job(claimed['id'])['status'] == 'done'
    assert calls[0].url.host == 'gpu.example'
    assert panel.gateway_headers()['Authorization'] == 'Bearer regression-gateway-key'


def test_p2_2_named_image_workflows_freeze_server_bundle_and_reject_client_bundle(studio_env):
    panel, client = studio_env
    bundle = {'format': 'koma-workflow/v1', 'workflow': {'1': {'class_type': 'KSampler', 'inputs': {'steps': 20, 'seed': 1}}}, 'sources': {'models': {}, 'nodes': {}}}
    panel.WORKFLOW_LIBRARY.upload({'name': 'queue-form-image', 'workflow': bundle['workflow'], 'sources': bundle['sources']})
    saved = client.post('/api/studio/workflow-form', json={'wf': 'queue-form-image', 'values': {'1.steps': 25}, 'locked': ['1.steps']})
    assert saved.status_code == 200, saved.text
    response = client.post('/api/queue', json={'prompt': 'draw', 'wf': 'queue-form-image', 'workflow_values': {'1.seed': 7}})
    assert response.status_code == 200, response.text
    snapshot = response.json()['items'][0]['snapshot']
    assert snapshot['workflow_values'] == {'1.steps': 25, '1.seed': 7}
    assert snapshot['workflow_bundle']['workflow']['1']['inputs']['steps'] == 20
    assert snapshot['workflow_bundle']['locked_values'] == {'1.steps': 25}
    panel.WORKFLOW_LIBRARY.upload({'name': 'queue-forgery-image', 'workflow': bundle['workflow'], 'sources': bundle['sources']})
    rejected = client.post('/api/queue', json={'prompt': 'draw', 'wf': 'queue-forgery-image', 'workflow_bundle': {'workflow': {'1': {'class_type': 'KSampler', 'inputs': {'steps': 99}}}}})
    assert rejected.status_code == 400, rejected.text


def test_p2_4_federation_claim_uses_all_declared_node_slots(studio_env):
    panel, _ = studio_env
    for index in range(3):
        node(panel.STUDIO.store, name=f'pool-{index}', max_concurrency=2, capabilities=['image'])
    entries = [{'prompt': f'job-{index}'} for index in range(5)]
    panel.QUEUE_STORE.enqueue(entries)
    claimed = []
    for _ in range(5):
        item = panel.QUEUE_STORE.claim_next(max_running=6, federation=True)
        assert item is not None
        claimed.append(item)
    assert len(claimed) == 5
    assert panel.QUEUE_STORE.claim_next(max_running=6, federation=True) is None


def test_disabled_imported_pool_node_keeps_primary_queue_dispatch(studio_env, monkeypatch):
    panel, client = studio_env
    node(panel.STUDIO.store, enabled=False)
    monkeypatch.setitem(panel.STATE, 'url', 'https://primary.example')
    def handler(request):
        assert request.url.host == 'primary.example'
        if request.url.path == '/generate-stream':
            return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                content=b'event: final\ndata: {"data":[{"name":"koma_1700000000_a1b2c3d4.png"}]}\n\n')
        from test_image_cache import PNG
        return httpx.Response(200, content=PNG, headers={'content-type': 'image/png'})
    mock_sync(monkeypatch, handler)
    monkeypatch.setattr(panel.STUDIO, 'emit', lambda *args: None)
    assert client.post('/api/queue', json={'prompt': 'primary'}).status_code == 200
    job = panel.QUEUE_STORE.claim_next()
    panel._execute_queue_job_sync(job, threading.Event())
    assert panel.QUEUE_STORE.get_job(job['id'])['status'] == 'done'


def test_workflow_form_offline_locks_and_queued_saved_values(studio_env):
    panel, client = studio_env
    panel.WORKFLOW_LIBRARY.upload({'name': 'dynamic', 'workflow': {'1': {'class_type': 'CLIPTextEncode', 'inputs': {'text': 'original', 'linked': ['2', 0]}}, '2': {'class_type': 'CLIPLoader', 'inputs': {}}}})
    result = client.get('/api/studio/workflow-form?wf=dynamic')
    assert result.status_code == 200, result.text
    assert result.json()['verified'] is False and result.json()['offline'] is True
    assert [field['id'] for field in result.json()['groups'][0]['fields']] == ['1.text']
    saved = client.post('/api/studio/workflow-form', json={'wf': 'dynamic', 'values': {'1.text': 'saved'}, 'locked': ['1.text'], 'hidden': []})
    assert saved.status_code == 200
    denied = client.post('/api/studio/workflow-form', json={'wf': 'dynamic', 'values': {'1.text': 'different'}, 'locked': [], 'hidden': []})
    assert denied.status_code == 409
    assert client.post('/api/studio/workflow-form', json={'wf': 'dynamic', 'values': {'1.linked': 'overwrite'}}).status_code == 400
    queued = client.post('/api/queue', json={'wf': 'dynamic', 'prompt': 'go'}).json()['items'][0]
    assert queued['snapshot']['workflow_values'] == {'1.text': 'saved'}
    assert 'workflow_bundle' in queued['snapshot']
    assert client.post('/api/queue', json={'wf': 'dynamic', 'prompt': 'go', 'workflow_values': {'1.text': 'override locked'}}).status_code == 409


def test_workflow_form_online_uses_runtime_schema(studio_env, monkeypatch):
    panel, client = studio_env
    panel.WORKFLOW_LIBRARY.upload({'name': 'dynamic', 'workflow': {'1': {'class_type': 'KSampler', 'inputs': {'steps': 20}}}})
    monkeypatch.setitem(panel.STATE, 'url', 'http://gpu.example')
    calls = []
    def handler(request):
        calls.append(request)
        if request.method == 'POST' and json.loads(request.content)['values'].get('1.steps', 1) > 50:
            return httpx.Response(400, json={'error': 'out of range'})
        return httpx.Response(200, json={'wf': 'dynamic', 'values': {'1.steps': 20}, 'groups': [{'fields': [{'id': '1.steps', 'type': 'number', 'min': 1, 'max': 50}]}]})
    mock_sync(monkeypatch, handler)
    result = client.get('/api/studio/workflow-form?wf=dynamic')
    assert result.status_code == 200 and result.json()['verified']
    assert result.json()['groups'][0]['fields'][0]['max'] == 50
    assert client.post('/api/studio/workflow-form', json={'wf': 'dynamic', 'values': {'1.steps': 51}}).status_code == 502
    assert panel.STUDIO.store.get('workflow-form', 'dynamic') is None


def test_online_panel_only_form_uses_real_gateway_schema_and_locked_values(studio_env, services, monkeypatch):
    gateway, _ = services
    panel, client = studio_env
    wf = 'panel-only-form'
    panel.WORKFLOW_LIBRARY.upload({'name': wf, 'workflow': {'1': {'class_type': 'KSampler', 'inputs': {'steps': 20, 'cfg': 1.0}}}})
    panel.STUDIO.store.put('workflow-form', wf, {'id': wf, 'values': {'1.steps': 25}, 'locked': ['1.steps'], 'hidden': []})
    monkeypatch.setitem(panel.STATE, 'url', 'http://gateway.example')
    definitions = {'KSampler': {'input': {'required': {'steps': ['INT', {'min': 1, 'max': 50}], 'cfg': ['FLOAT', {'min': 0, 'max': 10}]}}}}
    original_async = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: original_async(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=definitions))))
    upstream = TestClient(gateway.app)
    original_client = httpx.Client
    def relay(request):
        response = upstream.request(request.method, request.url.path, headers=dict(request.headers), content=request.content)
        return httpx.Response(response.status_code, headers=dict(response.headers), content=response.content)
    monkeypatch.setattr(httpx, 'Client', lambda *args, **kwargs: original_client(transport=httpx.MockTransport(relay)))
    response = client.get('/api/studio/workflow-form?wf=' + wf)
    assert response.status_code == 200, response.text
    form = response.json()
    fields = {field['id']: field for group in form['groups'] for field in group['fields']}
    assert fields['1.steps']['value'] == 25 and fields['1.steps']['locked'] and fields['1.steps']['max'] == 50
    # A new panel-only graph is schema-checked on the actual gateway even
    # though it has never been installed in the GPU's workflow directory.
    response = client.post('/api/studio/workflow-form', json={'wf': wf, 'values': {'1.steps': 25, '1.cfg': 11}, 'locked': ['1.steps']})
    assert response.status_code == 502, response.text
    assert panel.STUDIO.store.get('workflow-form', wf)['values'] == {'1.steps': 25}


def test_running_node_reservations_balance_pool(studio_env, monkeypatch):
    panel, _ = studio_env
    first = node(panel.STUDIO.store, url='http://one.example')
    second = node(panel.STUDIO.store, name='second', url='http://two.example')
    mock_sync(monkeypatch, lambda request: httpx.Response(200, json={'status': 'ok', 'vram_gb': 24}))
    a = panel.STUDIO.select_node({'needs_video': True}, 'job-a')
    b = panel.STUDIO.select_node({'needs_video': True}, 'job-b')
    assert a['id'] != b['id']
    with pytest.raises(StudioError):
        panel.STUDIO.select_node({'needs_video': True}, 'job-c')
    panel.STUDIO.release_node('job-a')
    panel.STUDIO.release_node('job-b')


def test_node_routing_obeys_runtime_health_and_capability_intersection(studio_env, monkeypatch):
    panel, _ = studio_env
    item = node(panel.STUDIO.store)
    info = {'status': 'degraded', 'ok': True, 'capabilities': ['llm'], 'llm_ready': True, 'vram_gb': 24}
    mock_sync(monkeypatch, lambda request: httpx.Response(200, json=info))
    assert not panel.STUDIO.health_node(item)['health']['online']
    with pytest.raises(StudioError):
        panel.STUDIO.select_node({'needs_llm': True})
    info['status'] = 'ok'
    panel.STUDIO.health_node(item)
    assert panel.STUDIO.select_node({'needs_llm': True})['id'] == item['id']
    with pytest.raises(StudioError):
        panel.STUDIO.select_node({'needs_video': True})
    info['llm_ready'] = False
    panel.STUDIO.health_node(item)
    with pytest.raises(StudioError):
        panel.STUDIO.select_node({'needs_llm': True})


def managed_setup(panel, monkeypatch, tmp_path):
    from panel.engine_setup import EngineSetupStore
    import panel.studio_nodes as module
    setup = EngineSetupStore(tmp_path / 'engine')
    setup.save_kaggle_credentials({'username': 'test', 'key': 'test-kaggle-key'})
    accounts = []
    for number in (1, 2):
        value = setup.upsert_colab_account({'type': 'authorized_user', 'client_id': 'test-client-' + str(number),
            'client_secret': 'test-secret-' + str(number), 'refresh_token': 'test-refresh-' + str(number)}, label='account ' + str(number))
        accounts.append(value['account']['id'] if 'account' in value else value['active_id'])
    monkeypatch.setattr(panel, 'ENGINE_SETUP', setup)
    monkeypatch.setattr(setup, 'find_colab_cli', lambda: 'test-colab-cli')
    monkeypatch.setattr(module.StudioNodes, 'interpreter', staticmethod(lambda: 'test-python'))
    class FakeControl:
        def __init__(self, path, python, root, power, env=None):
            self.path, self.python, self.power, self.env, self.requests = path, python, power, env, []
        def snapshot(self):
            return json.loads(self.path.read_text()) if self.path.exists() else {}
        def request(self, action, reason=''):
            self.requests.append(action)
            self.power.update(desired=action, colab_request_id='request-' + str(len(self.requests)), confirmed_at=0)
            return {'ok': True, 'confirmed': False}
        def stop_worker(self): pass
    monkeypatch.setattr(module, 'ColabControl', FakeControl)
    return setup, accounts


def test_two_managed_colab_accounts_have_independent_lifecycle(studio_env, monkeypatch, tmp_path):
    import os
    panel, client = studio_env
    setup, accounts = managed_setup(panel, monkeypatch, tmp_path)
    original_credentials = os.environ.get('GOOGLE_APPLICATION_CREDENTIALS')
    nodes = []
    for index, account_id in enumerate(accounts):
        result = client.post('/api/studio/nodes', json={'name': 'colab ' + str(index), 'provider': 'colab', 'managed': True,
            'account_id': account_id, 'accelerator': 'L4', 'high_ram': True, 'vram_gb': 24, 'capabilities': ['image', 'video']})
        assert result.status_code == 200, result.text
        nodes.append(result.json()['item'])
    for item in nodes:
        assert client.post('/api/studio/nodes/' + item['id'] + '/power', json={'action': 'on'}).status_code == 200
    a, b = [panel.STUDIO.nodes.controls[item['id']] for item in nodes]
    assert a.env['GOOGLE_APPLICATION_CREDENTIALS'] != b.env['GOOGLE_APPLICATION_CREDENTIALS']
    assert a.env['KOMA_COLAB_SESSION'] != b.env['KOMA_COLAB_SESSION']
    assert a.env['KOMA_POWER_STATE_FILE'] != b.env['KOMA_POWER_STATE_FILE']
    assert a.env['KOMA_COLAB_CLI_CONFIG'] != b.env['KOMA_COLAB_CLI_CONFIG']
    assert a.env['KOMA_GATEWAY_KEY'] != b.env['KOMA_GATEWAY_KEY']
    assert json.loads(__import__('pathlib').Path(a.env['GOOGLE_APPLICATION_CREDENTIALS']).read_text())['client_id'] != json.loads(__import__('pathlib').Path(b.env['GOOGLE_APPLICATION_CREDENTIALS']).read_text())['client_id']
    assert os.environ.get('GOOGLE_APPLICATION_CREDENTIALS') == original_credentials
    assert client.post('/api/studio/nodes/' + nodes[0]['id'] + '/power', json={'action': 'on'}).status_code == 200
    assert a.requests == ['on']  # persisted on intent prevents blind new request
    a.path.write_text(json.dumps({'phase': 'ready', 'url': 'https://node-a.example', 'endpoint': 'owned-a'}))
    b.path.write_text(json.dumps({'phase': 'ready', 'url': 'https://node-b.example', 'endpoint': 'owned-b'}))
    result = client.post('/api/studio/nodes/' + nodes[0]['id'] + '/power', json={'action': 'off'})
    assert result.status_code == 200 and result.json()['phase'] == 'stopping'
    assert client.get('/api/studio/nodes/' + nodes[0]['id'] + '/status').json()['phase'] == 'stopping'
    assert b.power.snapshot()['desired'] == 'on' and b.requests == ['on']
    assert client.delete('/api/studio/nodes/' + nodes[0]['id']).status_code == 409
    assert client.put('/api/studio/nodes/' + nodes[0]['id'], json={'account_id': accounts[1]}).status_code == 409
    with pytest.raises(StudioError):
        panel.STUDIO.nodes.guard_account_delete(accounts[0])
    a.path.write_text(json.dumps({'phase': 'off', 'url': '', 'endpoint': '', 'confirmed_at': 123}))
    state = client.get('/api/studio/nodes/' + nodes[0]['id'] + '/status').json()
    assert state['phase'] == 'off' and state['confirmed']
    assert client.delete('/api/studio/nodes/' + nodes[0]['id']).status_code == 200


def test_managed_route_uses_owned_gateway_key(studio_env, monkeypatch, tmp_path):
    panel, client = studio_env
    _, accounts = managed_setup(panel, monkeypatch, tmp_path)
    item = panel.STUDIO.store.upsert('nodes', {'name': 'owned', 'provider': 'colab', 'managed': True,
        'account_id': accounts[0], 'vram_gb': 24, 'capabilities': ['image', 'video']})
    panel.STUDIO.nodes.power(item, 'on')
    control = panel.STUDIO.nodes.controls[item['id']]
    control.path.write_text(json.dumps({'phase': 'ready', 'url': 'https://owned.example', 'endpoint': 'owned'}))
    mock_sync(monkeypatch, lambda request: httpx.Response(200, json={'status': 'ok', 'capabilities': ['image', 'video'], 'vram_gb': 24}))
    url, headers, selected = panel.STUDIO.reserve_gateway({'needs_video': True}, 'test-job')
    assert selected['id'] == item['id'] and url == 'https://owned.example'
    assert headers['Authorization'] == 'Bearer ' + control.env['KOMA_GATEWAY_KEY']
    panel.STUDIO.release_node('test-job')


@pytest.mark.parametrize('dataset,expected', [('huggingface', 200), ('test/private-models', 409)])
def test_managed_node_checks_kaggle_only_for_private_models(studio_env, monkeypatch, tmp_path, dataset, expected):
    panel, client = studio_env
    setup, accounts = managed_setup(panel, monkeypatch, tmp_path)
    setup.clear_kaggle_credentials()
    monkeypatch.setitem(panel.CFG, 'kaggle_cfg', str(tmp_path / 'missing-kaggle'))
    item = panel.STUDIO.store.upsert('nodes', {'name': 'models', 'provider': 'colab', 'managed': True,
        'account_id': accounts[0], 'model_dataset': dataset, 'capabilities': ['image']})
    response = client.post('/api/studio/nodes/' + item['id'] + '/power', json={'action': 'on'})
    assert response.status_code == expected, response.text
    if expected == 200:
        control = panel.STUDIO.nodes.controls[item['id']]
        assert control.requests == ['on']
        assert control.env['KOMA_COLAB_KAGGLE_CONFIG'] == ''
        assert control.env['KOMA_COLAB_MODEL_DATASET'] == 'huggingface'
        assert control.env['KOMA_DEPLOY_PROFILE'] == 'image-lite'
    else:
        assert item['id'] not in panel.STUDIO.nodes.controls
        assert 'Kaggle' in response.json()['error']


def test_managed_restart_recovers_deployed_gateway_key(studio_env, monkeypatch, tmp_path):
    panel, _ = studio_env
    _, accounts = managed_setup(panel, monkeypatch, tmp_path)
    item = panel.STUDIO.store.upsert('nodes', {'name': 'owned', 'provider': 'colab', 'managed': True,
        'account_id': accounts[0], 'vram_gb': 24, 'capabilities': ['image']})
    panel.STUDIO.nodes.power(item, 'on')
    control = panel.STUDIO.nodes.controls.pop(item['id'])
    key = control.env['KOMA_GATEWAY_KEY']
    private = panel.STUDIO.store._secrets()
    private.pop('nodes:' + item['id'])
    panel.STUDIO.store._save_secrets(private)
    recovered = panel.STUDIO.nodes.controller(item)
    assert recovered.env['KOMA_GATEWAY_KEY'] == key
    assert panel.STUDIO.store.private('nodes', item['id'])['api_key'] == key


@pytest.mark.parametrize('patch', [{'route_requirements': {'min_vram': True}}, {'workflow_values': {'1.text': []}}, {'workflow_values': {'1.text': float('inf')}}])
def test_queue_rejects_invalid_studio_fields(patch):
    with pytest.raises(QueueError):
        validate_snapshot({'prompt': 'x', **patch})


@pytest.mark.parametrize('failure',['before_headers','after_chunk','send_cancel','store_error','close_error'])
def test_p1_7_chat_cleans_all_resources(studio_env,monkeypatch,failure):
    import asyncio,anyio
    panel,_=studio_env;service=panel.STUDIO;closed=[]
    conversation=service.store.upsert('conversations',{'title':'cleanup','messages':[]})
    selected=node(service.store)
    def reserve(requirements,ident,node_id=None):
        service.node_jobs[ident]=selected['id'];return 'https://gpu.example',{},selected
    monkeypatch.setattr(service,'reserve_gateway',reserve)
    original=httpx.AsyncClient
    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n'
            await anyio.sleep_forever()
        async def aclose(self):
            closed.append('response')
            if failure=='close_error':raise httpx.ReadError('close failure')
    class Client(original):
        async def send(self,*args,**kwargs):
            if failure=='send_cancel':raise asyncio.CancelledError()
            return await super().send(*args,**kwargs)
        async def aclose(self):closed.append('client');await super().aclose()
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:Client(transport=httpx.MockTransport(lambda req:httpx.Response(200,stream=Stream())),**kw))
    if failure=='store_error':
        def broken(*args,**kwargs):raise RuntimeError('store failure')
        monkeypatch.setattr(service.store,'upsert',broken)
    async def exercise():
        try:
            response=await service.chat(None,{'messages':[{'role':'user','content':'hello'}],'model':'test','stream':True,'node_id':selected['id'],'conversation_id':conversation['id']})
            async def receive():await anyio.sleep_forever()
            async def send(message):
                if failure=='before_headers' and message['type']=='http.response.start':raise asyncio.CancelledError()
                if message['type']=='http.response.body' and message.get('body'):raise asyncio.CancelledError()
            await response({'type':'http','asgi':{'spec_version':'2.4'}},receive,send)
        except (asyncio.CancelledError,RuntimeError):pass
        assert service.llm_active==0
        assert service.active_modes=={} and service.node_jobs=={}
        assert 'client' in closed
        assert failure=='send_cancel' or 'response' in closed
    asyncio.run(exercise())


def test_p1_8_restore_conflict_and_secret_lifecycle(studio_env,monkeypatch):
    import hashlib
    from PIL import Image
    panel,client=studio_env;service=panel.STUDIO
    n=node(service.store)
    channel=service.store.upsert('notifications',{'name':'safe fixture','type':'webhook','url':'https://fixture.invalid/never-send','enabled':True})
    snapshot=service.backup()
    assert next(row for row in snapshot['records'] if row['id']==channel['id'])['value']['enabled'] is False
    assert client.post('/api/studio/backup',json=snapshot).status_code==200
    assert service.store.private('nodes',n['id'])=={} and service.store.private('notifications',channel['id'])=={}
    monkeypatch.setattr(service.nodes,'check_change',lambda node,*args:(_ for _ in ()).throw(StudioError(409,'owned runtime')))
    assert client.post('/api/studio/backup',json=snapshot).status_code==409


def test_p1_8_restore_clears_only_overwritten_secrets(studio_env):
    panel, client = studio_env
    service = panel.STUDIO
    included = node(service.store, name='included')
    snapshot = service.backup()
    retained = node(service.store, name='retained')
    channel = service.store.upsert('notifications', {
        'name': 'retained', 'type': 'webhook', 'url': 'https://fixture.invalid/never-send'})
    retained_node_secret = service.store.private('nodes', retained['id'])
    retained_channel_secret = service.store.private('notifications', channel['id'])
    assert client.post('/api/studio/backup', json=snapshot).status_code == 200
    assert service.store.private('nodes', included['id']) == {}
    assert service.store.private('nodes', retained['id']) == retained_node_secret
    assert service.store.private('notifications', channel['id']) == retained_channel_secret


def test_p1_8_cross_provider_name_collision_is_atomic(studio_env):
    import hashlib
    from PIL import Image
    panel,client=studio_env;name='koma_1_aaaaaaaa.png';files=[];payloads={}
    for provider,color in [('kaggle','red'),('colab','blue')]:
        image=io.BytesIO();Image.new('RGB',(2,2),color).save(image,format='PNG');payload=image.getvalue();path='media/'+provider+'/'+name
        files.append({'path':path,'provider':provider,'name':name,'size':len(payload),'sha256':hashlib.sha256(payload).hexdigest()});payloads[path]=payload
    archive=io.BytesIO()
    with zipfile.ZipFile(archive,'w') as output:
        output.writestr('manifest.json',json.dumps({'version':1,'records':[],'archive_version':1,'media_included':True,'media_files':files}))
        for path,payload in payloads.items():output.writestr(path,payload)
    assert client.post('/api/studio/backup/archive',content=archive.getvalue(),headers={'Content-Type':'application/zip'}).status_code==409
    assert not (panel.IMAGE_CACHE.path/name).exists()


@pytest.mark.parametrize('stream', [False, True])
def test_multimodal_chat_persistence_and_mmproj_settings(studio_env, monkeypatch, stream):
    panel, client = studio_env
    monkeypatch.setitem(panel.STATE, 'url', 'http://gpu.example')
    img = 'data:image/png;base64,iVBORw0KGgo='
    parts = [{'type': 'image_url', 'image_url': {'url': img}}, {'type': 'text', 'text': '看图说话'}]

    # Reject non-base64 / external image_url values (SSRF boundary).
    bad = client.post('/api/studio/chat', json={'messages': [{'role': 'user', 'content': [{'type': 'image_url', 'image_url': {'url': 'https://evil.invalid/a.png'}}]}]})
    assert bad.status_code == 400

    ident = client.post('/api/studio/conversations', json={'title': '识图', 'messages': []}).json()['item']['id']
    original = httpx.AsyncClient

    def handler(request):
        payload = json.loads(request.content)
        assert payload['messages'][0]['content'] == parts
        if stream:
            return httpx.Response(200, headers={'content-type': 'text/event-stream'}, content='data: {"choices":[{"delta":{"content":"看到猫"}}]}\n\ndata: [DONE]\n\n'.encode('utf-8'))
        return httpx.Response(200, json={'choices': [{'message': {'role': 'assistant', 'content': '看到猫'}}]})

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: original(transport=httpx.MockTransport(handler)))
    res = client.post('/api/studio/chat', json={'conversation_id': ident, 'messages': [{'role': 'user', 'content': parts}], 'stream': stream})
    assert res.status_code == 200, res.text
    assert '看到猫' in res.text
    saved = client.get('/api/studio/conversations/' + ident).json()['item']
    assert saved['messages'][0]['content'] == parts and saved['messages'][1]['content'] == '看到猫'

    # Actionable missing mmproj error translation from upstream gateway.
    monkeypatch.setattr(httpx, 'AsyncClient', lambda *args, **kwargs: original(transport=httpx.MockTransport(
        lambda request: httpx.Response(400, json={'error': {'message': 'image input is not supported without --mmproj'}})
    )))
    no_vision = client.post('/api/studio/chat', json={'messages': [{'role': 'user', 'content': parts}], 'stream': True})
    assert no_vision.status_code == 400 and 'mmproj' in no_vision.json()['error']

    # mmproj settings forward when configured and strip when never configured; force-clear when previously set.
    calls = []
    mock_sync(monkeypatch, lambda request: (calls.append(json.loads(request.content)), httpx.Response(200, json={'ok': True}))[1])
    assert client.put('/api/studio/settings', json={'llm': {'repo': 'owner/vl', 'filename': 'q4.gguf', 'sha256': 'a' * 64}}).status_code == 200
    assert client.post('/api/studio/llm/start', json={}).status_code == 200
    assert 'mmproj_filename' not in calls[-2]
    assert client.put('/api/studio/settings', json={'llm': {'mmproj_filename': 'mmproj-f16.gguf', 'mmproj_sha256': 'b' * 64}}).status_code == 200
    assert client.post('/api/studio/llm/start', json={}).status_code == 200
    assert calls[-2]['mmproj_filename'] == 'mmproj-f16.gguf' and calls[-2]['mmproj_sha256'] == 'b' * 64
    assert client.post('/api/studio/llm/switch', json={'llm': {'repo': 'owner/vl', 'filename': 'q4.gguf', 'sha256': 'a' * 64, 'mmproj_filename': '', 'mmproj_sha256': ''}}).status_code == 200
    assert calls[-1]['mmproj_filename'] == ''


def test_node_client_config_and_v1_models_include_online_amd_llm(studio_env, monkeypatch):
    panel, client = studio_env
    created = client.post('/api/studio/nodes', json={
        'name': 'AMD LLM',
        'provider': 'amd',
        'instance_type': 'gpu',
        'url': 'https://amd-test.example',
        'api_key': 'amd-secret-key-1234',
        'capabilities': ['llm'],
        'deploy_profile': 'llm-only',
        'vram_gb': 48,
        'enabled': True,
    })
    assert created.status_code == 200, created.text
    item = created.json()['item']
    assert 'amd-secret-key-1234' not in created.text
    assert 'amd-secret-key-1234' not in client.get('/api/studio/nodes').text

    def handler(request):
        if request.url.path == '/v1/models':
            return httpx.Response(200, json={'data': [{'id': 'qwen4-35b'}]})
        return httpx.Response(200, json={
            'status': 'ok',
            'llm_ready': True,
            'loaded_llm': 'qwen4-35b-q5',
            'vram_total_gb': 48.0,
            'capabilities': ['llm'],
        })

    mock_sync(monkeypatch, handler)
    assert client.post(f"/api/studio/nodes/{item['id']}/health", json={}).status_code == 200

    # Cross-origin POST is rejected
    bad_origin = client.post(
        f"/api/studio/nodes/{item['id']}/client-config",
        json={},
        headers={'Origin': 'https://evil.example'},
    )
    assert bad_origin.status_code == 403

    cfg_res = client.post(f"/api/studio/nodes/{item['id']}/client-config", json={})
    assert cfg_res.status_code == 200, cfg_res.text
    cfg = cfg_res.json()
    assert cfg['direct_base_url'] == 'https://amd-test.example/v1'
    assert cfg['direct_api_key'] == 'amd-secret-key-1234'
    assert cfg['model'] == 'qwen4-35b-q5'
    assert cfg['online'] is True

    # Unified panel client-api returns KOMA_API_KEY and pool models
    monkeypatch.setattr(panel, 'KOMA_API_KEY', 'panel-client-secret-99')
    panel_cfg = client.post('/api/studio/client-api', json={})
    assert panel_cfg.status_code == 200
    assert panel_cfg.json()['api_key'] == 'panel-client-secret-99'
    assert 'qwen4-35b-q5' in panel_cfg.json()['models']

    # Even with primary engine offline, GET /v1/models lists the online AMD LLM node
    monkeypatch.setitem(panel.STATE, 'url', None)
    models_res = client.get('/v1/models', headers={'Authorization': 'Bearer panel-client-secret-99'})
    assert models_res.status_code == 200, models_res.text
    ids = [m['id'] for m in models_res.json()['data']]
    assert 'qwen4-35b-q5' in ids and 'local-llm' in ids


def test_chat_completions_preserves_openai_tools_and_tool_roles(studio_env, monkeypatch):
    from llm_runtime import validate_chat
    panel, client = studio_env
    monkeypatch.setattr(panel, 'KOMA_API_KEY', 'client-tool-key')
    monkeypatch.setitem(panel.STATE, 'url', 'https://primary.example')
    captured = []
    original = httpx.AsyncClient

    def handler(request):
        body = json.loads(request.content)
        captured.append(body)
        return httpx.Response(200, json={
            'id': 'chatcmpl-1',
            'choices': [{'index': 0, 'message': {
                'role': 'assistant',
                'content': None,
                'tool_calls': [{'id': 'call_1', 'type': 'function', 'function': {'name': 'bash', 'arguments': '{"command":"ls"}'}}],
            }, 'finish_reason': 'tool_calls'}],
        })

    monkeypatch.setattr(httpx, 'AsyncClient', lambda *a, **kw: original(transport=httpx.MockTransport(handler)))
    payload = {
        'model': 'qwen3.5-35b',
        'stream': False,
        'tools': [{'type': 'function', 'function': {'name': 'bash', 'parameters': {'type': 'object'}}}],
        'tool_choice': 'auto',
        'messages': [
            {'role': 'system', 'content': 'You are a coding assistant.'},
            {'role': 'user', 'content': 'run ls'},
            {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'call_0', 'type': 'function', 'function': {'name': 'bash', 'arguments': '{}'}}]},
            {'role': 'tool', 'tool_call_id': 'call_0', 'name': 'bash', 'content': 'ok'},
        ],
    }
    assert validate_chat(payload) is payload
    res = client.post('/v1/chat/completions', json=payload, headers={'Authorization': 'Bearer client-tool-key'})
    assert res.status_code == 200, res.text
    assert len(captured) == 1
    sent = captured[0]
    assert sent['tools'] == payload['tools']
    assert sent['tool_choice'] == 'auto'
    assert sent['messages'][2]['content'] is None and sent['messages'][2]['tool_calls'][0]['id'] == 'call_0'
    assert sent['messages'][3]['role'] == 'tool' and sent['messages'][3]['tool_call_id'] == 'call_0'


def test_chat_stream_handles_ssl_error_without_asgi_crash(studio_env, monkeypatch):
    import ssl
    panel, client = studio_env
    monkeypatch.setitem(panel.STATE, 'url', 'http://gpu.example')
    Client = httpx.AsyncClient

    class FailingSSLStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b': keep-alive\n\n'
            raise ssl.SSLError('DECRYPTION_FAILED_OR_BAD_RECORD_MAC')

        async def aclose(self):
            pass

    monkeypatch.setattr(
        httpx,
        'AsyncClient',
        lambda **kw: Client(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(
                    200,
                    headers={'content-type': 'text/event-stream'},
                    stream=FailingSSLStream(),
                )
            ),
            **kw,
        ),
    )
    res = client.post(
        '/api/studio/chat',
        json={'messages': [{'role': 'user', 'content': 'hi'}], 'stream': True},
    )
    assert res.status_code == 200
    assert 'event: error' in res.text
    assert 'LLM stream interrupted' in res.text
    assert panel.STUDIO.llm_active == 0


def test_chat_retries_and_resets_pool_on_initial_ssl_error(studio_env, monkeypatch):
    import ssl
    import panel.studio as studio_mod
    panel, client = studio_env
    monkeypatch.setitem(panel.STATE, 'url', 'http://gpu.example')
    attempts = []

    class FakePooledClient:
        def __init__(self, fail_first):
            self.fail_first = fail_first
            self.is_closed = False

        def build_request(self, method, url, **kwargs):
            return httpx.Request(method, url, **kwargs)

        async def send(self, request, stream=False):
            attempts.append(self.fail_first)
            if self.fail_first:
                raise ssl.SSLError('DECRYPTION_FAILED_OR_BAD_RECORD_MAC')
            return httpx.Response(
                200,
                headers={'content-type': 'application/json'},
                json={'choices': [{'message': {'role': 'assistant', 'content': 'ok'}}]},
            )

        async def aclose(self):
            self.is_closed = True

    first_client = FakePooledClient(fail_first=True)
    second_client = FakePooledClient(fail_first=False)
    created = iter([first_client, second_client])

    def fake_ctor(**kw):
        return next(created)

    monkeypatch.setattr(studio_mod, '_REAL_ASYNC_CLIENT', fake_ctor)
    monkeypatch.setattr(httpx, 'AsyncClient', fake_ctor)
    res = client.post(
        '/api/studio/chat',
        json={'messages': [{'role': 'user', 'content': 'hi'}], 'stream': False},
    )
    assert res.status_code == 200, res.text
    assert res.json()['choices'][0]['message']['content'] == 'ok'
    assert attempts == [True, False]
    assert first_client.is_closed
    assert panel.STUDIO._chat_http_pool is not None and panel.STUDIO._chat_http_pool[1] is second_client


def test_apply_node_region_source_routes_domestic_and_overseas_nodes():
    from panel.studio import apply_node_region_source

    assert apply_node_region_source({'repo': 'org/m'}, 'colab')['source'] == 'huggingface'
    assert apply_node_region_source({'repo': 'org/m'}, 'kaggle')['source'] == 'huggingface'
    assert apply_node_region_source({'repo': 'org/m'}, 'amd')['source'] == 'hf-mirror'
    assert apply_node_region_source({'repo': 'org/m'}, 'modelscope')['source'] == 'hf-mirror'
    # Never route private token requests through third-party mirrors.
    assert apply_node_region_source({'repo': 'org/m', 'token': 'hf_secret'}, 'amd')['source'] == 'huggingface'
    # Direct URLs automatically rewrite between huggingface.co and hf-mirror.com by node region.
    assert apply_node_region_source(
        {'source': 'url', 'url': 'https://huggingface.co/org/m/resolve/main/a.safetensors'},
        'amd',
    )['url'] == 'https://hf-mirror.com/org/m/resolve/main/a.safetensors'
    assert apply_node_region_source(
        {'source': 'url', 'url': 'https://hf-mirror.com/org/m/resolve/main/a.safetensors'},
        'colab',
    )['url'] == 'https://huggingface.co/org/m/resolve/main/a.safetensors'
    # Private token URLs stay on official huggingface.co even for domestic nodes.
    assert apply_node_region_source(
        {'source': 'url', 'url': 'https://huggingface.co/org/m/resolve/main/a.safetensors', 'token': 'hf_secret'},
        'amd',
    )['url'] == 'https://huggingface.co/org/m/resolve/main/a.safetensors'


def test_extract_probe_hardware_and_cuda_arch_details(monkeypatch):
    monkeypatch.setenv('KOMA_API_KEY', 'test-key-for-probe')
    import koma_api
    from panel.studio import _extract_probe_hardware

    t4_arch = koma_api._cuda_arch_details('7.5')
    assert t4_arch['gpu_arch'] == 'Turing (sm_75)'
    assert t4_arch['fp16_supported'] is True
    assert t4_arch['int8_supported'] is True
    assert t4_arch['bf16_supported'] is False
    assert t4_arch['fp8_supported'] is False

    l4_arch = koma_api._cuda_arch_details('8.9')
    assert l4_arch['gpu_arch'] == 'Ada Lovelace (sm_89)'
    assert l4_arch['bf16_supported'] is True
    assert l4_arch['fp8_supported'] is True

    hw = _extract_probe_hardware({
        **t4_arch,
        'cpu_cores': 2,
        'ram_free_gb': 10.4,
        'ram_total_gb': 12.67,
        'driver_version': '550.54.15',
    }, 'colab')
    assert hw['cpu_cores'] == 2
    assert hw['ram_free_gb'] == 10.4
    assert hw['gpu_arch'] == 'Turing (sm_75)'
    assert hw['bf16_supported'] is False
    assert hw['region'] == 'overseas'
    assert hw['recommended_source'] == 'huggingface'

    amd_hw = _extract_probe_hardware({'gpu_arch': 'RDNA 3 (gfx1100)'}, 'amd')
    assert amd_hw['region'] == 'domestic'
    assert amd_hw['recommended_source'] == 'hf-mirror'


def test_workflow_call_retries_transient_ssl_eof(studio_env, monkeypatch):
    panel, _ = studio_env
    attempts = []

    class FlakyClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method, target, **kwargs):
            attempts.append((method, target))
            if len(attempts) == 1:
                raise httpx.ConnectError('[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol')
            return httpx.Response(200, json={'ok': True, 'active': 'demo'})

    monkeypatch.setattr(panel.httpx, 'Client', FlakyClient)
    monkeypatch.setattr(panel.time, 'sleep', lambda _: None)
    data = panel._workflow_call('https://demo.trycloudflare.com', 'GET', 'workflow')
    assert data == {'ok': True, 'active': 'demo'}
    assert len(attempts) == 2


def test_koma_api_build_workflow_auto_falls_back_to_installed_checkpoint(tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setenv('KOMA_API_KEY', 'test-key-for-fallback')
    import koma_api

    ckpt_dir = tmp_path / 'models' / 'checkpoints'
    ckpt_dir.mkdir(parents=True)
    (ckpt_dir / 'Illustrious-XL-v2.0.safetensors').write_bytes(b'fake-ckpt')
    monkeypatch.setattr(koma_api, 'MODEL_CACHE', SimpleNamespace(comfy_root=tmp_path), raising=False)

    wf = koma_api.build_workflow('a scenic sunset', '', 1024, 1024, 8, 1.0, 42)
    assert wf['1']['class_type'] == 'CheckpointLoaderSimple'
    assert wf['1']['inputs']['ckpt_name'] == 'Illustrious-XL-v2.0.safetensors'
    assert wf['7']['inputs']['steps'] == 24
    assert wf['7']['inputs']['cfg'] == 6.5
