"""Shutdown intent survives restart, startup checks and uncertain platform state."""
import asyncio
import threading

import pytest
from fastapi.testclient import TestClient

from koma_power import PowerStore, power_proof, verify_power, start_power_guard
from test_regressions import KEY, KERNEL, services


def test_power_intent_survives_restart_and_separates_kernels(tmp_path):
    path = tmp_path / 'power.json'
    store = PowerStore(path, KERNEL)
    store.update(desired='off', awaiting_run=True, push_at=123)
    assert PowerStore(path, KERNEL).snapshot() == store.snapshot()
    assert PowerStore(path, 'other/kernel').snapshot()['desired'] == 'unknown'
    path.write_text('invalid', encoding='utf-8')
    with pytest.raises(ValueError): PowerStore(path, KERNEL)


def test_signed_power_is_bound_to_fresh_challenge_and_kernel():
    challenge = 'a' * 32
    data = power_proof(challenge, KERNEL, 'off', KEY)
    assert verify_power(data, challenge, KERNEL, KEY) == 'off'
    assert verify_power(data, 'b' * 32, KERNEL, KEY) is None
    assert verify_power(data, challenge, 'other/kernel', KEY) is None
    assert verify_power({**data, 'desired': 'on'}, challenge, KERNEL, KEY) is None
    assert verify_power(data, challenge, KERNEL, 'wrong') is None


def test_cancel_without_tunnel_is_saved_and_never_claims_confirmed(services):
    _, panel = services
    panel.STATE.update(phase='booting', kaggle='QUEUED', url=None)
    result = asyncio.run(panel._handle_power('off'))
    assert result['ok'] and not result['confirmed'] and panel.PUSH_CANCEL.is_set()
    assert panel.POWER.snapshot()['desired'] == 'off'
    assert panel.STATE['phase'] == 'stopping'
    assert '尚未确认' in result['msg']
    # Even force-on must not clear a still-pending cancellation.
    asyncio.run(panel._handle_power('on', force=True))
    assert panel.PUSH_CANCEL.is_set() and panel.POWER.snapshot()['desired'] == 'off'
    challenge = 'a' * 32
    response = TestClient(panel.app).get('/api/power-state', params={'challenge': challenge, 'kernel': KERNEL})
    assert response.status_code == 200 and response.headers['cache-control'] == 'no-store'
    assert verify_power(response.json(), challenge, KERNEL, KEY) == 'off'
    assert TestClient(panel.app).get('/api/power-state', params={'challenge': 'bad', 'kernel': KERNEL}).status_code == 422


def test_stale_terminal_status_cannot_confirm_cancelled_push(services, monkeypatch):
    _, panel = services
    panel.POWER.update(desired='off', awaiting_run=True)
    panel.PUSH_CANCEL.set()
    panel.STATE.update(phase='stopping', kaggle='COMPLETE')
    monkeypatch.setattr(panel, 'kaggle_status', lambda: 'COMPLETE')
    monkeypatch.setattr(panel, 'ntfy_urls', lambda: [])
    class End(BaseException): pass
    monkeypatch.setattr(panel.time, 'sleep', lambda n: (_ for _ in ()).throw(End()))
    with pytest.raises(End): panel.poller()
    assert panel.STATE['phase'] == 'stopping'
    monkeypatch.setattr(panel, 'kaggle_status', lambda: 'CANCELLED')
    with pytest.raises(End): panel.poller()
    assert panel.STATE['phase'] == 'off'


def test_power_guard_stops_before_work_and_during_startup():
    with pytest.raises(SystemExit):
        start_power_guard('http://control', KERNEL, KEY, fetch=lambda *a: 'off')
    def unavailable(*args): raise OSError('network unavailable')
    with pytest.raises(OSError):
        start_power_guard('http://control', KERNEL, KEY, fetch=unavailable)
    states = iter(['on', 'off'])
    stopped = threading.Event()
    thread = start_power_guard('http://control', KERNEL, KEY, interval=.01,
                              fetch=lambda *a: next(states), exit_process=lambda code: stopped.set())
    assert stopped.wait(1)
    thread.join(1)
    assert not thread.is_alive()


def test_power_guard_stops_if_control_becomes_unavailable():
    stopped = threading.Event()
    attempts = 0
    def fetch(*args):
        nonlocal attempts
        attempts += 1
        if attempts == 1: return 'on'
        raise OSError('offline')
    thread = start_power_guard('http://control', KERNEL, KEY, interval=.01, unavailable_timeout=.03,
                              fetch=fetch, exit_process=lambda code: stopped.set())
    assert stopped.wait(1)
    thread.join(1)


def test_power_guard_honors_runtime_limit_while_control_is_online():
    stopped = threading.Event()
    thread = start_power_guard('http://control', KERNEL, KEY, interval=.01, max_runtime=.03,
                              fetch=lambda *a: 'on', exit_process=lambda code: stopped.set())
    assert stopped.wait(1)
    thread.join(1)


def test_stopping_rejects_new_generation_even_if_tunnel_is_alive(services):
    _, panel = services
    panel.PUSH_CANCEL.set()
    panel.STATE.update(phase='stopping', url='https://old.trycloudflare.com')
    response = TestClient(panel.app).post('/api/generate-stream', json={'prompt': 'x'},
                                        headers={'Authorization': 'Bearer client-key'})
    assert response.status_code == 503 and '停止中' in response.json()['error']


def test_bootstrap_exchange_rejects_wrong_expired_cancelled_and_replayed_tickets(services):
    import hashlib, time
    _, panel = services
    client = TestClient(panel.app)
    ticket = 'a' * 64
    panel.POWER.update(desired='on', awaiting_run=True, bootstrap_hash=hashlib.sha256(ticket.encode()).hexdigest(),
                       bootstrap_expires=time.time() + 60)
    def exchange(t=ticket, kernel=KERNEL):
        return client.post('/api/bootstrap-key', json={'ticket':t, 'kernel':kernel})
    assert exchange('b' * 64).status_code == 403
    assert exchange(kernel='other/kernel').status_code == 403
    good = exchange()
    assert good.status_code == 200 and good.json()['key'] == KEY
    assert good.headers['cache-control'] == 'no-store'
    assert panel.POWER.snapshot()['awaiting_run'] is True
    assert exchange().status_code == 403
    panel.POWER.update(bootstrap_hash=hashlib.sha256(ticket.encode()).hexdigest(), bootstrap_expires=time.time()-1)
    assert exchange().status_code == 403
    panel.POWER.update(bootstrap_expires=time.time()+60, desired='off')
    assert exchange().status_code == 403


def test_pending_startup_keeps_on_intent_after_five_minutes_and_honors_timeout(services, monkeypatch):
    _, panel = services
    panel.POWER.update(desired='on', awaiting_run=True, boot_at=100, startup_minutes=20)
    panel.STATE.update(phase='booting', kaggle='ERROR', push_at=100)
    monkeypatch.setattr(panel.time, 'time', lambda: 700)
    monkeypatch.setattr(panel, 'kaggle_status', lambda: 'ERROR')
    monkeypatch.setattr(panel, 'ntfy_urls', lambda: [])
    class End(BaseException): pass
    monkeypatch.setattr(panel.time, 'sleep', lambda n: (_ for _ in ()).throw(End()))
    with pytest.raises(End): panel.poller()
    assert panel.STATE['phase'] == 'booting' and panel.POWER.snapshot()['desired'] == 'on'
    panel.lifecycle_tick(1301)
    assert panel.STATE['phase'] == 'stopping' and panel.POWER.snapshot()['desired'] == 'off'


def test_push_uses_private_temporary_ticket_and_platform_runtime_limit(services, monkeypatch, tmp_path):
    import json
    from types import SimpleNamespace
    _, panel = services
    panel.POWER.update(desired='on', max_runtime_minutes=120)
    metadata={'id':KERNEL, 'is_private':True, 'code_file':'main.ipynb'}
    (tmp_path/'kernel-metadata.json').write_text(json.dumps(metadata))
    (tmp_path/'main.ipynb').write_text('__KOMA_BOOTSTRAP_TICKET__')
    monkeypatch.setitem(panel.CFG, 'batch_dir', str(tmp_path))
    monkeypatch.setattr(panel, 'kaggle_quota', lambda: {'time_used':0, 'time_reserved':0, 'total_time_allowed':108000})
    captured=[]
    def run(cmd, **kwargs):
        import pathlib
        path=pathlib.Path(cmd[cmd.index('-p')+1])
        ticket=(path/'main.ipynb').read_text()
        assert len(ticket)==64 and KEY not in ticket
        assert panel.POWER.snapshot()['bootstrap_hash']
        assert cmd[-2:]==['--timeout','7200']
        captured.append(path)
        return SimpleNamespace(returncode=0,stdout='Kernel successfully pushed',stderr='')
    monkeypatch.setattr(panel.subprocess,'run',run)
    assert panel.push_kernel()[0]
    assert not captured[0].exists()
    assert (tmp_path/'main.ipynb').read_text()=='__KOMA_BOOTSTRAP_TICKET__'
    metadata['is_private']=False
    (tmp_path/'kernel-metadata.json').write_text(json.dumps(metadata))
    assert panel.push_kernel()[0] is False


def test_cancel_ack_needs_zero_reserved_quota_before_confirming_stop(services, monkeypatch):
    _, panel = services
    panel.POWER.update(desired='off', awaiting_run=False)
    panel.PUSH_CANCEL.set()
    panel.STATE.update(phase='stopping', kaggle='CANCEL_ACKNOWLEDGED')
    monkeypatch.setattr(panel, 'kaggle_status', lambda: 'CANCEL_ACKNOWLEDGED')
    monkeypatch.setattr(panel, 'ntfy_urls', lambda: [])
    class End(BaseException): pass
    monkeypatch.setattr(panel.time, 'sleep', lambda n: (_ for _ in ()).throw(End()))
    for quota in [None, {'time_reserved':100}]:
        monkeypatch.setattr(panel, 'kaggle_quota', lambda: quota)
        with pytest.raises(End): panel.poller()
        assert panel.STATE['phase']=='stopping' and not panel.POWER.snapshot()['confirmed_at']
    monkeypatch.setattr(panel, 'kaggle_quota', lambda: {'time_reserved':0})
    with pytest.raises(End): panel.poller()
    assert panel.STATE['phase']=='off' and panel.POWER.snapshot()['confirmed_at']


def test_push_clamps_runtime_to_real_available_quota(services, monkeypatch, tmp_path):
    import json
    from types import SimpleNamespace
    _, panel=services
    panel.POWER.update(desired='on')
    (tmp_path/'kernel-metadata.json').write_text(json.dumps({'id':KERNEL,'is_private':True,'code_file':'main.ipynb'}))
    (tmp_path/'main.ipynb').write_text('__KOMA_BOOTSTRAP_TICKET__')
    monkeypatch.setitem(panel.CFG,'batch_dir',str(tmp_path))
    monkeypatch.setattr(panel,'kaggle_quota',lambda: {'time_used':105300,'time_reserved':0,'total_time_allowed':108000})
    calls=[]
    monkeypatch.setattr(panel.subprocess,'run',lambda cmd,**kw: calls.append(cmd) or SimpleNamespace(returncode=0,stdout='successfully pushed',stderr=''))
    assert panel.push_kernel()[0] and calls[0][-1]=='2640'
    for quota in [None, {'time_used':107900,'time_reserved':0,'total_time_allowed':108000}]:
        monkeypatch.setattr(panel,'kaggle_quota',lambda: quota)
        calls.clear()
        assert panel.push_kernel()[0] is False and not calls


def test_old_cancel_ack_does_not_override_a_new_on_request(services, monkeypatch):
    _, panel=services
    panel.POWER.update(desired='off', awaiting_run=False)
    panel.PUSH_CANCEL.set()
    panel.STATE.update(phase='stopping', kaggle='CANCEL_ACKNOWLEDGED')
    monkeypatch.setattr(panel, 'kaggle_status', lambda:'CANCEL_ACKNOWLEDGED')
    monkeypatch.setattr(panel, 'ntfy_urls', lambda:[])
    def quota_during_new_on():
        panel.POWER.update(desired='on', awaiting_run=True, confirmed_at=0)
        panel.PUSH_RUNNING=True
        panel.PUSH_CANCEL.clear()
        panel.STATE['phase']='booting'
        return {'time_reserved':0}
    monkeypatch.setattr(panel,'kaggle_quota',quota_during_new_on)
    class End(BaseException): pass
    monkeypatch.setattr(panel.time,'sleep',lambda n:(_ for _ in ()).throw(End()))
    with pytest.raises(End): panel.poller()
    assert panel.STATE['phase']=='booting' and panel.POWER.snapshot()['desired']=='on'


def test_cancel_queued_kernel_pushes_cpu_only_placeholder_and_requires_zero_reserved_quota(services, monkeypatch):
    import json
    import pathlib
    from types import SimpleNamespace
    _, panel = services
    monkeypatch.setattr(panel, 'kaggle_quota', lambda: {'time_used': 0.0, 'time_reserved': 600.0, 'total_time_allowed': 108000.0})
    ok, msg = panel.cancel_queued_kernel()
    assert ok is False and '预留 GPU 额度' in msg

    pushed_meta = []
    monkeypatch.setattr(panel, 'kaggle_quota', lambda: {'time_used': 0.0, 'time_reserved': 0.0, 'total_time_allowed': 108000.0})
    def fake_run(cmd, **kwargs):
        d = pathlib.Path(cmd[cmd.index('-p') + 1])
        pushed_meta.append(json.loads((d / 'kernel-metadata.json').read_text(encoding='utf-8')))
        return SimpleNamespace(returncode=0, stdout='Kernel version 15 successfully pushed', stderr='')
    monkeypatch.setattr(panel.subprocess, 'run', fake_run)
    ok, _ = panel.cancel_queued_kernel()
    assert ok is True
    assert len(pushed_meta) == 1
    meta = pushed_meta[0]
    assert meta['id'] == KERNEL and meta['is_private'] is True
    assert meta['enable_gpu'] is False and meta['enable_tpu'] is False and meta['enable_internet'] is False
    assert meta['dataset_sources'] == []


def test_cancel_queue_power_action_and_reserved_quota_guard_on_complete(services, monkeypatch):
    _, panel = services
    client = TestClient(panel.app)
    client.cookies.set('koma_session', panel.make_session_token())

    # Reject when not QUEUED
    panel.STATE.update(phase='stopping', kaggle='RUNNING', url=None)
    assert client.post('/api/power', json={'action': 'cancel-queue'}).status_code == 409

    # Accept when QUEUED with no live gateway URL
    panel.STATE.update(phase='stopping', kaggle='QUEUED', url=None, queue_cancel_active=False)
    called = []
    monkeypatch.setattr(panel, '_do_cancel_queue', lambda: (called.append(True), setattr(panel, 'CANCEL_QUEUE_RUNNING', False)))
    res = client.post('/api/power', json={'action': 'cancel-queue'})
    assert res.status_code == 200 and res.json()['ok'] is True and res.json()['confirmed'] is False
    assert panel.STATE['queue_cancel_active'] is True

    # COMPLETE with non-zero reserved quota must stay stopping
    panel.POWER.update(desired='off', awaiting_run=False, confirmed_at=0.0)
    panel.PUSH_CANCEL.set()
    monkeypatch.setattr(panel, 'kaggle_status', lambda: 'COMPLETE')
    monkeypatch.setattr(panel, 'ntfy_urls', lambda: [])
    class End(BaseException): pass
    monkeypatch.setattr(panel.time, 'sleep', lambda n: (_ for _ in ()).throw(End()))
    monkeypatch.setattr(panel, 'kaggle_quota', lambda: {'time_used': 0.0, 'time_reserved': 120.0, 'total_time_allowed': 108000.0})
    with pytest.raises(End): panel.poller()
    assert panel.STATE['phase'] == 'stopping'

    # COMPLETE with reserved quota == 0 confirms off and clears queue_cancel_active
    monkeypatch.setattr(panel, 'kaggle_quota', lambda: {'time_used': 0.0, 'time_reserved': 0.0, 'total_time_allowed': 108000.0})
    with pytest.raises(End): panel.poller()
    assert panel.STATE['phase'] == 'off'
    assert panel.STATE['queue_cancel_active'] is False
    assert panel.POWER.snapshot()['confirmed_at'] > 0
    assert '无 GPU 占位任务撤销' in panel.STATE['detail']

