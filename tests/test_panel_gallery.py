"""Server gallery persistence keeps authentication and provider file boundaries."""
import json
import struct
import zlib
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from panel.image_cache import ImageCache
from test_image_cache import NAME, chunk
from test_regressions import KEY, services


def png(width, height, pixel):
    rows = (b'\x00' + bytes(pixel) * width) * height
    return (b'\x89PNG\r\n\x1a\n'
            + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b''))


COLAB_PNG = png(2, 3, (255, 0, 0))
KAGGLE_PNG = png(3, 2, (0, 0, 255))
URLS = {provider: f'https://{provider}-runtime.trycloudflare.com' for provider in ('colab', 'kaggle')}
PREFIXES = {'colab': '/koma-colab/', 'kaggle': '/koma/'}


@pytest.fixture
def gallery_panel(services, monkeypatch, tmp_path):
    from panel.gallery_library import GalleryLibrary
    _, panel = services
    library_path = tmp_path/'gallery.sqlite3'
    caches = {provider: ImageCache(tmp_path/provider/'images') for provider in URLS}
    monkeypatch.setattr(panel, 'GALLERY_LIBRARY', GalleryLibrary(library_path))
    monkeypatch.setattr(panel, 'COLAB_CONTROL', Mock())
    monkeypatch.setenv('KOMA_PROVIDER_LINKS', json.dumps(PREFIXES))
    calls = []
    real_client = httpx.Client
    def respond(request):
        calls.append(request)
        data = COLAB_PNG if request.url.host == 'colab-runtime.trycloudflare.com' else KAGGLE_PNG
        return httpx.Response(200, content=data, headers={'content-type': 'image/png'})
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: real_client(
        transport=httpx.MockTransport(respond), **kwargs))
    def select(provider, online=True):
        monkeypatch.setitem(panel.CFG, 'runtime_provider', provider)
        monkeypatch.setattr(panel, 'BASE_PATH', PREFIXES[provider].rstrip('/'))
        monkeypatch.setattr(panel, 'IMAGE_CACHE', caches[provider])
        monkeypatch.setitem(panel.STATE, 'url', URLS[provider] if online else None)
        monkeypatch.setitem(panel.STATE, 'phase', 'ready' if online else 'off')
    select('colab')
    client = TestClient(panel.app, base_url='https://public-panel.example')
    client.post('/login', data={'password': 'regression-password'})
    return SimpleNamespace(panel=panel, client=client, calls=calls, caches=caches,
                           select=select, library_path=library_path)


def test_original_check_never_fetches_or_trusts_metadata(gallery_panel):
    g = gallery_panel
    url = f'/api/gallery/colab/{NAME}/cached'
    path = g.caches['colab'].path / NAME
    path.write_bytes(COLAB_PNG)
    assert g.client.get(url).json() == {'cached': False}
    path.unlink()
    g.panel.GALLERY_LIBRARY.record('colab', NAME, {'prompt': 'metadata only'})
    assert g.client.get(url).json() == {'cached': False}
    path.write_bytes(COLAB_PNG[:24])
    assert g.client.get(url).json() == {'cached': False}
    path.write_bytes(COLAB_PNG)
    g.select('colab', online=False)
    assert g.client.get(url).json() == {'cached': True}
    assert g.client.get(url.replace('colab', 'kaggle')).status_code == 404
    assert g.client.get(url.replace(NAME, 'invalid.png')).status_code == 404
    g.client.delete(url.removesuffix('/cached'))
    path.write_bytes(COLAB_PNG)
    assert g.client.get(url).json() == {'cached': False}
    assert not g.calls


@pytest.mark.parametrize('method,path,status', [
    ('GET', '/api/gallery/colab/'+NAME+'/cached', 401),
    ('GET', '/api/gallery', 401), ('POST', '/api/gallery', 401),
    ('DELETE', '/api/gallery/colab/'+NAME, 401),
    ('GET', '/files/'+NAME, 401),
])
def test_gallery_and_cached_files_require_panel_login(gallery_panel, method, path, status):
    g = gallery_panel
    assert g.client.post('/api/gallery', json={'name': NAME, 'prompt': 'private prompt'}).status_code == 200
    g.client.post('/logout', follow_redirects=False)
    response = g.client.request(method, path, json={'name': NAME}, follow_redirects=False,
                                headers={'Authorization': 'Bearer '+KEY})
    assert response.status_code == status
    assert 'private prompt' not in response.text
    assert len(g.calls) == 1


def test_client_bearer_reads_cached_images_but_cannot_manage_gallery(gallery_panel):
    g = gallery_panel
    assert g.client.post('/api/gallery', json={'name': NAME, 'prompt': 'private prompt'}).status_code == 200
    g.client.post('/logout', follow_redirects=False)
    assert g.client.get('/files/'+NAME, follow_redirects=False).status_code == 302
    auth = {'Authorization': 'Bearer client-key'}
    image = g.client.get('/files/'+NAME, headers=auth)
    assert image.status_code == 200 and image.content == COLAB_PNG
    for method, path in [('GET', '/api/gallery'), ('POST', '/api/gallery'),
                         ('DELETE', '/api/gallery/colab/'+NAME)]:
        response = g.client.request(method, path, headers=auth, json={'name': NAME}, follow_redirects=False)
        assert response.status_code == 401 and 'private prompt' not in response.text
    assert (g.caches['colab'].path/NAME).read_bytes() == COLAB_PNG
    assert len(g.calls) == 1


def test_gallery_save_uses_owned_runtime_and_png_dimensions(gallery_panel):
    g = gallery_panel
    result = g.client.post('/api/gallery', json={
        'name': NAME, 'provider': 'colab', 'prompt': 'artist prompt, landscape',
        'basePrompt': 'landscape', 'neg': 'blurry',
        'artist': {'id': 'artist-1', 'name': 'Favorite artist', 'prompt': 'artist prompt'},
        'steps': 8, 'seed': '9007199254740993', 'wf': 'six-lora', 'upscale': False,
        'size': '9999x9999', 'width': 9999, 'height': 9999,
        'url': 'https://untrusted.example/files/'+NAME, 'access_token': 'private-token',
    })
    assert result.status_code == 200
    item = result.json()['item']
    assert item['size'] == '2x3' and item['seed'] == '9007199254740993'
    assert item['prompt'] == 'artist prompt, landscape' and item['basePrompt'] == 'landscape'
    assert item['artist']['prompt'] == 'artist prompt' and item['wf'] == 'six-lora'
    assert item['url'] == '/koma-colab/files/'+NAME
    assert len(g.calls) == 1
    assert str(g.calls[0].url) == URLS['colab']+'/files/'+NAME
    assert g.calls[0].headers['authorization'] == 'Bearer '+KEY
    assert (g.caches['colab'].path/NAME).read_bytes() == COLAB_PNG
    listing = g.client.get('/api/gallery').json()
    assert listing['total'] == 1 and listing['items'][0]['size'] == '2x3'
    assert 'untrusted.example' not in json.dumps(listing)
    assert 'private-token' not in json.dumps(listing)


@pytest.mark.parametrize('body', [
    {'url': 'https://untrusted.example/files/'+NAME},
    {'url': '//untrusted.example/files/'+NAME},
    {'name': NAME, 'provider': 'kaggle'},
    {'name': '../'+NAME}, {'name': 'sub/'+NAME},
])
def test_gallery_save_rejects_foreign_urls_providers_and_paths(gallery_panel, body):
    g = gallery_panel
    result = g.client.post('/api/gallery', json=body)
    assert result.status_code == 400
    assert not g.calls
    assert g.client.get('/api/gallery').json()['total'] == 0
    assert not list(g.caches['colab'].path.iterdir())


@pytest.mark.parametrize('url', [
    '/koma-colab/files/'+NAME,
    'https://public-panel.example/koma-colab/files/'+NAME,
    URLS['colab']+'/files/'+NAME,
])
def test_gallery_accepted_result_url_only_fetches_current_provider(gallery_panel, url):
    g = gallery_panel
    assert g.client.post('/api/gallery', json={'url': url}).status_code == 200
    assert len(g.calls) == 1 and str(g.calls[0].url) == URLS['colab']+'/files/'+NAME


def test_shared_gallery_and_same_named_images_survive_both_provider_shutdowns(gallery_panel, monkeypatch):
    from panel.gallery_library import GalleryLibrary
    g = gallery_panel
    for provider, prompt in [('colab', 'Colab image'), ('kaggle', 'Kaggle image')]:
        g.select(provider)
        assert g.client.post('/api/gallery', json={'name': NAME, 'prompt': prompt}).status_code == 200
    assert len(g.calls) == 2
    # Reopening the database simulates new panel processes; only disk remains.
    monkeypatch.setattr(g.panel, 'GALLERY_LIBRARY', GalleryLibrary(g.library_path))
    for provider, data, size in [('colab', COLAB_PNG, '2x3'), ('kaggle', KAGGLE_PNG, '3x2')]:
        g.select(provider, online=False)
        listing = g.client.get('/api/gallery').json()
        assert listing['total'] == 2
        items = {item['provider']: item for item in listing['items']}
        assert items['colab']['url'] == '/koma-colab/files/'+NAME
        assert items['kaggle']['url'] == '/koma/files/'+NAME
        assert len({item['id'] for item in listing['items']}) == 2
        assert items[provider]['size'] == size
        assert g.client.get('/files/'+NAME).content == data
    assert len(g.calls) == 2


def test_offline_gallery_scan_recovers_historical_cache_without_erasing_metadata(gallery_panel):
    g = gallery_panel
    historical = 'koma_1234567891_1234abcd.png'
    (g.caches['colab'].path/historical).write_bytes(COLAB_PNG)
    g.select('colab', online=False)
    listing = g.client.get('/api/gallery').json()
    assert listing['total'] == 1 and listing['items'][0]['size'] == '2x3'
    assert not g.calls
    result = g.client.post('/api/gallery', json={'name': historical, 'prompt': 'Saved prompt', 'wf': 'six-lora'})
    assert result.status_code == 200
    assert g.client.get('/files/'+historical).content == COLAB_PNG
    item = g.client.get('/api/gallery').json()['items'][0]
    assert item['prompt'] == 'Saved prompt' and item['wf'] == 'six-lora'
    assert not g.calls


def test_gallery_uncached_image_offline_is_not_recorded(gallery_panel):
    g = gallery_panel
    g.select('colab', online=False)
    result = g.client.post('/api/gallery', json={'name': NAME, 'prompt': 'Not downloaded'})
    assert result.status_code == 503
    assert g.client.get('/api/gallery').json()['total'] == 0
    assert not g.calls


def test_cross_provider_gallery_urls_reject_external_provider_link(gallery_panel, monkeypatch):
    g = gallery_panel
    assert g.client.post('/api/gallery', json={'name': NAME}).status_code == 200
    g.select('kaggle', online=False)
    monkeypatch.setenv('KOMA_PROVIDER_LINKS', json.dumps({'colab': '//untrusted.example/'}))
    item = g.client.get('/api/gallery').json()['items'][0]
    assert item['url'] == '/koma-colab/files/'+NAME


def test_offline_gallery_delete_removes_file_and_metadata_and_is_idempotent(gallery_panel):
    g = gallery_panel
    assert g.client.post('/api/gallery', json={'name': NAME, 'prompt': 'Delete me'}).status_code == 200
    g.select('colab', online=False)
    response = g.client.delete('/api/gallery/colab/'+NAME)
    assert response.status_code == 200 and response.json() == {'ok': True, 'deleted': True}
    assert not (g.caches['colab'].path/NAME).exists()
    assert g.client.get('/api/gallery').json()['total'] == 0
    assert g.client.get('/files/'+NAME).status_code == 404
    repeated = g.client.delete('/api/gallery/colab/'+NAME)
    assert repeated.status_code == 200 and repeated.json() == {'ok': True, 'deleted': False}
    assert len(g.calls) == 1


def test_gallery_delete_cannot_remove_other_providers_image(gallery_panel):
    g = gallery_panel
    for provider in ('colab', 'kaggle'):
        g.select(provider)
        assert g.client.post('/api/gallery', json={'name': NAME}).status_code == 200
    g.select('kaggle', online=False)
    response = g.client.delete('/api/gallery/colab/'+NAME)
    assert response.status_code == 404
    assert g.client.get('/api/gallery').json()['total'] == 2
    assert (g.caches['colab'].path/NAME).read_bytes() == COLAB_PNG
    assert (g.caches['kaggle'].path/NAME).read_bytes() == KAGGLE_PNG
    assert len(g.calls) == 2


@pytest.mark.parametrize('name', ['..%5c'+NAME, '%2e%2e%2f'+NAME, 'other.png'])
def test_gallery_delete_rejects_invalid_paths_without_touching_files(gallery_panel, name):
    g = gallery_panel
    assert g.client.post('/api/gallery', json={'name': NAME}).status_code == 200
    result = g.client.delete('/api/gallery/colab/'+name)
    assert result.status_code in (400, 404)
    assert (g.caches['colab'].path/NAME).read_bytes() == COLAB_PNG
    assert g.client.get('/api/gallery').json()['total'] == 1
    assert len(g.calls) == 1


def test_deleted_gallery_image_does_not_return_after_late_cache_scan_or_restart(gallery_panel, monkeypatch):
    from panel.gallery_library import GalleryLibrary
    g = gallery_panel
    assert g.client.post('/api/gallery', json={'name': NAME}).status_code == 200
    g.select('colab', online=False)
    assert g.client.delete('/api/gallery/colab/'+NAME).json()['deleted'] is True
    # A late download can leave an old file after deletion; scanning must honor
    # the persisted tombstone instead of silently recreating the user's entry.
    (g.caches['colab'].path/NAME).write_bytes(COLAB_PNG)
    monkeypatch.setattr(g.panel, 'GALLERY_LIBRARY', GalleryLibrary(g.library_path))
    assert g.client.get('/api/gallery').json()['total'] == 0
    assert len(g.calls) == 1


@pytest.mark.parametrize('method,path', [('GET', '/files/'+NAME), ('POST', '/api/gallery')])
def test_delete_during_cold_fetch_discards_late_png_and_rejects_result(gallery_panel, monkeypatch, method, path):
    g = gallery_panel
    image = g.caches['colab'].path/NAME
    def delete_during_fetch(url, name, key):
        g.panel.GALLERY_LIBRARY.delete('colab', name)
        image.write_bytes(COLAB_PNG)
        return image
    monkeypatch.setattr(g.caches['colab'], 'fetch', delete_during_fetch)
    response = g.client.request(method, path, json={'name': NAME})
    assert response.status_code == 404
    assert not image.exists()
    assert g.client.get('/api/gallery').json()['total'] == 0
    assert not g.calls
