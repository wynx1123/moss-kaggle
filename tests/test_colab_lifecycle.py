"""Exercise GPU ownership, durable intent, release proof, and recovery offline."""
import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from colab import manager
from panel.colab_control import ColabControl


class Client:
    def __init__(self, endpoints=('owned', 'someone-else')):
        self.endpoints = list(endpoints)
        self.releases = []
        self.error = False
        self.release_effective = True

    def list_assignments(self):
        if self.error:
            raise RuntimeError('private-token-must-not-escape')
        return [SimpleNamespace(endpoint=e) for e in self.endpoints]

    def unassign(self, endpoint):
        self.releases.append(endpoint)
        if self.release_effective:
            self.endpoints.remove(endpoint)


class Store:
    def __init__(self, endpoint='owned'):
        self.current = SimpleNamespace(endpoint=endpoint, kernel_id='existing-kernel') if endpoint else None
        self.removed = []

    def get(self, session):
        assert session == 'koma-colab'
        return self.current

    def remove(self, session):
        self.removed.append(session)
        self.current = None


@pytest.fixture
def supervisor(tmp_path):
    state, power = tmp_path/'state.json', tmp_path/'power.json'
    power.write_text(json.dumps({'desired': 'on', 'colab_request_id': 'request1'}))
    client, store = Client(), Store()
    allocate, register, deploy = Mock(), Mock(), Mock(return_value=True)
    s = manager.Supervisor(client, store, state, power,
                           allocate=allocate, register=register, deploy=deploy,
                           sleep=lambda _: None)
    return s


def set_intent(s, desired, request_id='request1'):
    s.power_path.write_text(json.dumps({'desired': desired, 'colab_request_id': request_id}))


def test_p1_9_managed_supervisor_exits_after_confirmed_release(supervisor, monkeypatch):
    s = supervisor
    set_intent(s, 'off')
    monkeypatch.setenv('KOMA_COLAB_STATE', str(s.state_path))
    monkeypatch.setenv('KOMA_POWER_STATE_FILE', str(s.power_path))
    monkeypatch.setenv('KOMA_COLAB_EXIT_WHEN_OFF', '1')
    monkeypatch.setattr(manager, 'sdk_dependencies', lambda session: (s.client, s.store, s.allocate, s.register, s.reconcile))
    monkeypatch.setattr(manager, 'Supervisor', lambda *args, **kwargs: s)
    def unexpected_poll(seconds):
        pytest.fail('A confirmed-off managed supervisor must exit before another five-second poll')
    monkeypatch.setattr(manager.time, 'sleep', unexpected_poll)
    manager.supervise()
    state = manager.read(s.state_path)
    assert state['phase'] == 'off' and state['confirmed_at'] > 0
    assert state['endpoint'] == '' and not state.get('pending_allocation')
    assert not s.state_path.with_suffix('.pid').exists()


def test_p1_9_confirmed_off_snapshot_stays_off_and_reaps_worker(tmp_path, monkeypatch):
    from koma_power import PowerStore
    path = tmp_path / 'state.json'
    path.write_text(json.dumps({'phase': 'off', 'confirmed_at': 123, 'updated_at': 123,
                                'endpoint': '', 'pending_allocation': ''}))
    power = PowerStore(tmp_path / 'power.json', 'fixture')
    power.update(desired='off', boot_at=999)
    control = ColabControl(path, sys.executable, tmp_path, power)
    reaped = []
    monkeypatch.setattr(control, 'stop_worker', lambda: reaped.append(True))
    monkeypatch.setattr(control, 'ensure_worker', lambda: pytest.fail('Confirmed off must not restart a worker'))
    assert control.snapshot()['phase'] == 'off'
    assert power.snapshot()['boot_at'] == 0
    assert reaped == [True]


def test_long_model_deployment_keeps_panel_state_fresh(supervisor, monkeypatch, tmp_path):
    s = supervisor
    s.save(endpoint='owned', phase='deploying', detail='Downloading models')
    clock = {'seconds': 1000.0}
    process = SimpleNamespace(returncode=0, pid=123)
    process.poll = lambda: None if clock['seconds'] < 1120 else 0
    monkeypatch.setattr(manager.subprocess, 'Popen', lambda *args, **kwargs: process)
    monkeypatch.setattr(manager.time, 'monotonic', lambda: clock['seconds'])
    monkeypatch.setattr(manager.time, 'time', lambda: clock['seconds'])
    monkeypatch.setattr(manager, 'ROOT', tmp_path)
    monkeypatch.setenv('KOMA_COLAB_KAGGLE_CONFIG', str(tmp_path/'kaggle.json'))
    monkeypatch.setenv('KOMA_COLAB_ACCESS_FILE', str(tmp_path/'access.json'))
    tunnel = tmp_path/'output/colab/tunnel.json'
    tunnel.parent.mkdir(parents=True)
    tunnel.write_text(json.dumps({'url':'https://owned-runtime.example'}))
    s.save()
    controller = ColabControl(s.state_path, sys.executable, tmp_path, None)
    monkeypatch.setattr(controller, 'ensure_worker', lambda: None)
    observed = []
    def advance(_):
        clock['seconds'] += 5
        observed.append(controller.snapshot()['phase'])
        state = manager.read(s.state_path)
        assert state['endpoint'] == 'owned' and state['detail'] == 'Downloading models'
    s.sleep = advance
    assert s.deployment()
    assert len(observed) == 24 and set(observed) == {'deploying'}
    assert manager.read(s.state_path)['phase'] == 'ready'


def test_long_assignment_stays_booting_without_duplicate_allocation(supervisor, monkeypatch, tmp_path):
    s = supervisor
    clock = {'seconds': 1000.0}
    monkeypatch.setattr(manager.time, 'time', lambda: clock['seconds'])
    monkeypatch.setattr(manager, 'ALLOCATION_HEARTBEAT_SECONDS', .005)
    s.save(endpoint='', phase='off')
    controller = ColabControl(s.state_path, sys.executable, tmp_path, None)
    monkeypatch.setattr(controller, 'ensure_worker', lambda: None)
    observed = []
    def long_assignment(allocation_id):
        for _ in range(5):  # 150 seconds pass before the assignment arrives.
            clock['seconds'] += 30
            deadline = time.monotonic() + 1
            while manager.read(s.state_path)['updated_at'] < clock['seconds']:
                assert time.monotonic() < deadline, 'Pending assignment stopped reporting progress'
                threading.Event().wait(.002)
            state = controller.snapshot()
            observed.append(state['phase'])
            assert state['pending_allocation'] == str(allocation_id)
            assert state['endpoint'] == ''
            assert s.client.releases == []
        s.client.endpoints.append('new-owned')
        return SimpleNamespace(endpoint='new-owned')
    s.allocate.side_effect = long_assignment
    s.tick()
    assert observed == ['booting'] * 5
    s.allocate.assert_called_once()
    assert s.register.call_args.args[0].endpoint == 'new-owned'
    state = manager.read(s.state_path)
    assert state['endpoint'] == 'new-owned' and state['pending_allocation'] == ''
    assert state['phase'] == 'deploying'


def test_adopts_only_named_existing_session_and_reuses_kernel(supervisor):
    s = supervisor
    s.tick()
    s.allocate.assert_not_called()
    s.register.assert_called_once()
    assert s.register.call_args.args[0].endpoint == 'owned'
    assert s.register.call_args.args[1] == 'existing-kernel'
    assert manager.read(s.state_path)['endpoint'] == 'owned'
    assert s.client.releases == []


def test_ready_status_failure_never_releases_or_redeploys(supervisor):
    s = supervisor
    s.save(endpoint='owned', phase='ready', url='https://gateway.example')
    s.client.error = True
    s.tick()
    state = manager.read(s.state_path)
    assert state['phase'] == 'ready' and state['endpoint'] == 'owned'
    assert 'private-token' not in state['detail']
    s.client.error = False
    s.tick()
    assert s.client.releases == []
    s.allocate.assert_not_called()
    s.deploy.assert_not_called()


def test_off_releases_only_owned_assignment_and_requires_api_proof(supervisor):
    s = supervisor
    set_intent(s, 'off')
    s.client.release_effective = False
    s.tick()
    state = manager.read(s.state_path)
    assert state['phase'] == 'stopping'
    assert state['endpoint'] == 'owned'
    assert state.get('confirmed_at', 0) == 0
    assert s.client.releases == ['owned']
    assert s.store.removed == []
    s.client.release_effective = True
    s.tick()
    state = manager.read(s.state_path)
    assert state['phase'] == 'off' and state['confirmed_at'] > 0
    assert state['endpoint'] == ''
    assert s.client.endpoints == ['someone-else']
    assert s.store.removed == ['koma-colab']


def test_off_api_failure_preserves_ownership_and_never_confirms(supervisor):
    s = supervisor
    s.save(endpoint='owned', phase='ready')
    set_intent(s, 'off')
    s.client.error = True
    s.tick()
    assert manager.read(s.state_path)['phase'] == 'stopping'
    assert manager.read(s.state_path)['endpoint'] == 'owned'
    assert s.client.releases == []


def test_release_does_not_remove_or_adopt_replacement_cli_session(supervisor):
    s = supervisor
    s.save(endpoint='owned')
    s.store.current = SimpleNamespace(endpoint='someone-else', kernel_id='other')
    set_intent(s, 'off')
    s.tick()
    s.tick()
    assert s.client.releases == ['owned']
    assert s.store.current.endpoint == 'someone-else'
    assert s.store.removed == []


def test_deployment_failure_cleans_gpu_and_does_not_retry_same_request(supervisor):
    s = supervisor
    s.deploy.side_effect = RuntimeError('private-token')
    s.tick()
    state = manager.read(s.state_path)
    assert state['phase'] == 'error'
    assert state['endpoint'] == '' and state['failed_request'] == 'request1'
    assert s.client.releases == ['owned']
    assert 'private-token' not in state['detail']
    s.tick()
    s.allocate.assert_not_called()
    assert s.deploy.call_count == 1


def test_failed_cleanup_retries_until_api_confirms_then_allows_new_request(supervisor):
    s = supervisor
    s.deploy.side_effect = RuntimeError('failure')
    s.client.release_effective = False
    s.tick()
    assert manager.read(s.state_path)['cleanup_required'] is True
    s.tick()
    assert s.deploy.call_count == 1
    s.client.release_effective = True
    set_intent(s, 'on', 'request2')
    s.tick()
    assert manager.read(s.state_path)['endpoint'] == ''
    assert manager.read(s.state_path)['cleanup_required'] is False
    s.allocate.side_effect = lambda allocation_id: (s.client.endpoints.append('new') or SimpleNamespace(endpoint='new'))
    s.deploy.side_effect = None
    s.tick()
    s.allocate.assert_called_once()
    assert manager.read(s.state_path)['endpoint'] == 'new'


def test_allocation_ownership_persisted_before_registration_failure(supervisor):
    s = supervisor
    s.save(endpoint='', phase='off')
    s.allocate.side_effect = lambda allocation_id: (s.client.endpoints.append('new') or SimpleNamespace(endpoint='new'))
    def fail_register(assignment, kernel_id):
        assert manager.read(s.state_path)['endpoint'] == 'new'
        assert kernel_id is None
        raise RuntimeError('register failed')
    s.register.side_effect = fail_register
    s.tick()
    assert s.client.releases == ['new']
    assert 'owned' in s.client.endpoints  # unrelated to this allocation


def test_stop_during_deployment_cancels_and_releases(supervisor):
    s = supervisor
    def cancel():
        set_intent(s, 'off')
        return False
    s.deploy.side_effect = cancel
    s.tick()
    assert manager.read(s.state_path)['phase'] == 'off'
    assert s.client.releases == ['owned']


def test_lost_runtime_requires_explicit_retry(supervisor):
    s = supervisor
    s.save(endpoint='owned', phase='ready', url='https://gateway.example')
    s.client.endpoints.remove('owned')
    s.tick()
    assert manager.read(s.state_path)['phase'] == 'error'
    s.tick()
    s.allocate.assert_not_called()


def test_uncertain_allocation_is_reconciled_by_persisted_uuid_then_released(supervisor):
    s = supervisor
    s.save(endpoint='', phase='off')
    def allocate(allocation_id):
        assert manager.read(s.state_path)['pending_allocation'] == str(allocation_id)
        s.client.endpoints.append('uncertain')
        raise RuntimeError('response lost after allocation')
    s.allocate.side_effect = allocate
    s.reconcile = Mock(return_value=SimpleNamespace(endpoint='uncertain'))
    s.tick()
    assert s.reconcile.call_args.args[0] == s.allocate.call_args.args[0]
    assert s.client.releases == ['uncertain']
    assert manager.read(s.state_path)['pending_allocation'] == ''


def test_unknown_allocation_waits_for_reconciliation_even_after_restart(supervisor):
    s = supervisor
    s.save(endpoint='', phase='stopping', cleanup_required=True,
           pending_allocation='12345678-1234-5678-1234-567812345678')
    set_intent(s, 'off')
    s.reconcile = Mock(side_effect=RuntimeError('API offline'))
    s.tick()
    state = manager.read(s.state_path)
    assert state['phase'] == 'stopping'
    assert state['pending_allocation']
    assert state.get('confirmed_at', 0) == 0
    s.allocate.assert_not_called()
    s.reconcile.side_effect = None
    s.reconcile.return_value = None  # GET confirmed no VM for this UUID
    s.tick()
    assert manager.read(s.state_path)['phase'] == 'off'
    assert s.client.releases == []


def test_restart_during_allocation_adopts_reconciled_endpoint_without_reallocation(supervisor):
    s = supervisor
    s.save(endpoint='', phase='booting', pending_allocation='12345678-1234-5678-1234-567812345678')
    s.reconcile = Mock(return_value=SimpleNamespace(endpoint='owned'))
    s.tick()
    s.allocate.assert_not_called()
    assert manager.read(s.state_path)['endpoint'] == 'owned'
    assert manager.read(s.state_path)['pending_allocation'] == ''
    s.deploy.assert_called_once()


def test_supervisor_duplicate_lock_exits_without_sdk_or_gpu_calls(tmp_path, monkeypatch):
    def already_locked(*_):
        raise BlockingIOError()
    monkeypatch.setitem(sys.modules, 'fcntl', SimpleNamespace(flock=already_locked, LOCK_EX=1, LOCK_NB=2))
    monkeypatch.setenv('KOMA_COLAB_STATE', str(tmp_path/'state.json'))
    monkeypatch.setenv('KOMA_POWER_STATE_FILE', str(tmp_path/'power.json'))
    sdk = Mock()
    monkeypatch.setattr(manager, 'sdk_dependencies', sdk)
    manager.supervise()
    sdk.assert_not_called()
    assert not (tmp_path/'state.pid').exists()


def test_controller_does_not_launch_duplicate_before_pid_file(tmp_path, monkeypatch):
    process = Mock()
    process.poll.return_value = None
    spawn = Mock(return_value=process)
    monkeypatch.setattr('panel.colab_control.subprocess.Popen', spawn)
    control = ColabControl(tmp_path/'state.json', 'python', tmp_path, Mock())
    control.ensure_worker()
    control.ensure_worker()
    spawn.assert_called_once()


def test_controller_persists_new_intent_and_never_confirms_it(tmp_path, monkeypatch):
    power = Mock()
    control = ColabControl(tmp_path/'state.json', 'python', tmp_path, power)
    monkeypatch.setattr(control, 'ensure_worker', lambda: None)
    first = control.request('off')
    id1 = power.update.call_args.kwargs['colab_request_id']
    second = control.request('off')
    id2 = power.update.call_args.kwargs['colab_request_id']
    assert id1 != id2
    assert power.update.call_args.kwargs['confirmed_at'] == 0
    assert first['confirmed'] is False and second['confirmed'] is False


@pytest.mark.parametrize('content', ['{bad', json.dumps({'phase':'off', 'updated_at':time.time()-100})])
def test_controller_corrupt_or_stale_state_never_claims_off(tmp_path, monkeypatch, content):
    path = tmp_path/'state.json'
    path.write_text(content)
    control = ColabControl(path, 'python', tmp_path, Mock())
    monkeypatch.setattr(control, 'ensure_worker', lambda: None)
    assert control.snapshot()['phase'] == 'error'
