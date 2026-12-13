import json
import threading
from pathlib import Path

import httpx
import pytest

from test_regressions import services
from test_civitai_gateway import AUTH, DATA, FILE as PROBE_FILE, MANAGED, runtime
from test_studio_backend import mock_sync, node, studio_env
from workflow_support import workflow_hash


ROOT = '/api/studio/loras'
CREDENTIALS = '/api/workflows/credentials'
SHA256 = 'ab' * 32
SOURCE = 'https://civitai.com/api/download/models/123?type=Model&format=SafeTensor'
SIGNED = 'https://files.redmallow.com/model?X-Amz-Signature=private-signature'
B2_FILE = 'https://b2.civitai.com/file/models/film.safetensors'
B2_SIGNED = B2_FILE + '?Authorization=' + 'aB-0_.' * 18 + '&b2ContentDisposition=attachment'
FILE = {'id': 456, 'type': 'Model', 'name': 'film.safetensors', 'primary': True, 'sizeKB': 1.5,
        'metadata': {'format': 'SafeTensor'}, 'hashes': {'SHA256': SHA256.upper()}, 'downloadUrl': SOURCE,
        'pickleScanResult': 'Success', 'virusScanResult': 'Success'}
MODEL = {'id': 42, 'name': 'Film', 'type': 'LORA', 'nsfw': False, 'tags': ['35mm'], 'creator': {'username': 'Alice'}}
VERSION = {'id': 123, 'modelId': 42, 'name': 'v1', 'baseModel': 'MOSS Image', 'files': [FILE],
           'status': 'Published', 'stats': {'downloadCount': 21}, 'trainedWords': ['film']}
CHECK_FILE = {'filename': 'film.safetensors', 'sha256': SHA256, 'size': 1536}
INSTALL = {'node_id': 'primary', 'wf': None, 'instance': 'gpu-1', 'base_name': 'moss_base.safetensors',
           'versionId': 123, 'fileId': 456, 'sha256': SHA256, 'workflow_hash': ''}
FILM_DIGEST = 'df4be87eaf369e8d10ff734e60bf2a86321f237c6efd947e1ff9a103dd0bf6fe'
FILM_DOWNLOAD = 'https://civitai.com/api/download/models/3449403'
FILM_ARCHIVE = ('https://hf-mirror.com/mossloras/moss-image-lora-archive/resolve/main/'
                '2026-11-03/MOSS-Image/3035672_MOSS-35mm/3449403/MOSS_35mm_film_style_v2_000000552.safetensors')
FILM_FILE = {**FILE, 'id': 3349094, 'name': FILM_ARCHIVE.rsplit('/', 1)[1], 'downloadUrl': FILM_DOWNLOAD,
             'sizeKB': 145157248 / 1024, 'hashes': {'SHA256': FILM_DIGEST.upper()}}
FILM_VERSION = {**VERSION, 'id': 3449403, 'modelId': 3035672, 'model': {**MODEL, 'id': 3035672}, 'files': [FILM_FILE]}
FILM_INSTALL = {**INSTALL, 'versionId': 3449403, 'fileId': 3349094, 'sha256': FILM_DIGEST}


def report(**changes):
    return {'ok': True, 'instance': 'gpu-1', 'base_name': INSTALL['base_name'], 'can_append': True, 'can_clip': True,
            'workflow_ready': True, 'workflow_reason': '',
            'active_loras': ['existing.safetensors'], 'workflow_hash': '', 'free_bytes': 16384, 'reason': '',
            'items': [{'sha256': SHA256, 'available': False, 'lora_name': '', 'debug': SIGNED}], 'debug': SIGNED, **changes}


def test_public_search_filters_versions_files_and_preview(studio_env, monkeypatch):
    _, client = studio_env
    image = {'type': 'image', 'nsfwLevel': 1, 'url': 'https://image.civitai.com/public.png'}
    invalid = [{'id': 0}, {'name': '../file.safetensors'}, {'type': 'VAE'}, {'name': 'image.ckpt'},
               {'metadata': {'format': 'PickleTensor'}}, {'pickleScanResult': 'Pending'}, {'virusScanResult': 'Danger'},
               {'hashes': {'SHA256': 'A'}}, {'sizeKB': 0}]
    version = {**VERSION, 'files': [{**FILE, **change} for change in invalid] + [FILE],
               'images': [{**image, 'nsfwLevel': 4}, {**image, 'type': 'video'}, {**image, 'url': SIGNED},
                          {**image, 'url': image['url'] + '?query=hidden'}]}
    other = {**VERSION, 'id': 124, 'status': None, 'publishedAt': '2024-01-01T00:00:00Z'}
    excluded = [{'id': None}, {'status': 'Draft'}, {'usageControl': 'GenerationOnly'}, {'availability': 'Private'},
                {'modelId': 99}, {'nsfw': True}, {'files': []}, {'baseModel': 'SDXL'},
                {'status': None, 'publishedAt': '2099-01-01T00:00:00Z'}]
    model = {**MODEL, 'modelVersions': [version, other, *[{**VERSION, **change} for change in excluded]]}

    def handler(request):
        assert 'authorization' not in request.headers and request.url.host == 'civitai.com'
        if request.url.path == '/api/v1/models/42':
            return httpx.Response(200, json=model)
        assert request.url.path == '/api/v1/models'
        assert dict(request.url.params) == {'types': 'LORA', 'nsfw': 'false', 'limit': '12', 'cursor': 'abc=1',
            'query': 'film', 'baseModels': 'MOSS Image', 'tag': '35mm', 'username': 'Alice', 'sort': 'Newest', 'ids': '42,43'}
        models = [None, {}, model, {**model, 'id': 99}, {**model, 'nsfw': True}, {**model, 'type': 'Checkpoint'},
                  {**model, 'mode': 'Archived'}, {**model, 'status': 'Draft'}]
        return httpx.Response(200, json={'items': models, 'metadata': {'nextCursor': 98, 'nextPage': SIGNED}})

    mock_sync(monkeypatch, handler)
    result = client.get(ROOT + '/search', params={'query': 'film', 'baseModels': 'MOSS Image', 'cursor': 'abc=1',
                        'ids': '42,43', 'tag': '35mm', 'username': 'Alice', 'sort': 'Newest', 'nsfw': 'true', 'limit': '99'})
    assert result.status_code == 200 and result.json()['nextCursor'] == '98'
    assert [item['versionId'] for item in result.json()['items']] == [123, 124]
    assert result.json()['items'][0] == {'modelId': 42, 'versionId': 123, 'name': 'Film', 'version': 'v1',
        'baseModel': 'MOSS Image', 'creator': 'Alice', 'tags': ['35mm'], 'trainedWords': ['film'], 'downloads': 21,
        'preview': image['url'], 'files': [{'fileId': 456, 'name': 'film.safetensors', 'primary': True, 'size': 1536, 'sha256': SHA256}]}
    assert 'downloadUrl' not in result.text and SIGNED not in result.text and 'hidden' not in result.text
    direct = client.get(ROOT + '/search', params={'modelId': '42', 'baseModels': 'MOSS Image'})
    assert direct.json() == {'items': result.json()['items'], 'nextCursor': ''}


def test_credentials_and_library_persist_only_public_card(studio_env, monkeypatch):
    panel, client = studio_env
    assert client.get(ROOT + '/library').json() == {'items': [], 'configured': False}
    assert client.put(CREDENTIALS, json={'civitai': 'token'}, headers={'Origin': 'https://foreign.example'}).status_code == 403
    assert client.put(CREDENTIALS, json={'civitai': 'bad\nkey'}).status_code == 400
    result = client.put(CREDENTIALS, json={'civitai': 'catalog-key', 'github': 'git-key'})
    assert result.json() == {'configured': {'civitai': True, 'github': True, 'huggingface': False}}
    assert client.get(CREDENTIALS).json() == result.json() and result.headers['cache-control'] == 'no-store'
    calls = []

    def handler(request):
        assert request.url.path == '/api/v1/model-versions/123' and 'authorization' not in request.headers
        calls.append(request)
        return httpx.Response(200, json={**VERSION, 'model': MODEL, 'private': SIGNED})

    mock_sync(monkeypatch, handler)
    assert client.get(ROOT + '/search?modelId=99&versionId=123').status_code == 409
    card = client.get(ROOT + '/search?versionId=123').json()['items'][0]
    assert client.put(ROOT + '/library/123', json={'saved': True, 'item': {}}).status_code == 400
    assert client.put(ROOT + '/library/123', json={'saved': True}).json() == {'item': card}
    assert client.get(ROOT + '/library').json() == {'items': [card], 'configured': True}
    assert not any(secret in panel.STUDIO.store.path.read_bytes() for secret in (b'catalog-key', b'private-signature', b'downloadUrl'))
    assert client.put(CREDENTIALS, json={'civitai': ''}).json()['configured'] == {'civitai': False, 'github': True, 'huggingface': False}
    assert client.put(ROOT + '/library/123', json={'saved': False}).status_code == 200
    assert client.get(ROOT + '/library').json() == {'items': [], 'configured': False} and len(calls) == 3
    client.cookies.clear()
    assert client.get(CREDENTIALS).status_code == client.get(ROOT + '/library').status_code == 401


def test_invalid_input_rejected_before_upstream_request(studio_env, monkeypatch):
    _, client = studio_env
    mock_sync(monkeypatch, lambda request: pytest.fail('invalid input contacted upstream'))
    for params in ({'sort': 'fake'}, {'modelId': '../1'}, {'versionId': '0'}, {'cursor': 'a' * 1025},
                   {'ids': ','.join(str(number) for number in range(1, 14))}, {'ids': '1,0'}):
        assert client.get(ROOT + '/search', params=params).status_code == 400
    for change in ({'filename': '.hidden/model.safetensors'}, {'size': True}, {'sha256': 'ab'}, {'url': SOURCE}):
        assert client.post(ROOT + '/check', json={'node_id': 'primary', 'files': [{**CHECK_FILE, **change}]}).status_code == 400
    assert client.post(ROOT + '/install', json={**INSTALL, 'url': SOURCE}).status_code == 400


@pytest.mark.parametrize('upstream,expected', [(401, 403), (403, 403), (404, 404), (429, 429), (500, 502), (200, 502)])
def test_catalog_errors_are_sanitized(studio_env, monkeypatch, upstream, expected):
    _, client = studio_env
    mock_sync(monkeypatch, lambda request: httpx.Response(upstream, json={'error': SIGNED}))
    result = client.get(ROOT + '/search')
    assert result.status_code == expected and SIGNED not in result.text


def test_check_uses_selected_node_workflow_saved_locks_and_hash(studio_env, monkeypatch):
    panel, client = studio_env
    selected = node(panel.STUDIO.store, url='https://target.example')
    monkeypatch.setitem(panel.STATE, 'url', 'https://primary.example')
    panel.WORKFLOW_LIBRARY.upload({'name': 'image', 'workflow': {'1': {'class_type': 'KSampler', 'inputs': {'steps': 20, 'cfg': 1, 'seed': 4}}}})
    panel.STUDIO.store.put('workflow-form', 'image', {'values': {'1.steps': 25}, 'locked': ['1.steps', '1.seed']})
    body = {'node_id': selected['id'], 'wf': 'image', 'workflow_values': {'1.cfg': 2}, 'files': [CHECK_FILE]}

    def handler(request):
        assert request.url.host == 'target.example' and request.url.path == '/loras/check'
        assert request.headers['authorization'] == 'Bearer private-test-key'
        payload = json.loads(request.content)
        assert payload['files'] == [CHECK_FILE] and payload['workflow_values'] == {'1.steps': 25, '1.cfg': 2}
        assert payload['workflow']['locked_values'] == {'1.steps': 25, '1.seed': 4}
        return httpx.Response(200, json=report(workflow_hash='graph-hash', workflow_ready=True, workflow_reason=''))

    mock_sync(monkeypatch, handler)
    result = client.post(ROOT + '/check', json=body)
    assert result.status_code == 200 and result.json()['workflow_hash'] == 'graph-hash' and result.json()['can_clip'] is True
    assert result.json()['workflow_ready'] is True and result.json()['workflow_reason'] == ''
    assert result.json()['items'] == [{'available': False, 'lora_name': '', 'sha256': SHA256}] and SIGNED not in result.text
    assert client.post(ROOT + '/check', json={**body, 'workflow_values': {'1.steps': 8}}).status_code == 409
    assert client.post(ROOT + '/check', json={**body, 'workflow_values': {'1.seed': 5}}).status_code == 409
    assert client.post(ROOT + '/check', json={**body, 'wf': '../image'}).status_code == 400
    assert client.post(ROOT + '/check', json={**body, 'node_id': 'missing'}).status_code == 404
    for changes in ({'enabled': False}, {'capabilities': ['llm']}):
        blocked = node(panel.STUDIO.store, **changes)
        assert client.post(ROOT + '/check', json={**body, 'node_id': blocked['id']}).status_code == 409


@pytest.mark.parametrize('fields,reason', [({}, ''), ({'workflow_ready': 'true', 'workflow_reason': {}}, ''),
    ({'workflow_ready': False, 'workflow_reason': '缺少节点 Sampler'}, '缺少节点 Sampler')])
def test_workflow_readiness_defaults_and_missing_dependencies(studio_env, monkeypatch, fields, reason):
    panel, client = studio_env
    monkeypatch.setitem(panel.STATE, 'url', 'https://primary.example')
    response = report(items=[], **fields)
    if not fields:
        response.pop('workflow_ready')
    mock_sync(monkeypatch, lambda request: httpx.Response(200, json=response))
    result = client.post(ROOT + '/check', json={'node_id': 'primary', 'files': []})
    assert result.status_code == 200 and result.json()['workflow_ready'] is False
    assert result.json()['workflow_reason'] == reason and result.json()['can_append'] is True


def test_managed_queue_requires_target_and_server_owned_workflow(studio_env, monkeypatch):
    panel, client = studio_env
    graph = {'1': {'class_type': 'KSampler', 'inputs': {'steps': 20, 'seed': 7}}}
    panel.WORKFLOW_LIBRARY.upload({'name': 'image', 'workflow': graph})
    panel.STUDIO.store.put('workflow-form', 'image', {'values': {'1.steps': 25}, 'locked': ['1.steps', '1.seed']})
    context = {'instance': 'gpu-1', 'base_name': INSTALL['base_name'], 'workflow_hash': workflow_hash(graph),
               'files': [{'sha256': SHA256, 'lora_name': 'film.safetensors', 'versionId': 123, 'fileId': 456}]}
    payload = {'prompt': 'image', 'wf': 'image', 'lora_context': context,
               'loras': [{'lora_name': 'film.safetensors', 'strength_model': 0.8}]}
    built_in = {**payload, 'wf': None, 'lora_context': {**context, 'workflow_hash': ''}}
    disabled = node(panel.STUDIO.store, enabled=False)
    llm = node(panel.STUDIO.store, capabilities=['llm'])
    mock_sync(monkeypatch, lambda request: pytest.fail('invalid queue input contacted gateway'))
    for snapshot in (payload, built_in):
        assert client.post('/api/queue', json=snapshot).status_code == 400
        for changes, status in [({'route_requirements': {'mode': 'image'}}, 400),
                                ({'route_requirements': {'node_id': 'primary', 'mode': 'llm'}}, 400),
                                ({'route_requirements': {'node_id': 'primary', 'needs_video': True}}, 400),
                                ({'route_requirements': {'node_id': 'not-a-node'}}, 404),
                                ({'route_requirements': {'node_id': disabled['id']}}, 409),
                                ({'route_requirements': {'node_id': llm['id']}}, 409),
                                ({'_locked_values': {'1.steps': 99}}, 400), ({'workflow_bundle': {'workflow': graph}}, 400),
                                ({'workflow_bundle': None}, 400), ({'lora_context': []}, 400),
                                ({'lora_context': {**context, 'workflow_hash': '0' * 64}}, 409)]:
            entry = {**snapshot, 'route_requirements': {'node_id': 'primary'}, **changes}
            result = client.post('/api/queue', json={'items': [{'prompt': 'valid'}, {'snapshot': entry}]})
            assert result.status_code == status, result.text
    for changes, status in [({'workflow_values': {'1.steps': 40}}, 409), ({'workflow_values': {'1.seed': 8}}, 409),
                            ({'lora_context': {key: value for key, value in context.items() if key != 'workflow_hash'}}, 409),
                            ({'wf': 'missing'}, 404), ({'wf': ' image '}, 400), ({'wf': None}, 409)]:
        result = client.post('/api/queue', json={**payload, 'route_requirements': {'node_id': 'primary'}, **changes})
        assert result.status_code == status, result.text
    assert not panel.QUEUE_STORE.list_jobs()['items']


def test_unmanaged_queue_keeps_original_workflow_form_call(studio_env, monkeypatch):
    panel, client = studio_env
    panel.WORKFLOW_LIBRARY.upload({'name': 'image', 'workflow': {'1': {'class_type': 'KSampler', 'inputs': {'steps': 20}}}})
    monkeypatch.setitem(panel.STATE, 'url', 'https://primary.example')
    calls = []

    def original_call(method, path, body):
        calls.append((method, path, body['values']))
        return {'form': {'groups': []}}

    monkeypatch.setattr(panel.STUDIO, 'call', original_call)
    result = client.post('/api/queue', json={'prompt': 'image', 'wf': 'image', 'workflow_values': {'1.steps': 25},
                         'route_requirements': {'min_vram': 8}, 'loras': [{'lora_name': 'custom.safetensors'}]})
    assert result.status_code == 200 and calls == [('POST', '/workflow/form', {'1.steps': 25})]


def test_recommended_workflow_reaches_sampler_through_panel_queue(studio_env, runtime, monkeypatch):
    panel, client = studio_env
    monkeypatch.setitem(panel.STATE, 'url', 'https://primary.example')
    monkeypatch.setattr(panel.STUDIO, 'emit', lambda *args: None)
    graph = json.loads((Path(__file__).resolve().parents[1] / 'workflows/marker_512_test.json').read_text('utf-8'))
    panel.WORKFLOW_LIBRARY.upload({'name': '胶片测试', 'workflow': graph})
    for node_spec in graph.values():
        fields = runtime.info.setdefault(node_spec['class_type'], {'input': {'required': {}}})['input']['required']
        for key, value in node_spec['inputs'].items():
            if key in ('clip_name', 'unet_name', 'vae_name'):
                fields[key] = ['COMBO', {'options': [value]}]
    runtime.choices.append(MANAGED)
    (runtime.directory / MANAGED).write_bytes(DATA)

    def handler(request):
        if request.url.path == '/health':
            return httpx.Response(200, json={'status': 'ok', 'vram_gb': 24, 'capabilities': ['image']})
        reply = runtime.client.request(request.method, request.url.path, headers=AUTH, content=request.content)
        return httpx.Response(reply.status_code, headers={'content-type': reply.headers['content-type']}, content=reply.content)

    mock_sync(monkeypatch, handler)
    probe = {'node_id': 'primary', 'wf': '胶片测试', 'steps': 8, 'files': [PROBE_FILE]}
    response = client.post(ROOT + '/check', json=probe)
    assert response.status_code == 200, response.text
    status = response.json()
    assert status['workflow_ready'] and status['can_append'] and status['can_clip'], status
    assert status['items'][0]['lora_name'] == MANAGED
    context = {key: status[key] for key in ('instance', 'base_name', 'workflow_hash')}
    context['files'] = [{'lora_name': MANAGED, 'sha256': PROBE_FILE['sha256'], 'versionId': 123, 'fileId': 456}]
    payload = {'prompt': 'rain', 'wf': probe['wf'], 'steps': 8, 'route_requirements': {'node_id': 'primary'},
               'lora_context': context, 'loras': [{'lora_name': MANAGED, 'strength_model': -0.5, 'strength_clip': 0.3}]}
    queued = client.post('/api/queue', json=payload)
    assert queued.status_code == 200, queued.text
    claimed = panel.QUEUE_STORE.claim_next()
    panel._execute_queue_job_sync(claimed, threading.Event())
    completed = panel.QUEUE_STORE.get_job(claimed['id'])
    assert completed['status'] == 'done', completed.get('error')
    final = runtime.runs[0]
    loader = final['9']['inputs']['model'][0]
    assert final[loader]['inputs'] == {'model': ['1', 0], 'clip': ['2', 0], 'lora_name': MANAGED,
                                      'strength_model': -0.5, 'strength_clip': 0.3}
    assert final['6']['inputs']['clip'] == final['7']['inputs']['clip'] == [loader, 1]
    assert runtime.outputs == [{'11'}]


@pytest.mark.parametrize('workflow', ['film', None])
def test_queue_preserves_managed_loras_and_validates_form_on_selected_node(studio_env, monkeypatch, workflow):
    panel, client = studio_env
    selected = node(panel.STUDIO.store, url='https://selected.example')
    graph = {'1': {'class_type': 'UNETLoader', 'inputs': {'unet_name': INSTALL['base_name']}},
             '2': {'class_type': 'LoraLoaderModelOnly', 'inputs': {'model': ['1', 0], 'lora_name': 'original.safetensors', 'strength_model': 0.5}},
             '3': {'class_type': 'KSampler', 'inputs': {'model': ['2', 0], 'steps': 20, 'seed': 1, 'cfg': 3}}}
    if workflow:
        panel.WORKFLOW_LIBRARY.upload({'name': workflow, 'workflow': graph})
        result = client.post('/api/studio/workflow-form', json={'wf': workflow, 'values': {'3.steps': 25}, 'locked': ['3.steps', '3.cfg']})
        assert result.status_code == 200, result.text
    monkeypatch.setitem(panel.STATE, 'url', 'https://primary.example')
    monkeypatch.setattr(panel.STUDIO, 'emit', lambda *args: None)
    filename = f'civ_123_456_{SHA256[:12]}.safetensors'
    context = {'instance': 'gpu-1', 'base_name': INSTALL['base_name'], 'workflow_hash': workflow_hash(graph) if workflow else '',
               'files': [{'sha256': SHA256, 'lora_name': filename, 'versionId': 123, 'fileId': 456}]}
    slots = [{'lora_name': filename, 'strength_model': 0.8, 'enabled': True}]
    if workflow:
        slots.insert(0, {'node_id': '2', 'lora_name': 'original.safetensors', 'strength_model': 0.65, 'enabled': True})
    payload = {'prompt': 'scene', 'wf': workflow, 'loras': slots, 'lora_context': context,
               'route_requirements': {'node_id': selected['id'], 'mode': 'image'}}
    if workflow:
        payload['workflow_values'] = {'3.seed': 7}
    calls = {}

    def handler(request):
        assert request.url.host == 'selected.example' and request.headers['authorization'] == 'Bearer private-test-key'
        if request.url.path == '/workflow/form':
            calls['form'] = json.loads(request.content)
            return httpx.Response(200, json={'form': {'groups': []}})
        if request.url.path == '/health':
            return httpx.Response(200, json={'status': 'ok', 'vram_gb': 24, 'capabilities': ['image']})
        if request.url.path == '/generate-stream':
            calls['generate'] = json.loads(request.content)
            return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                                  content=b'event: final\ndata: {"data":[{"name":"koma_1700000000_a1b2c3d4.png"}]}\n\n')
        from test_image_cache import PNG
        return httpx.Response(200, headers={'content-type': 'image/png'}, content=PNG)

    mock_sync(monkeypatch, handler)
    response = client.post('/api/queue', json=payload)
    assert response.status_code == 200, response.text
    snapshot = response.json()['items'][0]['snapshot']
    assert snapshot['route_requirements']['node_id'] == selected['id']
    assert snapshot['lora_context'] == context and snapshot['loras'] == slots
    if workflow:
        assert calls['form']['workflow_bundle']['workflow']['3']['inputs'] == {'model': ['2', 0], 'steps': 25, 'seed': 7, 'cfg': 3}
        assert calls['form']['values'] == {'3.seed': 7} and calls['form']['locked'] == ['3.steps', '3.cfg']
        assert snapshot['workflow_bundle']['workflow'] == graph
        assert snapshot['workflow_bundle']['locked_values'] == {'3.steps': 25, '3.cfg': 3}
        assert snapshot['workflow_values'] == {'3.steps': 25, '3.seed': 7}
        panel.WORKFLOW_LIBRARY.upload({'name': workflow, 'overwrite': True, 'workflow': {'4': {'class_type': 'SaveImage', 'inputs': {}}}})
    claimed = panel.QUEUE_STORE.claim_next()
    panel._execute_queue_job_sync(claimed, threading.Event())
    completed = panel.QUEUE_STORE.get_job(claimed['id'])
    assert completed['status'] == 'done', completed
    assert calls['generate']['lora_context'] == context and calls['generate']['loras'] == slots
    if workflow:
        assert calls['generate']['workflow_bundle'] == snapshot['workflow_bundle']
        assert calls['generate']['workflow_values'] == snapshot['workflow_values']
    else:
        assert 'form' not in calls and 'workflow_bundle' not in calls['generate']


@pytest.mark.parametrize('signed,redirect', [(SIGNED, 302), (B2_SIGNED, 307)])
def test_download_forwards_signed_url_only_to_selected_node(studio_env, monkeypatch, signed, redirect):
    panel, client = studio_env
    selected = node(panel.STUDIO.store, url='https://target.example')
    assert client.put(CREDENTIALS, json={'civitai': 'catalog-key'}).status_code == 200
    filename = f'civ_123_456_{SHA256[:12]}.safetensors'
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path == '/api/v1/model-versions/123':
            assert request.url.host == 'civitai.com' and 'authorization' not in request.headers
            return httpx.Response(200, json={**VERSION, 'model': MODEL})
        if request.url.path == '/api/download/models/123':
            assert str(request.url) == SOURCE and request.headers['authorization'] == 'Bearer catalog-key'
            return httpx.Response(redirect, headers={'location': signed})
        assert request.url.host == 'target.example' and request.headers['authorization'] == 'Bearer private-test-key'
        assert b'catalog-key' not in request.content
        if request.url.path == '/loras/check':
            assert json.loads(request.content) == {'files': [{**CHECK_FILE, 'filename': filename}]}
            return httpx.Response(200, json=report())
        assert request.url.path == '/cache/download'
        assert json.loads(request.content) == {'source': 'url', 'target_dir': 'loras', 'filename': filename, 'sha256': SHA256, 'url': signed}
        return httpx.Response(200, json={'task': {'id': 'task-1', 'url': signed, 'debug': 'unexpected'}})

    mock_sync(monkeypatch, handler)
    response = client.post(ROOT + '/install', json={**INSTALL, 'node_id': selected['id']})
    assert response.json() == {'task': {'id': 'task-1', 'filename': filename}}
    assert paths == ['/api/v1/model-versions/123', '/loras/check', '/api/download/models/123', '/cache/download']


def test_archive_is_opt_in_and_only_sends_pinned_download_to_gpu(studio_env, monkeypatch):
    panel, client = studio_env
    selected = node(panel.STUDIO.store, url='https://target.example')
    assert client.put(CREDENTIALS, json={'civitai': 'catalog-key'}).status_code == 200
    body = {**FILM_INSTALL, 'node_id': selected['id']}
    filename = 'civ_3449403_3349094_df4be87eaf36.safetensors'
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path == '/api/v1/model-versions/3449403':
            assert request.url.host == 'civitai.com' and 'authorization' not in request.headers
            return httpx.Response(200, json=FILM_VERSION)
        if str(request.url) == FILM_DOWNLOAD:
            assert request.headers['authorization'] == 'Bearer catalog-key'
            return httpx.Response(403)
        assert request.url.host == 'target.example' and request.headers['authorization'] == 'Bearer private-test-key'
        if request.url.path == '/loras/check':
            assert json.loads(request.content) == {'files': [{'filename': filename, 'size': 145157248, 'sha256': FILM_DIGEST}]}
            return httpx.Response(200, json=report(free_bytes=145157248, items=[{'sha256': FILM_DIGEST, 'available': False}]))
        assert request.url.path == '/cache/download'
        assert json.loads(request.content) == {'source': 'url', 'target_dir': 'loras', 'filename': filename,
                                               'sha256': FILM_DIGEST, 'url': FILM_ARCHIVE}
        return httpx.Response(200, json={'task': {'id': 'archive-1', 'url': FILM_ARCHIVE}})

    mock_sync(monkeypatch, handler)
    for extra in ({'source': 'other'}, {'source': 'hf-mirror', 'url': 'https://other.example/file'}):
        assert client.post(ROOT + '/install', json={**body, **extra}).status_code == 400
    assert not paths
    assert client.post(ROOT + '/install', json=body).status_code == 403
    assert paths == ['/api/v1/model-versions/3449403', '/loras/check', '/api/download/models/3449403']
    paths.clear()
    result = client.post(ROOT + '/install', json={**body, 'source': 'hf-mirror'})
    assert result.status_code == 200 and result.json() == {'task': {'id': 'archive-1', 'filename': filename}}
    assert paths == ['/api/v1/model-versions/3449403', '/loras/check', '/cache/download']
    original = Path.read_text
    for broken in ([], {'3449403': {'path': '../test.safetensors'}}, {'3449403': 'invalid'}):
        paths.clear()
        monkeypatch.setattr(Path, 'read_text', lambda p, *a, **kw: json.dumps(broken)
                            if p.name == 'civitai_archive.json' else original(p, *a, **kw))
        assert client.post(ROOT + '/install', json={**body, 'source': 'hf-mirror'}).status_code == 409
        assert paths == ['/api/v1/model-versions/3449403', '/loras/check']


@pytest.mark.parametrize('version_change,file_change', [({'id': 123}, {}), ({}, {'id': 456}),
    ({}, {'sizeKB': FILM_FILE['sizeKB'] + 1}), ({}, {'hashes': {'SHA256': SHA256}}),
    ({'availability': 'Private'}, {}), ({}, {'virusScanResult': 'Pending'})])
def test_archive_rejects_unlisted_changed_or_restricted_file(studio_env, monkeypatch, version_change, file_change):
    panel, client = studio_env
    monkeypatch.setitem(panel.STATE, 'url', 'https://primary.example')
    file = {**FILM_FILE, **file_change}
    version = {**FILM_VERSION, **version_change, 'files': [file]}
    digest = file['hashes']['SHA256'].lower()
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path == f"/api/v1/model-versions/{version['id']}":
            return httpx.Response(200, json=version)
        assert request.url.path == '/loras/check'
        return httpx.Response(200, json=report(free_bytes=2**30, items=[{'sha256': digest, 'available': False}]))

    mock_sync(monkeypatch, handler)
    # The request agrees with the latest metadata. Only the pinned manifest can detect drift.
    result = client.post(ROOT + '/install', json={**FILM_INSTALL, 'source': 'hf-mirror', 'versionId': version['id'],
                                                  'fileId': file['id'], 'sha256': digest})
    assert result.status_code == 409
    if 'availability' in version_change or 'virusScanResult' in file_change:
        assert paths == ['/api/v1/model-versions/3449403']
    else:
        assert '公开归档' in result.text


@pytest.mark.parametrize('change,expected', [({'instance': 'gpu-2'}, 409), ({'base_name': 'other'}, 409),
    ({'workflow_hash': 'new'}, 409), ({'can_append': False}, 409), ({'workflow_ready': False}, 409),
    ({'free_bytes': 1}, 409), ({'items': []}, 502),
    ({'items': [{'available': True, 'sha256': SHA256, 'lora_name': '../unsafe.safetensors'}]}, 502),
    ({'items': [{'available': True, 'sha256': SHA256, 'lora_name': 'cached/film.safetensors'}], 'free_bytes': 0}, 200)])
def test_install_rechecks_context_and_reuses_matching_file(studio_env, monkeypatch, change, expected):
    panel, client = studio_env
    monkeypatch.setitem(panel.STATE, 'url', 'https://primary.example')

    def handler(request):
        if request.url.path == '/api/v1/model-versions/123':
            return httpx.Response(200, json={**VERSION, 'model': MODEL})
        assert request.url.path == '/loras/check' and request.url.host == 'primary.example'
        return httpx.Response(200, json=report(**change))

    mock_sync(monkeypatch, handler)
    response = client.post(ROOT + '/install', json=INSTALL)
    assert response.status_code == expected
    if expected == 200:
        assert response.json() == {'lora_name': 'cached/film.safetensors'}
    assert client.post(ROOT + '/install', json={**INSTALL, 'sha256': '0' * 64}).status_code == 409


@pytest.mark.parametrize('version_id,family,base', [(123, 'SDXL 1.0', 'moss.safetensors'),
    (3412961, 'MOSS Image', 'moss_sft.safetensors'), (3508328, 'MOSS Image', 'pornmastermoss.safetensors'),
    (3414043, 'MOSS Image', 'moss_sft.safetensors'), (3429014, 'MOSS Image', 'moss_base.safetensors'),
    (3429070, 'MOSS Image', 'checkpoints/MOSS_base.safetensors'),
    (3478963, 'MOSS Image', 'moss_base.safetensors'), (3506143, 'MOSS Image', 'moss_sft.safetensors')])
def test_moss_rejects_wrong_family_or_variant(studio_env, monkeypatch, version_id, family, base):
    panel, client = studio_env
    monkeypatch.setitem(panel.STATE, 'url', 'https://primary.example')

    def handler(request):
        if request.url.path == f'/api/v1/model-versions/{version_id}':
            name = {3478963: 'MossSFT_8steps_dmd_latest', 3506143: 'MOSS-Base-Distill-4stepv1'}.get(version_id, 'v1')
            return httpx.Response(200, json={**VERSION, 'model': MODEL, 'id': version_id, 'baseModel': family, 'name': name})
        assert request.url.path == '/loras/check'
        return httpx.Response(200, json=report(base_name=base))

    mock_sync(monkeypatch, handler)
    result = client.post(ROOT + '/install', json={**INSTALL, 'versionId': version_id, 'base_name': base})
    assert result.status_code == 409 and 'MOSS' in result.text


@pytest.mark.parametrize('source,target,expected', [('https://bad.example/api/download/models/123', SIGNED, 409),
    (SOURCE + '&token=bad', SIGNED, 409), (SOURCE, 'https://civitai.com.bad.example/file', 502),
    (SOURCE, 'https://civitai.com/file?access_token=private', 502), (SOURCE, SIGNED + '&extra=catalog-key', 502),
    (SOURCE, B2_FILE + '?Authorization=short', 502), (SOURCE, B2_SIGNED + '&token=bad', 502),
    (SOURCE, B2_SIGNED + '&Authorization=' + 'x' * 80, 502),
    (SOURCE, B2_SIGNED.replace('b2.civitai.com', 'files.civitai.com'), 502),
    (SOURCE, B2_SIGNED.replace('/file/', '/other/'), 502), (SOURCE, B2_SIGNED.replace('.safetensors', '.html'), 502),
    (SOURCE, B2_SIGNED.replace('Authorization=', 'Authorization=catalog%2Dkey'), 502),
    (SOURCE + '&Authorization=' + 'x' * 80, B2_SIGNED, 409),
    (SOURCE, None, 409)])
def test_download_rejects_untrusted_sources_and_token_echo(studio_env, monkeypatch, source, target, expected):
    panel, client = studio_env
    monkeypatch.setitem(panel.STATE, 'url', 'https://primary.example')
    client.put(CREDENTIALS, json={'civitai': 'catalog-key'})

    def handler(request):
        if request.url.path == '/api/v1/model-versions/123':
            return httpx.Response(200, json={**VERSION, 'model': MODEL, 'files': [{**FILE, 'downloadUrl': source}]})
        if request.url.path == '/loras/check':
            return httpx.Response(200, json=report())
        assert str(request.url) == SOURCE
        return httpx.Response(302, headers={'location': target}) if target else httpx.Response(200)

    mock_sync(monkeypatch, handler)
    result = client.post(ROOT + '/install', json=INSTALL)
    assert result.status_code == expected and 'catalog-key' not in result.text and SIGNED not in result.text
