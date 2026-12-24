"""Tests for VPS probe metrics, async node model downloads, and Google Drive model browser."""
from __future__ import annotations

import asyncio
import hashlib
import json
import urllib.parse

from fastapi.testclient import TestClient
import httpx
import pytest

import model_cache
from panel.colab_oauth import (
    ColabOAuthError,
    DRIVE_READONLY_SCOPE,
    PUBLIC_SCOPES,
    classify_drive_model,
    list_drive_models,
)
from panel.engine_setup import EngineSetupStore
from test_regressions import services  # noqa: F401


def _authed_client(panel) -> TestClient:
    client = TestClient(panel.app, headers={'Origin': 'http://testserver'})
    client.cookies.set('koma_session', panel.make_session_token())
    return client


def test_download_spec_supports_hf_mirror_modelscope_url_and_gdrive():
    hf = model_cache.resolve_download_spec({
        'source': 'huggingface', 'repo': 'org/model', 'filename': 'sub/a.safetensors', 'target_dir': 'loras',
    })
    assert hf['url'] == 'https://huggingface.co/org/model/resolve/main/sub/a.safetensors'
    assert hf['target'] == 'loras/a.safetensors'

    mirror = model_cache.resolve_download_spec({
        'source': 'hf-mirror', 'repo': 'org/model', 'filename': 'b.gguf', 'target_dir': 'diffusion_models',
    })
    assert mirror['url'] == 'https://hf-mirror.com/org/model/resolve/main/b.gguf'
    assert mirror['target'] == 'diffusion_models/b.gguf'

    ms = model_cache.resolve_download_spec({
        'source': 'modelscope', 'repo': 'AI-ModelScope/Flux', 'filename': 'flux.safetensors', 'target_dir': 'checkpoints',
    })
    assert ms['url'] == 'https://modelscope.cn/models/AI-ModelScope/Flux/resolve/master/flux.safetensors'
    assert ms['target'] == 'checkpoints/flux.safetensors'

    direct = model_cache.resolve_download_spec({
        'source': 'url', 'url': 'https://cdn.example.com/weights/my_vae.safetensors', 'target_dir': 'vae',
    })
    assert direct['basename'] == 'my_vae.safetensors'
    assert direct['target'] == 'vae/my_vae.safetensors'

    llm = model_cache.resolve_download_spec({
        'source': 'hf-mirror', 'repo': 'org/llm', 'filename': 'qwen.gguf', 'target_dir': 'llm',
    })
    assert llm['target'] == ''

    with pytest.raises(model_cache.CacheError):
        model_cache.resolve_download_spec({
            'source': 'gdrive', 'url': 'https://evil.example/drive/v3/files/123?alt=media', 'filename': 'a.safetensors',
        })


def test_hf_endpoint_env_only_applies_to_implicit_hf_source(monkeypatch):
    monkeypatch.setenv('HF_ENDPOINT', 'https://hf-mirror.com')
    implicit = model_cache.resolve_download_spec({
        'source': 'hf', 'repo': 'org/model', 'filename': 'a.safetensors', 'target_dir': 'loras',
    })
    assert implicit['url'] == 'https://hf-mirror.com/org/model/resolve/main/a.safetensors'
    explicit_official = model_cache.resolve_download_spec({
        'source': 'huggingface', 'repo': 'org/model', 'filename': 'a.safetensors', 'target_dir': 'loras',
    })
    assert explicit_official['url'] == 'https://huggingface.co/org/model/resolve/main/a.safetensors'
    monkeypatch.delenv('HF_ENDPOINT', raising=False)
    overseas = model_cache.resolve_download_spec({
        'source': 'hf', 'repo': 'org/model', 'filename': 'a.safetensors', 'target_dir': 'loras',
    })
    assert overseas['url'] == 'https://huggingface.co/org/model/resolve/main/a.safetensors'


def test_async_model_download_tracks_progress_links_comfy_and_redacts_token(tmp_path, monkeypatch):
    payload = b'safetensors-dummy-model-bytes' * 64
    expected_sha = hashlib.sha256(payload).hexdigest()
    captured_headers = {}

    cache = model_cache.ModelCache(tmp_path / 'cache')
    cache.comfy_root = tmp_path / 'ComfyUI'
    monkeypatch.setattr(model_cache, 'public_https', lambda url: url)

    def handler(request: httpx.Request):
        captured_headers.update(dict(request.headers))
        return httpx.Response(200, headers={'Content-Length': str(len(payload))}, content=payload)

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(handler), **kw))

    async def run():
        started = cache.start_download({
            'source': 'hf-mirror',
            'repo': 'demo/loras',
            'filename': 'style/demo_lora.safetensors',
            'target_dir': 'loras',
            'token': 'super-secret-token-value',
        })
        assert started['ok'] is True
        task_id = started['task']['id']
        await cache._download_tasks[task_id]
        listing = cache.list_downloads()
        return task_id, listing

    task_id, listing = asyncio.run(run())
    task = next(item for item in listing['items'] if item['id'] == task_id)
    assert task['status'] == 'done'
    assert task['percent'] == 100.0
    assert task['downloaded_bytes'] == len(payload)
    assert task['sha256'] == expected_sha
    assert 'super-secret-token-value' not in json.dumps(task)
    assert captured_headers.get('authorization') == 'Bearer super-secret-token-value'
    assert (cache.root / 'demo_lora.safetensors').read_bytes() == payload
    linked = cache.comfy_root / 'models' / 'loras' / 'demo_lora.safetensors'
    assert linked.exists()
    assert linked.read_bytes() == payload


def test_gateway_probe_endpoint_returns_system_vram_and_queue_metrics(services, monkeypatch):
    gateway, _ = services
    original = httpx.AsyncClient

    def handler(request: httpx.Request):
        if request.url.path.endswith('/system_stats'):
            return httpx.Response(200, json={'devices': [{
                'type': 'cuda', 'name': 'AMD Radeon PRO W7900D',
                'vram_total': 48 * 1024**3, 'vram_free': 36 * 1024**3,
            }]})
        if request.url.path.endswith('/queue'):
            return httpx.Response(200, json={'queue_running': [['a']], 'queue_pending': [['b'], ['c']]})
        return httpx.Response(200, json={})

    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    client = TestClient(gateway.app)
    res = client.get('/probe')
    assert res.status_code == 200
    data = res.json()
    assert data['gpu_name'] == 'AMD Radeon PRO W7900D'
    assert data['vram_total_gb'] == 48.0
    assert data['vram_used_gb'] == 12.0
    assert data['queue_running'] == 1
    assert data['queue_pending'] == 2
    assert 'disk_free_gb' in data and 'disk_total_gb' in data


def test_panel_probe_endpoint_records_latency_and_metrics(services, monkeypatch):
    _, panel = services
    client = _authed_client(panel)

    created = client.post('/api/studio/nodes', json={
        'name': 'AMD W7900D',
        'provider': 'amd',
        'instance_type': 'gpu',
        'url': 'https://rc-demo.radeon.firstdg.ai',
        'api_key': 'secret-node-key-1234567890',
        'capabilities': ['image', 'video'],
        'vram_gb': 48,
    })
    assert created.status_code == 200
    node_id = created.json()['item']['id']

    original_client = httpx.Client

    def fake_handler(request: httpx.Request):
        if request.url.path == '/v1/models':
            return httpx.Response(200, json={'data': [{'id': 'moss-image'}]})
        assert request.url.path == '/health'
        return httpx.Response(200, json={
            'status': 'ok',
            'comfy_ready': True,
            'capabilities': ['image', 'video'],
            'gpu_name': 'Radeon PRO W7900D',
            'vram_total_gb': 47.98,
            'vram_used_gb': 10.5,
            'cpu_percent': 23.4,
            'ram_used_gb': 14.2,
            'ram_total_gb': 55.0,
            'disk_free_gb': 120.5,
            'disk_total_gb': 200.0,
            'queue_running': 1,
            'queue_pending': 0,
            'cached_models': ['demo.safetensors'],
        })

    monkeypatch.setattr(httpx, 'Client', lambda **kw: original_client(transport=httpx.MockTransport(fake_handler), **kw))

    res = client.post('/api/studio/probe', json={})
    assert res.status_code == 200
    body = res.json()
    assert body['ok'] is True
    assert body['primary']['id'] == 'primary'
    probed = next(n for n in body['nodes'] if n['id'] == node_id)
    h = probed['health']
    assert h['online'] is True
    assert h['auth_status'] == 'verified'
    assert h['latency_ms'] >= 0
    assert h['gpu_name'] == 'Radeon PRO W7900D'
    assert h['vram_used_gb'] == 10.5
    assert h['vram_total_gb'] == 47.98
    assert h['cpu_percent'] == 23.4
    assert h['ram_used_gb'] == 14.2
    assert h['disk_free_gb'] == 120.5
    assert h['queue_running'] == 1


def test_google_drive_scope_classification_and_listing():
    # Default PUBLIC_SCOPES must NOT include restricted drive.readonly (Google blocks colab-cli client).
    assert DRIVE_READONLY_SCOPE not in PUBLIC_SCOPES
    assert 'https://www.googleapis.com/auth/drive.file' in PUBLIC_SCOPES
    assert classify_drive_model('anime_style.safetensors') == {
        'category': 'lora', 'category_label': 'LoRA', 'default_target_dir': 'loras',
    }
    assert classify_drive_model('flux1-dev-Q4_K_S.GGUF') == {
        'category': 'gguf', 'category_label': '模型（GGUF）', 'default_target_dir': 'diffusion_models',
    }
    assert classify_drive_model('notes.txt') is None

    creds = {'client_id': 'cid', 'client_secret': 'csec', 'refresh_token': '1//ref'}
    captured = {}

    def fake_post(url, data):
        return 200, {'access_token': 'ya29.fake-token'}

    def fake_get(url, headers):
        captured['url'] = url
        captured['auth'] = headers.get('Authorization')
        return 200, {
            'files': [
                {'id': 'file_lora_1', 'name': 'character_v2.safetensors', 'size': '157286400', 'modifiedTime': '2026-12-01T10:00:00Z'},
                {'id': 'file_gguf_1', 'name': 'qwen_q4.gguf', 'size': '4294967296', 'modifiedTime': '2026-12-02T10:00:00Z'},
                {'id': 'file_ignored', 'name': 'readme.md', 'size': '1024'},
            ]
        }

    result = list_drive_models(creds, query='qwen', http_post=fake_post, http_get=fake_get)
    assert captured['auth'] == 'Bearer ya29.fake-token'
    parsed_qs = urllib.parse.parse_qs(urllib.parse.urlsplit(captured['url']).query)
    assert "name contains 'qwen'" in parsed_qs['q'][0]
    assert result['summary'] == {'total': 2, 'lora': 1, 'gguf': 1}
    assert [item['category'] for item in result['items']] == ['lora', 'gguf']

    # Insufficient scope returns actionable 403 error
    def fake_get_403(url, headers):
        return 403, {'error': {'message': 'Request had insufficient authentication scopes.'}}

    with pytest.raises(ColabOAuthError) as exc:
        list_drive_models(creds, http_post=fake_post, http_get=fake_get_403)
    assert exc.value.status == 403
    assert 'drive.readonly' in exc.value.message


def test_panel_drive_models_route_handles_unconfigured_and_dispatch(services, monkeypatch, tmp_path):
    _, panel = services
    store = EngineSetupStore(tmp_path)
    monkeypatch.setattr(panel, 'ENGINE_SETUP', store)
    client = _authed_client(panel)

    # Unconfigured returns authorized=False gracefully so UI shows inline OAuth wizard
    empty = client.get('/api/studio/drive/models')
    assert empty.status_code == 200
    assert empty.json()['authorized'] is False
    assert empty.json()['items'] == []

    # Save an account and verify dispatch sends ephemeral token to node's /cache/download
    store.upsert_colab_account({
        'type': 'authorized_user',
        'client_id': 'cid',
        'client_secret': 'csec',
        'refresh_token': '1//ref',
    }, label='Test Drive Account')

    created = client.post('/api/studio/nodes', json={
        'name': 'AMD Node',
        'provider': 'amd',
        'instance_type': 'gpu',
        'url': 'https://rc-drive.radeon.firstdg.ai',
        'api_key': 'secret-node-key-1234567890',
        'capabilities': ['image', 'video'],
        'vram_gb': 48,
    })
    node_id = created.json()['item']['id']

    dispatched = {}
    import panel.colab_oauth as colab_oauth_mod
    monkeypatch.setattr(colab_oauth_mod, 'refresh_access_token', lambda creds: 'ya29.ephemeral-drive-token')

    original_client = httpx.Client

    def fake_node_handler(request: httpx.Request):
        dispatched['path'] = request.url.path
        dispatched['body'] = json.loads(request.content.decode('utf-8'))
        return httpx.Response(200, json={'ok': True, 'task': {'id': 'dl_test1', 'status': 'queued'}})

    monkeypatch.setattr(httpx, 'Client', lambda **kw: original_client(transport=httpx.MockTransport(fake_node_handler), **kw))

    res = client.post('/api/studio/drive/dispatch', json={
        'file_id': '1AbCdEfGhIjKlMnOp',
        'filename': 'anime_lora.safetensors',
        'target_dir': 'loras',
        'node_id': node_id,
    })
    assert res.status_code == 200
    assert dispatched['path'] == '/cache/download'
    assert dispatched['body']['source'] == 'gdrive'
    assert dispatched['body']['url'] == 'https://www.googleapis.com/drive/v3/files/1AbCdEfGhIjKlMnOp?alt=media'
    assert dispatched['body']['target_dir'] == 'loras'
    assert dispatched['body']['token'] == 'ya29.ephemeral-drive-token'

    # Public Google Drive share link mode works without restricted OAuth scopes
    dispatched.clear()
    link_res = client.post('/api/studio/drive/dispatch', json={
        'mode': 'public_link',
        'file_id': 'https://drive.google.com/file/d/1ZxYvWuTsRqPoNmLk/view?usp=sharing',
        'filename': 'flux_q4.gguf',
        'target_dir': 'diffusion_models',
        'node_id': node_id,
    })
    assert link_res.status_code == 200
    assert dispatched['body']['source'] == 'url'
    assert dispatched['body']['url'] == 'https://drive.usercontent.google.com/download?id=1ZxYvWuTsRqPoNmLk&export=download&confirm=t'
    assert dispatched['body']['target_dir'] == 'diffusion_models'


def test_multi_platform_coexistence_routes_image_to_amd_and_llm_to_modelscope(services, monkeypatch):
    _, panel = services
    client = _authed_client(panel)

    amd_res = client.post('/api/studio/nodes', json={
        'name': 'AMD W7900D 生图机',
        'provider': 'amd',
        'instance_type': 'gpu',
        'url': 'https://rc-amd-draw.radeon.firstdg.ai',
        'api_key': 'amd-secret-key-1234567890',
        'capabilities': ['image', 'video'],
        'vram_gb': 48,
    })
    ms_res = client.post('/api/studio/nodes', json={
        'name': '魔搭 LLM 副驾驶',
        'provider': 'modelscope',
        'instance_type': 'gpu',
        'url': 'https://ms-llm.example.com',
        'api_key': 'ms-secret-key-1234567890',
        'capabilities': ['llm'],
        'vram_gb': 24,
    })
    assert amd_res.status_code == 200 and ms_res.status_code == 200
    amd_id = amd_res.json()['item']['id']
    ms_id = ms_res.json()['item']['id']

    # Mark both online simultaneously
    original_client = httpx.Client

    def fake_health(request: httpx.Request):
        if request.url.path == '/v1/models':
            return httpx.Response(200, json={'data': [{'id': 'test-model'}]})
        host = request.url.host
        if 'radeon.firstdg.ai' in host:
            return httpx.Response(200, json={'status': 'ok', 'comfy_ready': True, 'capabilities': ['image', 'video'], 'vram_total_gb': 48})
        return httpx.Response(200, json={'status': 'ok', 'llm_ready': True, 'capabilities': ['llm'], 'vram_total_gb': 24})

    monkeypatch.setattr(httpx, 'Client', lambda **kw: original_client(transport=httpx.MockTransport(fake_health), **kw))
    assert client.post('/api/studio/probe', json={}).status_code == 200

    # Image routing selects AMD node; explicit node_id selects target cleanly
    picked_img = panel.STUDIO.select_node({'mode': 'image', 'node_id': amd_id}, node_id=amd_id)
    assert picked_img['id'] == amd_id
    picked_llm = panel.STUDIO.select_node({'mode': 'llm', 'needs_llm': True, 'node_id': ms_id}, node_id=ms_id)
    assert picked_llm['id'] == ms_id

    # Explicit primary bypasses pool
    assert panel.STUDIO.uses_pool({'route_requirements': {'node_id': 'primary', 'mode': 'image'}}) is False
    assert panel.STUDIO.uses_pool({'route_requirements': {'node_id': amd_id, 'mode': 'image'}}) is True
