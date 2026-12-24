"""Power / queue status shown to the user must follow the real platform state."""
import pytest
from fastapi.testclient import TestClient

from test_regressions import services  # noqa: F401  (fixture)


class End(BaseException):
    pass


def tick(panel, monkeypatch, status, health=None, ntfy=()):
    """Run exactly one poller iteration against a fake Kaggle status."""
    monkeypatch.setattr(panel, 'kaggle_status', status if callable(status) else (lambda: status))
    monkeypatch.setattr(panel, 'ntfy_urls', lambda: list(ntfy))
    monkeypatch.setattr(panel, 'health', health or (lambda url, instance=None: None))
    monkeypatch.setattr(panel.WORKFLOW_LIBRARY, 'sync', lambda *a: None)
    monkeypatch.setattr(panel.time, 'sleep', lambda n: (_ for _ in ()).throw(End()))
    with pytest.raises(End):
        panel.poller()


READY = {'status': 'ok', 'comfy_ready': True, 'steps': 8, 'instance': 'old-instance'}


def test_queued_new_instance_keeps_live_old_instance_and_reports_queue(services, monkeypatch):
    _, panel = services
    shutdowns = []
    monkeypatch.setattr(panel, '_shutdown_sync', lambda url: shutdowns.append(url) or True)
    panel.POWER.update(desired='on')
    panel.STATE.update(phase='ready', kaggle='RUNNING', url='http://old.invalid')
    tick(panel, monkeypatch, 'QUEUED', health=lambda url, instance=None: dict(READY))
    assert shutdowns == []                       # queueing alone never kills the serving instance
    assert panel.STATE['phase'] == 'ready'       # generation stays usable on the old instance
    assert panel.STATE['kaggle'] == 'QUEUED'
    assert '排队' in panel.STATE['detail']
    client = TestClient(panel.app)
    client.cookies.set('koma_session', panel.make_session_token())
    assert client.get('/api/status').json()['kaggle'] == 'QUEUED'
    assert client.get('/api/power-settings').json()['kaggle'] == 'QUEUED'


def test_queued_without_old_instance_is_booting_with_queue_detail(services, monkeypatch):
    _, panel = services
    panel.POWER.update(desired='on')
    panel.STATE.update(phase='booting', kaggle='UNKNOWN', url=None)
    tick(panel, monkeypatch, 'QUEUED')
    assert panel.STATE['phase'] == 'booting' and panel.STATE['kaggle'] == 'QUEUED'
    assert 'Kaggle 队列中' in panel.STATE['detail']


def test_stop_wins_over_queued_old_instance_and_only_then_shuts_it_down(services, monkeypatch):
    _, panel = services
    shutdowns = []
    monkeypatch.setattr(panel, '_shutdown_sync', lambda url: shutdowns.append(url) or True)
    panel.request_stop()
    panel.STATE.update(url='http://old.invalid', kaggle='QUEUED')
    tick(panel, monkeypatch, 'QUEUED', health=lambda url, instance=None: dict(READY))
    assert panel.STATE['phase'] == 'stopping'
    assert shutdowns == ['http://old.invalid']


def test_stop_requested_during_health_check_is_never_overwritten(services, monkeypatch):
    _, panel = services
    panel.POWER.update(desired='on')
    panel.STATE.update(phase='deploying', kaggle='RUNNING', url='http://new.invalid')
    monkeypatch.setattr(panel, '_shutdown_sync', lambda url: True)

    def slow_health(url, instance=None):
        panel.request_stop()   # user presses stop while the poller waits on /health
        return dict(READY)
    tick(panel, monkeypatch, 'RUNNING', health=slow_health)
    assert panel.STATE['phase'] == 'stopping'
    # A poller inference racing with a stop request is refused under LOCK.
    assert panel._set(_unless_stopping=True, phase='ready') is False
    assert panel.STATE['phase'] == 'stopping'


def test_old_run_status_seen_while_pushing_cannot_clear_awaiting_run(services, monkeypatch):
    _, panel = services
    monkeypatch.setattr(panel, 'PUSH_RUNNING', True)
    panel.POWER.update(desired='on', awaiting_run=True)
    panel.STATE.update(phase='booting', kaggle='RUNNING', url=None, detail='正在推送 Kaggle notebook…')
    tick(panel, monkeypatch, 'RUNNING', ntfy=[{'url': 'http://old.invalid', 'issued_at': 1, 'instance': 'x'}],
         health=lambda url, instance=None: dict(READY))
    assert panel.POWER.snapshot()['awaiting_run'] is True
    assert panel.STATE['phase'] == 'booting' and panel.STATE['url'] is None
    assert panel.STATE['detail'] == '正在推送 Kaggle notebook…'


def test_status_fetched_across_a_push_is_dropped_and_old_terminal_stays_booting(services, monkeypatch):
    _, panel = services
    panel.POWER.update(desired='on')
    panel.STATE.update(phase='booting', kaggle='COMPLETE', url=None)
    monkeypatch.setattr(panel, 'push_kernel', lambda: (True, 'successfully pushed'))
    monkeypatch.setattr(panel, 'PUSH_RUNNING', True)

    def status_straddling_push():
        panel._do_push(None)    # push finishes while this (old) status request is in flight
        return 'RUNNING'
    tick(panel, monkeypatch, status_straddling_push)
    assert panel.STATE['kaggle'] == 'UNKNOWN'          # stale RUNNING was discarded
    assert panel.POWER.snapshot()['awaiting_run'] is True
    assert panel.STATE['phase'] == 'booting'
    tick(panel, monkeypatch, 'COMPLETE')                 # old version's terminal status
    assert panel.STATE['phase'] == 'booting'
    assert panel.POWER.snapshot()['desired'] == 'on'
    tick(panel, monkeypatch, 'QUEUED')
    assert panel.POWER.snapshot()['awaiting_run'] is False


@pytest.mark.parametrize('phase,kaggle,awaiting,expected', [
    ('booting', 'COMPLETE', False, 5), ('deploying', 'RUNNING', False, 5), ('checking', 'UNKNOWN', False, 5),
    ('stopping', 'RUNNING', False, 5), ('ready', 'QUEUED', False, 5), ('ready', 'RUNNING', False, 20),
    ('off', 'COMPLETE', False, 20), ('off', 'COMPLETE', True, 5), ('ready', 'ERR:timeout', False, 5),
    ('error', 'ERROR', False, 20),
])
def test_kaggle_poll_interval_is_fast_only_during_transitions(services, phase, kaggle, awaiting, expected):
    _, panel = services
    panel.POWER.update(awaiting_run=awaiting)
    panel.STATE.update(phase=phase, kaggle=kaggle)
    assert panel._kaggle_poll_interval() == expected


def test_poll_interval_is_fast_while_pushing_or_stop_requested(services, monkeypatch):
    _, panel = services
    panel.STATE.update(phase='ready', kaggle='RUNNING')
    monkeypatch.setattr(panel, 'PUSH_RUNNING', True)
    assert panel._kaggle_poll_interval() == 5
    monkeypatch.setattr(panel, 'PUSH_RUNNING', False)
    panel.PUSH_CANCEL.set()
    assert panel._kaggle_poll_interval() == 5


def test_stop_during_push_is_not_replaced_by_booting_on_cancel_acknowledged(services, monkeypatch):
    _, panel = services
    monkeypatch.setattr(panel, 'PUSH_RUNNING', True)
    monkeypatch.setattr(panel, 'kaggle_quota', lambda: pytest.fail('quota is not queried while pushing'))
    panel.request_stop()   # user presses stop while the new notebook is being pushed
    tick(panel, monkeypatch, 'CANCEL_ACKNOWLEDGED')   # previous run's cancel status
    assert panel.STATE['phase'] == 'stopping'
    monkeypatch.setattr(panel, 'PUSH_RUNNING', False)
    panel.PUSH_CANCEL.clear()
    panel.POWER.update(desired='on')
    panel.STATE.update(phase='booting')
    tick(panel, monkeypatch, 'CANCEL_ACKNOWLEDGED')
    assert panel.STATE['phase'] == 'booting'
