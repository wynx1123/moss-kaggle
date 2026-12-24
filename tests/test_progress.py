"""Real protocol progress, isolation, streaming errors and cancellation boundaries."""
import asyncio
import json
import pathlib
import subprocess
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from support.mock_comfy import PNG
from koma_progress import ComfyProgress
from test_regressions import KEY, services


def test_browser_stream_reader():
    script = pathlib.Path(__file__).with_name('progress.test.js')
    result = subprocess.run(['node', '--test', str(script)], capture_output=True, text=True, encoding='utf-8', timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr


GRAPH = {'7': {'class_type': 'KSampler'}, '8': {'class_type': 'VAEDecode'},
         '9': {'class_type': 'ImageUpscaleWithModel'}}


def test_progress_filters_jobs_and_replays_early_events():
    events = []
    observer = ComfyProgress('http://localhost:8188', GRAPH, events.append)
    observer.accept({'type': 'progress', 'data': {'prompt_id': 'other', 'node': '7', 'value': 6, 'max': 8}})
    observer.accept({'type': 'progress', 'data': {'prompt_id': 'mine', 'node': '7', 'value': 3, 'max': 8}})
    assert not events
    observer.bind('mine')
    assert len(events) == 1 and events[0]['percent'] == 37.5 and events[0]['phase'] == 'sampling'
    observer.accept({'type': 'executing', 'data': {'node': '8'}})  # legacy client-scoped event
    assert events[-1]['phase'] == 'decoding' and events[-1]['percent'] is None
    observer.accept({'type': 'progress', 'data': {'node': '9', 'value': 1, 'max': 4}})
    assert events[-1]['phase'] == 'upscaling' and events[-1]['percent'] == 25


@pytest.mark.parametrize('current,total', [(True, 8), (1, 0), (-1, 8), (9, 8),
    (float('nan'), 8), (1, float('inf')), ('3', 8), (10 ** 500, 8)])
def test_progress_rejects_invalid_counts(current, total):
    events = []
    observer = ComfyProgress('http://localhost:8188', GRAPH, events.append)
    observer.bind('mine')
    observer.accept({'type': 'progress', 'data': {'value': current, 'max': total, 'node': '7'}})
    assert not events


def test_cached_and_unknown_nodes_do_not_invent_percentages():
    events = []
    observer = ComfyProgress('http://localhost:8188', GRAPH, events.append)
    observer.bind('mine')
    observer.accept({'type': 'execution_cached', 'data': {'nodes': ['7', '8']}})
    observer.accept({'type': 'executing', 'data': {'node': 'custom'}})
    assert events[0]['cached_nodes'] == 2 and events[0]['percent'] is None
    assert events[1]['phase'] == 'executing' and events[1]['percent'] is None


def test_stream_validates_auth_and_one_image(services):
    gateway, panel = services
    for app, path in [(gateway.app, '/generate-stream'), (panel.app, '/api/generate-stream')]:
        response = TestClient(app).post(path, json={'prompt': 'x'}, follow_redirects=False)
        assert response.status_code == 401
    client = TestClient(gateway.app)
    for body in [{'prompt': 'x', 'n': 2}, {'prompt': ' '}, {'prompt': 'x', 'steps': 0}]:
        assert client.post('/generate-stream', json=body, headers={'Authorization': 'Bearer ' + KEY}).status_code == 422
    assert TestClient(panel.app).get('/progress.js', follow_redirects=False).status_code == 302
    assert TestClient(panel.app).get('/progress.js', headers={'Cookie': 'koma_session=' + panel.make_session_token()}).status_code == 200


def test_stream_final_and_error(services, monkeypatch):
    gateway, _ = services
    async def generate(*args, progress):
        progress({'phase': 'sampling', 'current': 3, 'total': 8, 'percent': 37.5})
        return PNG
    monkeypatch.setattr(gateway, 'generate', generate)
    client = TestClient(gateway.app)
    response = client.post('/generate-stream', json={'prompt': 'x', 'seed': '18446744073709551615'},
                           headers={'Authorization': 'Bearer ' + KEY})
    packets = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
    assert packets[0]['current'] == 3 and packets[0]['total'] == 8
    assert [p['seq'] for p in packets] == list(range(1, len(packets) + 1))
    assert len({p['job_id'] for p in packets}) == 1
    assert packets[-1]['data'][0]['seed'] == '18446744073709551615'
    media_url = packets[-1]['data'][0]['url']
    assert client.get(media_url).status_code == 401
    assert client.get(media_url, headers={'Authorization': 'Bearer ' + KEY}).content == PNG
    async def fail(*args, progress):
        raise RuntimeError('real engine failure')
    monkeypatch.setattr(gateway, 'generate', fail)
    response = client.post('/generate-stream', json={'prompt': 'x'}, headers={'Authorization': 'Bearer ' + KEY})
    assert 'event: error' in response.text and 'real engine failure' in response.text
    assert 'event: final' not in response.text


def test_stream_disconnect_preserves_gpu_lock_only_after_submission(services, monkeypatch):
    gateway, _ = services
    async def scenario():
        started, finish = asyncio.Event(), asyncio.Event()
        async def run(graph, timeout, progress):
            progress({'phase': 'submitting'})
            started.set()
            await finish.wait()
            return PNG
        monkeypatch.setattr(gateway, '_run_once', run)
        async def body(): return {'prompt': 'x'}
        request = SimpleNamespace(headers={'authorization': 'Bearer ' + KEY}, json=body, base_url='http://test/')
        # Disconnect while still waiting for GPU: no prompt may be submitted.
        await gateway.GPU_LOCK.acquire()
        response = await gateway.images_progress_stream(request)
        await anext(response.body_iterator)
        await asyncio.sleep(0)
        await response.body_iterator.aclose()
        assert not started.is_set() and not gateway.BACKGROUND_GENERATIONS
        gateway.GPU_LOCK.release()
        # An already submitted image drains in the background without dropping its lock.
        response = await gateway.images_progress_stream(request)
        await anext(response.body_iterator)
        await started.wait()
        await response.body_iterator.aclose()
        assert gateway.GPU_LOCK.locked() and gateway.BACKGROUND_GENERATIONS
        finish.set()
        await asyncio.gather(*gateway.BACKGROUND_GENERATIONS)
        await asyncio.sleep(0)
        assert not gateway.GPU_LOCK.locked() and not gateway.BACKGROUND_GENERATIONS
    asyncio.run(scenario())
