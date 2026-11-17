import asyncio
import httpx
from fastapi.testclient import TestClient
from test_regressions import services, KEY


def test_timeout_removes_only_submitted_prompt_before_unlock(services, monkeypatch):
    gateway, _ = services
    calls = []
    running = True
    def handle(request):
        nonlocal running
        calls.append((request.method, request.url.path, request.content))
        if request.url.path == '/prompt':
            return httpx.Response(200, json={'prompt_id': 'mine'})
        if request.url.path == '/history/mine':
            return httpx.Response(200, json={})
        if request.url.path == '/interrupt':
            running = False
        if request.method == 'GET' and request.url.path == '/queue':
            return httpx.Response(200, json={'queue_running': [[1,'mine',{},{}]] if running else [],
                                            'queue_pending': [[2,'other',{},{}]]})
        return httpx.Response(200, json={})
    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: real_client(transport=httpx.MockTransport(handle), **kw))
    async def scenario():
        async with gateway.GPU_LOCK:
            try:
                await gateway._run_comfy({}, .01, None, None)
            except TimeoutError:
                assert gateway.GPU_LOCK.locked()
        assert not gateway.GPU_LOCK.locked()
    asyncio.run(scenario())
    assert ('POST', '/queue', b'{"delete":["mine"]}') in calls
    assert any(path == '/interrupt' for _, path, _ in calls)
    assert gateway.ENGINE_JOB['phase'] == 'stopped'


def test_diagnostics_requires_auth(services):
    gateway, _ = services
    assert TestClient(gateway.app).get('/diagnostics').status_code == 401


def test_cleanup_never_interrupts_an_unrelated_running_prompt(services, monkeypatch):
    gateway, _ = services
    paths=[]
    def handle(request):
        paths.append(request.url.path)
        return httpx.Response(200, json={'queue_running': [[1,'other',{},{}]],'queue_pending': []})
    real_client=httpx.AsyncClient
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:real_client(transport=httpx.MockTransport(handle),**kw))
    asyncio.run(gateway._cancel_comfy_prompt('mine'))
    assert '/interrupt' not in paths and gateway.ACTIVITY.accepting


def test_failed_cleanup_stops_admission_and_requests_notebook_exit(services, monkeypatch, tmp_path):
    gateway, _=services
    marker=tmp_path/'STOP';monkeypatch.setenv('MOSS_STOP_FILE',str(marker))
    def handle(request):
        raise httpx.ConnectError('engine disconnected',request=request)
    real_client=httpx.AsyncClient
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:real_client(transport=httpx.MockTransport(handle),**kw))
    asyncio.run(gateway._cancel_comfy_prompt('mine'))
    assert not gateway.ACTIVITY.accepting and marker.exists()
    assert gateway.ENGINE_JOB['phase']=='stop_unconfirmed'
