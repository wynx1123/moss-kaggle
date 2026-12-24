"""Offline tests for managed local cloudflared callback tunnel and Kaggle auto-tunnel push."""
from __future__ import annotations

import json
import sys
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from panel import callback_tunnel
from panel.engine_setup import EngineSetupStore
from test_regressions import services


class _FakeProc:
    def __init__(self, log_handle, url: str = 'https://koma-demo-123.trycloudflare.com'):
        self.returncode = None
        if url:
            log_handle.write(f'INF |  {url}  |\n'.encode('utf-8'))
            log_handle.flush()

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = 0

    def kill(self):
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


def test_callback_tunnel_manager_ensure_reuse_and_stop(tmp_path, monkeypatch):
    manager = callback_tunnel.CallbackTunnelManager(tmp_path)
    fake_bin = tmp_path / 'cloudflared.exe'
    fake_bin.write_bytes(b'stub')
    monkeypatch.setenv('KOMA_CLOUDFLARED', str(fake_bin))
    spawned = []

    def fake_popen(cmd, stdout=None, **kwargs):
        proc = _FakeProc(stdout)
        spawned.append((cmd, proc))
        return proc

    monkeypatch.setattr(callback_tunnel.subprocess, 'Popen', fake_popen)
    monkeypatch.setattr(manager, '_probe_healthz', lambda url, timeout=4.0: True)

    with pytest.raises(callback_tunnel.CallbackTunnelError):
        manager.ensure(0)

    started = manager.ensure(8765, timeout_seconds=5)
    assert started['active'] is True
    assert started['url'] == 'https://koma-demo-123.trycloudflare.com'
    assert started['port'] == 8765
    assert started['reused'] is False
    assert '--url' in spawned[0][0] and 'http://127.0.0.1:8765' in spawned[0][0]
    assert manager.is_live_url('https://koma-demo-123.trycloudflare.com') is True

    reused = manager.ensure(8765, timeout_seconds=5)
    assert reused['reused'] is True
    assert len(spawned) == 1

    stopped = manager.stop()
    assert stopped['active'] is False
    assert stopped['stopped_url'] == 'https://koma-demo-123.trycloudflare.com'
    assert spawned[0][1].poll() == 0
    assert manager.is_live_url('https://koma-demo-123.trycloudflare.com') is False


def test_callback_tunnel_api_starts_builds_batch_and_stops_cleanly(services, tmp_path, monkeypatch):
    _, panel = services
    setup = EngineSetupStore(tmp_path / 'engine')
    tunnel = callback_tunnel.CallbackTunnelManager(tmp_path / 'engine')
    fake_bin = tmp_path / 'cloudflared.exe'
    fake_bin.write_bytes(b'stub')
    monkeypatch.setenv('KOMA_CLOUDFLARED', str(fake_bin))
    monkeypatch.setattr(panel, 'ENGINE_SETUP', setup)
    monkeypatch.setattr(panel, 'CALLBACK_TUNNEL', tunnel)
    monkeypatch.setattr(panel, '_is_single_panel_editable', lambda: True)
    monkeypatch.setitem(panel.CFG, 'batch_dir', str(tmp_path / 'batch'))
    monkeypatch.setitem(panel.CFG, 'kernel', 'alice/koma-studio')
    creds_path = setup.save_kaggle_credentials({'username': 'alice', 'key': 'KGAT_test_token'})
    monkeypatch.setitem(panel.CFG, 'kaggle_cfg', str(creds_path.parent))

    rebuilt = []
    monkeypatch.setattr(
        setup,
        'rebuild_kaggle_batch',
        lambda root, batch_dir, **kw: rebuilt.append(kw),
    )
    monkeypatch.setattr(
        callback_tunnel.subprocess,
        'Popen',
        lambda cmd, stdout=None, **kw: _FakeProc(stdout, 'https://panel-auto-01.trycloudflare.com'),
    )

    client = TestClient(panel.app, base_url='http://127.0.0.1:8765')
    headers = {
        'Cookie': 'koma_session=' + panel.make_session_token(),
        'Origin': 'http://127.0.0.1:8765',
    }
    resp = client.post('/api/engine-setup/callback-tunnel', json={'action': 'start'}, headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body['ok'] is True
    assert body['batch_rebuilt'] is True
    assert body['tunnel']['url'] == 'https://panel-auto-01.trycloudflare.com'
    assert body['setup']['kaggle']['public_url'] == 'https://panel-auto-01.trycloudflare.com'
    assert body['setup']['kaggle']['callback_tunnel']['active'] is True
    assert rebuilt and rebuilt[0]['public_url'] == 'https://panel-auto-01.trycloudflare.com'

    stop_resp = client.post('/api/engine-setup/callback-tunnel', json={'action': 'stop'}, headers=headers)
    assert stop_resp.status_code == 200
    stop_body = stop_resp.json()
    assert stop_body['ok'] is True
    assert stop_body['tunnel']['active'] is False
    assert stop_body['setup']['kaggle']['public_url'] == ''


def test_kaggle_auto_callback_ready_starts_tunnel_and_rebuilds_before_push(services, tmp_path, monkeypatch):
    _, panel = services
    setup = EngineSetupStore(tmp_path / 'engine')
    tunnel = callback_tunnel.CallbackTunnelManager(tmp_path / 'engine')
    fake_bin = tmp_path / 'cloudflared.exe'
    fake_bin.write_bytes(b'stub')
    monkeypatch.setenv('KOMA_CLOUDFLARED', str(fake_bin))
    monkeypatch.setattr(panel, 'ENGINE_SETUP', setup)
    monkeypatch.setattr(panel, 'CALLBACK_TUNNEL', tunnel)
    monkeypatch.setattr(panel, '_is_single_panel_editable', lambda: True)
    monkeypatch.setitem(panel.CFG, 'batch_dir', str(tmp_path / 'batch'))
    monkeypatch.setitem(panel.CFG, 'kernel', '')
    creds_path = setup.save_kaggle_credentials({'username': 'bob', 'key': 'KGAT_test_token'})
    monkeypatch.setitem(panel.CFG, 'kaggle_cfg', str(creds_path.parent))

    rebuilt = []
    monkeypatch.setattr(
        setup,
        'rebuild_kaggle_batch',
        lambda root, batch_dir, **kw: rebuilt.append(kw),
    )
    monkeypatch.setattr(
        callback_tunnel.subprocess,
        'Popen',
        lambda cmd, stdout=None, **kw: _FakeProc(stdout, 'https://auto-boot-99.trycloudflare.com'),
    )

    try:
        panel._ensure_kaggle_callback_ready(8765)
        assert panel.CFG['kernel'] == 'bob/koma-studio'
        assert setup.load_state()['public_url'] == 'https://auto-boot-99.trycloudflare.com'
        assert len(rebuilt) == 1
        assert rebuilt[0]['kernel'] == 'bob/koma-studio'
        assert rebuilt[0]['public_url'] == 'https://auto-boot-99.trycloudflare.com'
    finally:
        tunnel.stop()


def test_cloudflared_429_falls_back_to_localhost_run(tmp_path, monkeypatch):
    manager = callback_tunnel.CallbackTunnelManager(tmp_path)
    fake_bin = tmp_path / 'cloudflared.exe'
    fake_bin.write_bytes(b'stub')
    monkeypatch.setenv('KOMA_CLOUDFLARED', str(fake_bin))
    monkeypatch.setattr(manager, 'find_ssh', lambda: tmp_path / 'ssh.exe')

    class _RateLimitedProc:
        def __init__(self, log_handle):
            log_handle.write(b'ERR Error unmarshaling QuickTunnel response: error code: 1015 status_code="429 Too Many Requests"\n')
            log_handle.flush()

        def poll(self):
            return 1

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 1

    calls = []

    def fake_popen(cmd, stdout=None, **kwargs):
        calls.append(cmd)
        if 'tunnel' in cmd:
            return _RateLimitedProc(stdout)
        return _FakeProc(stdout, 'https://abc123.app.lhr.life')

    monkeypatch.setattr(callback_tunnel.subprocess, 'Popen', fake_popen)

    try:
        started = manager.ensure(8765, timeout_seconds=5)
        assert started['active'] is True
        assert started['provider'] == 'localhost.run'
        assert started['url'] == 'https://abc123.app.lhr.life'
        assert callback_tunnel.is_quick_tunnel_url(started['url']) is True
        assert len(calls) == 2
        assert 'nokey@localhost.run' in calls[1]
    finally:
        manager.stop()


def test_kaggle_status_treats_403_with_valid_quota_as_uncreated_kernel(services, monkeypatch):
    _, panel = services

    class _Forbidden:
        returncode = 1
        stdout = ''
        stderr = '403 Client Error: Forbidden for url: https://api.kaggle.com/api/v1/kernels/status\n'

    monkeypatch.setattr(panel.subprocess, 'run', lambda *a, **kw: _Forbidden())
    sample_quota = {'time_used': 0.0, 'time_reserved': 0.0, 'total_time_allowed': 108000.0}
    monkeypatch.setattr(panel, 'kaggle_quota', lambda: sample_quota)
    assert panel.kaggle_status() == 'NOT_FOUND'
    assert panel.STATE['quota'] == sample_quota

    monkeypatch.setattr(panel, 'kaggle_quota', lambda: None)
    assert panel.kaggle_status().startswith('ERR:Kaggle 凭据鉴权失败')


def test_throttled_localhost_run_tunnel_rotates_on_next_ensure(tmp_path, monkeypatch):
    manager = callback_tunnel.CallbackTunnelManager(tmp_path)
    fake_bin = tmp_path / 'cloudflared.exe'
    fake_bin.write_bytes(b'stub')
    monkeypatch.setenv('KOMA_CLOUDFLARED', str(fake_bin))
    monkeypatch.setattr(manager, 'find_ssh', lambda: tmp_path / 'ssh.exe')
    monkeypatch.setattr(manager, '_probe_healthz', lambda url, timeout=4.0: True)

    urls = iter(['https://old-slow.app.lhr.life', 'https://fresh-fast.app.lhr.life'])

    class _RateLimitedCf:
        def __init__(self, log_handle):
            log_handle.write(b'error code: 1015 status_code="429 Too Many Requests"\n')
            log_handle.flush()

        def poll(self):
            return 1

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 1

    def fake_popen(cmd, stdout=None, **kwargs):
        if 'tunnel' in cmd:
            return _RateLimitedCf(stdout)
        return _FakeProc(stdout, next(urls))

    monkeypatch.setattr(callback_tunnel.subprocess, 'Popen', fake_popen)

    try:
        first = manager.ensure(8765, timeout_seconds=5)
        assert first['url'] == 'https://old-slow.app.lhr.life'
        (tmp_path / 'callback-tunnel-lhr.log').write_text(
            'requests to your tunnel have been slowed by 58 seconds in the past 1 minutes\n',
            encoding='utf-8',
        )
        rotated = manager.ensure(8765, timeout_seconds=5)
        assert rotated['reused'] is False
        assert rotated['url'] == 'https://fresh-fast.app.lhr.life'
    finally:
        manager.stop()



