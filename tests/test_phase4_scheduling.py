"""Phase 4 (v2.3) tests: Colab multi-account vault, High-RAM/VRAM/auto-queue, persistent queue, dual-port & /comfy/ proxy."""
from __future__ import annotations

import asyncio
import base64
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import httpx
import pytest

from colab import manager
from panel.colab_oauth import ColabOAuthFlowStore, extract_email_from_id_token
from panel.engine_setup import EngineSetupStore
from panel.queue_store import QueueStore
from test_regressions import services  # noqa: F401


def _authed_client(panel) -> TestClient:
    client = TestClient(panel.app)
    client.cookies.set('koma_session', panel.make_session_token())
    return client


def _make_fake_id_token(email: str) -> str:
    hdr = base64.urlsafe_b64encode(b'{"alg":"RS256"}').rstrip(b'=').decode()
    pay = base64.urlsafe_b64encode(json.dumps({'email': email}).encode()).rstrip(b'=').decode()
    return f'{hdr}.{pay}.sig'


def _creds(tag: str) -> dict[str, str]:
    return {
        'type': 'authorized_user',
        'client_id': f'cid-{tag}.apps.googleusercontent.com',
        'client_secret': f'secret-{tag}-never-leak',
        'refresh_token': f'1//0g_refresh_{tag}_never_leak',
    }


def test_colab_multi_account_vault_lifecycle_and_active_guard(services, monkeypatch, tmp_path):
    _, panel = services
    store = EngineSetupStore(tmp_path)
    monkeypatch.setattr(panel, 'ENGINE_SETUP', store)
    monkeypatch.setattr(panel, 'COLAB_CONTROL', None)
    monkeypatch.setattr(panel, '_activate_colab_control', lambda: False)
    monkeypatch.delenv('KOMA_PROVIDER_LINKS', raising=False)
    monkeypatch.delenv('GOOGLE_APPLICATION_CREDENTIALS', raising=False)
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'kaggle')
    for var in ('KOMA_COLAB_ACCELERATOR', 'KOMA_COLAB_HIGH_RAM', 'KOMA_COLAB_AUTO_QUEUE', 'KOMA_COLAB_MIN_VRAM_GB', 'KOMA_DUAL_PORT'):
        monkeypatch.setenv(var, '')
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'colab')
    panel.STATE.update(phase='off')

    # Verify id_token email extraction works without external libs
    assert extract_email_from_id_token(_make_fake_id_token('artist1@example.com')) == 'artist1@example.com'
    assert extract_email_from_id_token('not-a-jwt') == ''

    # Legacy single google-authorized-user.json auto-migrates into vault
    (tmp_path / 'credentials').mkdir(parents=True, exist_ok=True)
    (tmp_path / 'credentials/google-authorized-user.json').write_text(json.dumps(_creds('legacy')), encoding='utf-8')

    client = _authed_client(panel)
    listed = client.get('/api/colab-accounts')
    assert listed.status_code == 200
    body = listed.json()
    assert len(body['accounts']) == 1
    assert body['accounts'][0]['id'] == 'default'
    assert 'never-leak' not in json.dumps(body)

    # Add second Pro account via API
    added = client.post('/api/colab-accounts', json={
        'label': 'Pro 主号',
        'email': 'pro@example.com',
        'credentials': _creds('pro'),
        'activate': True,
    })
    assert added.status_code == 200
    pro_id = added.json()['account']['id']
    assert added.json()['active_id'] == pro_id
    assert 'never-leak' not in json.dumps(added.json())

    # Active credentials file on disk must now match Pro account
    disk_creds = json.loads((tmp_path / 'credentials/google-authorized-user.json').read_text(encoding='utf-8'))
    assert disk_creds['refresh_token'] == '1//0g_refresh_pro_never_leak'

    # Export specific non-active account by account_id (requires exact panel password)
    exp_legacy = client.post('/api/colab-oauth/export', json={'password': 'regression-password', 'account_id': 'default'})
    assert exp_legacy.status_code == 200
    assert exp_legacy.json()['refresh_token'] == '1//0g_refresh_legacy_never_leak'

    # Rename Pro account
    renamed = client.patch(f'/api/colab-accounts/{pro_id}', json={'label': 'A100 专属号'})
    assert renamed.status_code == 200
    assert renamed.json()['account']['label'] == 'A100 专属号'

    # Block switching active account while Colab GPU is live
    monkeypatch.setattr(panel, 'COLAB_CONTROL', SimpleNamespace(stop_worker=lambda: None))
    panel.STATE.update(phase='ready')
    blocked = client.post('/api/colab-accounts/default/activate', json={})
    assert blocked.status_code == 409

    # Allow switch once GPU is off, then delete the old account
    panel.STATE.update(phase='off')
    switched = client.post('/api/colab-accounts/default/activate', json={})
    assert switched.status_code == 200
    assert switched.json()['active_id'] == 'default'
    disk_creds2 = json.loads((tmp_path / 'credentials/google-authorized-user.json').read_text(encoding='utf-8'))
    assert disk_creds2['refresh_token'] == '1//0g_refresh_legacy_never_leak'

    deleted = client.delete(f'/api/colab-accounts/{pro_id}')
    assert deleted.status_code == 200
    assert len(deleted.json()['accounts']) == 1


def test_engine_setup_persists_high_ram_auto_queue_min_vram_and_dual_port(services, monkeypatch, tmp_path):
    _, panel = services
    store = EngineSetupStore(tmp_path)
    monkeypatch.setattr(panel, 'ENGINE_SETUP', store)
    monkeypatch.setattr(panel, 'COLAB_CONTROL', None)
    monkeypatch.setattr(panel, '_activate_colab_control', lambda: False)
    monkeypatch.delenv('KOMA_PROVIDER_LINKS', raising=False)
    monkeypatch.delenv('GOOGLE_APPLICATION_CREDENTIALS', raising=False)
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'kaggle')
    for var in ('KOMA_COLAB_ACCELERATOR', 'KOMA_COLAB_HIGH_RAM', 'KOMA_COLAB_AUTO_QUEUE', 'KOMA_COLAB_MIN_VRAM_GB', 'KOMA_DUAL_PORT'):
        monkeypatch.setenv(var, '')
        monkeypatch.delenv(var, raising=False)

    client = _authed_client(panel)
    res = client.put('/api/engine-setup', json={
        'runtime_provider': 'colab',
        'colab_accelerator': 'H100',
        'colab_high_ram': True,
        'colab_auto_queue': True,
        'colab_min_vram_gb': 40,
        'colab_dual_port': True,
    })
    assert res.status_code == 200
    colab_cfg = res.json()['setup']['colab']
    assert colab_cfg['accelerator'] == 'H100'
    assert colab_cfg['high_ram'] is True
    assert colab_cfg['auto_queue'] is True
    assert colab_cfg['min_vram_gb'] == 40
    assert colab_cfg['dual_port'] is True

    # Invalid values rejected
    assert client.put('/api/engine-setup', json={'colab_min_vram_gb': 999}).status_code == 400
    assert client.put('/api/engine-setup', json={'colab_high_ram': 'yes'}).status_code == 400
    assert client.put('/api/engine-setup', json={'colab_accelerator': 'RTX9999'}).status_code == 400


def test_colab_supervisor_min_vram_downgrade_guard_and_auto_queue(tmp_path):
    state_path = tmp_path / 'state.json'
    power_path = tmp_path / 'power.json'
    power_path.write_text(json.dumps({'desired': 'on', 'colab_request_id': 'req-1', 'startup_minutes': 30}), encoding='utf-8')

    endpoints: list[str] = []
    released: list[str] = []

    class FakeClient:
        def list_assignments(self):
            return [SimpleNamespace(endpoint=ep) for ep in endpoints]

        def unassign(self, ep):
            released.append(ep)
            if ep in endpoints:
                endpoints.remove(ep)

    class FakeStore:
        def get(self, _):
            return None

        def remove(self, _):
            pass

    # 1. Downgrade guard: requested min_vram_gb=20, Colab downgraded to T4 (15 GB) -> release immediately & auto-queue!
    def allocate_downgraded(_alloc_id):
        endpoints.append('ep-downgraded-t4')
        return SimpleNamespace(endpoint='ep-downgraded-t4', accelerator='T4')

    sup = manager.Supervisor(
        FakeClient(),
        FakeStore(),
        state_path,
        power_path,
        allocate=allocate_downgraded,
        register=MagicMock(),
        deploy=MagicMock(return_value=True),
        sleep=lambda _: None,
        reconcile=lambda _: None,
        accelerator='L4',
        high_ram=True,
        auto_queue=True,
        min_vram_gb=20.0,
    )
    sup.tick()
    assert released == ['ep-downgraded-t4']
    st = manager.read(state_path)
    assert st['phase'] == 'booting'
    assert st['queue_attempt'] == 1
    assert st['next_retry_at'] > 0
    assert '降级分配了 T4' in st['detail']
    assert sup.deploy.call_count == 0

    # 2. Auto-queue on transient capacity refusal keeps booting without marking permanent error
    state_path.unlink()
    sup2 = manager.Supervisor(
        FakeClient(),
        FakeStore(),
        state_path,
        power_path,
        allocate=MagicMock(side_effect=RuntimeError('capacity exhausted')),
        register=MagicMock(),
        deploy=MagicMock(return_value=True),
        sleep=lambda _: None,
        reconcile=lambda _: None,
        accelerator='A100',
        high_ram=True,
        auto_queue=True,
        min_vram_gb=36.0,
    )
    sup2.tick()
    st2 = manager.read(state_path)
    assert st2['phase'] == 'booting'
    assert st2['queue_attempt'] == 1
    assert '自动排队抢卡中' in st2['detail']


def test_lora_storyboard_waits_for_verified_node_and_leaves_other_nodes_free(tmp_path):
    store = QueueStore(tmp_path / 'queue.sqlite3')
    store.enqueue([{'prompt': f'shot {i}', 'route_requirements': {'node_id': target}}
                   for i, target in enumerate(['amd-1', 'amd-1', 'amd-2'])])
    limits = dict(max_running=3, federation=True, node_slots={'amd-1': 1, 'amd-2': 2})
    first = store.claim_next(**limits)
    assert first['snapshot']['prompt'] == 'shot 0'
    assert store.claim_next(**limits)['snapshot']['prompt'] == 'shot 2'
    assert store.claim_next(**limits) is None
    assert store.has_queued()
    store.mark_done(first['id'], {'name': 'shot.png'})
    assert store.claim_next(**limits)['snapshot']['prompt'] == 'shot 1'


def test_persistent_server_queue_crud_concurrency_and_restart_recovery(services, monkeypatch, tmp_path):
    _, panel = services
    qdb = tmp_path / 'queue.sqlite3'
    qstore = QueueStore(qdb)
    monkeypatch.setattr(panel, 'QUEUE_STORE', qstore)
    monkeypatch.setattr(panel, 'KOMA_API_KEY', 'bearer-token-only')

    anon = TestClient(panel.app)
    assert anon.get('/api/queue').status_code == 401
    assert anon.get('/api/queue', headers={'Authorization': 'Bearer bearer-token-only'}).status_code == 401

    client = _authed_client(panel)
    # Cross-origin blocked
    assert client.post('/api/queue', json={'prompt': 'test'}, headers={'Origin': 'https://evil.example'}).status_code == 403

    # Enqueue batch of 2 jobs
    enq = client.post('/api/queue', json={
        'items': [
            {'title': 'Shot 1', 'snapshot': {'prompt': '1girl, cherry blossoms', 'width': 832, 'height': 1216, 'steps': 8}},
            {'title': 'Shot 2', 'snapshot': {'prompt': '1girl, night rooftop', 'width': 1024, 'height': 1024, 'steps': 8}},
        ]
    })
    assert enq.status_code == 200
    created = enq.json()['items']
    assert len(created) == 2

    # Switch concurrency to 2 (dual-port)
    assert client.put('/api/queue/settings', json={'concurrency': 2}).status_code == 200
    assert client.put('/api/queue/settings', json={'concurrency': 3}).status_code == 400
    assert qstore.get_concurrency() == 2

    # Claim up to 2 concurrent jobs
    j1 = qstore.claim_next(max_running=2)
    j2 = qstore.claim_next(max_running=2)
    assert j1 is not None and j2 is not None and j1['id'] != j2['id']
    assert qstore.claim_next(max_running=2) is None

    # Cannot delete a running job directly
    assert client.delete(f"/api/queue/{j1['id']}").status_code == 409

    # Simulate restart recovery: reopen SQLite on disk and recover orphaned running jobs
    reopened = QueueStore(qdb)
    assert reopened.recover_orphaned_running() == 2
    monkeypatch.setattr(panel, 'QUEUE_STORE', reopened)
    after = client.get('/api/queue').json()
    assert after['durable'] is True
    assert after['concurrency'] == 2
    assert after['stats']['failed'] == 2

    # Retry preserves exact frozen snapshot
    retried = client.post(f"/api/queue/{j1['id']}/retry")
    assert retried.status_code == 200
    retried_item = retried.json()['item']
    assert retried_item['status'] == 'queued'
    assert retried_item['snapshot']['prompt'] == '1girl, cherry blossoms'

    # Cancel queued job and clear finished
    cancelled = client.post(f"/api/queue/{retried_item['id']}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()['item']['status'] == 'cancelled'
    cleared = client.post('/api/queue/clear')
    assert cleared.status_code == 200
    assert cleared.json()['removed'] == 3


def test_dual_port_pool_and_authenticated_comfy_proxy(services, monkeypatch):
    gateway, panel = services

    # 1. Dual-port URL parsing rejects non-loopback SSRF and caps at 2 ports
    assert gateway._parse_comfy_urls(
        'http://127.0.0.1:8188, http://127.0.0.1:8189, http://169.254.169.254:80, http://127.0.0.1:8190',
        'http://127.0.0.1:8188',
    ) == ['http://127.0.0.1:8188', 'http://127.0.0.1:8189']

    # Acquire two ports concurrently
    monkeypatch.setattr(gateway, 'COMFY_URLS', ['http://127.0.0.1:8188', 'http://127.0.0.1:8189'])
    monkeypatch.setattr(gateway, 'GPU_LOCK', asyncio.Semaphore(2))
    picked: list[str] = []

    async def _run_dual():
        async with gateway._acquire_comfy_port() as p1:
            picked.append(p1)
            async with gateway._acquire_comfy_port() as p2:
                picked.append(p2)

    asyncio.run(_run_dual())
    assert set(picked) == {'http://127.0.0.1:8188', 'http://127.0.0.1:8189'}

    # 2. Gateway /comfy/ requires Bearer API_KEY and blocks path traversal
    gw_client = TestClient(gateway.app)
    assert gw_client.get('/comfy/system_stats').status_code == 401
    assert gw_client.get('/comfy/..%2Fetc/passwd', headers={'Authorization': f'Bearer {gateway.API_KEY}'}).status_code in (400, 404, 422)

    # 3. Panel /comfy/ requires session cookie ONLY (rejects Bearer & anonymous!) and injects GATEWAY_KEY server-side
    monkeypatch.setattr(panel, 'KOMA_API_KEY', 'client-bearer-only')
    anon = TestClient(panel.app, follow_redirects=False)
    assert anon.get('/comfy/').status_code == 302
    assert anon.get('/comfy/', headers={'Authorization': 'Bearer client-bearer-only'}).status_code == 302

    client = _authed_client(panel)
    # Offline GPU -> 503
    panel.STATE.update(url=None, phase='off')
    assert client.get('/comfy/system_stats').status_code == 503

    # Cross-origin POST blocked
    panel.STATE.update(url='https://gpu.example.com', phase='ready')
    assert client.post('/comfy/prompt', json={}, headers={'Origin': 'https://evil.example'}).status_code == 403

    # Valid session proxies with server-side GATEWAY_KEY and strips sensitive headers
    captured = {}

    class DummyAsyncClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def request(self, method, target, content=None, headers=None):
            captured['method'] = method
            captured['target'] = target
            captured['headers'] = headers
            return httpx.Response(200, json={'system': {'os': 'linux'}}, headers={'content-type': 'application/json'})

    monkeypatch.setattr(panel.httpx, 'AsyncClient', DummyAsyncClient)
    proxied = client.get('/comfy/system_stats?x=1')
    assert proxied.status_code == 200
    assert proxied.json()['system']['os'] == 'linux'
    assert proxied.headers['cache-control'] == 'no-store'
    assert proxied.headers['content-security-policy'] == "frame-ancestors 'self'"
    assert captured['target'] == 'https://gpu.example.com/comfy/system_stats?x=1'
    assert captured['headers']['Authorization'] == f'Bearer {panel.GATEWAY_KEY}'
