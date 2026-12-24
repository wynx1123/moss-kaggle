"""Panel image caching stays authenticated and preserves provider boundaries."""
import httpx
import pytest
from fastapi.testclient import TestClient

from panel.image_cache import ImageCache
from test_colab_panel import setup_managed
from test_image_cache import NAME, PNG
from test_regressions import KEY, services


def managed_cache(panel, monkeypatch, tmp_path, handler):
    from panel.gallery_library import GalleryLibrary
    setup_managed(panel, monkeypatch)
    monkeypatch.setitem(panel.STATE, 'url', 'https://owned-runtime.trycloudflare.com')
    monkeypatch.setattr(panel, 'IMAGE_CACHE', ImageCache(tmp_path/'images'))
    monkeypatch.setattr(panel, 'GALLERY_LIBRARY', GalleryLibrary(tmp_path/'gallery.sqlite3'))
    real_client = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: real_client(
        transport=httpx.MockTransport(handler), **kwargs))
    client = TestClient(panel.app, base_url='https://public-panel.example')
    client.post('/login', data={'password':'regression-password'})
    return client


def test_managed_file_fetch_is_cached_private_and_available_after_gpu_off(services, monkeypatch, tmp_path):
    _, panel = services
    calls = []
    def respond(request):
        calls.append(request)
        return httpx.Response(200, content=PNG, headers={'content-type':'image/png'})
    client = managed_cache(panel, monkeypatch, tmp_path, respond)
    response = client.get('/files/'+NAME, headers={'origin':'https://public-panel.example'})
    assert response.status_code == 200 and response.content == PNG
    assert response.headers['content-type'] == 'image/png'
    assert response.headers['cache-control'].startswith('private,')
    assert calls[0].headers['host'] == 'owned-runtime.trycloudflare.com'
    assert calls[0].headers['authorization'] == 'Bearer '+KEY
    assert str(calls[0].url) == 'https://owned-runtime.trycloudflare.com/files/'+NAME
    monkeypatch.setitem(panel.STATE, 'url', None)
    monkeypatch.setitem(panel.STATE, 'phase', 'off')
    assert client.get('/files/'+NAME).content == PNG
    assert len(calls) == 1
    client.post('/logout', follow_redirects=False)
    assert client.get('/files/'+NAME, follow_redirects=False).status_code == 302
    assert len(calls) == 1


def test_managed_uncached_file_without_gpu_returns_actionable_error(services, monkeypatch, tmp_path):
    _, panel = services
    client = managed_cache(panel, monkeypatch, tmp_path, lambda _: pytest.fail('No GPU URL may be contacted'))
    monkeypatch.setitem(panel.STATE, 'url', None)
    result = client.get('/files/'+NAME)
    assert result.status_code == 503 and '未缓存' in result.json()['error']


def test_kaggle_and_colab_use_independent_file_caches(services, monkeypatch, tmp_path):
    _, panel = services
    calls = []
    def respond(request):
        calls.append(request)
        return httpx.Response(200, content=PNG, headers={'content-type':'image/png'})
    client = managed_cache(panel, monkeypatch, tmp_path, respond)
    assert client.get('/files/'+NAME).status_code == 200
    colab_cache = panel.IMAGE_CACHE
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'kaggle')
    kaggle_cache = ImageCache(tmp_path/'kaggle-images')
    monkeypatch.setattr(panel, 'IMAGE_CACHE', kaggle_cache)
    monkeypatch.setitem(panel.STATE, 'url', None)
    assert client.get('/files/'+NAME).status_code == 503
    assert len(calls) == 1  # The other provider's cached PNG is not exposed.
    monkeypatch.setitem(panel.STATE, 'url', 'https://kaggle-runtime.trycloudflare.com')
    assert client.get('/files/'+NAME).content == PNG
    assert len(calls) == 2
    assert calls[-1].url.host == 'kaggle-runtime.trycloudflare.com'
    assert (kaggle_cache.path/NAME).read_bytes() == PNG
    monkeypatch.setitem(panel.STATE, 'url', None)
    assert client.get('/files/'+NAME).content == PNG
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'colab')
    monkeypatch.setattr(panel, 'IMAGE_CACHE', colab_cache)
    assert client.get('/files/'+NAME).content == PNG
    assert len(calls) == 2


def test_observer_file_uses_existing_proxy_and_never_server_cache(services, monkeypatch):
    _, panel = services
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'colab')
    monkeypatch.setattr(panel, 'COLAB_CONTROL', None)
    monkeypatch.setitem(panel.STATE, 'url', 'http://127.0.0.1:8000')
    monkeypatch.setattr(panel.IMAGE_CACHE, 'fetch', lambda *_: pytest.fail('Observer must not use managed cache'))
    real_client = httpx.AsyncClient
    calls = []
    def respond(request):
        calls.append(request)
        return httpx.Response(200, content=PNG, headers={'content-type':'image/png'})
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: real_client(
        transport=httpx.MockTransport(respond), **kwargs))
    client = TestClient(panel.app)
    client.post('/login', data={'password':'regression-password'})
    result = client.get('/files/'+NAME, headers={'origin':'https://8081-example.colab.dev'})
    assert result.status_code == 200 and result.content == PNG
    assert calls[0].headers['host'] == '8081-example.colab.dev'
