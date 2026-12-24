"""Python media gallery, streaming and durable generation without external GPUs."""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import ssl
import struct
import threading
from types import SimpleNamespace
import urllib.parse
import zipfile

from fastapi.testclient import TestClient
import httpx
import pytest

from panel.gallery_library import GalleryError, GalleryLibrary
from panel.image_cache import ImageCache, ImageFetchError
from panel.media_cache import MEDIA_CHUNK_BYTES, valid_video_file
from panel.queue_store import QueueError, QueueStore, validate_snapshot
from test_image_cache import PNG, mock_http
from test_regressions import services  # noqa: F401
from test_studio_backend import node, studio_env  # noqa: F401


FIXTURES = Path(__file__).parent / 'fixtures'
MP4 = (FIXTURES / 'tiny_video.mp4').read_bytes()
WEBM = (FIXTURES / 'tiny_video.webm').read_bytes()
PNG_NAME = 'koma_1700000000_a1b2c3d4.png'
MP4_NAME = 'koma_1700000001_a1b2c3d4.mp4'
WEBM_NAME = 'koma_1700000002_a1b2c3d4.webm'
ASSET = {'provider': 'kaggle', 'name': PNG_NAME}
VIDEO_SNAPSHOT = {'job_type': 'video', 'profile': 'wan', 'width': 512, 'height': 896,
                  'frames': 81, 'fps': 24, 'wf': 'video-test', 'mode': 'ref2v',
                  'prompt': 'camera moves', 'reference_images': [ASSET],
                  'bindings': {'prompt': {'node_id': '1', 'input': 'text'}}}
H3_SNAPSHOT = {'job_type': 'video', 'profile': 'minimax-h3', 'mode': 't2v', 'wf': 'local-h3',
               'width': 512, 'height': 896, 'frames': 124, 'fps': 24, 'prompt': 'camera moves'}


@pytest.fixture
def media_env(services):
    _, panel = services
    client = TestClient(panel.app)
    client.cookies.set('koma_session', panel.make_session_token())
    client.headers['Origin'] = 'http://testserver'
    return panel, client


def import_video(client, data=MP4, mime='video/mp4', metadata=None):
    headers = {'Content-Type': mime}
    if metadata is not None:
        headers['X-Koma-Metadata'] = urllib.parse.quote(json.dumps(metadata))
    return client.post('/api/gallery/media', content=data, headers=headers)


def remember_png(panel):
    path = panel.IMAGE_CACHE.store_png(PNG_NAME, PNG)
    return panel._remember_image(path)


@pytest.mark.parametrize('data,mime', [(MP4, 'video/mp4'), (WEBM, 'video/webm')])
def test_video_import_offline_gallery_playback_range_and_delete(media_env, data, mime):
    panel, client = media_env
    result = import_video(client, data, mime, {'duration_sec': 1, 'fps': 5, 'frame_count': 5})
    assert result.status_code == 200, result.text
    assert result.headers['cache-control'] == 'no-store'
    item = result.json()['items'][0]
    name = item['name']
    assert item['media_type'] == 'video' and item['mime_type'] == mime
    assert item['duration_sec'] == 1 and item['fps'] == 5 and item['frame_count'] == 5
    assert item['operation'] == 'import'
    assert client.get('/api/gallery').json()['total'] == 1
    full = client.get('/files/' + name)
    assert full.content == data and full.headers['content-type'] == mime
    part = client.get('/files/' + name, headers={'Range': 'bytes=5-22'})
    assert part.status_code == 206 and part.content == data[5:23]
    assert part.headers['content-range'] == f'bytes 5-22/{len(data)}'
    assert part.headers['content-length'] == '18'
    tail = client.get('/files/' + name, headers={'Range': 'bytes=-7'})
    assert tail.content == data[-7:]
    assert client.get('/files/' + name, headers={'Range': f'bytes={len(data)}-'}).status_code == 416
    assert client.get(f'/api/gallery/kaggle/{name}/thumbnail').status_code == 200
    assert client.delete('/api/gallery/kaggle/' + name).status_code == 200
    assert client.get('/files/' + name).status_code == 404
    assert client.get('/api/gallery').json()['total'] == 0
    assert not (panel.IMAGE_CACHE.path / name).exists()


def test_video_import_uses_existing_png_poster_and_parent(media_env):
    panel, client = media_env
    remember_png(panel)
    result = import_video(client, metadata={'poster_name': PNG_NAME,
        'parent_id': 'kaggle:' + PNG_NAME, 'operation': 'ref2v'})
    assert result.status_code == 200
    item = result.json()['items'][0]
    poster = client.get(f"/api/gallery/kaggle/{item['name']}/thumbnail")
    assert poster.status_code == 200
    assert poster.headers['content-type'] in ('image/webp', 'image/png')
    assert item['parent_id'] == 'kaggle:' + PNG_NAME
    missing = import_video(client, metadata={'poster_name': 'koma_9_1234abcd.png'})
    assert missing.status_code == 400


@pytest.mark.parametrize('metadata', [
    {'duration_sec': True}, {'duration_sec': 0}, {'fps': float('inf')}, {'fps': 241},
    {'frame_count': True}, {'frame_count': 0}, {'poster_name': '../private.png'},
    {'parent_id': 'https://private.example'}, {'operation': 'private-op'},
    {'mime_type': 'video/webm'}, {'media_type': 'image'},
])
def test_video_import_rejects_bad_metadata_before_writing(media_env, metadata):
    panel, client = media_env
    result = import_video(client, metadata=metadata)
    assert result.status_code == 400
    assert list(panel.IMAGE_CACHE.path.iterdir()) == []


@pytest.mark.parametrize('data,mime', [(b'<html>secret</html>', 'video/mp4'), (WEBM, 'video/mp4'),
                                      (MP4[:-30], 'video/mp4'), (MP4, 'video/quicktime')])
def test_invalid_video_import_leaves_no_partial_file(media_env, data, mime):
    panel, client = media_env
    result = import_video(client, data, mime)
    assert result.status_code in (400, 415)
    assert panel.GALLERY_LIBRARY.listing()['total'] == 0
    assert list(panel.IMAGE_CACHE.path.iterdir()) == []


def test_video_import_is_bounded_by_stream_and_metadata_header(media_env, monkeypatch):
    panel, client = media_env
    monkeypatch.setattr(panel, 'MAX_VIDEO_BYTES', len(MP4) - 1)
    response = client.post('/api/gallery/media', content=iter([MP4[:500], MP4[500:]]),
                           headers={'Content-Type': 'video/mp4'})
    assert response.status_code == 413
    assert list(panel.IMAGE_CACHE.path.iterdir()) == []
    huge_header = client.post('/api/gallery/media', content=MP4,
        headers={'Content-Type': 'video/mp4', 'X-Koma-Metadata': 'x' * 16385})
    assert huge_header.status_code == 413


def test_video_import_requires_session_and_same_origin(services):
    _, panel = services
    client = TestClient(panel.app)
    for headers in ({}, {'Authorization': 'Bearer client-key'}):
        assert client.post('/api/gallery/media', content=MP4,
                           headers={**headers, 'Content-Type': 'video/mp4'}).status_code == 401
    client.cookies.set('koma_session', panel.make_session_token())
    for origin in ('', 'https://other.example', 'https://testserver/private'):
        result = client.post('/api/gallery/media', content=MP4,
            headers={'Content-Type': 'video/mp4', 'Origin': origin})
        assert result.status_code == 403
    good = client.post('/api/gallery/media', content=MP4,
        headers={'Content-Type': 'video/mp4', 'Origin': 'https://testserver'})
    assert good.status_code == 200


def test_video_cached_files_accept_third_party_bearer_but_management_does_not(media_env):
    panel, client = media_env
    name = import_video(client).json()['items'][0]['name']
    client.cookies.clear()
    auth = {'Authorization': 'Bearer client-key'}
    assert client.get('/files/' + name, headers=auth).content == MP4
    assert client.get('/api/gallery', headers=auth).status_code == 401
    assert client.delete('/api/gallery/kaggle/' + name, headers=auth).status_code == 401


def test_video_range_reader_uses_fixed_blocks(media_env):
    panel, _ = media_env
    class Tracked(io.BytesIO):
        calls = []
        def read(self, count=-1):
            self.calls.append(count)
            assert 0 < count <= MEDIA_CHUNK_BYTES
            return super().read(count)
    source = Tracked(b'x' * (MEDIA_CHUNK_BYTES * 3 + 3))
    class PathLike:
        def open(self, mode):
            return source
    chunks = list(panel._iter_file_chunks(PathLike(), 5, MEDIA_CHUNK_BYTES * 2 + 1))
    assert [len(chunk) for chunk in chunks] == [MEDIA_CHUNK_BYTES, MEDIA_CHUNK_BYTES, 1]


def test_video_download_streams_to_private_atomic_file_and_offline_cache(tmp_path, monkeypatch):
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(200, content=MP4, headers={'Content-Type': 'video/mp4'})
    mock_http(monkeypatch, handler)
    cache = ImageCache(tmp_path / 'images')
    path = cache.fetch('https://owned.example', MP4_NAME, 'private-gateway-fixture')
    assert path.read_bytes() == MP4
    assert calls[0].url == 'https://owned.example/files/' + MP4_NAME
    assert calls[0].headers['authorization'] == 'Bearer private-gateway-fixture'
    assert cache.fetch(None, MP4_NAME, None) == path
    assert len(calls) == 1
    assert list(cache.path.iterdir()) == [path]


def test_video_download_limits_fail_closed_and_clean_temporary_files(tmp_path, monkeypatch):
    import panel.image_cache as module
    monkeypatch.setattr(module, 'MAX_VIDEO_BYTES', len(MP4) - 1)
    mock_http(monkeypatch, lambda request: httpx.Response(200, content=MP4))
    cache = ImageCache(tmp_path)
    with pytest.raises(ImageFetchError) as error:
        cache.fetch('https://owned.example', MP4_NAME, 'private-token')
    assert error.value.status == 413
    assert list(tmp_path.iterdir()) == []


def test_late_video_download_after_delete_is_discarded(media_env, monkeypatch):
    panel, client = media_env
    monkeypatch.setitem(panel.STATE, 'url', 'https://owned.example')
    def handler(request):
        panel.GALLERY_LIBRARY.delete('kaggle', MP4_NAME)
        return httpx.Response(200, content=MP4)
    mock_http(monkeypatch, handler)
    result = client.get('/files/' + MP4_NAME)
    assert result.status_code == 404
    assert not (panel.IMAGE_CACHE.path / MP4_NAME).exists()
    assert client.get('/api/gallery').json()['total'] == 0


def test_video_zip_has_media_and_json_sidecar_without_read_bytes(media_env, monkeypatch):
    panel, client = media_env
    item = import_video(client).json()['items'][0]
    original = Path.read_bytes
    def guarded(path):
        if path.suffix in ('.mp4', '.webm'):
            pytest.fail('Video ZIP must stream source data')
        return original(path)
    monkeypatch.setattr(Path, 'read_bytes', guarded)
    result = client.post('/api/gallery/batch', json={'action': 'zip', 'items': [item['id']]})
    assert result.status_code == 200
    with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
        assert archive.read(item['name']) == MP4
        metadata = json.loads(archive.read(Path(item['name']).stem + '.json'))
        assert metadata['media_type'] == 'video'
    assert client.post('/api/cloud-gallery/push', json={'name': item['name']}).status_code == 400
    assert client.post('/api/gallery/batch', json={'action': 'delete', 'items': [item['id']]}).json()['deleted'] == 1


def test_media_queue_normalizes_snapshot_and_rejects_missing_inputs(tmp_path):
    snapshot = validate_snapshot(VIDEO_SNAPSHOT)
    assert snapshot['bindings']['prompt'] == [{'node_id': '1', 'input': 'text'}]
    assert snapshot['parent_id'] == 'kaggle:' + PNG_NAME
    assert snapshot['tail_frames'] == 5 and snapshot['motion_strength'] == 0.5
    store = QueueStore(tmp_path / 'queue.sqlite3')
    for patch in [{'reference_images': []}, {'mode': 'storyboard'}, {'source_media': {'name': '../private'}},
                  {'motion_strength': True}, {'tail_frames': 4}, {'bindings': {'x': {'node_id': '../x', 'input': 'text'}}}]:
        with pytest.raises(QueueError):
            store.enqueue([{**VIDEO_SNAPSHOT, **patch}])
    assert store.list_jobs()['items'] == []


def test_h3_text_video_queue_preserves_empty_lineage_and_skips_upload(media_env, monkeypatch):
    panel, client = media_env
    monkeypatch.setitem(panel.STATE, 'url', 'https://owned.example')
    bundle = json.loads((FIXTURES.parents[1] / 'workflows/minimax-h3-t2v.json').read_text(encoding='utf-8'))
    monkeypatch.setattr(panel.WORKFLOW_LIBRARY, 'export', lambda name: bundle)
    for patch in [{'reference_images': [ASSET]}, {'source_media': ASSET}, {'prompt': '  '},
                  {'parent_id': 'kaggle:' + PNG_NAME}, {'operation': 'ref2v'},
                  {'profile': 'wan', 'frames': 81}, {'frames': 3609}, {'negative_prompt': 'no rain'},
                  {'cfg_scale': 5}, {'vae_tiling': True}, {'offload': True}]:
        with pytest.raises(QueueError):
            validate_snapshot({**H3_SNAPSHOT, **patch})

    calls = []
    def handler(request):
        calls.append(request.method)
        if request.url.path == '/koma-jobs':
            submission = json.loads(request.content)
            assert submission['protocol'] == 'media'
            payload = submission['body']
            assert payload['workflow_bundle'] == bundle and payload['reference_images'] == []
            assert payload['mode'] == payload['operation'] == 't2v' and 'parent_id' not in payload
            return httpx.Response(200, json={'id': submission['id'], 'phase': 'complete', 'result': {
                'images': [{'name': MP4_NAME, 'operation': 't2v', 'duration_sec': 1, 'fps': 5, 'frame_count': 5}]}})
        assert request.url.path == '/files/' + MP4_NAME
        return httpx.Response(200, content=MP4)

    mock_http(monkeypatch, handler)
    job = panel.QUEUE_STORE.enqueue([H3_SNAPSHOT])[0]
    panel._execute_queue_job_sync(job, threading.Event())
    stored = panel.QUEUE_STORE.get_job(job['id'])
    assert stored['status'] == 'done', stored
    item, = client.get('/api/gallery').json()['items']
    assert item['operation'] == 't2v' and not item.get('parent_id')
    assert calls == ['POST', 'GET']


def test_h3_receipt_reconnects_without_resubmitting_accepted_work(media_env, monkeypatch):
    panel, _ = media_env
    monkeypatch.setattr(panel, '_VIDEO_POLL_SECONDS', 0)
    job = panel.QUEUE_STORE.enqueue([H3_SNAPSHOT])[0]
    receipt_id = hashlib.sha256(job['id'].encode()).hexdigest()[:32]
    event = {'phase': 'sampling', 'current': 7, 'total': 20, 'percent': 35}
    calls = []
    def handler(request):
        calls.append(request.method)
        if request.method == 'POST':
            assert json.loads(request.content)['id'] == receipt_id and len(calls) == 1
            raise httpx.ReadTimeout('response lost')
        assert request.url.path == '/koma-jobs/' + receipt_id
        if len(calls) == 2:
            return httpx.Response(502, text='temporary tunnel failure')
        if len(calls) == 3:
            return httpx.Response(200, json={'id': receipt_id, 'phase': 'running', 'progress': {**event, 'secret': 'hidden'}})
        assert panel.QUEUE_STORE.get_job(job['id'])['progress'] == event
        return httpx.Response(200, json={'id': receipt_id, 'phase': 'complete', 'result': {'images': []}})
    with httpx.Client(transport=httpx.MockTransport(handler)) as gpu:
        result = panel._run_h3_video_job(gpu, 'https://selected.example', {'job_id': job['id']}, threading.Event())
    assert calls == ['POST', 'GET', 'GET', 'GET'] and result == {'images': []}


def test_h3_receipt_cancel_uses_same_id_after_unconfirmed_submission(media_env, monkeypatch):
    panel, _ = media_env
    monkeypatch.setattr(panel, '_VIDEO_POLL_SECONDS', 0)
    job = panel.QUEUE_STORE.enqueue([H3_SNAPSHOT])[0]
    receipt_id = hashlib.sha256(job['id'].encode()).hexdigest()[:32]
    endpoint = '/koma-jobs/' + receipt_id
    cancel = threading.Event()
    calls = []
    def handler(request):
        calls.append(request.url.path)
        if request.url.path == '/koma-jobs':
            assert json.loads(request.content)['id'] == receipt_id
            if len(calls) == 1:
                return httpx.Response(502)
            cancel.set()
            return httpx.Response(200, json={'id': receipt_id, 'phase': 'running'})
        if request.url.path == endpoint:
            return httpx.Response(404)
        assert request.url.path == endpoint + '/cancel' and request.method == 'POST'
        return httpx.Response(200, json={'id': receipt_id, 'phase': 'error', 'cancelled': True})
    with httpx.Client(transport=httpx.MockTransport(handler)) as gpu:
        assert panel._run_h3_video_job(gpu, 'https://selected.example', {'job_id': job['id']}, cancel) is None
    assert calls == ['/koma-jobs', endpoint, '/koma-jobs', endpoint + '/cancel']


@pytest.mark.parametrize('artist', [None, {'id': 'a1', 'name': 'Ink', 'prompt': 'ink, fine lines'}])
def test_image_queue_preserves_artist_and_base_prompt_in_gallery(media_env, monkeypatch, artist):
    panel, client = media_env
    monkeypatch.setitem(panel.STATE, 'url', 'https://owned.example')
    monkeypatch.setattr(panel.STUDIO, 'emit', lambda *args: None)
    prompt = 'sunrise, ink, fine lines' if artist else 'sunrise'
    loras = [{'lora_name': 'detail.safetensors', 'strength_model': 0.6}]

    def handler(request):
        if request.url.path == '/generate-stream':
            body = json.loads(request.content)
            assert body['prompt'] == prompt and body['loras'] == loras
            return httpx.Response(200, text='event: final\ndata: ' + json.dumps({'name': PNG_NAME}) + '\n\n')
        assert request.url.path == '/files/' + PNG_NAME
        return httpx.Response(200, content=PNG, headers={'content-type': 'image/png'})

    mock_http(monkeypatch, handler)
    queued = client.post('/api/queue', json={'basePrompt': 'sunrise', 'prompt': prompt, 'artist': artist, 'loras': loras})
    assert queued.status_code == 200, queued.text
    job = panel.QUEUE_STORE.claim_next()
    panel._execute_queue_job_sync(job, threading.Event())
    completed = panel.QUEUE_STORE.get_job(job['id'])
    assert completed['status'] == 'done', completed
    item, = client.get('/api/gallery').json()['items']
    assert item['prompt'] == completed['result']['prompt'] == prompt
    assert item['basePrompt'] == completed['result']['basePrompt'] == 'sunrise'
    assert item.get('artist') == completed['result']['artist'] == artist


def test_media_queue_execution_stages_inputs_uses_frozen_workflow_and_caches_result(media_env, monkeypatch):
    panel, client = media_env
    remember_png(panel)
    monkeypatch.setitem(panel.STATE, 'url', 'https://owned.example')
    bundle = {'version': 1, 'workflow': {'1': {'class_type': 'ExampleVideo', 'inputs': {'text': 'old'}}}, 'sources': {}}
    monkeypatch.setattr(panel.WORKFLOW_LIBRARY, 'export', lambda name: bundle)
    calls = []
    def handler(request):
        calls.append(request)
        if request.method == 'PUT':
            assert request.content == PNG
            return httpx.Response(200, json={'name': PNG_NAME})
        if request.url.path == '/media/generate':
            body = json.loads(request.content)
            assert body['workflow_bundle'] == bundle
            assert body['source_media'] if 'source_media' in body else body['reference_images'] == [ASSET]
            return httpx.Response(200, json={'images': [{'name': MP4_NAME, 'url': 'https://evil.example/private',
                'duration_sec': 1, 'fps': 5, 'frame_count': 5, 'poster_name': PNG_NAME}]})
        if request.url.path.endswith('.mp4'):
            return httpx.Response(200, content=MP4)
        pytest.fail('Unexpected request ' + str(request.url))
    mock_http(monkeypatch, handler)
    job = panel.QUEUE_STORE.enqueue([VIDEO_SNAPSHOT])[0]
    panel._execute_queue_job_sync(job, threading.Event())
    result = panel.QUEUE_STORE.get_job(job['id'])
    assert result['status'] == 'done', result
    assert result['result']['media_type'] == 'video'
    assert result['result']['name'] == MP4_NAME
    assert 'evil.example' not in json.dumps(result)
    assert [request.method for request in calls] == ['PUT', 'POST', 'GET']


def test_failed_media_queue_does_not_leak_gateway_errors_or_poison_next_job(media_env, monkeypatch):
    panel, _ = media_env
    remember_png(panel)
    monkeypatch.setitem(panel.STATE, 'url', 'https://owned.example')
    monkeypatch.setattr(panel.WORKFLOW_LIBRARY, 'export', lambda name: {'workflow': {}})
    def handler(request):
        return (httpx.Response(200, json={'name': PNG_NAME}) if request.method == 'PUT'
                else httpx.Response(500, text='private-gateway-fixture https://owned.example'))
    mock_http(monkeypatch, handler)
    first, second = panel.QUEUE_STORE.enqueue([VIDEO_SNAPSHOT, VIDEO_SNAPSHOT])
    panel._execute_queue_job_sync(first, threading.Event())
    stored = panel.QUEUE_STORE.get_job(first['id'])
    assert stored['status'] == 'failed'
    assert 'private-gateway' not in stored['error'] and 'owned.example' not in stored['error']
    assert panel.QUEUE_STORE.get_job(second['id'])['status'] == 'queued'


def test_seedvr2_queue_accepts_image_and_video_sources_and_has_safe_default_title(tmp_path):
    store = QueueStore(tmp_path / 'queue.sqlite3')
    for media_type, name in [('image', PNG_NAME), ('video', MP4_NAME)]:
        snapshot = {'job_type': 'seedvr2', 'media_type': media_type, 'wf': 'seedvr2-test',
                    'source_media': {'provider': 'kaggle', 'name': name}}
        item = store.enqueue([snapshot])[0]
        assert item['snapshot']['operation'] == 'seedvr2'
        assert item['snapshot']['parent_id'] == 'kaggle:' + name
        assert 'SeedVR2' in item['title']


def test_queue_api_freezes_media_workflow_and_retry_keeps_original(media_env, monkeypatch):
    panel, client = media_env
    bundle = {'version': 1, 'workflow': {'1': {'class_type': 'Original', 'inputs': {}}}, 'sources': {}}
    monkeypatch.setattr(panel.WORKFLOW_LIBRARY, 'export', lambda name: bundle)
    response = client.post('/api/queue', json=VIDEO_SNAPSHOT)
    assert response.status_code == 200, response.text
    item = response.json()['items'][0]
    bundle['workflow']['1']['class_type'] = 'Changed'
    stored = panel.QUEUE_STORE.get_job(item['id'])
    assert stored['snapshot']['workflow_bundle']['workflow']['1']['class_type'] == 'Original'
    retry = client.post('/api/queue/' + item['id'] + '/retry', json={})
    assert retry.status_code == 200
    assert retry.json()['item']['snapshot']['workflow_bundle']['workflow']['1']['class_type'] == 'Original'
    forged = client.post('/api/queue', json={**VIDEO_SNAPSHOT, 'workflow_bundle': bundle})
    assert forged.status_code == 400


def test_h3_selected_gpu_supplies_capabilities_and_frozen_video_without_primary(studio_env, monkeypatch):
    panel, client = studio_env
    selected = node(panel.STUDIO.store, url='https://video.example', capabilities=['video'])
    route = {'node_id': selected['id'], 'mode': 'video', 'needs_video': True}
    snapshot = {**H3_SNAPSHOT, 'route_requirements': route, 'steps': 12}
    bundle = json.loads((FIXTURES.parents[1] / 'workflows/minimax-h3-t2v.json').read_text(encoding='utf-8'))
    capabilities = {'ffmpeg': True, 'media_workflows': [{'name': snapshot['wf'], 'modes': ['t2v'], 'ready': True}]}
    monkeypatch.setattr(panel, '_VIDEO_POLL_SECONDS', 0)
    monkeypatch.setattr(panel.STUDIO, 'emit', lambda *args: None)
    calls = []

    def handler(request):
        assert request.url.host == 'video.example'
        assert request.headers['authorization'] == 'Bearer private-test-key'
        calls.append(request.url.path)
        if request.url.path == '/media/capabilities':
            return httpx.Response(200, json=capabilities)
        if request.url.path == '/workflow/export/local-h3':
            assert not panel.QUEUE_STORE._lock._is_owned()
            return httpx.Response(200, json=bundle)
        if request.url.path == '/health':
            return httpx.Response(200, json={'status': 'ok', 'capabilities': ['video'], 'comfy_ready': True})
        if request.url.path == '/koma-jobs':
            submission = json.loads(request.content)
            body = submission['body']
            assert body['workflow_bundle'] == bundle and body['mode'] == 't2v'
            return httpx.Response(200, json={'id': submission['id'], 'phase': 'queued'})
        if request.url.path.startswith('/koma-jobs/'):
            return httpx.Response(200, json={'id': request.url.path.split('/')[-1], 'phase': 'complete', 'result': {
                'images': [{'name': MP4_NAME, 'operation': 't2v', 'steps': 12,
                            'size': '512x896', 'duration_sec': 1, 'fps': 5, 'frame_count': 5}]}})
        assert request.url.path == '/files/' + MP4_NAME
        return httpx.Response(200, content=MP4)

    mock_http(monkeypatch, handler)
    assert client.get('/api/video/capabilities?node_id=primary').status_code == 503
    assert client.get('/api/video/capabilities?node_id=' + selected['id']).json() == capabilities
    result = client.post('/api/queue', json={'items': [snapshot, snapshot]})
    assert result.status_code == 200, result.text
    assert 'private-test-key' not in result.text
    assert all(row['snapshot']['workflow_bundle'] == bundle for row in result.json()['items'])
    first = panel.QUEUE_STORE.claim_next(federation=True, node_slots={selected['id']: 1})
    panel._execute_queue_job_sync(first, threading.Event())
    completed = panel.QUEUE_STORE.get_job(first['id'])
    assert completed['status'] == 'done', completed
    item, = client.get('/api/gallery').json()['items']
    assert item['operation'] == 't2v' and item['size'] == '512x896' and item['steps'] == 12
    receipt_id = hashlib.sha256(first['id'].encode()).hexdigest()[:32]
    assert calls == ['/media/capabilities', '/workflow/export/local-h3', '/health', '/koma-jobs',
                     '/koma-jobs/' + receipt_id, '/files/' + MP4_NAME]


def test_h3_node_reads_retry_transient_failures_before_enqueuing_once(studio_env, monkeypatch):
    panel, client = studio_env
    selected = node(panel.STUDIO.store, url='https://video.example', capabilities=['video'])
    snapshot = {**H3_SNAPSHOT, 'route_requirements': {'node_id': selected['id'], 'mode': 'video'}}
    bundle = json.loads((FIXTURES.parents[1] / 'workflows/minimax-h3-t2v.json').read_text(encoding='utf-8'))
    delays, calls = [], []
    monkeypatch.setattr(panel, 'time', SimpleNamespace(monotonic=lambda: 0, sleep=delays.append, time=panel.time.time))

    class Interrupted(httpx.SyncByteStream):
        def __iter__(self):
            yield b'x' * 65536
            raise httpx.RemoteProtocolError('disconnected during export')

    def handler(request):
        assert request.method == 'GET' and request.url.host == 'video.example'
        assert request.headers['authorization'] == 'Bearer private-test-key'
        calls.append(request.url.path)
        if len(calls) == 1:
            raise httpx.ConnectError('cold tunnel')
        if len(calls) == 2:
            return httpx.Response(503)
        if len(calls) == 3:
            return httpx.Response(200, json={'available': True})
        if len(calls) == 4:
            return httpx.Response(200, stream=Interrupted())
        return httpx.Response(200, json=bundle)

    mock_http(monkeypatch, handler)
    assert client.get('/api/video/capabilities?node_id=' + selected['id']).json() == {'available': True}
    result = client.post('/api/queue', json=snapshot)
    assert result.status_code == 200, result.text
    job, = panel.QUEUE_STORE.list_jobs()['items']
    assert job['snapshot']['workflow_bundle'] == bundle
    assert calls == ['/media/capabilities'] * 3 + ['/workflow/export/local-h3'] * 2
    assert delays == [.25, .75, .25]


@pytest.mark.parametrize('elapsed, attempts', [(0, 3), (15, 1)])
def test_h3_capability_retry_limits_and_sanitizes_errors(media_env, monkeypatch, elapsed, attempts):
    panel, client = media_env
    monkeypatch.setitem(panel.STATE, 'url', 'https://owned.example')
    calls = []
    monkeypatch.setattr(panel, 'time', SimpleNamespace(monotonic=lambda: len(calls) * elapsed,
                                                       sleep=lambda _: None, time=panel.time.time))

    def handler(request):
        calls.append(request.url.path)
        raise httpx.ReadTimeout('private upstream details')

    mock_http(monkeypatch, handler)
    response = client.get('/api/video/capabilities')
    assert response.status_code == 502 and 'private' not in response.text
    assert calls == ['/media/capabilities'] * attempts


@pytest.mark.parametrize('failure', [401, 403, 404, 429, 500, 'tls', 'invalid', 'oversized'])
def test_h3_capabilities_do_not_retry_permanent_errors(media_env, monkeypatch, failure):
    panel, client = media_env
    monkeypatch.setitem(panel.STATE, 'url', 'https://owned.example')
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if failure == 'tls':
            raise httpx.ConnectError('private details') from ssl.SSLCertVerificationError('invalid certificate')
        if failure == 'oversized':
            return httpx.Response(200, content=b'x' * 65537)
        return httpx.Response(200 if failure == 'invalid' else failure, text='private details')

    mock_http(monkeypatch, handler)
    response = client.get('/api/video/capabilities')
    assert response.status_code == (404 if failure == 404 else 502)
    assert 'private' not in response.text and calls == ['/media/capabilities']


def test_h3_node_failures_do_not_fall_back_or_accept_client_workflows(studio_env, monkeypatch):
    panel, client = studio_env
    selected = node(panel.STUDIO.store, url='https://video.example', capabilities=['video'])
    disabled = node(panel.STUDIO.store, url='https://disabled.example', enabled=False)
    monkeypatch.setitem(panel.STATE, 'url', 'https://primary.example')
    calls = []
    def handler(request):
        calls.append(request.url.host)
        return httpx.Response(302, headers={'location':'https://redirected.example'}, text='upstream secret')
    mock_http(monkeypatch, handler)
    for node_id, status in [('missing', 404), (disabled['id'], 409), (selected['id'], 502)]:
        snapshot = {**H3_SNAPSHOT, 'route_requirements': {'node_id': node_id, 'mode': 'video'}}
        for response in [client.get('/api/video/capabilities?node_id=' + node_id),
                         client.post('/api/queue', json=snapshot)]:
            assert response.status_code == status, response.text
            assert 'upstream secret' not in response.text
    forged = {**snapshot, 'workflow_bundle': {'workflow': {}}}
    assert client.post('/api/queue', json={'items': [snapshot, forged]}).status_code == 400
    assert calls == ['video.example', 'video.example'] and not panel.QUEUE_STORE.list_jobs()['items']


def test_video_operation_proxies_stage_owned_files_and_cache_results(media_env, monkeypatch):
    panel, client = media_env
    first = import_video(client).json()['items'][0]
    second = import_video(client, WEBM, 'video/webm').json()['items'][0]
    monkeypatch.setitem(panel.STATE, 'url', 'https://owned.example')
    calls = []
    def handler(request):
        calls.append(request)
        if request.url.path == '/media/capabilities':
            return httpx.Response(200, json={'available': True, 'ffmpeg': True})
        if request.method == 'PUT':
            assert request.content in (MP4, WEBM)
            return httpx.Response(200, json={'name': request.url.path.rsplit('/', 1)[-1]})
        if request.url.path == '/video/extract-frames':
            assert json.loads(request.content)['source_media']['name'] == first['name']
            return httpx.Response(200, json={'images': [{'name': PNG_NAME}]})
        if request.url.path == '/video/stitch':
            assert len(json.loads(request.content)['segments']) == 2
            return httpx.Response(200, json={'images': [{'name': MP4_NAME, 'duration_sec': 2, 'fps': 5, 'frame_count': 10}]})
        if request.url.path.endswith('.png'):
            return httpx.Response(200, content=PNG)
        if request.url.path.endswith('.mp4'):
            return httpx.Response(200, content=MP4)
        pytest.fail('Unexpected GPU request')
    mock_http(monkeypatch, handler)
    capabilities = client.get('/api/video/capabilities')
    assert capabilities.status_code == 200 and capabilities.json()['ffmpeg'] is True
    extracted = client.post('/api/video/extract-frames', json={
        'source_media': {'provider': 'kaggle', 'name': first['name']}, 'timestamps_sec': [0],
    })
    assert extracted.status_code == 200, extracted.text
    assert extracted.json()['items'][0]['operation'] == 'extract'
    assert extracted.json()['items'][0]['parent_id'] == first['id']
    stitched = client.post('/api/video/stitch', json={'segments': [
        {'provider': 'kaggle', 'name': first['name']}, {'provider': 'kaggle', 'name': second['name']},
    ], 'overlap_frames': 0, 'fps': 24})
    assert stitched.status_code == 200, stitched.text
    assert stitched.json()['items'][0]['operation'] == 'stitch'
    assert all(request.url.host == 'owned.example' for request in calls)


def test_video_operations_reject_foreign_assets_and_hide_upstream_failures(media_env, monkeypatch):
    panel, client = media_env
    first = import_video(client).json()['items'][0]
    monkeypatch.setitem(panel.STATE, 'url', 'https://owned.example')
    foreign = client.post('/api/video/extract-frames', json={
        'source_media': {'provider': 'colab', 'name': first['name']},
    })
    assert foreign.status_code == 400
    def handler(request):
        return (httpx.Response(200, json={}) if request.method == 'PUT'
                else httpx.Response(500, text='private-marker-in-upstream https://owned.example'))
    mock_http(monkeypatch, handler)
    failed = client.post('/api/video/extract-frames', json={
        'source_media': {'provider': 'kaggle', 'name': first['name']},
    })
    assert failed.status_code == 502
    assert 'private-marker' not in failed.text and 'owned.example' not in failed.text


def test_video_range_header_large_numbers_are_bounded(media_env):
    panel, client = media_env
    name = import_video(client).json()['items'][0]['name']
    huge = '9' * 5000
    assert client.get('/files/' + name, headers={'Range': 'bytes=' + huge + '-'}).status_code == 416
    assert client.get('/files/' + name, headers={'Range': 'bytes=-' + huge}).content == MP4
