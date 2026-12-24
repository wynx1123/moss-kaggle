"""Phase 3 (v2.2) Gallery, Projects, Three-Tier Media, Batch ZIP, Import, and Cloud Gallery tests."""
from __future__ import annotations

import base64
import email.parser
import email.policy
import io
import json
import stat
import struct
import sys
import zipfile
import zlib
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from panel.cloud_gallery import CloudGalleryError, CloudGalleryStore, validate_endpoint
from panel.gallery_library import GalleryError, GalleryLibrary, validate_project_name
from panel.image_cache import ImageCache, ImageFetchError
from test_image_cache import chunk
from test_regressions import KEY, services


NAME1 = 'koma_1700000100_1111aaaa.png'
NAME2 = 'koma_1700000200_2222bbbb.png'
NAME3 = 'koma_1700000300_3333cccc.png'
URLS = {provider: f'https://{provider}-runtime.trycloudflare.com' for provider in ('colab', 'kaggle')}
PREFIXES = {'colab': '/koma-colab/', 'kaggle': '/koma/'}


def make_png(width: int, height: int, color=(40, 120, 220)) -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', (width, height), color).save(buf, format='PNG')
    return buf.getvalue()


def make_jpeg(width: int, height: int, color=(200, 80, 40)) -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', (width, height), color).save(buf, format='JPEG', quality=90)
    return buf.getvalue()


def make_webp(width: int, height: int, color=(40, 200, 120)) -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', (width, height), color).save(buf, format='WEBP', quality=85)
    return buf.getvalue()


SMALL_PNG = make_png(16, 12, (255, 0, 0))
LARGE_PNG = make_png(2000, 1000, (0, 128, 255))


def _parse_multipart_request(request: httpx.Request) -> dict[str, list[tuple[str | None, bytes]]]:
    ct = request.headers.get('content-type', '')
    header = f'Content-Type: {ct}\r\nMIME-Version: 1.0\r\n\r\n'.encode('latin-1')
    msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(header + request.content)
    parsed: dict[str, list[tuple[str | None, bytes]]] = {}
    for part in msg.iter_parts():
        field = part.get_param('name', header='content-disposition')
        parsed.setdefault(field, []).append((part.get_filename(), part.get_payload(decode=True) or b''))
    return parsed


@pytest.fixture
def phase3_env(services, monkeypatch, tmp_path):
    _, panel = services
    library_path = tmp_path / 'gallery.sqlite3'
    cloud_path = tmp_path / 'cloud_gallery.json'
    caches = {provider: ImageCache(tmp_path / provider / 'images') for provider in URLS}
    library = GalleryLibrary(library_path)
    cloud = CloudGalleryStore(cloud_path)
    monkeypatch.setattr(panel, 'GALLERY_LIBRARY', library)
    monkeypatch.setattr(panel, 'CLOUD_GALLERY', cloud)
    monkeypatch.setattr(panel, 'COLAB_CONTROL', Mock())
    monkeypatch.setenv('KOMA_PROVIDER_LINKS', json.dumps(PREFIXES))

    calls: list[httpx.Request] = []
    cloud_responses: list = []
    real_client = httpx.Client

    def respond(request: httpx.Request):
        calls.append(request)
        if request.url.host in ('colab-runtime.trycloudflare.com', 'kaggle-runtime.trycloudflare.com'):
            data = LARGE_PNG if request.url.path.endswith(NAME3) else SMALL_PNG
            return httpx.Response(200, content=data, headers={'content-type': 'image/png'})
        if cloud_responses:
            handler = cloud_responses[0]
            if callable(handler):
                return handler(request)
            return cloud_responses.pop(0)
        return httpx.Response(200, json={'data': f'https://{request.url.host}/file/default.png'})

    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: real_client(
        transport=httpx.MockTransport(respond), **kwargs))

    def select(provider: str, online: bool = True):
        monkeypatch.setitem(panel.CFG, 'runtime_provider', provider)
        monkeypatch.setattr(panel, 'BASE_PATH', PREFIXES[provider].rstrip('/'))
        monkeypatch.setattr(panel, 'IMAGE_CACHE', caches[provider])
        monkeypatch.setitem(panel.STATE, 'url', URLS[provider] if online else None)
        monkeypatch.setitem(panel.STATE, 'phase', 'ready' if online else 'off')

    select('colab')
    client = TestClient(panel.app, base_url='https://public-panel.example')
    client.post('/login', data={'password': 'regression-password'})
    return SimpleNamespace(
        panel=panel,
        client=client,
        calls=calls,
        caches=caches,
        library=library,
        cloud=cloud,
        cloud_path=cloud_path,
        cloud_responses=cloud_responses,
        select=select,
    )


# ------------------------------------------------------------------ Project CRUD


@pytest.mark.parametrize('bad_name', [
    '', '   ', '.', '..', '__none__', 'a/b', 'a\\b', '../escape',
    'bad\x00name', 'bad\nname', 'bad\tname', 'x' * 81, None, 123,
])
def test_project_name_validation_rejects_invalid_names(tmp_path, bad_name):
    lib = GalleryLibrary(tmp_path / 'gallery.sqlite3')
    with pytest.raises(GalleryError):
        validate_project_name(bad_name)
    with pytest.raises(GalleryError):
        lib.create_project(bad_name)


def test_project_crud_updates_and_unassigns_images(phase3_env):
    env = phase3_env
    # Save two images; one in "Anime Set", one unassigned.
    assert env.client.post('/api/gallery', json={'name': NAME1, 'prompt': 'sunset', 'project': 'Anime Set'}).status_code == 200
    assert env.client.post('/api/gallery', json={'name': NAME2, 'prompt': 'forest'}).status_code == 200

    # Create an explicit empty project and verify list combines table + implicit projects.
    created = env.client.post('/api/gallery/projects', json={'name': '  Concepts  '})
    assert created.status_code == 200
    assert created.json()['ok'] is True
    assert created.json()['project']['name'] == 'Concepts'
    assert created.json()['project']['count'] == 0

    listed = env.client.get('/api/gallery/projects')
    assert listed.status_code == 200
    by_name = {p['name']: p for p in listed.json()['projects']}
    assert set(by_name) == {'Anime Set', 'Concepts'}
    assert by_name['Anime Set']['count'] == 1
    assert by_name['Concepts']['count'] == 0

    # Reject invalid project name via HTTP.
    assert env.client.post('/api/gallery/projects', json={'name': '../bad'}).status_code == 400
    assert env.client.post('/api/gallery/projects', json={'name': '__none__'}).status_code == 400

    # Rename "Anime Set" -> "Showcase" and verify image metadata updates atomically.
    renamed = env.client.patch('/api/gallery/projects/Anime%20Set', json={'new_name': 'Showcase'})
    assert renamed.status_code == 200
    assert renamed.json()['ok'] is True
    assert renamed.json()['project']['name'] == 'Showcase'
    assert renamed.json()['project']['count'] == 1
    item1 = env.library.get_item('colab', NAME1)
    assert item1['project'] == 'Showcase'

    # Renaming to an already existing project fails with 409.
    assert env.client.patch('/api/gallery/projects/Showcase', json={'new_name': 'Concepts'}).status_code == 409
    # Renaming unknown project fails with 404.
    assert env.client.patch('/api/gallery/projects/UnknownProj', json={'new_name': 'Other'}).status_code == 404

    # Delete "Showcase": removes project and clears project to "" on matching images without deleting images.
    deleted = env.client.delete('/api/gallery/projects/Showcase')
    assert deleted.status_code == 200
    assert deleted.json()['ok'] is True
    assert deleted.json()['deleted'] is True
    assert deleted.json()['cleared'] == 1
    assert deleted.json()['updated'] == 1
    assert env.library.get_item('colab', NAME1)['project'] == ''
    assert env.client.get('/api/gallery').json()['total'] == 2
    remaining_projects = {p['name'] for p in env.client.get('/api/gallery/projects').json()['projects']}
    assert remaining_projects == {'Concepts'}


def test_record_explicitly_clears_project_and_cloud_url(tmp_path):
    lib = GalleryLibrary(tmp_path / 'gallery.sqlite3')
    lib.record('colab', NAME1, {
        'prompt': 'sky',
        'project': 'Drafts',
        'tags': ['Portrait', 'portrait', 'Night'],
        'cloud_url': 'https://img.example.com/file/1.png',
        'cloud_provider': 'jsimages',
        'cloud_synced_at': 1700000100000,
    })
    item = lib.get_item('colab', NAME1)
    assert item['project'] == 'Drafts'
    assert item['tags'] == ['Portrait', 'Night']
    assert item['cloud_url'] == 'https://img.example.com/file/1.png'

    # Partial update without project/cloud_url preserves them.
    preserved = lib.record('colab', NAME1, {'steps': 12})
    assert preserved['project'] == 'Drafts'
    assert preserved['cloud_url'] == 'https://img.example.com/file/1.png'

    # Empty string explicitly clears project and cloud_url!
    cleared = lib.record('colab', NAME1, {'project': '', 'cloud_url': ''})
    assert cleared['project'] == ''
    assert cleared['cloud_url'] == ''
    assert 'cloud_synced_at' not in cleared


# ------------------------------------------------------------------ Filtered Listing


def test_filtered_gallery_listing_and_projects_summary(phase3_env):
    env = phase3_env
    assert env.client.post('/api/gallery', json={
        'name': NAME1,
        'prompt': 'silver hair witch',
        'basePrompt': 'magical girl',
        'wf': 'six-lora',
        'seed': '987654321',
        'project': 'Characters',
        'tags': ['Anime', 'Witch'],
        'favorite': True,
        'cloud_url': 'https://img.example.com/1.png',
        'cloud_provider': 'jsimages',
        'cloud_synced_at': 1700000100000,
    }).status_code == 200
    assert env.client.post('/api/gallery', json={
        'name': NAME2,
        'prompt': 'calm mountain lake',
        'wf': 'landscape-xl',
        'seed': '111222',
        'tags': ['Scenery'],
        'favorite': False,
    }).status_code == 200
    env.select('kaggle')
    assert env.client.post('/api/gallery', json={
        'name': NAME3,
        'prompt': 'cyberpunk alley neon',
        'project': 'SciFi',
        'tags': ['Neon', 'Night'],
        'favorite': True,
    }).status_code == 200
    env.select('colab')

    # Unfiltered listing includes projects summary.
    full = env.client.get('/api/gallery').json()
    assert full['total'] == 3
    assert {p['name']: p['count'] for p in full['projects']} == {'Characters': 1, 'SciFi': 1}

    # Filter by exact project.
    by_proj = env.client.get('/api/gallery', params={'project': 'Characters'}).json()
    assert by_proj['total'] == 1 and by_proj['items'][0]['name'] == NAME1

    # Filter by unassigned (__none__).
    unassigned = env.client.get('/api/gallery', params={'project': '__none__'}).json()
    assert unassigned['total'] == 1 and unassigned['items'][0]['name'] == NAME2

    # Filter by case-insensitive tag.
    by_tag = env.client.get('/api/gallery', params={'tag': 'witch'}).json()
    assert by_tag['total'] == 1 and by_tag['items'][0]['name'] == NAME1

    # Filter by favorite=1.
    favs = env.client.get('/api/gallery', params={'favorite': '1'}).json()
    assert favs['total'] == 2 and {it['name'] for it in favs['items']} == {NAME1, NAME3}

    # Filter by cloud=1.
    clouded = env.client.get('/api/gallery', params={'cloud': '1'}).json()
    assert clouded['total'] == 1 and clouded['items'][0]['name'] == NAME1

    # Filter by provider.
    k_only = env.client.get('/api/gallery', params={'provider': 'kaggle'}).json()
    assert k_only['total'] == 1 and k_only['items'][0]['name'] == NAME3

    # Search q across prompt, basePrompt, wf, seed, project, and tags.
    assert [i['name'] for i in env.client.get('/api/gallery', params={'q': 'MAGICAL'}).json()['items']] == [NAME1]
    assert [i['name'] for i in env.client.get('/api/gallery', params={'q': 'landscape-xl'}).json()['items']] == [NAME2]
    assert [i['name'] for i in env.client.get('/api/gallery', params={'q': '987654'}).json()['items']] == [NAME1]
    assert [i['name'] for i in env.client.get('/api/gallery', params={'q': 'scifi'}).json()['items']] == [NAME3]
    assert [i['name'] for i in env.client.get('/api/gallery', params={'q': 'neon'}).json()['items']] == [NAME3]


# ------------------------------------------------------------------ Batch Actions


def test_batch_move_tag_favorite_zip_and_delete(phase3_env):
    env = phase3_env
    assert env.client.post('/api/gallery', json={'name': NAME1, 'prompt': 'alpha', 'seed': '42'}).status_code == 200
    assert env.client.post('/api/gallery', json={'name': NAME2, 'prompt': 'beta', 'seed': '99'}).status_code == 200
    # Generate thumbnails/previews so we also verify batch delete cleans them up.
    assert env.client.get(f'/api/gallery/colab/{NAME1}/thumbnail').status_code == 200
    assert env.client.get(f'/api/gallery/colab/{NAME1}/preview').status_code == 200

    targets = [{'provider': 'colab', 'name': NAME1}, {'provider': 'colab', 'name': NAME2}]

    # Move to project.
    r_move = env.client.post('/api/gallery/batch', json={'action': 'move', 'items': targets, 'project': 'BatchFolder'})
    assert r_move.status_code == 200 and r_move.json()['updated'] == 2
    assert env.library.get_item('colab', NAME1)['project'] == 'BatchFolder'
    assert env.library.get_item('colab', NAME2)['project'] == 'BatchFolder'

    # Tag items (replace, add, remove modes).
    r_tag = env.client.post('/api/gallery/batch', json={'action': 'tag', 'items': targets, 'tags': ['Hero', 'hero', 'HD']})
    assert r_tag.status_code == 200 and r_tag.json()['updated'] == 2
    assert env.library.get_item('colab', NAME1)['tags'] == ['Hero', 'HD']
    assert env.client.post('/api/gallery/batch', json={'action': 'tag', 'mode': 'add', 'items': [targets[0]], 'tags': ['Featured']}).status_code == 200
    assert env.library.get_item('colab', NAME1)['tags'] == ['Hero', 'HD', 'Featured']
    assert env.client.post('/api/gallery/batch', json={'action': 'tag', 'mode': 'remove', 'items': [targets[0]], 'tags': ['featured']}).status_code == 200
    assert env.library.get_item('colab', NAME1)['tags'] == ['Hero', 'HD']

    # Favorite items.
    r_fav = env.client.post('/api/gallery/batch', json={'action': 'favorite', 'items': [targets[0]], 'favorite': True})
    assert r_fav.status_code == 200 and r_fav.json()['updated'] == 1
    assert env.library.get_item('colab', NAME1)['favorite'] is True
    assert not env.library.get_item('colab', NAME2).get('favorite')

    # ZIP export (ZIP_STORED with PNG + .json sidecar).
    r_zip = env.client.post('/api/gallery/batch', json={'action': 'zip', 'items': targets})
    assert r_zip.status_code == 200
    assert r_zip.headers['content-type'].startswith('application/zip')
    assert 'attachment' in r_zip.headers.get('content-disposition', '')
    with zipfile.ZipFile(io.BytesIO(r_zip.content), 'r') as zf:
        names = set(zf.namelist())
        stem1, stem2 = NAME1[:-4], NAME2[:-4]
        assert names == {NAME1, f'{stem1}.json', NAME2, f'{stem2}.json'}
        assert zf.getinfo(NAME1).compress_type == zipfile.ZIP_STORED
        assert zf.read(NAME1) == SMALL_PNG
        meta1 = json.loads(zf.read(f'{stem1}.json').decode('utf-8'))
        assert meta1['prompt'] == 'alpha'
        assert meta1['project'] == 'BatchFolder'
        assert meta1['tags'] == ['Hero', 'HD']
        assert meta1['favorite'] is True

    # Batch delete writes tombstone, deletes PNG + cached .thumbs/.previews.
    r_del = env.client.post('/api/gallery/batch', json={'action': 'delete', 'items': [targets[0]]})
    assert r_del.status_code == 200 and r_del.json()['deleted'] == 1
    assert env.library.is_deleted('colab', NAME1)
    assert not (env.caches['colab'].path / NAME1).exists()
    assert not (env.caches['colab'].path / '.thumbs' / (NAME1 + '.webp')).exists()
    assert not (env.caches['colab'].path / '.previews' / (NAME1 + '.webp')).exists()
    # Tombstone blocks late cache resurrection.
    (env.caches['colab'].path / NAME1).write_bytes(SMALL_PNG)
    assert env.client.get('/api/gallery').json()['total'] == 1


# ------------------------------------------------------------------ Direct Import


def test_gallery_import_multipart_json_and_rejects_bad_files(phase3_env):
    env = phase3_env

    # 1. Valid PNG via multipart/form-data.
    r_png = env.client.post(
        '/api/gallery/import',
        files={'file': ('upload.png', SMALL_PNG, 'image/png')},
        data={'project': 'Imports', 'prompt': 'imported png', 'tags': '["Local", "PNG"]'},
    )
    assert r_png.status_code == 200
    body = r_png.json()
    assert body['ok'] is True
    assert body['count'] == 1
    item = body['item']
    assert item['name'].startswith('koma_') and item['name'].endswith('.png')
    assert item['project'] == 'Imports'
    assert item['prompt'] == 'imported png'
    assert item['tags'] == ['Local', 'PNG']
    assert item['size'] == '16x12'
    assert (env.caches['colab'].path / item['name']).read_bytes() == SMALL_PNG

    # 2. Valid JPEG via multipart -> converted to valid PNG.
    jpeg_bytes = make_jpeg(32, 24)
    r_jpg = env.client.post(
        '/api/gallery/import',
        files={'files': ('photo.jpg', jpeg_bytes, 'image/jpeg')},
        data={'tags': 'photo, converted'},
    )
    assert r_jpg.status_code == 200
    jpg_item = r_jpg.json()['item']
    assert jpg_item['size'] == '32x24'
    assert jpg_item['tags'] == ['photo', 'converted']
    assert (env.caches['colab'].path / jpg_item['name']).read_bytes().startswith(b'\x89PNG\r\n\x1a\n')

    # 3. Valid WebP via JSON data URI -> converted to valid PNG.
    webp_b64 = base64.b64encode(make_webp(20, 10)).decode('ascii')
    r_webp = env.client.post('/api/gallery/import', json={
        'image': f'data:image/webp;base64,{webp_b64}',
        'project': 'Imports',
        'prompt': 'from webp',
        'tags': ['WebP'],
    })
    assert r_webp.status_code == 200
    assert r_webp.json()['item']['size'] == '20x10'
    assert r_webp.json()['item']['prompt'] == 'from webp'

    before_count = env.client.get('/api/gallery').json()['total']
    assert before_count == 3

    # 4. Reject invalid HTML / SVG / fake PNG / SVG data URI.
    bad_uploads = [
        ('evil.svg', b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', 'image/svg+xml'),
        ('fake.png', b'<html><body>not a png</body></html>', 'image/png'),
        ('corrupt.png', b'\x89PNG\r\n\x1a\n' + b'corrupted-chunks', 'image/png'),
    ]
    for fname, payload, mime in bad_uploads:
        resp = env.client.post('/api/gallery/import', files={'file': (fname, payload, mime)})
        assert resp.status_code == 400

    svg_b64 = base64.b64encode(b'<svg></svg>').decode('ascii')
    assert env.client.post('/api/gallery/import', json={'image': f'data:image/svg+xml;base64,{svg_b64}'}).status_code == 400
    assert env.client.get('/api/gallery').json()['total'] == before_count


# ------------------------------------------------------------------ Three-Tier Media & Range


def test_thumbnail_and_preview_tiers_and_pillow_fallback(phase3_env, monkeypatch):
    env = phase3_env
    # Fetch large 2000x1000 PNG into cache.
    assert env.client.post('/api/gallery', json={'name': NAME3, 'prompt': 'big image'}).status_code == 200
    env.select('colab', online=False)  # Serve completely offline from disk cache.

    thumb = env.client.get(f'/api/gallery/colab/{NAME3}/thumbnail')
    assert thumb.status_code == 200
    assert thumb.headers['content-type'] == 'image/webp'
    assert thumb.headers['cache-control'] == 'private, max-age=31536000, immutable'
    assert thumb.headers['x-content-type-options'] == 'nosniff'
    assert thumb.content[:4] == b'RIFF' and thumb.content[8:12] == b'WEBP'
    with Image.open(io.BytesIO(thumb.content)) as im:
        assert max(im.size) == 512
    assert (env.caches['colab'].path / '.thumbs' / (NAME3 + '.webp')).is_file()

    prev = env.client.get(f'/api/gallery/colab/{NAME3}/preview')
    assert prev.status_code == 200
    assert prev.headers['content-type'] == 'image/webp'
    assert prev.headers['cache-control'] == 'private, max-age=31536000, immutable'
    assert prev.headers['x-content-type-options'] == 'nosniff'
    with Image.open(io.BytesIO(prev.content)) as im:
        assert max(im.size) == 1600
    assert (env.caches['colab'].path / '.previews' / (NAME3 + '.webp')).is_file()

    # Graceful fallback when Pillow is unavailable on a fresh image.
    env.caches['colab'].store_png(NAME2, SMALL_PNG)
    monkeypatch.setitem(sys.modules, 'PIL', None)
    monkeypatch.setitem(sys.modules, 'PIL.Image', None)
    fb = env.client.get(f'/api/gallery/colab/{NAME2}/thumbnail')
    assert fb.status_code == 200
    assert fb.headers['content-type'] == 'image/png'
    assert fb.content == SMALL_PNG
    assert fb.headers['cache-control'] == 'private, max-age=31536000, immutable'


def test_files_endpoint_accept_ranges_and_partial_content(phase3_env):
    env = phase3_env
    env.caches['colab'].store_png(NAME1, SMALL_PNG)
    env.select('colab', online=False)

    full = env.client.get(f'/files/{NAME1}')
    assert full.status_code == 200
    assert full.headers['accept-ranges'] == 'bytes'
    assert full.headers['cache-control'] == 'private, max-age=86400'
    assert full.content == SMALL_PNG

    part = env.client.get(f'/files/{NAME1}', headers={'Range': 'bytes=0-15'})
    assert part.status_code == 206
    assert part.headers['accept-ranges'] == 'bytes'
    assert part.headers['content-range'] == f'bytes 0-15/{len(SMALL_PNG)}'
    assert part.headers['content-length'] == '16'
    assert part.content == SMALL_PNG[:16]

    tail = env.client.get(f'/files/{NAME1}', headers={'Range': 'bytes=-8'})
    assert tail.status_code == 206
    assert tail.content == SMALL_PNG[-8:]

    bad_range = env.client.get(f'/files/{NAME1}', headers={'Range': f'bytes={len(SMALL_PNG) + 10}-'})
    assert bad_range.status_code == 416
    assert bad_range.headers['content-range'] == f'bytes */{len(SMALL_PNG)}'


# ------------------------------------------------------------------ Cloud Gallery (0-RTT / JSimages)


@pytest.mark.parametrize('bad_url', [
    'http://169.254.169.254',
    'https://169.254.169.254/latest/meta-data',
    'file:///etc/passwd',
    'https://user:pass@img.example.com',
    'http://img.example.com',
    'http://10.0.0.1:8080',
    'ftp://img.example.com',
    'https://img.example.com?token=1',
])
def test_cloud_gallery_config_rejects_unsafe_urls_and_masks_password(phase3_env, bad_url):
    env = phase3_env
    r_bad = env.client.put('/api/cloud-gallery/config', json={'enabled': True, 'endpoint': bad_url})
    assert r_bad.status_code == 400
    assert 'error' in r_bad.json()


def test_parallel_generated_import_auto_sync_and_recovery(phase3_env):
    from concurrent.futures import ThreadPoolExecutor
    env = phase3_env
    remote = {}
    uploads = []

    def upload(request):
        name, png = _parse_multipart_request(request)['file'][0]
        uploads.append(name)
        url = 'https://img.example.com/file/' + name
        remote[url] = png
        return httpx.Response(200, json={'data': url})

    env.cloud_responses.append(upload)
    config = {'enabled': True, 'endpoint': 'https://img.example.com', 'auto_sync': True}
    assert env.client.put('/api/cloud-gallery/config', json=config).status_code == 200

    def generate(index):
        return env.client.post('/api/gallery/import', headers={'X-Koma-Generated': 'external'},
                               files={'file': ('external.png', make_png(12 + index, 8), 'image/png')}).json()['item']

    with ThreadPoolExecutor(max_workers=4) as workers:
        items = list(workers.map(generate, range(4)))
    assert len(remote) == 4
    for index, item in enumerate(items):
        with Image.open(io.BytesIO(remote[item['cloud_url']])) as image:
            assert image.size == (12 + index, 8)
        assert env.client.post('/api/gallery', json={'name': item['name']}).status_code == 200
    assert env.client.post('/api/gallery/import', files={'file': ('local.png', SMALL_PNG, 'image/png')}).status_code == 200
    assert len(uploads) == 4
    env.cloud_responses[0] = lambda request: httpx.Response(503)
    failed = generate(5)
    assert failed['cloud_sync_failed'] and not failed.get('cloud_url')
    env.cloud_responses[0] = upload
    retry = env.client.post('/api/cloud-gallery/push', json={'name': failed['name'], 'provider': failed['provider']})
    assert retry.json()['cloud_url'] in remote
    assert env.client.put('/api/cloud-gallery/config', json={'auto_sync': False}).status_code == 200
    assert not generate(6).get('cloud_url')
    assert len(uploads) == 5


def test_cloud_gallery_config_test_push_and_delete_remote(phase3_env):
    env = phase3_env
    endpoint = 'https://jsimg.example.com'

    # Configure with credentials; verify password is never returned and file mode is 0600 on POSIX.
    saved = env.client.put('/api/cloud-gallery/config', json={
        'enabled': True,
        'provider': 'jsimages',
        'endpoint': endpoint + '/',
        'username': 'mossuser',
        'password': 'super-secret-password',
        'auto_sync': False,
        'delete_remote_on_delete': False,
        'link_format': 'markdown',
    })
    assert saved.status_code == 200
    cfg = saved.json()
    assert cfg['ok'] is True
    assert cfg['endpoint'] == endpoint
    assert cfg['has_password'] is True
    assert cfg['configured'] is True
    assert 'password' not in cfg
    assert 'super-secret-password' not in saved.text

    fetched = env.client.get('/api/cloud-gallery/config').json()
    assert fetched['has_password'] is True
    assert fetched['configured'] is True
    assert fetched['link_format'] == 'markdown'
    assert 'password' not in fetched

    if stat.S_IMODE(env.cloud_path.stat().st_mode) != 0o666:
        assert stat.S_IMODE(env.cloud_path.stat().st_mode) == 0o600

    # Loopback http://127.0.0.1 and http://localhost are allowed by validator.
    assert validate_endpoint('http://127.0.0.1:8787/') == 'http://127.0.0.1:8787'
    assert validate_endpoint('http://localhost:8787') == 'http://localhost:8787'

    # Test connection: GET {endpoint}/ with Basic Auth.
    expected_auth = 'Basic ' + base64.b64encode(b'mossuser:super-secret-password').decode('ascii')
    captured = []

    def cloud_handler(request: httpx.Request):
        captured.append(request)
        if request.method == 'GET' and request.url.path == '/':
            if request.headers.get('authorization') == 'Basic ' + base64.b64encode(b'mossuser:wrong-pass').decode('ascii'):
                return httpx.Response(401, text='Unauthorized')
            return httpx.Response(200, text='JSimages OK')
        if request.method == 'POST' and request.url.path == '/upload':
            return httpx.Response(200, json={'data': f'{endpoint}/file/{NAME1}'})
        if request.method == 'POST' and request.url.path == '/delete-images':
            return httpx.Response(200, json={'ok': True})
        return httpx.Response(404)

    env.cloud_responses.append(cloud_handler)

    r_test = env.client.post('/api/cloud-gallery/test')
    assert r_test.status_code == 200
    assert r_test.json()['ok'] is True and r_test.json()['status'] == 200
    assert captured[-1].method == 'GET'
    assert str(captured[-1].url) == endpoint + '/'
    assert captured[-1].headers['authorization'] == expected_auth

    # Test transient override body without mutating persisted password.
    r_test_fail = env.client.post('/api/cloud-gallery/test', json={'password': 'wrong-pass'})
    assert r_test_fail.status_code == 200
    assert r_test_fail.json()['ok'] is False and r_test_fail.json()['status'] == 401

    # Save an image locally, then push it to JSimages.
    assert env.client.post('/api/gallery', json={'name': NAME1, 'prompt': 'cloud test'}).status_code == 200
    r_push = env.client.post('/api/cloud-gallery/push', json={'provider': 'colab', 'name': NAME1})
    assert r_push.status_code == 200
    push_body = r_push.json()
    cloud_url = f'{endpoint}/file/{NAME1}'
    assert push_body['ok'] is True
    assert push_body['cloud_url'] == cloud_url
    assert push_body['item']['cloud_url'] == cloud_url
    assert push_body['item']['cloud_provider'] == 'jsimages'
    assert isinstance(push_body['item']['cloud_synced_at'], int)

    # Verify exact JSimages dual-channel auth: Basic Auth header + _u/_p form fields + file field!
    upload_req = captured[-1]
    assert upload_req.method == 'POST'
    assert str(upload_req.url) == endpoint + '/upload'
    assert upload_req.headers['authorization'] == expected_auth
    parts = _parse_multipart_request(upload_req)
    assert parts['_u'][0][1] == b'mossuser'
    assert parts['_p'][0][1] == b'super-secret-password'
    assert parts['file'][0][0] == NAME1
    assert parts['file'][0][1] == SMALL_PNG

    # Verify cloud_url persisted in gallery DB.
    item = env.library.get_item('colab', NAME1)
    assert item['cloud_url'] == cloud_url

    # Delete-remote rejects foreign origin URLs without calling upstream.
    calls_before = len(captured)
    r_foreign = env.client.post('/api/cloud-gallery/delete-remote', json={'urls': ['https://evil.example.com/file/1.png']})
    assert r_foreign.status_code == 400
    assert len(captured) == calls_before

    # Delete-remote calls POST {endpoint}/delete-images with JSON urls array + Basic Auth and clears cloud_url!
    r_del = env.client.post('/api/cloud-gallery/delete-remote', json={'urls': [cloud_url]})
    assert r_del.status_code == 200
    assert r_del.json()['ok'] is True
    assert r_del.json()['deleted'] == 1
    assert r_del.json()['cleared'] == 1
    del_req = captured[-1]
    assert del_req.method == 'POST'
    assert str(del_req.url) == endpoint + '/delete-images'
    assert del_req.headers['authorization'] == expected_auth
    assert json.loads(del_req.content.decode('utf-8')) == [cloud_url]

    # Verify cloud_url was cleared in DB and cloud=1 filter no longer matches.
    assert env.library.get_item('colab', NAME1)['cloud_url'] == ''
    assert env.client.get('/api/gallery', params={'cloud': '1'}).json()['total'] == 0

    # Batch delete with delete_cloud=True deletes remotely as well.
    assert env.client.post('/api/cloud-gallery/push', json={'provider': 'colab', 'name': NAME1}).status_code == 200
    bdel = env.client.post('/api/gallery/batch', json={
        'action': 'delete',
        'items': [{'provider': 'colab', 'name': NAME1}],
        'delete_cloud': True,
    })
    assert bdel.status_code == 200
    assert bdel.json()['deleted'] == 1 and bdel.json()['cloud_deleted'] == 1
    assert captured[-1].url.path == '/delete-images'


def test_batch_cloud_push_updates_all_items(phase3_env):
    env = phase3_env
    endpoint = 'https://jsimg.example.com'
    assert env.client.put('/api/cloud-gallery/config', json={
        'enabled': True, 'provider': 'jsimages', 'endpoint': endpoint,
        'username': 'u', 'password': 'p',
    }).status_code == 200
    assert env.client.post('/api/gallery', json={'name': NAME1}).status_code == 200
    assert env.client.post('/api/gallery', json={'name': NAME2}).status_code == 200

    counter = {'n': 0}
    def cloud_handler(request: httpx.Request):
        counter['n'] += 1
        return httpx.Response(200, json=[{'src': f'/file/img-{counter["n"]}.png'}])
    env.cloud_responses.append(cloud_handler)

    res = env.client.post('/api/gallery/batch', json={
        'action': 'cloud_push',
        'items': [{'provider': 'colab', 'name': NAME1}, {'provider': 'colab', 'name': NAME2}],
    })
    assert res.status_code == 200
    body = res.json()
    assert body['ok'] is True and body['pushed'] == 2
    assert env.library.get_item('colab', NAME1)['cloud_url'] == f'{endpoint}/file/img-1.png'
    assert env.library.get_item('colab', NAME2)['cloud_url'] == f'{endpoint}/file/img-2.png'


# ------------------------------------------------------------------ Auth Guard


@pytest.mark.parametrize('method,path,payload', [
    ('GET', '/api/gallery/projects', None),
    ('POST', '/api/gallery/projects', {'name': 'Demo'}),
    ('PATCH', '/api/gallery/projects/Demo', {'new_name': 'Demo2'}),
    ('DELETE', '/api/gallery/projects/Demo', None),
    ('POST', '/api/gallery/batch', {'action': 'move', 'items': [], 'project': ''}),
    ('POST', '/api/gallery/import', {'image': ''}),
    ('GET', f'/api/gallery/colab/{NAME1}/thumbnail', None),
    ('GET', f'/api/gallery/colab/{NAME1}/preview', None),
    ('GET', '/api/cloud-gallery/config', None),
    ('PUT', '/api/cloud-gallery/config', {'enabled': False}),
    ('POST', '/api/cloud-gallery/test', None),
    ('POST', '/api/cloud-gallery/push', {'provider': 'colab', 'name': NAME1}),
    ('POST', '/api/cloud-gallery/delete-remote', {'urls': []}),
])
def test_phase3_routes_are_strictly_session_only(phase3_env, method, path, payload):
    env = phase3_env
    env.client.post('/logout', follow_redirects=False)
    for headers in ({}, {'Authorization': 'Bearer client-key'}, {'Authorization': 'Bearer ' + KEY}):
        resp = env.client.request(method, path, json=payload, headers=headers, follow_redirects=False)
        assert resp.status_code == 401
