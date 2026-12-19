"""Exercise the authenticated Studio deployment wizard with two isolated HTTP transports."""
import json
from types import SimpleNamespace

import httpx
import pytest

from notebooks.llm_presets import get_template
from panel import model_catalog
from test_regressions import services  # noqa: F401
from test_studio_backend import mock_sync, node, studio_env  # noqa: F401


API = '/api/studio/llm/'
GIB = 1024 ** 3
PRESET = get_template('qwen4-35b-a3b-rp-uncensored-q5')
REPO = PRESET['repo']
FILE = PRESET['files'][0]
SMALL = {'filename': 'nested/Small Model-Q4_K_M.gguf', 'size': 4 * GIB, 'sha256': 'b' * 64}
PRIVATE = 'mock-studio-node-credential'


@pytest.fixture(autouse=True)
def local_files(tmp_path, monkeypatch):
    monkeypatch.setenv('ARTIST_LIBRARY_DB', str(tmp_path / 'artists.sqlite3'))
    monkeypatch.setenv('KOMA_POWER_STATE_FILE', str(tmp_path / 'power.json'))
    monkeypatch.setenv('KOMA_WORKFLOW_LIBRARY', str(tmp_path / 'library.json'))
    monkeypatch.setenv('KOMA_DATA_DIR', str(tmp_path))


@pytest.fixture
def wizard(studio_env, monkeypatch):
    panel, client = studio_env
    monkeypatch.setitem(panel.STATE, 'url', 'https://primary.example')
    monkeypatch.setattr(model_catalog, '_CATALOG', {})
    item = node(panel.STUDIO.store, provider='amd', url='https://selected.example', api_key=PRIVATE)
    node(panel.STUDIO.store, provider='amd', url='https://other.example', api_key='wrong-node')
    env = SimpleNamespace(
        panel=panel, client=client, target={'node_id': item['id']}, calls=[], hub=[], upstream_code=200,
        status={'supported': True, 'installed': True, 'state': 'idle', 'gpu_total_bytes': 48 * GIB,
                'api_key': PRIVATE, 'config': {'token': PRIVATE}, 'base_url': 'https://wrong.example'},
        cache={'free_bytes': 55 * GIB, 'bytes': 0, 'config': {'max_bytes': 100 * GIB, 'token': PRIVATE}, 'items': []},
    )

    def gateway(request):
        env.calls.append(request)
        if request.url.host == 'selected.example':
            assert request.headers['authorization'] == 'Bearer ' + PRIVATE
        else:
            assert request.url.host == 'primary.example'
            assert request.headers['authorization'] == 'Bearer ' + panel.GATEWAY_KEY
        if request.url.path == '/cache/status':
            assert request.method == 'GET'
            return httpx.Response(200, json=env.cache)
        if request.url.path == '/llm/status':
            return httpx.Response(200, json={'running': True, 'config': {
                'model': PRESET['model'], 'context_length': 524288, 'token': PRIVATE}})
        if request.url.path == '/cache/config':
            assert request.method == 'POST'
            env.cache['config'].update(json.loads(request.content))
            return httpx.Response(200, json=env.cache)
        if env.upstream_code != 200:
            return httpx.Response(env.upstream_code, json={'error': PRIVATE})
        if request.method == 'POST':
            if request.url.path == '/llm/deploy/cancel':
                env.status.update(state='cancelled')
            else:
                assert request.url.path == '/llm/deploy'
                env.status.update(id='job-42', state='downloading', downloaded=42, model=json.loads(request.content)['model'])
        else:
            assert request.url.path == '/llm/deploy'
        return httpx.Response(200, json=env.status)

    def hub(request):
        env.hub.append(request)
        assert request.url.host == 'huggingface.co'
        assert 'authorization' not in request.headers
        if request.url.path == '/api/models':
            return httpx.Response(200, json=[{'id': REPO, 'likes': 7, 'downloads': 100}])
        assert request.url.path == '/api/models/' + REPO
        return httpx.Response(200, json={
            'id': REPO, 'sha': PRESET['revision'], 'siblings': [
                {'rfilename': row['filename'], 'lfs': {'size': row['size'], 'sha256': row['sha256']}}
                for row in (FILE, SMALL)
            ],
        })

    mock_sync(monkeypatch, gateway)
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(hub), **kw))
    return env


def checked(response, expected=200):
    assert response.status_code == expected, response.text
    assert PRIVATE not in response.text and 'wrong.example' not in response.text
    assert response.headers['cache-control'] == 'no-store'
    return response.json()


def test_keyword_to_verified_rp_deployment_and_cancel(wizard):
    client, target = wizard.client, wizard.target
    search = checked(client.post(API + 'search', json={'q': '千问4 角色扮演'}))
    assert search['items'][0]['repo'] == REPO and not search['direct']
    assert wizard.hub[0].url.params['search'] == 'Qwen4 RP' and not wizard.calls
    options = checked(client.post(API + 'options', json={**target, 'repo': REPO}))
    assert options['files'][0]['recommended'] and options['files'][0]['filename'] == FILE['filename']
    assert options['source'] == 'hf-mirror' and options['gpu_total_bytes'] == 48 * GIB
    assert options['files'][0]['context_length'] == PRESET['context_length'] == 524288
    # Caller-supplied extras may never override the pinned revision or runtime settings.
    payload = {**target, **FILE, 'repo': REPO, 'source': options['source'], 'revision': 'f' * 40,
               'url': 'https://wrong.example', 'model': 'wrong', 'api_key': 'wrong', 'context_length': 512}
    started = checked(client.post(API + 'deploy', json=payload))
    assert started['state'] == 'downloading' and started['base_url'] == 'https://selected.example/v1'
    assert len(wizard.hub) == 2  # Search and metadata. The submit uses the server's cached snapshot.
    assert json.loads(wizard.calls[-1].content) == {
        **FILE, 'repo': REPO, 'source': 'hf-mirror', 'revision': PRESET['revision'],
        'model': PRESET['model'], 'context_length': PRESET['context_length'], 'gpu_layers': PRESET['gpu_layers'],
    }
    status = checked(client.get(API + 'deploy', params=target))
    assert status['downloaded'] == 42 and status['id'] == started['id']
    cancelled = checked(client.post(API + 'deploy/cancel', json={**target, 'id': started['id'], 'token': 'ignored'}))
    assert cancelled['state'] == 'cancelled'
    assert json.loads(wizard.calls[-1].content) == {'id': 'job-42'}
    assert {req.url.host for req in wizard.calls} == {'selected.example'}
    assert PRIVATE not in json.dumps(wizard.panel.STUDIO.store.export())


def test_smaller_amd_keeps_conservative_context(wizard):
    wizard.status['gpu_total_bytes'] = 40 * GIB
    payload = {**wizard.target, 'repo': REPO, **FILE, 'context_length': 524288}
    checked(wizard.client.post(API + 'deploy', json=payload))
    assert json.loads(wizard.calls[-1].content)['context_length'] == 32768


def test_strata_engine_is_bound_to_the_selected_gateway_and_weight(wizard):
    wizard.status.update(strata_sha256=FILE['sha256'], current_engine='strata')
    payload = {**wizard.target, 'repo': REPO}
    options = checked(wizard.client.post(API + 'options', json=payload))
    assert options['files'][0]['engines'] == ['llama.cpp', 'strata']
    assert options['files'][1]['engines'] == ['llama.cpp']
    request = {**payload, **FILE, 'engine': 'strata'}
    checked(wizard.client.post(API + 'deploy', json=request))
    assert json.loads(wizard.calls[-1].content)['engine'] == 'strata'
    wizard.status.pop('strata_sha256')
    checked(wizard.client.post(API + 'deploy', json=request), 409)


def test_running_context_from_older_gateway_only_for_matching_model(wizard):
    wizard.status.update(running=True, current_model=PRESET['model'])
    status = checked(wizard.client.get(API + 'deploy', params=wizard.target))
    assert status['context_length'] == 524288 and 'config' not in status
    wizard.status.update(current_model='other')
    assert 'context_length' not in checked(wizard.client.get(API + 'deploy', params=wizard.target))


def test_browsing_without_target_never_contacts_primary(wizard):
    search = checked(wizard.client.post(API + 'search', json={'q': 'https://huggingface.co/' + REPO}))
    assert search['direct'] and search['items'][0]['repo'] == REPO
    options = checked(wizard.client.post(API + 'options', json={'repo': REPO}))
    assert options['gpu_total_bytes'] == 0 and options['source'] == 'hf'
    assert not wizard.calls


def test_explicit_primary_uses_its_own_authorization_and_generic_defaults(wizard):
    payload = {'repo': REPO, **SMALL, 'node_id': 'primary'}
    started = checked(wizard.client.post(API + 'deploy', json=payload))
    assert started['base_url'] == 'https://primary.example/v1'
    assert {r.url.host for r in wizard.calls} == {'primary.example'}
    config = json.loads(wizard.calls[-1].content)
    assert config['source'] == 'hf' and config['context_length'] == 8192
    assert config['model'] == 'small-model-q4_k_m' and config['filename'] == SMALL['filename']


@pytest.mark.parametrize('target,code', [({}, 400), ({'node_id': 'unknown'}, 404)])
def test_missing_or_deleted_target_cannot_fall_back_to_primary(wizard, target, code):
    checked(wizard.client.get(API + 'deploy', params=target), code)
    checked(wizard.client.post(API + 'deploy', json={**target, 'repo': REPO, **FILE}), code)
    checked(wizard.client.post(API + 'deploy/cancel', json={**target, 'id': 'job-42'}), code)
    assert not wizard.calls and not wizard.hub


@pytest.mark.parametrize('patch', [{'size': FILE['size'] + 1}, {'sha256': '0' * 64}, {'filename': 'other.gguf'}])
def test_rechecks_exact_artifact_on_submit(wizard, patch):
    payload = {**wizard.target, 'repo': REPO, **FILE, **patch}
    checked(wizard.client.post(API + 'deploy', json=payload), 409)
    assert all(request.method == 'GET' for request in wizard.calls)


def test_cache_and_capacity_rechecked_even_when_metadata_is_cached(wizard):
    payload = {**wizard.target, 'repo': REPO, **FILE}
    assert checked(wizard.client.post(API + 'options', json=payload))['files'][0]['recommended']
    wizard.cache['bytes'] = 97 * GIB
    failure = checked(wizard.client.post(API + 'deploy', json=payload), 409)
    assert '缓存' in failure['error'] and all(r.method == 'GET' for r in wizard.calls)
    wizard.cache['items'] = [{'name': FILE['filename'], 'bytes': FILE['size']}]
    options = checked(wizard.client.post(API + 'options', json=payload))
    assert options['files'][0]['cached'] and not options['files'][0]['blocked']
    assert len(wizard.hub) == 1


def test_budget_blocks_new_work_but_permits_status_and_cancel(wizard):
    wizard.panel.STUDIO.budget_tripped = True
    checked(wizard.client.post(API + 'deploy', json={**wizard.target, 'repo': REPO, **FILE}), 409)
    assert not wizard.calls and not wizard.hub
    wizard.status.update(id='job-42', state='downloading')
    checked(wizard.client.get(API + 'deploy', params=wizard.target))
    checked(wizard.client.post(API + 'deploy/cancel', json={**wizard.target, 'id': 'job-42'}))


def test_raise_limit_only_for_selected_file_and_node(wizard):
    payload = {**wizard.target, 'repo': REPO, **SMALL}
    wizard.cache['bytes'] = 97 * GIB
    options = checked(wizard.client.post(API + 'options', json=payload))
    selected = next(f for f in options['files'] if f['filename'] == SMALL['filename'])
    assert selected['blocked'] and selected['raise_cache_to_gib'] == 101
    for limit in (100, 101.0, 103, None):
        checked(wizard.client.post(API + 'cache-limit', json={**payload, 'raise_cache_to_gib': limit}), 409)
    payload['raise_cache_to_gib'] = 101
    wizard.cache['free_bytes'] = 8 * GIB
    checked(wizard.client.post(API + 'cache-limit', json=payload), 409)
    wizard.cache['free_bytes'] = 10 * GIB
    wizard.status.update(state='downloading')
    checked(wizard.client.post(API + 'cache-limit', json=payload), 409)
    wizard.status.update(state='idle')
    assert checked(wizard.client.post(API + 'cache-limit', json=payload))['max_gib'] == 101
    assert wizard.calls[-1].url.path == '/cache/status'
    assert [(r.url.path, json.loads(r.content)) for r in wizard.calls if r.method == 'POST'] == [
        ('/cache/config', {'max_bytes': 101 * GIB})]
    checked(wizard.client.post(API + 'cache-limit', json=payload), 409)
    assert not checked(wizard.client.post(API + 'options', json=payload))['files'][0]['blocked']


@pytest.mark.parametrize('patch', [{'provider': 'colab', 'url': ''}, {'provider': 'kaggle', 'url': ''},
                                   {'enabled': False}, {'capabilities': ['image']}])
def test_refuse_implicit_primary_or_ineligible_target(wizard, patch):
    target = node(wizard.panel.STUDIO.store, **patch)
    payload = {'node_id': target['id'], 'repo': REPO, **SMALL}
    for endpoint in ('deploy', 'options', 'cache-limit', 'deploy/cancel'):
        checked(wizard.client.post(API + endpoint, json=payload), 409)
    assert not wizard.calls and not wizard.hub


def test_explicit_chat_rechecks_recent_offline_status_after_cutover(wizard, monkeypatch):
    import time
    studio = wizard.panel.STUDIO
    node_id = wizard.target['node_id']
    target = studio.store.get('nodes', node_id)
    health = {'checked_at': int(time.time() * 1000), 'online': False, 'capabilities': []}
    studio.store.put('nodes', node_id, {**target, 'health': health})
    def probe(item):
        assert item['id'] == node_id
        studio.store.put('nodes', node_id, {**item, 'health': {**health, 'online': True, 'capabilities': ['llm']}})
    monkeypatch.setattr(studio, 'health_node', probe)
    assert studio.select_node({'needs_llm': True}, node_id=node_id)['id'] == node_id


@pytest.mark.parametrize('missing', ['supported', 'installed'])
def test_incompatible_gateway_stops_before_search_or_download(wizard, missing):
    wizard.status[missing] = False
    payload = {**wizard.target, **FILE, 'repo': REPO}
    checked(wizard.client.post(API + 'options', json=payload), 409)
    checked(wizard.client.post(API + 'deploy', json=payload), 409)
    assert not wizard.hub and all(request.method == 'GET' for request in wizard.calls)


def test_ready_job_exposes_only_connection_info_and_public_smoke_test(wizard):
    wizard.status.update(state='ready', current_model=PRESET['model'], model=PRESET['model'], running=True,
                         answer='391', token=PRIVATE, headers={'Authorization': 'Bearer ' + PRIVATE},
                         internal_path='/local/private', url='https://wrong.example/?signature=' + PRIVATE)
    result = checked(wizard.client.get(API + 'deploy', params=wizard.target))
    assert result['current_model'] == PRESET['model'] and result['answer'] == '391' and result['running']
    assert result['base_url'] == 'https://selected.example/v1'
    assert not {'config', 'url', 'api_key', 'token', 'headers', 'internal_path'}.intersection(result)


@pytest.mark.parametrize('remote,expected', [(404, 409), (405, 409), (409, 409), (401, 403), (403, 403), (500, 502)])
def test_unavailable_node_errors_do_not_expose_upstream_body(wizard, remote, expected):
    wizard.upstream_code = remote
    failure = checked(wizard.client.get(API + 'deploy', params=wizard.target), expected)
    assert failure['error']


def test_failure_is_job_status_and_does_not_trip_frontend_http_error_handling(wizard):
    wizard.status.update(state='failed', error='模型加载失败', rollback='restored')
    data = checked(wizard.client.get(API + 'deploy', params=wizard.target))
    assert 'error' not in data and data['failure_message'] == '模型加载失败' and data['rollback'] == 'restored'


@pytest.mark.parametrize('unsafe_error', [
    {'message': 'upstream details', 'token': PRIVATE},
    '下载失败 https://weights.example/model.gguf?signature=' + PRIVATE,
    'Authorization: Bearer ' + PRIVATE,
    'Bearer other-credential',
])
def test_failed_job_hides_structured_or_sensitive_diagnostics(wizard, unsafe_error):
    wizard.status.update(state='failed', error=unsafe_error)
    data = checked(wizard.client.get(API + 'deploy', params=wizard.target))
    message = data['failure_message']
    assert data['state'] == 'failed' and isinstance(message, str) and any('\u4e00' <= c <= '\u9fff' for c in message)
    assert 'weights.example' not in message and 'bearer' not in message.lower() and 'upstream' not in message


def test_invalid_input_and_session_rejected_before_sending_any_request(wizard):
    client = wizard.client
    checked(client.post(API + 'search', json={'q': 'https://other.invalid/a/b'}), 400)
    checked(client.post(API + 'deploy/cancel', json=wizard.target), 400)
    checked(client.get(API + 'options', params=wizard.target), 405)
    checked(client.put(API + 'deploy', json=wizard.target), 405)
    assert client.post(API + 'deploy', json=wizard.target, headers={'Origin': 'https://other.invalid'}).status_code == 403
    client.cookies.clear()
    assert client.get(API + 'deploy', params=wizard.target).status_code == 401
    assert client.post(API + 'search', json={'q': REPO}).status_code == 401
    assert not wizard.calls and not wizard.hub
