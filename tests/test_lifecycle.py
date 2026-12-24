import asyncio
import json
import threading
import urllib.parse
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from koma_power import ActivityTracker, ActivityStopping, PowerStore, fetch_policy, policy_proof, start_lifecycle_guard, locate_model_dataset
from test_regressions import services, KEY, KERNEL


def test_jobs_queue_and_completion_reset_idle_but_polling_does_not():
    now = [0.0]
    activity = ActivityTracker(lambda: now[0])
    activity.mark_ready()
    now[0] = 1900
    with activity.job():
        with activity.job():
            assert activity.snapshot()['pending'] == 2
            assert not activity.stop_if_idle(1800)
        now[0] += 5000
        assert not activity.stop_if_idle(1800)
    assert activity.snapshot()['idle_seconds'] == 0
    now[0] += 1800
    assert activity.snapshot()['idle_seconds'] == 1800
    assert activity.snapshot()['idle_seconds'] == 1800
    assert activity.stop_if_idle(1800)
    with pytest.raises(ActivityStopping):
        with activity.job(): pass


def test_idle_cannot_start_before_ready_or_when_disabled():
    a = ActivityTracker(lambda: 10000)
    a.last = 0
    assert not a.stop_if_idle(60)
    a.mark_ready()
    a.last = 0
    assert not a.stop_if_idle(0)


@pytest.mark.parametrize('relative',['models/moss-models','datasets/user/models/moss-models','user/models/moss-models'])
def test_mount_discovery_supports_legacy_and_current_layouts(tmp_path,relative):
    path=tmp_path/relative;path.mkdir(parents=True)
    assert locate_model_dataset(tmp_path,'models')==path
    with pytest.raises(RuntimeError):locate_model_dataset(tmp_path,'wrong-models')


def test_policy_is_signed_and_tamper_is_rejected(monkeypatch, tmp_path):
    state = PowerStore(tmp_path/'power.json', KERNEL).snapshot()
    def reply(request, timeout):
        challenge=urllib.parse.parse_qs(urllib.parse.urlparse(request.full_url).query)['challenge'][0]
        data=policy_proof(challenge,KERNEL,state,KEY)
        if tamper[0]: data['policy']['idle_minutes']=999
        class R:
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def read(self,n):return json.dumps(data).encode()
        assert request.get_header('User-agent') == 'KOMA-PowerGuard/1.0'
        return R()
    tamper=[False]
    monkeypatch.setattr('urllib.request.urlopen',reply)
    assert fetch_policy('https://control',KERNEL,KEY)['policy']['idle_minutes']==30
    tamper[0]=True
    with pytest.raises(RuntimeError):fetch_policy('https://control',KERNEL,KEY)


def test_settings_persist_and_require_cookie_not_client_key(services):
    _,p=services
    client=TestClient(p.app)
    assert client.post('/api/power-settings',json={'idle_minutes':30},headers={'Authorization':'Bearer client-key'}).status_code==401
    client.post('/login',data={'password':'regression-password'})
    assert client.post('/api/power-settings',json={'idle_minutes':45,'auto_start':False}).status_code==200
    assert PowerStore(p.POWER.path,KERNEL).snapshot()['idle_minutes']==45
    for values in [{'idle_minutes':True},{'idle_minutes':-1},{'max_runtime_minutes':0},{'auto_start':'yes'},{'desired':'on'}]:
        assert client.post('/api/power-settings',json=values).status_code==422


def test_vps_guard_requires_gateway_atomic_idle_approval(services,monkeypatch):
    _,p=services
    p.STATE.update(phase='ready',url='https://verified.trycloudflare.com')
    monkeypatch.setattr(p,'fetch_activity',lambda u:{'pending':0,'ready':True,'accepting':True,'idle_seconds':1801})
    monkeypatch.setattr(p,'conditional_idle_stop',lambda u,s:False)
    p.lifecycle_tick()
    assert not p.PUSH_CANCEL.is_set()
    monkeypatch.setattr(p,'conditional_idle_stop',lambda u,s:True)
    p.lifecycle_tick()
    assert p.PUSH_CANCEL.is_set() and p.POWER.snapshot()['desired']=='off'
    assert p.STATE['phase']=='stopping'


def test_busy_gateway_and_failed_activity_never_count_as_idle(services,monkeypatch):
    _,p=services
    p.STATE.update(phase='ready',url='https://verified.trycloudflare.com')
    monkeypatch.setattr(p,'fetch_activity',lambda u:{'pending':1,'ready':True,'idle_seconds':99999})
    monkeypatch.setattr(p,'conditional_idle_stop',lambda *a:pytest.fail('Busy generation must not be stopped'))
    p.lifecycle_tick()
    assert not p.PUSH_CANCEL.is_set()
    monkeypatch.setattr(p,'fetch_activity',lambda u:None)
    p.lifecycle_tick()
    assert not p.PUSH_CANCEL.is_set() and p.STATE['activity'] is None


def test_vps_startup_cap_persists_stop_for_queued_notebook(services):
    _,p=services
    p.POWER.update(desired='on',boot_at=100,awaiting_run=True)
    p.STATE.update(phase='booting',kaggle='QUEUED')
    p.lifecycle_tick(1301)
    assert p.POWER.snapshot()['desired']=='off'
    assert p.POWER.snapshot()['awaiting_run']
    assert p.STATE['phase']=='stopping'


def test_notebook_guard_has_independent_idle_shutdown():
    policy={'idle_minutes':1,'startup_minutes':20,'max_runtime_minutes':120,'auto_start':True}
    stopped=threading.Event();calls=[]
    def activity(url,key,stop_after=None):
        calls.append(stop_after)
        return {'ready':True,'pending':0,'idle_seconds':61,'accepting':True,'stopping':stop_after==60}
    thread=start_lifecycle_guard('https://control',KERNEL,KEY,'http://gateway',interval=.005,
        fetch=lambda *a:{'desired':'on','policy':policy},activity=activity,exit_process=lambda code:stopped.set())
    assert stopped.wait(1)
    thread.join(1)
    assert 60 in calls and not thread.is_alive()


def test_gateway_conditional_shutdown_does_not_stop_active_job(services,monkeypatch,tmp_path):
    g,_=services
    monkeypatch.setattr(g,'comfy_ready',lambda:asyncio.sleep(0,result=True))
    monkeypatch.setattr(g,'comfy_queue_size',lambda:asyncio.sleep(0,result=0))
    client=TestClient(g.app)
    headers={'Authorization':'Bearer '+KEY}
    assert client.get('/activity',headers=headers).json()['ready']
    with g.ACTIVITY.job():
        g.ACTIVITY.last -= 9999
        assert client.post('/shutdown-if-idle',headers=headers,json={'idle_seconds':60}).status_code==409
    assert g.ACTIVITY.accepting


def test_comfy_jobs_survive_disconnection_and_prevent_idle_shutdown(services,monkeypatch):
    g,_=services
    monkeypatch.setattr(g,'comfy_ready',lambda:asyncio.sleep(0,result=True))
    monkeypatch.setattr(g,'comfy_queue_size',lambda:asyncio.sleep(0,result=1))
    client=TestClient(g.app);headers={'Authorization':'Bearer '+KEY}
    info=client.get('/activity',headers=headers).json()
    assert info['pending']==1 and info['comfy_jobs']==1
    g.ACTIVITY.last -= 99999
    assert client.post('/shutdown-if-idle',headers=headers,json={'idle_seconds':60}).status_code==409
    assert g.ACTIVITY.accepting


def test_startup_cap_does_not_kill_already_ready_instance(services):
    _, p = services
    p.POWER.update(desired='on', boot_at=100, awaiting_run=False, startup_minutes=20, max_runtime_minutes=120)
    p.STATE.update(phase='deploying', ever_ready_boot_at=100)
    p.PUSH_CANCEL.clear()
    p.lifecycle_tick(now=100 + 25 * 60)
    assert p.STATE['phase'] == 'deploying' and not p.PUSH_CANCEL.is_set()


def test_confirm_off_unblocks_stuck_stopping_when_quota_zero_or_forced(services, monkeypatch):
    _, p = services
    client = TestClient(p.app)
    assert client.post('/login', data={'password': p.PASSWORD}, follow_redirects=False).status_code == 302
    p.POWER.update(desired='off', awaiting_run=False, confirmed_at=0.0)
    p.PUSH_CANCEL.set()
    p.STATE.update(phase='stopping', url='https://dead.trycloudflare.com', kaggle='RUNNING')
    monkeypatch.setattr(p, 'health', lambda *a, **kw: None)
    monkeypatch.setattr(p, 'kaggle_status', lambda: 'RUNNING')
    monkeypatch.setattr(p, 'kaggle_quota', lambda: {'time_used': 100.0, 'time_reserved': 0.0, 'total_time_allowed': 108000.0})

    res = client.post('/api/power', json={'action': 'confirm-off'})
    assert res.status_code == 200 and res.json()['confirmed'] is True
    assert p.STATE['phase'] == 'off' and not p.PUSH_CANCEL.is_set()
    assert p.POWER.snapshot()['confirmed_at'] > 0
    assert client.get('/api/power-settings').json()['confirmed'] is True

    # When quota is still reserved, normal confirm-off reports unconfirmed and force resets cleanly
    p.POWER.update(desired='off', awaiting_run=False, confirmed_at=0.0)
    p.PUSH_CANCEL.set()
    p.STATE.update(phase='stopping', url=None, kaggle='RUNNING')
    monkeypatch.setattr(p, 'kaggle_quota', lambda: {'time_used': 100.0, 'time_reserved': 600.0, 'total_time_allowed': 108000.0})

    res2 = client.post('/api/power', json={'action': 'confirm-off'})
    assert res2.status_code == 200 and res2.json()['confirmed'] is False and res2.json()['can_force'] is True
    assert p.STATE['phase'] == 'stopping'

    res3 = client.post('/api/power', json={'action': 'confirm-off', 'force': True})
    assert res3.status_code == 200 and res3.json()['confirmed'] is True and res3.json()['forced'] is True
    assert client.get('/api/power-settings').json()['confirmed'] is False
    assert p.STATE['phase'] == 'off' and not p.PUSH_CANCEL.is_set()
