"""M1: 浏览器断线后，已提交的图片仍要保存，并由面板取回存入图库，不重复入库。"""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from support.mock_comfy import PNG
from test_regressions import KEY, services  # noqa: F401  (fixture)

AUTH = {'Authorization': 'Bearer ' + KEY}
GATEWAY_URL = 'https://gpu-runtime.trycloudflare.com'


def _disconnect_after_submission(gateway, monkeypatch, *, fail=None):
    """Start one SSE job, drop the connection after submission, let the GPU finish."""
    async def scenario():
        started, finish = asyncio.Event(), asyncio.Event()

        async def run(graph, timeout, progress):
            progress({'phase': 'submitting'})
            started.set()
            await finish.wait()
            if fail:
                raise RuntimeError(fail)
            return PNG
        monkeypatch.setattr(gateway, '_run_once', run)

        async def body():
            return {'prompt': 'disconnected prompt', 'seed': 42, 'steps': 8, 'size': '512x768'}
        request = SimpleNamespace(headers={'authorization': 'Bearer ' + KEY}, json=body, base_url='http://test/')
        response = await gateway.images_progress_stream(request)
        assert await anext(response.body_iterator) == ': connected\n\n'
        packet = await anext(response.body_iterator)
        job_id = json.loads(packet.split('data: ', 1)[1])['job_id']
        await started.wait()
        await response.body_iterator.aclose()          # 手机锁屏 / 网络抖动
        finish.set()
        await asyncio.gather(*gateway.BACKGROUND_GENERATIONS)
        return job_id
    return asyncio.run(scenario())


def test_disconnected_job_still_saves_png_and_is_listed(services, monkeypatch):
    gateway, _ = services
    job_id = _disconnect_after_submission(gateway, monkeypatch)
    saved = list(gateway.OUT_DIR.glob('koma_*.png'))
    assert len(saved) == 1 and saved[0].read_bytes() == PNG      # 修复前：断线即丢图
    items = TestClient(gateway.app).get('/recent-results', headers=AUTH).json()['items']
    assert items[0]['job_id'] == job_id and items[0]['status'] == 'complete'
    assert items[0]['name'] == saved[0].name
    assert items[0]['prompt'] == 'disconnected prompt' and items[0]['seed'] == '42' and items[0]['size'] == '512x768'


def test_disconnected_job_failure_is_listed_with_reason(services, monkeypatch):
    gateway, _ = services
    job_id = _disconnect_after_submission(gateway, monkeypatch, fail='显存不足')
    items = TestClient(gateway.app).get('/recent-results', headers=AUTH).json()['items']
    assert items == [{**items[0], 'job_id': job_id, 'status': 'error', 'message': '显存不足'}]


def test_disconnect_before_submission_is_listed_as_cancelled(services, monkeypatch):
    gateway, _ = services

    async def scenario():
        async def run(*a, **k):
            raise AssertionError('must not submit')
        monkeypatch.setattr(gateway, '_run_once', run)

        async def body():
            return {'prompt': 'x'}
        request = SimpleNamespace(headers={'authorization': 'Bearer ' + KEY}, json=body, base_url='http://test/')
        await gateway.GPU_LOCK.acquire()               # 还在排队等 GPU
        response = await gateway.images_progress_stream(request)
        await anext(response.body_iterator)
        await asyncio.sleep(0)
        await response.body_iterator.aclose()
        gateway.GPU_LOCK.release()
    asyncio.run(scenario())
    items = list(gateway.RECENT_RESULTS)
    assert len(items) == 1 and items[0]['status'] == 'error' and '尚未提交' in items[0]['message']


def test_recent_results_are_bounded_authenticated_and_once_per_job(services):
    gateway, _ = services
    for index in range(gateway.RECENT_RESULTS_LIMIT + 10):
        gateway.remember_result(f'{index:032x}', status='error', message=str(index))
    gateway.remember_result(f'{gateway.RECENT_RESULTS_LIMIT + 9:032x}', status='complete', name='koma_1_00000000.png')
    client = TestClient(gateway.app)
    assert client.get('/recent-results').status_code in (401, 403)
    items = client.get('/recent-results', headers=AUTH).json()['items']
    assert len(items) == gateway.RECENT_RESULTS_LIMIT
    assert items[0]['message'] == str(gateway.RECENT_RESULTS_LIMIT + 9)   # 最新在前，第一次的结局为准


@pytest.fixture
def linked(services, monkeypatch):
    """Panel whose gateway calls are served by the real gateway app."""
    gateway, panel = services
    gateway_client = TestClient(gateway.app)
    calls = []

    def respond(request):
        calls.append(request.url.path)
        reply = gateway_client.request(request.method, request.url.path, headers={'Authorization': request.headers.get('authorization', '')})
        return httpx.Response(reply.status_code, content=reply.content,
                              headers={'content-type': reply.headers.get('content-type', '')})
    real_client = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: real_client(transport=httpx.MockTransport(respond), **kwargs))
    monkeypatch.setattr(httpx, 'get', lambda url, **kwargs: real_client(transport=httpx.MockTransport(respond)).get(url, **kwargs))
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'kaggle')
    panel.STATE.update(phase='ready', url=GATEWAY_URL)
    client = TestClient(panel.app)
    client.cookies.set('koma_session', panel.make_session_token())
    return SimpleNamespace(gateway=gateway, panel=panel, calls=calls, client=client)


def test_panel_imports_disconnected_result_into_gallery_once(linked, monkeypatch):
    job_id = _disconnect_after_submission(linked.gateway, monkeypatch)
    reply = linked.client.get('/api/recent-results').json()
    assert reply['available'] is True
    item = reply['items'][0]
    assert item['job_id'] == job_id and item['status'] == 'complete'
    assert item['url'].endswith('/files/' + item['name']) and item['prompt'] == 'disconnected prompt'
    listing = linked.client.get('/api/gallery').json()
    assert [entry['name'] for entry in listing['items']] == [item['name']]
    assert listing['items'][0]['seed'] == '42'
    # 重复轮询（前端重连 + poller）不重复拉图、不重复入库
    file_fetches = sum(path.startswith('/files/') for path in linked.calls)
    linked.client.get('/api/recent-results')
    linked.panel.import_recent_results()
    assert sum(path.startswith('/files/') for path in linked.calls) == file_fetches == 1
    assert linked.client.get('/api/gallery').json()['total'] == 1


def test_panel_does_not_resurrect_a_deleted_result(linked, monkeypatch):
    _disconnect_after_submission(linked.gateway, monkeypatch)
    name = next(linked.gateway.OUT_DIR.glob('koma_*.png')).name
    linked.panel.GALLERY_LIBRARY.delete('kaggle', name)
    item = linked.client.get('/api/recent-results').json()['items'][0]
    assert item['status'] == 'deleted'
    assert linked.client.get('/api/gallery').json()['total'] == 0


def test_panel_tolerates_gateway_without_recent_results(services, monkeypatch):
    _, panel = services
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'kaggle')
    panel.STATE.update(phase='ready', url=GATEWAY_URL)
    monkeypatch.setattr(httpx, 'get', lambda url, **kw: httpx.Response(404, request=httpx.Request('GET', url)))
    assert panel.import_recent_results() == []


def test_poller_imports_in_background_at_most_once_per_interval(services, monkeypatch):
    _, panel = services
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'kaggle')
    panel.STATE.update(phase='ready', url=GATEWAY_URL)
    panel.RECENT_SYNC.update(at=0.0, running=False)
    started = []
    monkeypatch.setattr(panel, 'import_recent_results', lambda url=None: started.append(url))

    class Inline:
        def __init__(self, target, **kwargs): self.target = target
        def start(self): self.target()
    monkeypatch.setattr(panel.threading, 'Thread', Inline)
    assert panel._maybe_import_recent(1000.0) is True
    assert panel._maybe_import_recent(1010.0) is False          # 30 秒内不重复
    assert panel._maybe_import_recent(1031.0) is True
    assert started == [GATEWAY_URL, GATEWAY_URL] and panel.RECENT_SYNC['running'] is False
    panel.STATE.update(phase='off')
    assert panel._maybe_import_recent(2000.0) is False


def test_result_deleted_after_import_is_not_handed_back(linked, monkeypatch):
    _disconnect_after_submission(linked.gateway, monkeypatch)
    item = linked.client.get('/api/recent-results').json()['items'][0]
    assert item['status'] == 'complete'
    assert linked.client.delete(f"/api/gallery/kaggle/{item['name']}").json()['ok'] is True
    again = linked.client.get('/api/recent-results').json()['items'][0]
    assert again['status'] == 'deleted' and again['job_id'] == item['job_id']
