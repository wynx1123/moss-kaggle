"""Shared login appearance must work without widening access to private data."""
from fastapi.testclient import TestClient
import pytest
from test_regressions import services


@pytest.mark.parametrize('path,content_type', [
    ('/studio.css','text/css'), ('/studio.js','text/javascript'),
    ('/wallpapers/anime.webp','image/webp'),
    ('/wallpapers/mist.svg','image/svg+xml'), ('/wallpapers/dusk.svg','image/svg+xml'),
])
def test_appearance_assets_available_on_login(services,path,content_type):
    _,panel = services
    response = TestClient(panel.app).get(path,follow_redirects=False)
    assert response.status_code == 200
    assert response.headers['content-type'].startswith(content_type)
    assert response.headers['x-content-type-options'] == 'nosniff'


def test_appearance_does_not_expose_private_files(services):
    _,panel = services
    client = TestClient(panel.app)
    assert client.get('/api/prompt-library').status_code == 401
    assert client.get('/api/admin/info').status_code == 401
    cookie = {'Cookie':'moss_session=' + panel.make_session_token()}
    assert client.get('/wallpapers/panel.py',headers=cookie).status_code == 404
    assert client.get('/wallpapers/%2e%2e%2fpanel.py',headers=cookie).status_code == 404


def test_missing_appearance_asset_is_actionable(services,monkeypatch,tmp_path):
    _,panel = services
    monkeypatch.setattr(panel,'BASE',tmp_path)
    response = TestClient(panel.app).get('/studio.css')
    assert response.status_code == 503
    assert '前端文件' in response.text
