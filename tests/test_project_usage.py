"""Offline project attribution and pre-limit budget reminders."""
import threading
import time

import httpx

from test_regressions import services  # noqa: F401
from test_studio_backend import mock_sync, studio_env  # noqa: F401


def test_download_ledger_deduplicates_polling_and_excludes_resumed_bytes(studio_env, monkeypatch):
    panel, client = studio_env
    panel.GALLERY_LIBRARY.create_project('样片')
    task = {'id': 'dl_123', 'downloaded_bytes': 0, 'resumed_bytes': 0, 'updated_at': int(time.time() * 1000)}
    calls = []

    def gateway(method, path, body=None, **kwargs):
        calls.append((method, path, body))
        if path == '/cache/download':
            return {'ok': True, 'task': task}
        return {'ok': True, 'items': [task, {'id': 'dl_other', 'downloaded_bytes': 100},
                                       {'id': 'bad', 'downloaded_bytes': -10}]}

    monkeypatch.setattr(panel.STUDIO, 'call', gateway)
    path = '/api/studio/cache/download'
    assert client.post(path, json={'project': '不存在'}).status_code == 400 and not calls
    assert client.post(path, json={'project': '样片', 'filename': 'model.gguf'}).status_code == 200
    assert 'project' not in calls[0][2]
    for size in (800, 1000, 1000, 900):
        task.update(downloaded_bytes=size, resumed_bytes=400, url='https://private.example/path')
        assert client.get(path + 's').status_code == 200
    result = client.get('/api/studio/usage').json()['project_usage']
    assert [(item['project'], item['download_bytes']) for item in result['rows']] == [('样片', 600), ('', 100)]
    assert result['rows'][0]['inference_cost'] is None and result['idle_ms'] is None
    assert b'private.example' not in panel.STUDIO.store.path.read_bytes()


def test_completed_job_follows_gallery_and_survives_queue_prune(studio_env, monkeypatch):
    panel, client = studio_env
    studio = panel.STUDIO
    name = 'koma_1700000000_a1b2c3d4.png'
    monkeypatch.setattr(studio, 'emit', lambda *args: None)
    panel.GALLERY_LIBRARY.record('kaggle', name, {'project': '项目 A'})
    job = panel.QUEUE_STORE.enqueue([{'prompt': 'hidden prompt'}], provider='kaggle')[0]
    studio.begin_job(job['id'], 'image', {'id': 'node', 'cost_per_hour': 3})
    panel.QUEUE_STORE.mark_done(job['id'], {
        'provider': 'kaggle', 'name': name, 'inference_ms': 120000, 'duration_sec': 5,
        'images': [{'name': name}, {'name': 'another.png'}],
    })
    studio.job_finished(job['id'])
    studio.job_finished(job['id'])
    studio.release_node(job['id'])
    panel.QUEUE_STORE.clear_finished()
    rows = client.get('/api/studio/usage').json()['project_usage']['rows']
    assert rows == [{'project': '项目 A', 'jobs': 1, 'inference_ms': 120000, 'inference_cost': 0.1, 'download_bytes': None}]
    panel.GALLERY_LIBRARY.record('kaggle', name, {'project': '项目 B'})
    assert client.get('/api/studio/usage').json()['project_usage']['rows'][0]['project'] == '项目 B'
    assert b'hidden prompt' not in studio.store.path.read_bytes()


def test_gateway_time_ignores_queue_wait_and_result_download(studio_env, monkeypatch):
    panel, client = studio_env
    monkeypatch.setitem(panel.STATE, 'url', 'https://primary.example')
    monkeypatch.setattr(panel.STUDIO, 'emit', lambda *args: None)
    ticks = iter([10.0, 15.0, 16.25])
    from types import SimpleNamespace
    monkeypatch.setattr(panel, 'time', SimpleNamespace(monotonic=lambda: next(ticks), time=time.time))
    mock_sync(monkeypatch, lambda req: httpx.Response(404) if req.url.path.endswith('-stream')
              else httpx.Response(200, json={'data': [{'url': '/no-local-result'}]}))
    job = panel.QUEUE_STORE.enqueue([{'prompt': 'test', 'project': '新项目'}], provider='kaggle')[0]
    panel._execute_queue_job_sync(job, threading.Event())
    row, = client.get('/api/studio/usage').json()['project_usage']['rows']
    assert row['project'] == '新项目' and row['inference_ms'] == 1250
    assert row['inference_cost'] is None


def test_period_filter_and_missing_hourly_rate(studio_env):
    panel, client = studio_env
    now = int(time.time() * 1000)
    for index, (age, rate) in enumerate([(0, 1), (2, 0), (10, 3)]):
        panel.STUDIO.store.record_generation({
            'id': str(index), 'completed_at': now - age * 86400000,
            'result': {'inference_ms': 3600000},
        }, rate)
    today, week, month = [client.get('/api/studio/usage?period=' + period).json()['project_usage']['rows'][0]
                          for period in ['day', 'week', 'month']]
    assert [today['jobs'], week['jobs'], month['jobs']] == [1, 2, 3]
    assert today['inference_cost'] == 1
    assert week['inference_cost'] is None and month['inference_cost'] is None


def test_sampled_idle_time_excludes_gaps_and_cross_account_intervals(studio_env):
    panel, client = studio_env
    store = panel.STUDIO.store
    start = int(time.time() * 1000) - 1200000
    store.sample('a', 'idle', 30, 1, start)
    store.sample('b', 'image', 10, 1, start + 20000)
    store.sample('a', 'idle', 29, 1, start + 60000)
    store.sample('b', 'idle', 9, 1, start + 80000)
    store.sample('a', 'idle', 26, 1, start + 1000000)
    store.sample('a', 'idle', 26, 1, start + 1060000)
    data = client.get('/api/studio/usage').json()
    assert data['summary']['consumed'] == 5
    assert data['project_usage']['idle_cu'] == 4
    assert data['project_usage']['idle_ms'] == 60000
    assert data['project_usage']['rows'] == []


def test_budget_reminder_once_per_scope_before_stop(studio_env, monkeypatch):
    panel, client = studio_env
    studio = panel.STUDIO
    events, stops = [], []
    monkeypatch.setattr(studio, 'emit', lambda *args: events.append(args))
    monkeypatch.setattr(panel, 'request_stop', stops.append)
    start = int(time.time() // 86400 * 86400000) + 1
    monkeypatch.setattr(studio, 'session_started', start)
    studio.store.save_settings({'budgets': {'enabled': True, 'daily_cu': 20, 'session_cu': 10}})
    for account in ['a', 'b']:
        studio.store.sample(account, 'image', 30, 1, start)
        assert not studio.enforce_budget(studio.store.sample(account, 'image', 23, 1, start + 1))
        item = studio.store.sample(account, 'image', 22, 1, start + 2)
        assert not studio.enforce_budget(item)
        assert not studio.enforce_budget(item)
    assert [event[0] for event in events] == ['quota_low', 'quota_low']
    assert '每日' not in events[0][1] and '每日' in events[1][1] and '80%' in events[1][1]
    summary = client.get('/api/studio/usage').json()['project_usage']
    assert summary['budget_enabled'] and summary['daily_limit'] == 20 and summary['daily_consumed'] == 16
    assert not stops
    assert studio.enforce_budget(studio.store.sample('a', 'image', 20, 1, start + 3))
    assert events[-1][0] == 'budget_exceeded' and len(stops) == 1
