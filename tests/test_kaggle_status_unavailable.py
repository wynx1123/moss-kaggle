"""B1: Kaggle 拿不到状态（UNKNOWN / 持续 ERR:*）时，「检查状态中」必须有出口，且能开机。"""
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from test_regressions import services  # noqa: F401  (fixture)
from test_power_status import tick, READY


def _client(panel):
    client = TestClient(panel.app)
    client.cookies.set('koma_session', panel.make_session_token())
    return client


def _power_on(panel, monkeypatch):
    pushes = []
    pushed = Event()

    def fake_push(old=None, local_port=None):
        pushes.append(old)
        pushed.set()

    monkeypatch.setattr(panel, '_do_push', fake_push)
    reply = _client(panel).post('/api/power', json={'action': 'on'}).json()
    assert pushed.wait(2), reply
    return reply, pushes


def _checking(panel, desired='unknown', awaiting=False):
    panel.POWER.update(desired=desired, awaiting_run=awaiting, confirmed_at=0.0)
    panel.PUSH_CANCEL.clear()
    panel.STATE.update(phase='checking', kaggle='UNKNOWN', url=None, kaggle_failures=0)


@pytest.mark.parametrize('status,detail', [('NOT_FOUND', '尚未首次部署'), ('UNKNOWN', '尚无运行记录')])
def test_never_pushed_kernel_becomes_off_and_power_on_pushes(services, monkeypatch, status, detail):
    _, panel = services
    _checking(panel)
    tick(panel, monkeypatch, status)
    assert panel.STATE['phase'] == 'off'
    assert detail in panel.STATE['detail']
    reply, pushes = _power_on(panel, monkeypatch)
    assert reply['ok'] is True and '已有电源操作' not in reply['msg']
    assert pushes == [None] and panel.STATE['phase'] == 'booting'


def test_repeated_cli_errors_become_error_with_reason_and_allow_power_on(services, monkeypatch):
    _, panel = services
    _checking(panel)
    for _ in range(panel.KAGGLE_FAILURE_LIMIT - 1):
        tick(panel, monkeypatch, 'ERR:401 - Unauthorized')
        assert panel.STATE['phase'] == 'checking'      # 一两次抖动不改状态
    tick(panel, monkeypatch, 'ERR:401 - Unauthorized')
    assert panel.STATE['phase'] == 'error'
    assert '401 - Unauthorized' in panel.STATE['detail']
    assert '401 - Unauthorized' in panel.STATE['last_error']
    status = _client(panel).get('/api/status').json()
    assert status['phase'] == 'error' and '401' in status['last_error']
    reply, pushes = _power_on(panel, monkeypatch)
    assert pushes == [None] and reply['ok'] is True


def test_unknown_with_power_on_intent_is_not_reported_off(services, monkeypatch):
    _, panel = services
    _checking(panel, desired='on')
    tick(panel, monkeypatch, 'UNKNOWN')
    assert panel.STATE['phase'] == 'checking'          # 有开机意图：一次 UNKNOWN 不能说成已关机
    for _ in range(panel.KAGGLE_FAILURE_LIMIT - 1):
        tick(panel, monkeypatch, 'UNKNOWN')
    assert panel.STATE['phase'] == 'error'
    assert _power_on(panel, monkeypatch)[1] == [None]


def test_unknown_while_awaiting_new_run_stays_on_boot_path(services, monkeypatch):
    _, panel = services
    _checking(panel, desired='on', awaiting=True)
    for _ in range(panel.KAGGLE_FAILURE_LIMIT):
        tick(panel, monkeypatch, 'UNKNOWN')
    assert panel.STATE['phase'] == 'booting'           # 交给启动超时保护，不误报已关机
    assert panel.POWER.snapshot()['awaiting_run'] is True


def test_saved_stop_request_wins_over_unknown(services, monkeypatch):
    _, panel = services
    _checking(panel)
    panel.request_stop()
    for _ in range(panel.KAGGLE_FAILURE_LIMIT + 1):
        tick(panel, monkeypatch, 'UNKNOWN')
    assert panel.STATE['phase'] == 'stopping'


def test_unknown_or_errors_do_not_disturb_a_ready_instance(services, monkeypatch):
    _, panel = services
    panel.POWER.update(desired='unknown')
    panel.STATE.update(phase='ready', kaggle='RUNNING', url='http://live.invalid', kaggle_failures=0)
    for status in ['UNKNOWN'] + ['ERR:timeout'] * panel.KAGGLE_FAILURE_LIMIT:
        tick(panel, monkeypatch, status, health=lambda url, instance=None: dict(READY))
    assert panel.STATE['phase'] == 'ready' and panel.STATE['url'] == 'http://live.invalid'


def test_valid_status_resets_failure_streak(services, monkeypatch):
    _, panel = services
    _checking(panel, desired='on')
    tick(panel, monkeypatch, 'ERR:timeout')
    tick(panel, monkeypatch, 'ERR:timeout')
    tick(panel, monkeypatch, 'QUEUED')
    assert panel.STATE['kaggle_failures'] == 0
    panel.STATE['phase'] = 'checking'
    tick(panel, monkeypatch, 'ERR:timeout')
    assert panel.STATE['phase'] == 'checking'


@pytest.mark.parametrize('code,output,expected', [
    (0, 'moss/kernel has status "KernelWorkerStatus.RUNNING"', 'RUNNING'),
    (0, '', 'UNKNOWN'),
    (1, '404 Client Error: Not Found for url: https://www.kaggle.com/api/v1/kernels/status', 'NOT_FOUND'),
    (1, 'Kernel moss/kernel not found', 'NOT_FOUND'),
    (1, '401 - Unauthorized - Unauthenticated', 'ERR:401 - Unauthorized - Unauthenticated'),
    (1, '', 'ERR:kaggle CLI 退出码 1'),
])
def test_kaggle_status_separates_missing_kernel_from_cli_errors(services, monkeypatch, code, output, expected):
    _, panel = services
    monkeypatch.setattr(panel.subprocess, 'run',
                        lambda *a, **k: SimpleNamespace(returncode=code, stdout='', stderr=output))
    assert panel.kaggle_status() == expected
