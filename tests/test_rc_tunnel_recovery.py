import json

import pytest

from colab import start_tunnel as tunnel


EXPIRED = (1, 'Local FRPC is running with PID 5924, but the broker has no active tunnel.\n'
              'rc-tunnel: not_found: this Pod has no active tunnel')
IDLE = (1, 'No active tunnel')
EXPOSED = (0, 'Local port: 8000\nPublic URL: https://rc-my.radeon.firstdg.ai\nFRPC PID: 5924')
ACTIVE = (0, 'Status: active\n' + EXPOSED[1])


@pytest.fixture
def simulate(tmp_path, monkeypatch):
    monkeypatch.setattr(tunnel, '_frpc_identity', lambda pid: ['boot', 42])
    calls = []

    def run(*responses):
        results = iter(responses)
        calls.clear()

        def command(cmd, output_path, **kwargs):
            calls.append(cmd[1])
            code, text = next(results)
            output_path.write_text(text + '\n', encoding='utf-8')
            return code, text, None

        monkeypatch.setattr(tunnel, '_run_rc_command', command)
        tunnel._start_rc_tunnel(tmp_path, 'rc-tunnel')

    return run, calls


@pytest.mark.parametrize('change', ['legacy', 'reused', 'missing', 'pid', 'port', 'domain', 'extra', 'process'])
def test_expired_unproven_tunnel_preserved(tmp_path, monkeypatch, simulate, change):
    run, calls = simulate
    run(IDLE, EXPOSED)
    receipt, log, pid = (tmp_path / name for name in ('tunnel.json', 'tunnel.log', 'tunnel.pid'))
    if change == 'legacy':
        tunnel._write_receipt(receipt, 'https://rc-my.radeon.firstdg.ai')
    elif change == 'reused':
        # Simulate a different workspace with a matching log but no original receipt.
        receipt.unlink()
        run(ACTIVE)
    elif change == 'missing':
        log.unlink()
    elif change == 'pid':
        pid.write_text('8399')
    elif change == 'port':
        log.write_text(EXPOSED[1].replace('8000', '8888'))
    elif change == 'domain':
        receipt.write_text(receipt.read_text().replace('rc-my.', 'rc-other.'))
    elif change == 'extra':
        log.write_text(EXPOSED[1] + '\nFRPC PID: 1000')
    else:
        monkeypatch.setattr(tunnel, '_frpc_identity', lambda pid: ['boot', 43])
    saved = {p: p.read_bytes() for p in (receipt, log, pid) if p.exists()}
    with pytest.raises(RuntimeError, match='5924.*rc-tunnel status'):
        run(EXPIRED)
    assert calls == ['status']
    assert all(p.read_bytes() == data for p, data in saved.items())


def test_owned_active_reuse_keeps_original_receipt_for_expiry(tmp_path, simulate):
    run, calls = simulate
    run(IDLE, EXPOSED)
    receipt = tmp_path / 'tunnel.json'
    original = receipt.read_bytes()
    assert 'expose' in json.loads(original)
    for _ in range(2):
        run(ACTIVE)
        assert calls == ['status'] and receipt.read_bytes() == original
    run(EXPIRED, EXPIRED, (0, 'stopped'), IDLE, EXPOSED)
    assert calls == ['status', 'status', 'stop', 'status', 'expose']


@pytest.mark.parametrize('change', ['pid_missing', 'pid_changed', 'url_changed', 'no_pid_file', 'no_log',
                                    'changed_log', 'process_changed', 'no_process', 'bad_receipt'])
def test_uncertain_active_reuse_loses_ownership(tmp_path, simulate, monkeypatch, change):
    run, calls = simulate
    run(IDLE, EXPOSED)
    receipt, log, pid = (tmp_path / name for name in ('tunnel.json', 'tunnel.log', 'tunnel.pid'))
    status = ACTIVE[1]
    if change == 'pid_missing':
        status = status.split('\nFRPC PID')[0]
    elif change == 'pid_changed':
        status = status.replace('5924', '9000')
    elif change == 'url_changed':
        status = status.replace('rc-my.', 'rc-other.')
    elif change == 'no_pid_file':
        pid.unlink()
    elif change == 'no_log':
        log.unlink()
    elif change == 'changed_log':
        log.write_text(EXPOSED[1] + '\nother output')
    elif change == 'bad_receipt':
        receipt.write_text('{')
    else:
        identity = None if change == 'no_process' else ['other-boot', 42]
        monkeypatch.setattr(tunnel, '_frpc_identity', lambda pid: identity)
    run((0, status))
    assert calls == ['status']
    record = json.loads(receipt.read_text())
    assert 'expose' not in record and record['url'] in status
    # Later exact status, even with the original log restored, cannot recreate ownership.
    monkeypatch.setattr(tunnel, '_frpc_identity', lambda pid: ['boot', 42])
    log.write_text(EXPOSED[1])
    run(ACTIVE)
    with pytest.raises(RuntimeError, match='5924.*rc-tunnel status'):
        run(EXPIRED)
    assert calls == ['status']


@pytest.mark.parametrize('second', [ACTIVE, IDLE, (0, EXPIRED[1]), (1, EXPIRED[1] + '\nextra'),
                                    (1, EXPIRED[1].replace('5924', '7777'))])
def test_changed_status_prevents_stop(simulate, second):
    run, calls = simulate
    run(IDLE, EXPOSED)
    with pytest.raises(RuntimeError, match='rc-tunnel status'):
        run(EXPIRED, second)
    assert calls == ['status', 'status']


def test_expired_owned_recovered_only_after_confirmed_idle(tmp_path, simulate):
    run, calls = simulate
    run(IDLE, EXPOSED)
    run(EXPIRED, EXPIRED, (0, 'stopped'), IDLE, (0, EXPOSED[1].replace('rc-my.', 'rc-new.')))
    assert calls == ['status', 'status', 'stop', 'status', 'expose']
    assert json.loads((tmp_path / 'tunnel.json').read_text())['url'] == 'https://rc-new.radeon.firstdg.ai'


@pytest.mark.parametrize('results', [[(1, 'failed')], [(0, 'ok'), EXPIRED]])
def test_still_expired_or_stop_failed_no_second_attempt(simulate, results):
    run, calls = simulate
    run(IDLE, EXPOSED)
    with pytest.raises(RuntimeError, match='rc-tunnel status'):
        run(EXPIRED, EXPIRED, *results)
    assert calls.count('stop') == 1 and 'expose' not in calls
