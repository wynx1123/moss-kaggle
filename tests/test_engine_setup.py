"""Tests for single-panel Kaggle/Colab switching, credential setup API, and actionable errors."""
from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from panel.engine_setup import EngineSetupStore
from test_regressions import services  # noqa: F401


def _authed_client(panel) -> TestClient:
    client = TestClient(panel.app)
    client.cookies.set('koma_session', panel.make_session_token())
    return client


def test_fresh_colab_control_prepares_access_before_first_start(services, monkeypatch, tmp_path):
    _, panel = services
    store = EngineSetupStore(tmp_path)
    google = tmp_path / 'fake-authorized-user.json'
    google.write_text('{}')
    monkeypatch.setattr(panel, 'ENGINE_SETUP', store)
    monkeypatch.setattr(store, 'google_json_path', lambda: google)
    monkeypatch.setattr(store, 'find_colab_cli', lambda: 'test-cli')
    monkeypatch.setattr(panel, 'COLAB_CONTROL', None)
    monkeypatch.setattr(os, 'environ', {k: v for k, v in os.environ.items() if not k.startswith('KOMA_')})
    assert panel._activate_colab_control() is True
    assert os.environ['KOMA_COLAB_AUTH'] == 'adc'
    assert os.environ['KOMA_COLAB_MODEL_DATASET'] == 'huggingface'
    assert 'KOMA_COLAB_KAGGLE_CONFIG' not in os.environ
    access = Path(os.environ['KOMA_COLAB_ACCESS_FILE'])
    assert access == tmp_path / 'colab/access.json'
    before = access.read_bytes()
    data = json.loads(before)
    assert data['api_key'] == panel.GATEWAY_KEY
    assert data['password'] and data['session_secret']
    assert store.prepare_colab_access(panel.GATEWAY_KEY).read_bytes() == before


def test_engine_setup_requires_session_cookie_and_blocks_cross_origin(services, monkeypatch, tmp_path):
    _, panel = services
    monkeypatch.setattr(panel, 'ENGINE_SETUP', EngineSetupStore(tmp_path))
    monkeypatch.delenv('KOMA_PROVIDER_LINKS', raising=False)

    anon = TestClient(panel.app)
    assert anon.get('/api/engine-setup').status_code == 401
    assert anon.post('/api/engine-setup/provider', json={'provider': 'colab'}).status_code == 401
    assert anon.put('/api/engine-setup', json={'force_url': 'http://127.0.0.1:8000'}).status_code == 401

    # Bearer token must NOT be accepted for engine setup mutations.
    monkeypatch.setattr(panel, 'KOMA_API_KEY', 'bearer-secret-token')
    assert anon.get('/api/engine-setup', headers={'Authorization': 'Bearer bearer-secret-token'}).status_code == 401

    client = _authed_client(panel)
    cross = client.post(
        '/api/engine-setup/provider',
        json={'provider': 'colab'},
        headers={'Origin': 'https://evil.example'},
    )
    assert cross.status_code == 403


def test_private_colab_can_import_kaggle_credentials_after_google(services, monkeypatch, tmp_path):
    _, panel = services
    store = EngineSetupStore(tmp_path)
    google = tmp_path / 'fake-authorized-user.json'
    google.write_text('{}')
    store.save_state({'model_dataset': 'example/private'})
    monkeypatch.setattr(panel, 'ENGINE_SETUP', store)
    monkeypatch.setattr(store, 'google_json_path', lambda: google)
    monkeypatch.setattr(store, 'find_colab_cli', lambda: 'test-cli')
    monkeypatch.setattr(panel, 'COLAB_CONTROL', None)
    monkeypatch.setattr(panel, 'poll_colab', lambda: None)
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    monkeypatch.setattr(os, 'environ', {k: v for k, v in os.environ.items() if not k.startswith(('KOMA_', 'KAGGLE_'))})
    monkeypatch.setitem(panel.CFG, 'kaggle_cfg', str(tmp_path / 'missing'))
    monkeypatch.setitem(panel.CFG, 'kernel', '')
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'colab')
    monkeypatch.setitem(panel.STATE, 'phase', 'off')
    assert panel._activate_colab_control()
    assert not os.environ['KOMA_COLAB_KAGGLE_CONFIG']
    client = _authed_client(panel)
    result = client.put('/api/engine-setup', json={'kaggle_username': 'demo', 'kaggle_key': 'fake-key-for-test'})
    assert result.status_code == 200, result.text
    assert Path(os.environ['KOMA_COLAB_KAGGLE_CONFIG']) == store.creds_dir / 'kaggle.json'
    assert client.put('/api/engine-setup', json={'clear_kaggle_creds': True}).status_code == 200
    assert not os.environ['KOMA_COLAB_KAGGLE_CONFIG']


def test_single_panel_provider_switch_roundtrip_and_guards(services, monkeypatch, tmp_path):
    _, panel = services
    store = EngineSetupStore(tmp_path)
    monkeypatch.setattr(panel, 'ENGINE_SETUP', store)
    monkeypatch.delenv('KOMA_PROVIDER_LINKS', raising=False)
    monkeypatch.delenv('GOOGLE_APPLICATION_CREDENTIALS', raising=False)
    monkeypatch.setattr(panel, 'COLAB_CONTROL', None)
    monkeypatch.setattr(panel, '_activate_colab_control', lambda: False)
    monkeypatch.setitem(panel.CFG, 'force_url', '')
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'kaggle')
    panel.STATE.update(phase='error', kaggle='ERR:missing', last_error='old error')

    client = _authed_client(panel)

    # Switch Kaggle -> Colab
    res = client.post('/api/engine-setup/provider', json={'provider': 'colab'})
    assert res.status_code == 200
    body = res.json()
    assert body['ok'] is True
    assert body['status']['runtime_provider'] == 'colab'
    assert body['status']['phase'] == 'off'
    assert '尚未配置 Colab OAuth' in body['status']['detail']
    assert store.load_state()['runtime_provider'] == 'colab'

    # Switch Colab -> Kaggle
    res2 = client.post('/api/engine-setup/provider', json={'provider': 'kaggle'})
    assert res2.status_code == 200
    assert res2.json()['status']['runtime_provider'] == 'kaggle'
    assert store.load_state()['runtime_provider'] == 'kaggle'

    # Refuse switching while active managed GPU is ready
    panel.STATE.update(phase='ready')
    blocked = client.post('/api/engine-setup/provider', json={'provider': 'colab'})
    assert blocked.status_code == 409

    # Refuse switching in multi-provider mode (KOMA_PROVIDER_LINKS configured)
    panel.STATE.update(phase='off')
    monkeypatch.setenv('KOMA_PROVIDER_LINKS', json.dumps({'kaggle': '/koma/', 'colab': '/koma-colab/'}))
    multi = client.post('/api/engine-setup/provider', json={'provider': 'colab'})
    assert multi.status_code == 409
    assert client.get('/api/engine-setup').json()['editable'] is False


def test_engine_setup_saves_credentials_without_leaking_secrets_and_validates_urls(services, monkeypatch, tmp_path):
    _, panel = services
    store = EngineSetupStore(tmp_path)
    monkeypatch.setattr(panel, 'ENGINE_SETUP', store)
    monkeypatch.delenv('KOMA_PROVIDER_LINKS', raising=False)
    monkeypatch.delenv('GOOGLE_APPLICATION_CREDENTIALS', raising=False)
    monkeypatch.setattr(panel, 'COLAB_CONTROL', None)
    monkeypatch.setattr(panel, '_activate_colab_control', lambda: False)
    monkeypatch.setitem(panel.CFG, 'batch_dir', str(tmp_path / 'batch'))
    monkeypatch.setitem(panel.CFG, 'kernel', 'legacy-owner/moss-anime-api2')
    monkeypatch.setitem(panel.CFG, 'force_url', '')
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'kaggle')

    client = _authed_client(panel)

    # Reject metadata SSRF force_url
    bad_url = client.put('/api/engine-setup', json={'force_url': 'http://169.254.169.254/latest'})
    assert bad_url.status_code == 400

    # Save Kaggle credentials + direct force_url
    res = client.put('/api/engine-setup', json={
        'kaggle_username': 'alice',
        'kaggle_key': 'super-secret-kaggle-key-999',
        'force_url': 'https://gpu-demo.example.com/',
    })
    assert res.status_code == 200
    payload = res.json()
    assert payload['ok'] is True
    assert 'super-secret-kaggle-key-999' not in json.dumps(payload)
    assert payload['setup']['kaggle']['configured'] is True
    assert payload['setup']['kaggle']['username'] == 'alice'
    assert payload['setup']['kaggle']['kernel'] == 'alice/koma-studio'
    assert payload['setup']['force_url'] == 'https://gpu-demo.example.com'
    assert (tmp_path / 'credentials/kaggle.json').is_file()

    # Save Colab credentials (authorized_user) and verify secrets never leak
    bad_colab = client.put('/api/engine-setup', json={'colab_json': '{"type":"service_account"}'})
    assert bad_colab.status_code == 400

    res_colab = client.put('/api/engine-setup', json={
        'runtime_provider': 'colab',
        'colab_json': json.dumps({
            'type': 'authorized_user',
            'client_id': 'cid-123',
            'client_secret': 'csec-secret-456',
            'refresh_token': 'rtok-secret-789',
            'extra_ignored': 'drop-me',
        }),
        'colab_accelerator': 'L4',
    })
    assert res_colab.status_code == 200
    cpayload = res_colab.json()
    assert 'csec-secret-456' not in json.dumps(cpayload)
    assert 'rtok-secret-789' not in json.dumps(cpayload)
    assert cpayload['setup']['colab']['configured'] is True
    assert cpayload['setup']['colab']['accelerator'] == 'L4'
    saved_google = json.loads((tmp_path / 'credentials/google-authorized-user.json').read_text(encoding='utf-8'))
    assert set(saved_google) == {'type', 'client_id', 'client_secret', 'refresh_token'}

    # Clear saved credentials
    cleared = client.put('/api/engine-setup', json={'clear_kaggle_creds': True, 'clear_colab_creds': True})
    assert cleared.status_code == 200
    assert not (tmp_path / 'credentials/kaggle.json').exists()
    assert not (tmp_path / 'credentials/google-authorized-user.json').exists()


def test_kaggle_missing_credentials_produces_actionable_chinese_errors(services, monkeypatch, tmp_path):
    _, panel = services
    monkeypatch.setattr(panel, 'ENGINE_SETUP', EngineSetupStore(tmp_path))
    monkeypatch.setitem(panel.CFG, 'kaggle_cfg', str(tmp_path / 'missing-kaggle'))
    monkeypatch.setitem(panel.CFG, 'batch_dir', str(tmp_path / 'missing-batch'))
    monkeypatch.delenv('KAGGLE_USERNAME', raising=False)
    monkeypatch.delenv('KAGGLE_KEY', raising=False)
    monkeypatch.delenv('KAGGLE_API_TOKEN', raising=False)

    monkeypatch.setattr(
        panel.subprocess,
        'run',
        lambda *a, **k: SimpleNamespace(
            returncode=1,
            stdout='',
            stderr='Could not find kaggle.json. Make sure it is located in ~/.kaggle.\nFollow the instructions to authenticate at: https://github.com/Kaggle/kaggle-api',
        ),
    )
    status = panel.kaggle_status()
    assert status.startswith('ERR:未配置 Kaggle 凭据')
    assert 'https://github.c' not in status

    ok, msg = panel.push_kernel()
    assert ok is False
    assert '尚未配置 Kaggle 凭据' in msg


def test_kgat_token_exported_as_kaggle_api_token_and_loopback_public_url_rejected(services, monkeypatch, tmp_path):
    _, panel = services
    store = EngineSetupStore(tmp_path)
    monkeypatch.setattr(panel, 'ENGINE_SETUP', store)
    monkeypatch.delenv('KOMA_PROVIDER_LINKS', raising=False)
    monkeypatch.delenv('KAGGLE_API_TOKEN', raising=False)

    client = _authed_client(panel)

    # Loopback public_url must be rejected so Kaggle GPU doesn't try to call 127.0.0.1
    bad_pub = client.put('/api/engine-setup', json={'public_url': 'http://127.0.0.1:8000'})
    assert bad_pub.status_code == 400
    assert '回环地址' in bad_pub.json()['error']

    # Saving a KGAT_ API token causes _env() to export KAGGLE_API_TOKEN for Bearer auth
    res = client.put('/api/engine-setup', json={
        'kaggle_username': 'artist',
        'kaggle_key': 'KGAT_0123456789abcdef0123456789abcdef',
    })
    assert res.status_code == 200
    env = panel._env()
    assert env.get('KAGGLE_API_TOKEN') == 'KGAT_0123456789abcdef0123456789abcdef'


def test_single_panel_colab_identity_uses_colab_session_kernel(services, monkeypatch):
    _, panel = services
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'colab')
    monkeypatch.setitem(panel.CFG, 'kernel', '')
    monkeypatch.delenv('KOMA_COLAB_SESSION', raising=False)
    assert panel._expected_gateway_kernel() == 'colab:koma-colab'

    monkeypatch.setitem(panel.CFG, 'kernel', 'artist/koma-studio')
    assert panel._expected_gateway_kernel() == 'colab:koma-colab'

    monkeypatch.setenv('KOMA_COLAB_SESSION', 'custom-session')
    assert panel._expected_gateway_kernel() == 'colab:custom-session'

    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'kaggle')
    assert panel._expected_gateway_kernel() == 'artist/koma-studio'
