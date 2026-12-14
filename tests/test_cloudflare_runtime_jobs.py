"""Real FastAPI protocol handlers with durable asynchronous edge receipts."""
import asyncio
import base64
import importlib.util
import json
from pathlib import Path
import time

from fastapi.testclient import TestClient
from support.mock_comfy import PNG
from test_regressions import KEY, services

ROOT = Path(__file__).resolve().parents[1]
AUTH = {'Authorization': 'Bearer ' + KEY}


def plugin():
    specification = importlib.util.spec_from_file_location('koma_edge_jobs_test', ROOT / 'cloudflare/runtime-bootstrap/jobs.py')
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


def attach(gateway, monkeypatch):
    # Other gateway regression fixtures reuse the same imported FastAPI app.
    # Isolate our optional routes and startup handlers per test.
    monkeypatch.setattr(gateway.app.router, 'routes', list(gateway.app.router.routes))
    monkeypatch.setattr(gateway.app.router, 'on_startup', list(gateway.app.router.on_startup))
    monkeypatch.setattr(gateway, 'generate', gateway.generate)
    monkeypatch.setattr(gateway, 'generate_media', gateway.generate_media)
    return plugin().attach_jobs(gateway)


def completed(client, job_id):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        response = client.get('/koma-jobs/' + job_id, headers=AUTH)
        assert response.status_code == 200
        result = response.json()
        if result['phase'] in {'complete', 'error'}:
            return result
        time.sleep(0.01)
    raise AssertionError('GPU receipt did not complete')


def test_h3_progress_and_result_survive_disconnected_client(services, monkeypatch, tmp_path):
    gateway, _ = services
    calls = []

    async def generated(body, progress=None):
        calls.append(body['mode'])
        progress({'phase': 'sampling', 'current': 8, 'total': 20, 'percent': 40, 'message': 'private message'})
        return {'images': [{'name': 'koma_1_1234abcd.mp4'}]}

    monkeypatch.setattr(gateway, 'generate_media', generated)
    monkeypatch.setattr(gateway, 'ENGINE_JOB', {})
    monkeypatch.setenv('KOMA_EDGE_JOBS_DIR', str(tmp_path / 'jobs'))
    attach(gateway, monkeypatch)
    job_id = 'd' * 32
    payload = {'id': job_id, 'protocol': 'media', 'body': {'job_type': 'video', 'mode': 't2v'}}
    with TestClient(gateway.app) as client:
        client.post('/koma-jobs', json=payload, headers=AUTH)
        receipt = completed(client, job_id)
        assert receipt['phase'] == 'complete' and receipt['result']['images'][0]['name'].endswith('.mp4')
        assert receipt['progress'] == {'phase': 'sampling', 'current': 8, 'total': 20, 'percent': 40}
        assert gateway.ENGINE_JOB['current'] == 8
        assert client.post('/koma-jobs', json=payload, headers=AUTH).json() == receipt
        assert calls == ['t2v']


def test_gateway_jobs_are_idempotent_after_submit_response_is_discarded(services, monkeypatch, tmp_path):
    gateway, _ = services
    calls = []

    async def generated(*args, **kwargs):
        calls.append(args)
        kwargs['progress']({'phase': 'encoding', 'percent': None, 'source': 'comfy-ws'})
        await asyncio.sleep(0.05)
        kwargs['progress']({'phase': 'sampling', 'current': 8, 'total': 8, 'percent': 100, 'source': 'comfy-ws'})
        return PNG
    monkeypatch.setattr(gateway, 'generate', generated)
    monkeypatch.setenv('KOMA_EDGE_JOBS_DIR', str(tmp_path / 'jobs'))
    attach(gateway, monkeypatch)
    job_id = 'a' * 32
    payload = {'id': job_id, 'protocol': 'openai', 'body': {'prompt': 'test', 'response_format': 'url', 'seed': 0}}
    with TestClient(gateway.app) as client:
        assert client.post('/koma-jobs', json=payload).status_code == 401
        # Discard the submit response as a disconnected edge request would.
        client.post('/koma-jobs', json=payload, headers=AUTH)
        duplicate = client.post('/koma-jobs', json=payload, headers=AUTH)
        assert duplicate.status_code == 200
        conflict = client.post('/koma-jobs', json={**payload, 'body': {'prompt': 'different'}}, headers=AUTH)
        assert conflict.status_code == 409
        receipt = completed(client, job_id)
        assert receipt['phase'] == 'complete'
        assert receipt['result']['data'][0]['seed'] == '0'
        assert receipt['progress']['phase'] == 'sampling'
        name = receipt['result']['data'][0]['url'].split('/')[-1]
        assert client.get('/files/' + name, headers=AUTH).content == PNG
    assert len(calls) == 1
    stored = json.loads((tmp_path / 'jobs' / (job_id + '.json')).read_text())
    assert stored['phase'] == 'complete'


def test_gateway_nai_jobs_return_json_and_restart_never_replays_uncertain_compute(services, monkeypatch, tmp_path):
    gateway, _ = services
    calls = []

    async def generated(*args, **kwargs):
        calls.append(args)
        return PNG
    monkeypatch.setattr(gateway, 'generate', generated)
    directory = tmp_path / 'jobs'
    directory.mkdir()
    old_id = 'c' * 32
    (directory / (old_id + '.json')).write_text(json.dumps({'id': old_id, 'phase': 'running', 'request_hash': 'old'}))
    monkeypatch.setenv('KOMA_EDGE_JOBS_DIR', str(directory))
    attach(gateway, monkeypatch)
    with TestClient(gateway.app) as client:
        old = client.get('/koma-jobs/' + old_id, headers=AUTH).json()
        assert old['phase'] == 'error'
        assert '未重复提交' in old['error']['message']
        job_id = 'b' * 32
        response = client.post('/koma-jobs', json={'id': job_id, 'protocol': 'nai', 'body': {'input': 'test', 'parameters': {'seed': 0}}}, headers=AUTH)
        assert response.status_code == 200
        receipt = completed(client, job_id)
        assert receipt['phase'] == 'complete'
        assert base64.b64decode(receipt['result']['images'][0]['image']) == PNG
        assert receipt['result']['images'][0]['seed'] == 0
    assert len(calls) == 1
