"""Colab sessions must never trigger Kaggle power operations or claim to release its VM."""
import pytest
from fastapi.testclient import TestClient
from test_regressions import services


def test_colab_observes_live_gateway_without_kaggle_or_idle_shutdown(services, monkeypatch):
    _, panel = services
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'colab')
    monkeypatch.setitem(panel.CFG, 'force_url', 'http://127.0.0.1:8000')
    monkeypatch.setattr(panel, 'health', lambda url: {'status': 'ok', 'comfy_ready': True,
                                                    'instance': 'colab-test', 'steps': 8})
    monkeypatch.setattr(panel.WORKFLOW_LIBRARY, 'sync', lambda *args: None)
    monkeypatch.setattr(panel, 'kaggle_status', lambda: pytest.fail('Colab must not contact Kaggle'))
    monkeypatch.setattr(panel, 'conditional_idle_stop', lambda *args: pytest.fail('Killing the engine does not release Colab'))
    panel.poll_colab()
    panel.lifecycle_tick(now=10**12)
    assert panel.STATE['phase'] == 'ready'
    assert panel.STATE['kaggle'] == 'COLAB'
    assert panel.STATE['url'] == 'http://127.0.0.1:8000'


@pytest.mark.parametrize('route', ['/api/power', '/api/admin/force-power'])
@pytest.mark.parametrize('action', ['on', 'off'])
def test_colab_power_rejects_every_kaggle_mutation(services, monkeypatch, route, action):
    _, panel = services
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'colab')
    monkeypatch.setattr(panel, '_do_push', lambda *args: pytest.fail('Do not start a Kaggle VM'))
    monkeypatch.setattr(panel, '_shutdown_sync', lambda *args: pytest.fail('Do not kill the Colab gateway'))
    client = TestClient(panel.app)
    client.post('/login', data={'password': 'regression-password'})
    response = client.post(route, json={'action': action})
    assert response.status_code == 409
    assert response.json()['ok'] is False
    assert not panel.PUSH_CANCEL.is_set()


def test_colab_status_disables_auto_start_and_rejects_policy_edits(services, monkeypatch):
    _, panel = services
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'colab')
    client = TestClient(panel.app)
    client.post('/login', data={'password': 'regression-password'})
    status = client.get('/api/status').json()
    assert status['runtime_provider'] == 'colab'
    assert status['power_policy']['auto_start'] is False
    assert status['power_policy']['idle_minutes'] == 0
    assert client.post('/api/power-settings', json={'auto_start': True}).status_code == 409


def test_colab_https_login_works_with_partitioned_iframe_cookie(services, monkeypatch):
    _, panel = services
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'colab')
    client = TestClient(panel.app, base_url='https://colab-panel.example')
    response = client.post('/login', data={'password': 'regression-password'}, follow_redirects=False)
    cookie = response.headers['set-cookie'].lower()
    assert 'samesite=none' in cookie
    assert 'secure' in cookie and 'httponly' in cookie and 'partitioned' in cookie
    assert client.get('/api/status').status_code == 200


def test_colab_proxy_preserves_cookie_on_login_and_logout(services, monkeypatch):
    _, panel = services
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'colab')
    client = TestClient(panel.app)
    headers = {'origin': 'https://8081-example.colab.dev'}
    login = client.post('/login', data={'password': 'regression-password'}, headers=headers, follow_redirects=False)
    logout = client.post('https://testserver/logout', headers=headers, follow_redirects=False)
    for response in (login, logout):
        cookie = response.headers['set-cookie'].lower()
        assert 'samesite=none' in cookie and 'secure' in cookie and 'partitioned' in cookie


def test_colab_browser_receives_image_data_instead_of_loopback_url(services, monkeypatch):
    import json
    _, panel = services
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'colab')
    async def capture(request, path, body):
        return json.loads(body)
    monkeypatch.setattr(panel, 'proxy_client', capture)
    client = TestClient(panel.app)
    client.post('/login', data={'password': 'regression-password'})
    response = client.post('/api/generate', json={'prompt': 'test', 'response_format': 'url'})
    assert response.json()['response_format'] == 'b64_json'


def test_colab_image_proxy_requires_login_and_forwards_public_origin(services, monkeypatch):
    import httpx
    _, panel = services
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'colab')
    monkeypatch.setitem(panel.STATE, 'url', 'http://127.0.0.1:8000')
    real_client = httpx.AsyncClient
    captured = []
    def handle(request):
        captured.append(request)
        return httpx.Response(200, content=b'PNG', headers={'content-type': 'image/png'})
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: real_client(transport=httpx.MockTransport(handle), **kwargs))
    client = TestClient(panel.app)
    path = '/files/moss_1234567890_abcdef01.png'
    assert client.get(path, follow_redirects=False).status_code == 302
    client.post('/login', data={'password': 'regression-password'})
    response = client.get(path, headers={'origin': 'https://8081-example.colab.dev'})
    assert response.content == b'PNG'
    assert captured[-1].headers['host'] == '8081-example.colab.dev'
    assert captured[-1].headers['x-forwarded-proto'] == 'https'
    assert client.get('/files/invalid.png').status_code == 404
