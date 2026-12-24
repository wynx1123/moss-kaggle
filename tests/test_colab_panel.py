"""Managed provider integration must honor durable intent and shared login."""
import json
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient
from test_regressions import services


def setup_managed(panel, monkeypatch, phase='ready', desired='on'):
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'colab')
    panel.POWER.update(desired=desired)
    control = Mock()
    control.snapshot.return_value = {'phase': phase, 'url': 'https://gateway.example',
                                     'updated_at': 10, 'confirmed_at': 123 if phase == 'off' else 0}
    monkeypatch.setattr(panel, 'COLAB_CONTROL', control)
    monkeypatch.setattr(panel, 'health', lambda _: {'status': 'ok', 'comfy_ready': True, 'instance': 'test'})
    monkeypatch.setattr(panel, 'kaggle_status', lambda: pytest.fail('Managed Colab contacted Kaggle'))
    monkeypatch.setattr(panel, '_do_push', lambda *a: pytest.fail('Managed Colab pushed Kaggle'))
    monkeypatch.setattr(panel, '_shutdown_sync', lambda *a: pytest.fail('Gateway exit does not prove VM release'))
    return control


@pytest.mark.parametrize('phase', ['stopping', 'error', 'booting', 'deploying'])
def test_managed_lifecycle_phase_cannot_be_overridden_by_live_gateway(services, monkeypatch, phase):
    _, panel = services
    setup_managed(panel, monkeypatch, phase)
    sync = Mock()
    monkeypatch.setattr(panel.WORKFLOW_LIBRARY, 'sync', sync)
    panel.poll_colab()
    assert panel.STATE['phase'] == phase
    sync.assert_not_called()


def test_stop_intent_wins_over_older_ready_supervisor_snapshot(services, monkeypatch):
    _, panel = services
    setup_managed(panel, monkeypatch, 'ready', 'off')
    panel.poll_colab()
    assert panel.STATE['phase'] == 'stopping'
    assert panel.PUSH_CANCEL.is_set()
    assert panel.POWER.snapshot()['confirmed_at'] == 0


def test_start_intent_does_not_accept_older_release_confirmation(services, monkeypatch):
    _, panel = services
    setup_managed(panel, monkeypatch, 'off', 'on')
    panel.poll_colab()
    assert panel.STATE['phase'] == 'booting'
    assert panel.POWER.snapshot()['confirmed_at'] == 0
    assert not panel.PUSH_CANCEL.is_set()


@pytest.mark.parametrize('state,expected', [
    ({}, 'off'), ({'phase': 'checking'}, 'off'), ({'endpoint': 'owned-vm'}, 'checking'),
    ({'pending_allocation': 'pending'}, 'checking'), ({'cleanup_required': True}, 'checking'),
    ({'phase': 'error'}, 'error'),
])
def test_new_colab_authorization_allows_first_start_without_claiming_release(services, monkeypatch, state, expected):
    _, panel = services
    control = setup_managed(panel, monkeypatch, 'checking', 'unknown')
    control.snapshot.return_value = state
    panel.poll_colab()
    assert panel.api_status()['phase'] == expected
    assert not panel.PUSH_CANCEL.is_set()
    assert panel.POWER.snapshot()['confirmed_at'] == 0
    assert panel.POWER.snapshot()['desired'] == 'unknown'
    control.request.assert_not_called()


def test_stop_arriving_during_gateway_health_is_honored(services, monkeypatch):
    _, panel = services
    setup_managed(panel, monkeypatch, 'ready', 'on')
    def health(url):
        panel.POWER.update(desired='off')
        return {'status':'ok', 'comfy_ready':True}
    monkeypatch.setattr(panel, 'health', health)
    panel.poll_colab()
    assert panel.STATE['phase'] == 'stopping'
    assert panel.PUSH_CANCEL.is_set()


def test_managed_off_requires_supervisor_release_confirmation(services, monkeypatch):
    _, panel = services
    control = setup_managed(panel, monkeypatch, 'off', 'off')
    control.snapshot.return_value['confirmed_at'] = 0
    panel.poll_colab()
    assert panel.STATE['phase'] == 'stopping'
    control.snapshot.return_value['confirmed_at'] = 123
    panel.poll_colab()
    assert panel.STATE['phase'] == 'off'
    assert panel.POWER.snapshot()['confirmed_at'] == 123


@pytest.mark.parametrize('route', ['/api/power', '/api/admin/force-power'])
@pytest.mark.parametrize('action', ['on', 'off'])
def test_managed_power_dispatches_only_to_colab_controller(services, monkeypatch, route, action):
    _, panel = services
    control = setup_managed(panel, monkeypatch, 'off', 'off')
    def request(action):
        panel.POWER.update(desired=action)
        return {'ok': True, 'confirmed': False, 'msg': 'requested'}
    control.request.side_effect = request
    client = TestClient(panel.app)
    client.post('/login', data={'password': 'regression-password'})
    result = client.post(route, json={'action': action})
    assert result.status_code == 200 and result.json()['confirmed'] is False
    control.request.assert_called_once_with(action)
    assert panel.STATE['phase'] == ('booting' if action == 'on' else 'stopping')
    assert panel.PUSH_CANCEL.is_set() == (action == 'off')


def test_managed_idle_stop_requests_vm_release_without_kaggle_shutdown(services, monkeypatch):
    _, panel = services
    control = setup_managed(panel, monkeypatch)
    panel.POWER.update(idle_minutes=1)
    monkeypatch.setitem(panel.STATE, 'phase', 'ready')
    monkeypatch.setitem(panel.STATE, 'url', 'https://gateway.example')
    monkeypatch.setattr(panel, 'fetch_activity', lambda _: {'pending':0, 'idle_seconds':120, 'ready':True})
    monkeypatch.setattr(panel, 'conditional_idle_stop', lambda url, seconds: True)
    panel.lifecycle_tick()
    control.request.assert_called_once_with('off', '空闲 1 分钟自动关机')
    assert panel.STATE['phase'] == 'stopping'


def test_managed_generation_rejects_during_stop_with_colab_message(services, monkeypatch):
    _, panel = services
    setup_managed(panel, monkeypatch, 'stopping', 'off')
    monkeypatch.setitem(panel.STATE, 'phase', 'stopping')
    client = TestClient(panel.app)
    client.post('/login', data={'password':'regression-password'})
    response = client.post('/api/generate', json={'prompt':'test'})
    assert response.status_code == 503
    assert 'Colab' in str(response.json()) and 'Kaggle' not in str(response.json())


def test_managed_colab_login_cookie_is_shared_with_kaggle_and_logout(services, monkeypatch):
    _, panel = services
    setup_managed(panel, monkeypatch)
    monkeypatch.setattr(panel, 'BASE_PATH', '/koma-colab')
    client = TestClient(panel.app, base_url='https://server.example')
    response = client.post('/login', data={'password':'regression-password'}, follow_redirects=False)
    cookie = response.headers['set-cookie'].lower()
    assert 'samesite=lax' in cookie and 'path=/' in cookie
    assert 'partitioned' not in cookie
    assert response.headers['location'] == '/koma-colab/'
    assert client.get('/api/status').status_code == 200
    # The two server processes share the secret and host; changing the provider
    # here represents nginx dispatching the same cookie to the other process.
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'kaggle')
    monkeypatch.setattr(panel, 'BASE_PATH', '/koma')
    assert client.get('/api/status').status_code == 200
    logout = client.post('/logout', follow_redirects=False)
    assert 'partitioned' not in logout.headers['set-cookie'].lower()
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'colab')
    assert client.get('/api/status', follow_redirects=False).status_code == 401


@pytest.mark.parametrize('method,path', [
    ('POST', '/api/generate'),
    ('POST', '/api/generate-stream'),
])
def test_managed_proxy_preserves_cloudflare_host_and_public_image_prefix(services, monkeypatch, method, path):
    _, panel = services
    setup_managed(panel, monkeypatch)
    monkeypatch.setitem(panel.STATE, 'url', 'https://owned-runtime.trycloudflare.com')
    monkeypatch.setattr(panel, 'BASE_PATH', '/koma-colab')
    monkeypatch.setattr(panel.WORKFLOW_LIBRARY, 'sync', lambda *_: None)
    real_client = httpx.AsyncClient
    captured = []
    def respond(request):
        captured.append(request)
        return httpx.Response(200, content=b'OK', headers={'content-type':'text/plain'})
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: real_client(
        transport=httpx.MockTransport(respond), **kwargs))
    client = TestClient(panel.app, base_url='https://public-panel.example')
    client.post('/login', data={'password':'regression-password'})
    response = client.request(method, path, headers={'origin':'https://public-panel.example'},
                              json={'prompt':'test', 'response_format':'b64_json'} if method == 'POST' else None)
    assert response.status_code == 200
    upstream = captured[-1]
    assert upstream.headers['host'] == 'owned-runtime.trycloudflare.com'
    assert upstream.headers['x-koma-public-base'] == 'https://public-panel.example/koma-colab'
    assert upstream.headers['x-forwarded-proto'] == 'https'
    if method == 'POST':
        # Managed panels return a small URL result even when the legacy caller
        # requests base64; the browser downloads through the protected proxy.
        assert json.loads(upstream.content)['response_format'] == 'url'


def test_managed_generated_image_url_routes_through_server_prefix(services, monkeypatch):
    gateway, panel = services
    from support.mock_comfy import PNG
    setup_managed(panel, monkeypatch)
    monkeypatch.setitem(panel.STATE, 'url', 'https://owned-runtime.trycloudflare.com')
    monkeypatch.setattr(panel, 'BASE_PATH', '/koma-colab')
    monkeypatch.setattr(panel.WORKFLOW_LIBRARY, 'sync', lambda *_: None)
    async def generate(*args):
        return PNG
    monkeypatch.setattr(gateway, 'generate', generate)
    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: real_client(
        transport=httpx.ASGITransport(app=gateway.app), **kwargs))
    client = TestClient(panel.app, base_url='https://public-panel.example')
    client.post('/login', data={'password':'regression-password'})
    response = client.post('/api/generate', json={'prompt':'test', 'response_format':'b64_json'})
    assert response.status_code == 200
    result = response.json()['data'][0]
    assert result['url'].startswith('https://public-panel.example/koma-colab/files/koma_')
    assert 'b64_json' not in result
