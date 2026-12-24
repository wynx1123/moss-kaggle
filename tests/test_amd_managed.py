from __future__ import annotations

import io
import json
import tarfile
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from panel.amd_managed import (
    AmdManagedError,
    AmdManagedManager,
    _build_runtime_tarball,
    _normalize_catalog,
    _sanitize_log,
)
from test_regressions import services


def test_normalize_catalog_picks_gpu_defaults():
    raw = {
        'items': [
            {'kind': 'environment', 'id': 'env-cpu', 'name': 'CPU Basic'},
            {'kind': 'environment', 'id': 'env-pt', 'name': 'PyTorch ROCm 6.4'},
            {'kind': 'resource_pool', 'id': 'one-click', 'name': 'One-Click GPU'},
            {'kind': 'resource_template', 'id': 'tpl-1gpu', 'name': '1x W7900D', 'gpu_count': 1},
        ]
    }
    cat = _normalize_catalog(raw)
    assert len(cat['environments']) == 2
    assert cat['defaults'] == {
        'env': 'env-pt',
        'pod_type': 'one-click',
        'resource_template': 'tpl-1gpu',
    }


def test_build_runtime_tarball_includes_runtime_and_excludes_secrets(tmp_path):
    root = tmp_path / 'repo'
    (root / 'notebooks').mkdir(parents=True)
    (root / 'panel').mkdir(parents=True)
    (root / 'llm_runtime.py').write_text('# ok', encoding='utf-8')
    (root / 'notebooks' / 'bootstrap.py').write_text('# boot', encoding='utf-8')
    (root / 'panel' / 'panel.py').write_text('# panel', encoding='utf-8')
    (root / 'panel' / 'kaggle.json').write_text('{"key":"secret"}', encoding='utf-8')
    (root / 'panel' / 'studio.secrets.json').write_text('{}', encoding='utf-8')
    (root / 'LICENSE').write_text('license', encoding='utf-8')
    for name in ('.panel.env', 'node (1).json', 'colab-credentials.json', 'data.sqlite3-wal', 'backup.zip'):
        (root / 'panel' / name).write_text('private', encoding='utf-8')

    raw = _build_runtime_tarball(root)
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:gz') as tar:
        names = set(tar.getnames())
    assert names == {'LICENSE', 'llm_runtime.py', 'notebooks/bootstrap.py', 'panel/panel.py'}


def test_sanitize_log_redacts_tokens():
    assert '[REDACTED]' in _sanitize_log('token koma-node://eyJ1cmwiOiJodHRwczovL3guZXhhbXBsZSJ9 done')
    assert 'super-secret' not in _sanitize_log('{"api_key": "super-secret"}')


def test_amd_managed_deploy_pipeline_end_to_end(tmp_path, monkeypatch):
    repo = tmp_path / 'repo'
    (repo / 'notebooks').mkdir(parents=True)
    (repo / 'llm_runtime.py').write_text('# llm', encoding='utf-8')
    (repo / 'notebooks' / 'bootstrap.py').write_text('# boot', encoding='utf-8')

    mgr = AmdManagedManager(tmp_path / 'data', repo)
    mgr.cred_dir.mkdir(parents=True, exist_ok=True)
    mgr.ssh_key_path.write_text('PRIVATE', encoding='utf-8')
    mgr.ssh_key_path.with_suffix('.pub').write_text('ssh-ed25519 AAAA test', encoding='utf-8')

    calls = []
    state = {'created': False}

    def fake_run_rcc(args, *, timeout=45.0, expect_json=True):
        calls.append(args)
        if args == ['status']:
            inst = (
                {
                    'instance_id': 'amd-inst-1',
                    'status': 'ready',
                    'ready': True,
                    'ssh_host': 'ssh.amd.example',
                    'ssh_port': 32014,
                    'ssh_username': 'root',
                }
                if state['created']
                else None
            )
            return 0, {
                'account': {'email': 'dev@example.com', 'name': 'default'},
                'credits': {'credits': 67, 'unlimited_credits': False},
                'instance': inst,
                'errors': {},
            }, ''
        if args[:2] == ['instance', 'add-key']:
            return 0, {'ok': True}, ''
        if args[:2] == ['catalog', 'list']:
            return 0, {
                'items': [
                    {'kind': 'environment', 'id': 'env-rocm', 'name': 'PyTorch ROCm'},
                    {'kind': 'resource_pool', 'id': 'one-click', 'name': 'One-Click'},
                    {'kind': 'resource_template', 'id': 'tpl-1u', 'name': '1x GPU', 'gpu_count': 1},
                ]
            }, ''
        if args[:2] == ['instance', 'create']:
            state['created'] = True
            return 0, {'ok': True}, ''
        if args[:2] == ['instance', 'delete']:
            state['created'] = False
            return 0, {'ok': True}, ''
        return 0, {}, ''

    monkeypatch.setattr(mgr, '_rcc_binary', lambda: ['rcc'])
    monkeypatch.setattr(mgr, '_run_rcc', fake_run_rcc)
    monkeypatch.setattr(mgr, '_ssh_base_cmd', lambda host, port, user='root': ['ssh', f'{user}@{host}'])

    def fake_ssh_exec(host, port, remote_cmd, *, user='root', stdin_bytes=None, timeout=120.0):
        if 'koma-ssh-ready' in remote_cmd:
            return 0, 'koma-ssh-ready\n', ''
        if 'tar -xzf' in remote_cmd:
            assert stdin_bytes and len(stdin_bytes) > 20
            return 0, '', ''
        if 'pkill' in remote_cmd:
            return 0, '', ''
        if 'cat /workspace/moss-kaggle/koma-notebook-runtime/node.json' in remote_cmd:
            return 0, json.dumps({
                'url': 'https://rc-demo.radeon.firstdg.ai',
                'api_key': 'amd-super-secret-token',
                'capabilities': ['llm'],
                'deploy_profile': 'llm-only',
                'vram_gb': 48.0,
                'max_concurrency': 8,
            }), ''
        return 0, '', ''

    monkeypatch.setattr(mgr, '_ssh_exec', fake_ssh_exec)

    class FakeProc:
        def __init__(self, *a, **kw):
            self.stdout = iter([
                'Waiting for gateway\n',
                'Gateway ready\n',
                'koma-node://SHOULD_BE_REDACTED\n',
            ])
        def wait(self, timeout=None):
            return 0
        def terminate(self):
            pass

    monkeypatch.setattr('panel.amd_managed.subprocess.Popen', FakeProc)

    connected = []
    res = mgr.start_deploy({'mode': 'chat', 'llm_preset': 'qwen4-amd-verified'},
                           lambda receipt: (connected.append(receipt), {'id': 'node-amd-1'})[1])
    assert res['ok'] is True

    deadline = time.time() + 5
    while time.time() < deadline:
        st = mgr.get_status(refresh=False)
        if not st['deploy']['active']:
            break
        time.sleep(0.05)

    final = mgr.get_status(refresh=False)
    assert final['deploy']['phase'] == 'ready', final
    assert final['deploy']['node_id'] == 'node-amd-1'
    assert len(connected) == 1 and connected[0]['api_key'] == 'amd-super-secret-token'
    log_text = '\n'.join(row['msg'] for row in final['deploy']['logs'])
    assert 'SHOULD_BE_REDACTED' not in log_text
    assert 'amd-super-secret-token' not in log_text

    # Destroy cleanly
    disconnected = []
    dres = mgr.destroy_instance(lambda nid: disconnected.append(nid))
    assert dres['ok'] is True and disconnected == ['node-amd-1']


def test_amd_managed_routes_require_login_and_same_origin(services, monkeypatch):
    _, p = services
    client = TestClient(p.app)
    assert client.get('/api/amd-managed/status').status_code in (302, 401)
    assert client.post('/login', data={'password': p.PASSWORD}, follow_redirects=False).status_code == 302

    monkeypatch.setattr(p.AMD_MANAGED, 'get_status', lambda refresh=False: {'ok': True, 'rcc_installed': True, 'authenticated': False})
    r = client.get('/api/amd-managed/status')
    assert r.status_code == 200 and r.json()['rcc_installed'] is True

    bad = client.post('/api/amd-managed/deploy', json={}, headers={'Origin': 'https://evil.example'})
    assert bad.status_code == 403


def test_real_repo_runtime_tarball_includes_all_bootstrap_dependencies():
    repo_root = Path(__file__).resolve().parents[1]
    raw = _build_runtime_tarball(repo_root)
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:gz') as tar:
        names = set(tar.getnames())
    required = {
        'requirements.txt',
        'notebook_channels.py',
        'koma_api.py',
        'llm_runtime.py',
        'model_cache.py',
        'notebooks/bootstrap.py',
        'colab/start_tunnel.py',
        'colab/start_llm.py',
        'colab/runtime_setup.py',
    }
    assert required <= names, f'Missing from AMD SSH runtime tarball: {required - names}'


def test_rc_tunnel_recovers_pid1_broker_env_and_strips_proxies(monkeypatch):
    import colab.start_tunnel as st

    monkeypatch.delenv('FRP_BROKER_URL', raising=False)
    monkeypatch.delenv('FRP_BROKER_TLS_SERVER_NAME', raising=False)
    monkeypatch.delenv('RC_TUNNEL_CA_FILE', raising=False)
    monkeypatch.setenv('HTTP_PROXY', 'http://egress-proxy:3128')
    monkeypatch.setenv('https_proxy', 'http://egress-proxy:3128')
    monkeypatch.setattr(st, '_read_pid1_rc_env', lambda: {
        'FRP_BROKER_URL': 'https://frp-broker.example.svc:8443',
        'FRP_BROKER_TLS_SERVER_NAME': 'frp-broker.example.svc',
        'RC_TUNNEL_CA_FILE': '/var/run/secrets/frp-self-service/ca.crt',
    })

    env = st._rc_command_env(['/root/.local/bin/rc-tunnel', 'expose', '--port', '8000'])
    assert env['FRP_BROKER_URL'] == 'https://frp-broker.example.svc:8443'
    assert env['FRP_BROKER_TLS_SERVER_NAME'] == 'frp-broker.example.svc'
    assert env['RC_TUNNEL_CA_FILE'] == '/var/run/secrets/frp-self-service/ca.crt'
    assert 'HTTP_PROXY' not in env
    assert 'https_proxy' not in env
