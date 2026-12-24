"""Tests for unified Google Colab Web OAuth2 PKCE flow, password-gated export, and headless CLI."""
from __future__ import annotations

import base64
import hashlib
import json
import urllib.parse

from fastapi.testclient import TestClient
import pytest

from panel.colab_oauth import (
    ColabOAuthError,
    ColabOAuthFlowStore,
    REMOTE_REDIRECT_URI,
    extract_authorization_code,
    generate_pkce_pair,
)
from panel.engine_setup import EngineSetupStore
from scripts import authorize_colab
from test_regressions import services  # noqa: F401

FAKE_CLIENT = {
    'installed': {
        'client_id': 'test-client-id.apps.googleusercontent.com',
        'client_secret': 'test-client-secret-value',
        'auth_uri': 'https://accounts.google.com/o/oauth2/auth',
        'token_uri': 'https://oauth2.googleapis.com/token',
    }
}


def _authed_client(panel) -> TestClient:
    client = TestClient(panel.app)
    client.cookies.set('koma_session', panel.make_session_token())
    return client


def test_pkce_s256_and_authorization_code_extraction():
    verifier, challenge = generate_pkce_pair()
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode('ascii')).digest()).rstrip(b'=').decode('ascii')
    assert challenge == expected
    assert len(verifier) >= 43

    assert extract_authorization_code('  4/0A-sample_code_123  ') == '4/0A-sample_code_123'
    assert extract_authorization_code(
        'https://sdk.cloud.google.com/applicationdefaultauthcode.html?state=xyz&code=4%2F0A_url_code&scope=openid'
    ) == '4/0A_url_code'
    assert extract_authorization_code('code=4/0A_bare_query&scope=openid') == '4/0A_bare_query'
    with pytest.raises(ColabOAuthError):
        extract_authorization_code('   ')


def test_flow_store_is_single_use_and_trims_authorized_user():
    store = ColabOAuthFlowStore(ttl_seconds=600)
    started = store.start(FAKE_CLIENT)
    assert started['flow_id'] and started['client_source'] == 'custom'
    parsed = urllib.parse.urlsplit(started['auth_url'])
    params = urllib.parse.parse_qs(parsed.query)
    assert params['code_challenge_method'] == ['S256']
    assert params['redirect_uri'] == [REMOTE_REDIRECT_URI]
    assert params['token_usage'] == ['remote']
    assert 'https://www.googleapis.com/auth/colaboratory' in params['scope'][0]

    captured = {}

    def fake_post(url, data):
        captured['url'] = url
        captured['data'] = data
        return 200, {
            'access_token': 'short-lived-drop-me',
            'refresh_token': '1//0g_real_refresh_token',
            'expires_in': 3600,
        }

    creds = store.exchange(started['flow_id'], '4/0A_good_code', http_post=fake_post)
    assert captured['url'] == 'https://oauth2.googleapis.com/token'
    assert captured['data']['code'] == '4/0A_good_code'
    assert captured['data']['code_verifier']
    assert creds == {
        'type': 'authorized_user',
        'client_id': 'test-client-id.apps.googleusercontent.com',
        'client_secret': 'test-client-secret-value',
        'refresh_token': '1//0g_real_refresh_token',
    }
    assert 'access_token' not in creds

    # Replay must fail because flow was consumed on first exchange.
    with pytest.raises(ColabOAuthError):
        store.exchange(started['flow_id'], '4/0A_good_code', http_post=fake_post)


def test_panel_colab_oauth_routes_enforce_auth_csrf_and_password_gated_export(services, monkeypatch, tmp_path):
    _, panel = services
    store = EngineSetupStore(tmp_path)
    monkeypatch.setattr(panel, 'ENGINE_SETUP', store)
    monkeypatch.setattr(panel, 'COLAB_OAUTH_FLOWS', ColabOAuthFlowStore())
    monkeypatch.setattr(panel, 'COLAB_CONTROL', None)
    monkeypatch.setattr(panel, '_activate_colab_control', lambda: False)
    monkeypatch.delenv('KOMA_PROVIDER_LINKS', raising=False)
    monkeypatch.delenv('GOOGLE_APPLICATION_CREDENTIALS', raising=False)
    monkeypatch.setenv('KOMA_COLAB_OAUTH_CLIENT', json.dumps(FAKE_CLIENT))

    anon = TestClient(panel.app)
    assert anon.get('/api/colab-oauth/status').status_code == 401
    assert anon.post('/api/colab-oauth/start', json={}).status_code == 401
    assert anon.post('/api/colab-oauth/export', json={'password': 'regression-password'}).status_code == 401

    # Bearer token cannot access Colab OAuth routes.
    monkeypatch.setattr(panel, 'KOMA_API_KEY', 'bearer-only-key')
    assert anon.post('/api/colab-oauth/export', json={'password': 'regression-password'},
                     headers={'Authorization': 'Bearer bearer-only-key'}).status_code == 401

    client = _authed_client(panel)

    # Cross-origin blocked
    assert client.post('/api/colab-oauth/start', json={}, headers={'Origin': 'https://evil.example'}).status_code == 403

    # Export before configuration returns 404 (after valid password check)
    assert client.post('/api/colab-oauth/export', json={'password': 'wrong-password'}).status_code == 403
    assert client.post('/api/colab-oauth/export', json={'password': 'regression-password'}).status_code == 404

    # Start flow
    started = client.post('/api/colab-oauth/start', json={})
    assert started.status_code == 200
    assert started.headers['cache-control'] == 'no-store'
    flow_id = started.json()['flow_id']

    # Mock token exchange HTTP call inside panel.colab_oauth
    from panel import colab_oauth
    monkeypatch.setattr(
        colab_oauth,
        'exchange_token_http',
        lambda **kwargs: {
            'type': 'authorized_user',
            'client_id': kwargs['client_id'],
            'client_secret': kwargs['client_secret'],
            'refresh_token': '1//0g_panel_refresh_token',
        },
    )

    exchanged = client.post(
        '/api/colab-oauth/exchange',
        json={'flow_id': flow_id, 'code': '4/0A_code_ok', 'save': True, 'return_credentials': True},
    )
    assert exchanged.status_code == 200
    assert exchanged.headers['cache-control'] == 'no-store'
    body = exchanged.json()
    assert body['ok'] is True and body['saved'] is True
    assert body['credentials']['refresh_token'] == '1//0g_panel_refresh_token'
    assert (tmp_path / 'credentials/google-authorized-user.json').is_file()

    # Password-gated portable export succeeds only with exact panel password
    assert client.post('/api/colab-oauth/export', json={'password': 'wrong'}).status_code == 403
    exported = client.post('/api/colab-oauth/export', json={'password': 'regression-password'})
    assert exported.status_code == 200
    assert exported.headers['cache-control'] == 'no-store'
    assert 'colab-credentials.json' in exported.headers['content-disposition']
    assert exported.json() == {
        'type': 'authorized_user',
        'client_id': 'test-client-id.apps.googleusercontent.com',
        'client_secret': 'test-client-secret-value',
        'refresh_token': '1//0g_panel_refresh_token',
    }


def test_authorize_colab_headless_pkce_writes_0600_portable_file(tmp_path):
    client_file = tmp_path / 'oauth_config.json'
    client_file.write_text(json.dumps(FAKE_CLIENT), encoding='utf-8')
    out_file = tmp_path / 'colab-credentials.json'

    values = authorize_colab.export_headless_pkce(
        out_file,
        client_config=client_file,
        input_fn=lambda _prompt: '4/0A_cli_headless_code',
        http_post=lambda _url, _data: (200, {'refresh_token': '1//0g_cli_refresh', 'access_token': 'ignore'}),
    )
    assert values['refresh_token'] == '1//0g_cli_refresh'
    saved = json.loads(out_file.read_text(encoding='utf-8'))
    assert saved == {
        'type': 'authorized_user',
        'client_id': 'test-client-id.apps.googleusercontent.com',
        'client_secret': 'test-client-secret-value',
        'refresh_token': '1//0g_cli_refresh',
    }

    # Refuses overwrite without --force
    with pytest.raises(FileExistsError):
        authorize_colab.export_headless_pkce(
            out_file,
            client_config=client_file,
            force=False,
            input_fn=lambda _prompt: '4/0A_second',
            http_post=lambda _url, _data: (200, {'refresh_token': '1//0g_second'}),
        )
