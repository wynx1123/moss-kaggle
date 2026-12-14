"""Offline contracts for platform Notebook bootstrap and GPU backend selection."""
import json
import os
import sys
from types import SimpleNamespace

import pytest

from notebook_channels import CHANNELS, channel_for
from notebooks import bootstrap
from colab import start_services, start_llm, start_tunnel
from test_regressions import services  # noqa: F401


def torch_stub(backend='rocm', available=True, vram=31.5):
    return SimpleNamespace(version=SimpleNamespace(hip='7.2' if backend == 'rocm' else None),
        cuda=SimpleNamespace(is_available=lambda: available,
            get_device_properties=lambda _: SimpleNamespace(name='Test GPU', total_memory=vram * 1024**3)))


@pytest.mark.parametrize('extra', [
    ['--smoke-image'], ['--smoke-image', '--builtin-models', '--no-smoke'],
    ['--smoke-image', '--builtin-models', '--workflow', 'test.json'],
    ['--llm-only', '--builtin-models'], ['--llm-preset', 'qwen3-8b', '--workflow', 'test.json'],
    ['--with-panel', '--panel-port', '8000'], ['--with-panel', '--panel-port', '65536'],
    ['--download-connections', '0'], ['--download-connections', '129'],
])
def test_invalid_bootstrap_options_fail_before_creating_workspace(extra, tmp_path):
    with pytest.raises(SystemExit) as exc:
        bootstrap.main(['--provider', 'amd', '--work', str(tmp_path / 'work'), *extra])
    assert exc.value.code == 2 and not (tmp_path / 'work').exists()


@pytest.mark.parametrize('panel,fail', [(False, False), (True, False), (True, True)])
def test_image_smoke_checks_before_publishing_credentials(tmp_path, monkeypatch, capsys, panel, fail):
    from scripts import verify_deployment

    class Probe:
        def __enter__(self): return SimpleNamespace(connect_ex=lambda _: 1)
        def __exit__(self, *args): pass

    monkeypatch.setattr(sys, 'platform', 'linux')
    monkeypatch.setitem(sys.modules, 'torch', torch_stub())
    monkeypatch.setattr(bootstrap.socket, 'socket', Probe)
    monkeypatch.setattr(bootstrap.subprocess, 'run', lambda *a, **k: None)
    started, stopped = [], []

    def start(name, cmd, cwd, env, url, **options):
        if name == 'panel':
            assert url == 'http://127.0.0.1:8081/healthz'
            assert env['KOMA_KERNEL'] == 'amd:gpu' and env['KOMA_RUNTIME_PROVIDER'] == 'amd'
        started.append(name)
        return name

    def verify(url, key, **options):
        assert started == ['comfy', 'gateway']
        assert not (tmp_path / 'node.json').exists() and not (tmp_path / 'node.token').exists()
        assert url == 'http://127.0.0.1:8000' and key == bootstrap.access_for(tmp_path)['api_key']
        assert options['mode'] == 'image' and options['timeout'] == 1800
        if fail:
            raise RuntimeError('empty output')
        return {'ok': True, 'mode': 'image'}

    monkeypatch.setattr(verify_deployment, 'verify_gateway', verify)
    monkeypatch.setattr(start_services, 'start', start)
    monkeypatch.setattr(start_services, 'stop_process', stopped.append)
    (tmp_path / 'node.token').write_text('old token', encoding='utf-8')
    argv = ['--provider', 'amd', '--work', str(tmp_path), '--builtin-models', '--smoke-image']
    if panel:
        argv.append('--with-panel')
    if fail:
        with pytest.raises(RuntimeError, match='empty output'):
            bootstrap.main(argv)
        assert stopped == ['gateway', 'comfy']
        assert not (tmp_path / 'node.json').exists() and not (tmp_path / 'node.token').exists()
    else:
        bootstrap.main(argv)
        assert (tmp_path / 'node.json').exists() and (tmp_path / 'node.token').exists()
        assert ('panel' in started) is panel and not stopped
    state = json.loads((tmp_path / 'image-smoke.json').read_text(encoding='utf-8'))
    assert state['phase'] == ('failed' if fail else 'ready')
    assert bootstrap.access_for(tmp_path)['api_key'] not in capsys.readouterr().out


@pytest.mark.parametrize('provider', ['amd', 'modelscope', 'local', 'colab'])
def test_direct_panel_distinguishes_llm_from_comfy_and_does_not_manage_power(services, monkeypatch, provider):
    import asyncio
    from unittest.mock import Mock

    _, panel = services
    url = 'http://127.0.0.1:8000'
    monkeypatch.setitem(panel.CFG, 'runtime_provider', provider)
    monkeypatch.setitem(panel.CFG, 'force_url', url)
    monkeypatch.setattr(panel, 'COLAB_CONTROL', None)
    monkeypatch.setattr(panel, 'kaggle_status', lambda: pytest.fail('unexpected call to Kaggle'))
    observe = Mock()
    monkeypatch.setattr(panel.WORKFLOW_LIBRARY, 'observe', observe)
    state = {'status': 'ok', 'comfy_ready': False, 'llm_ready': True, 'loaded_llm': 'test-model', 'capabilities': ['llm']}
    monkeypatch.setattr(panel, 'health', lambda _: state)
    poll = panel.poll_colab if provider == 'colab' else panel.poll_direct_runtime
    poll()
    status = panel.api_status()
    assert status['runtime_provider'] == provider and not status['runtime_managed']
    assert status['phase'] == 'ready' and status['llm_ready'] and not status['comfy_proxy_available']
    assert status['loaded_llm'] == 'test-model'
    probe = panel.STUDIO.probe_primary(refresh=False)
    assert probe['provider'] == provider and 'Kaggle' not in probe['name']
    assert not probe['managed'] and probe['capabilities'] == ['llm']
    observe.assert_not_called()
    if provider != 'colab':
        assert not status['single_panel_switch'] and status['kaggle_url'] == ''
        assert asyncio.run(panel._handle_power('on')).status_code == 409
        assert asyncio.run(panel._handle_power('off')).status_code == 409
    state.update(llm_ready=False, comfy_ready=True, instance='instance-id', capabilities=['image', 'video'])
    monkeypatch.setenv('KOMA_VIDEO_MODEL', 'MiniMax H3')
    poll()
    assert panel.api_status()['comfy_proxy_available']
    if provider == 'amd':
        assert panel.api_status()['detail'] == 'MiniMax H3 视频已就绪'
    observe.assert_called_once_with(url, 'instance-id')
    monkeypatch.setattr(panel, 'health', lambda _: None)
    poll()
    assert panel.api_status()['phase'] != 'ready' and not panel.api_status()['llm_ready']


def test_specs_distinguish_ram_from_vram_and_reject_invalid_channels():
    assert len(CHANNELS) == 4
    assert channel_for('amd')['ram_gb'] == 55
    assert channel_for('amd')['vram_gb'] == 0
    assert channel_for('modelscope', 'amd')['backend'] == 'rocm'
    assert channel_for('modelscope', 'cpu')['vram_gb'] == 0
    with pytest.raises(ValueError):
        channel_for('amd', 'cpu')


@pytest.mark.parametrize('backend', ['cpu', 'cuda', 'rocm'])
def test_backend_detection_uses_torch_hip_and_device_memory(backend):
    hardware = bootstrap.detect_backend(backend, torch_stub(backend))
    assert hardware['backend'] == backend
    assert hardware['vram_gb'] == (0 if backend == 'cpu' else 31.5)


@pytest.mark.parametrize('expected,actual,available', [('rocm','cuda',True), ('cuda','rocm',True), ('rocm','rocm',False)])
def test_wrong_platform_image_fails_before_install(expected, actual, available):
    with pytest.raises(RuntimeError, match='PyTorch'):
        bootstrap.detect_backend(expected, torch_stub(actual, available))


@pytest.mark.parametrize('device_type,name,expected', [('cpu','cpu',0), ('cuda','AMD Radeon',24), ('cuda','NVIDIA',24)])
def test_gateway_health_does_not_report_cpu_ram_as_vram(services, monkeypatch, device_type, name, expected):
    import asyncio
    import httpx
    gateway, _ = services
    original = httpx.AsyncClient
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={'devices':[
        {'type':device_type, 'name':name, 'vram_total':24 * 1024**3, 'vram_free':16 * 1024**3}]}))
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **_: original(transport=transport))
    assert asyncio.run(gateway._comfy_gpu_info())['vram_total_gb'] == expected


def test_private_access_is_stable_and_corruption_is_not_silently_replaced(tmp_path):
    first = bootstrap.access_for(tmp_path)
    assert len(first['api_key']) >= 32
    assert bootstrap.access_for(tmp_path) == first
    if os.name == 'posix':
        assert (tmp_path / 'access.json').stat().st_mode & 0o777 == 0o600
    (tmp_path / 'access.json').write_text('{}')
    with pytest.raises(RuntimeError, match='access.json'):
        bootstrap.access_for(tmp_path)
    assert (tmp_path / 'access.json').read_text(encoding='utf-8') == '{}'


@pytest.mark.parametrize('builtin_models', [False, True])
@pytest.mark.parametrize('provider,instance,backend', [('modelscope','cpu','cpu'), ('modelscope','gpu','cuda'),
    ('modelscope','amd','rocm'), ('amd','gpu','rocm')])
def test_bootstrap_preserves_platform_torch_and_emits_private_connection(tmp_path, monkeypatch, capsys, provider, instance, backend, builtin_models):
    monkeypatch.setattr(sys, 'platform', 'linux')
    monkeypatch.setitem(sys.modules, 'torch', torch_stub(backend))
    probe = SimpleNamespace(connect_ex=lambda _: 1)
    class Probe:
        def __enter__(self): return probe
        def __exit__(self, *args): pass
    monkeypatch.setattr(bootstrap.socket, 'socket', lambda: Probe())
    monkeypatch.setattr(bootstrap.importlib.metadata, 'version', lambda _: '2.10.0+rocm7.2')
    setup, services = [], []
    monkeypatch.setattr(bootstrap.subprocess, 'run', lambda command, **kwargs: setup.append((command, kwargs)))
    monkeypatch.setattr(start_services, 'start', lambda *args, **kwargs: services.append((args, kwargs)))
    monkeypatch.delenv('KOMA_GITHUB_PROXY', raising=False)
    monkeypatch.delenv('HF_ENDPOINT', raising=False)
    monkeypatch.delenv('PIP_INDEX_URL', raising=False)
    monkeypatch.setattr(bootstrap, '_has_configured_pip_index', lambda env: False)
    bootstrap.main(['--provider', provider, '--instance-type', instance, '--work', str(tmp_path),
                    *(['--builtin-models'] if builtin_models else [])])
    receipt = json.loads((tmp_path / 'node.json').read_text(encoding='utf-8'))
    assert receipt['provider'] == provider and receipt['instance_type'] == instance
    assert receipt['vram_gb'] == (0 if backend == 'cpu' else 31.5)
    assert receipt['managed'] is False
    assert receipt['api_key'] == bootstrap.access_for(tmp_path)['api_key']
    assert receipt['api_key'] not in capsys.readouterr().out
    token_text = (tmp_path / 'node.token').read_text(encoding='utf-8').strip()
    assert token_text.startswith('koma-node://')
    assert token_text == bootstrap.encode_connection_token(receipt)
    env = setup[0][1]['env']
    assert env['PIP_CONSTRAINT'] == str(tmp_path / 'torch-constraints.txt')
    assert 'torch==2.10.0+rocm7.2' in (tmp_path / 'torch-constraints.txt').read_text(encoding='utf-8')
    assert env['KOMA_DEPLOY_PROFILE'] == ('image-lite' if builtin_models else 'video')
    assert env['KOMA_MODEL_SOURCE'] == ('huggingface' if builtin_models else 'kaggle')
    assert env['KOMA_DOWNLOAD_CONNECTIONS'] == '128'
    assert env['KOMA_GITHUB_PROXY'] == 'https://ghfast.top,https://gh-proxy.org'
    assert env['HF_ENDPOINT'] == 'https://hf-mirror.com'
    assert env['PIP_INDEX_URL'] == 'https://pypi.tuna.tsinghua.edu.cn/simple'
    assert env['GIT_HTTP_LOW_SPEED_LIMIT'] == '1024'
    assert env['GIT_HTTP_LOW_SPEED_TIME'] == '15'
    command = services[0][0][1]
    assert ('--cpu' in command) == (backend == 'cpu')
    assert ('--disable-dynamic-vram' in command) == (backend == 'rocm')
    assert services[0][1]['work'] == tmp_path
    assert services[1][0][3]['KOMA_ENABLE_JOBS'] == '1'
    assert services[1][0][3]['KOMA_API_KEY'] == receipt['api_key']
    if builtin_models:
        gateway_env = services[1][0][3]
        assert gateway_env['KOMA_UNET'] == 'moss_image_sft_int8_convrot.safetensors'
        assert gateway_env['KOMA_CLIP'] == 'qwen3.5_9b_int8_convrot.safetensors'
        assert gateway_env['KOMA_VAE'] == 'flux2-vae_small.safetensors'
        assert gateway_env['KOMA_TURBO_LORA'] == 'MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors'
        assert gateway_env['KOMA_DEFAULT_STEPS'] == '8'
        assert gateway_env['KOMA_DEFAULT_CFG'] == '1'


@pytest.mark.parametrize('panel_port, expected_port, connections', [(8081, 8189, 1), (8189, 8190, 64)])
def test_bootstrap_avoids_foreign_comfy_and_reserved_panel_port(tmp_path, monkeypatch, panel_port, expected_port, connections):
    class Probe:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def connect_ex(self, address): return 0 if address == ('127.0.0.1', 8188) else 1

    monkeypatch.setattr(sys, 'platform', 'linux')
    monkeypatch.setitem(sys.modules, 'torch', torch_stub())
    monkeypatch.setattr(bootstrap.socket, 'socket', Probe)
    setup, services = [], {}
    def run(command, **kwargs):
        setup.append(kwargs['env']['KOMA_DOWNLOAD_CONNECTIONS'])
    def start(name, cmd, cwd, env, url, **options):
        services[name] = (cmd, env, url)
    monkeypatch.setattr(bootstrap.subprocess, 'run', run)
    monkeypatch.setattr(start_services, 'start', start)
    bootstrap.main(['--provider', 'amd', '--work', str(tmp_path), '--builtin-models',
                    '--with-panel', '--panel-port', str(panel_port), '--download-connections', str(connections)])

    assert setup == [str(connections)]
    assert (tmp_path / 'comfy.port').read_text(encoding='ascii') == str(expected_port)
    cmd, _, health = services['comfy']
    assert cmd[cmd.index('--port') + 1] == str(expected_port)
    url = f'http://127.0.0.1:{expected_port}'
    assert health == url + '/system_stats'
    gateway_env = services['gateway'][1]
    assert gateway_env['COMFY_URL'] == gateway_env['COMFY_URLS'] == url
    assert services['panel'][2] == f'http://127.0.0.1:{panel_port}/healthz'


def test_bootstrap_can_explicitly_select_legacy_kaggle_models(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, 'platform', 'linux')
    monkeypatch.setitem(sys.modules, 'torch', torch_stub('rocm'))
    class Probe:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return None
        def connect_ex(self, _):
            return 1
    monkeypatch.setattr(bootstrap.socket, 'socket', lambda: Probe())
    monkeypatch.setattr(bootstrap.importlib.metadata, 'version', lambda _: '2.10.0+rocm7.2')
    setup, services = [], []
    monkeypatch.setattr(bootstrap.subprocess, 'run', lambda command, **kwargs: setup.append((command, kwargs)))
    monkeypatch.setattr(start_services, 'start', lambda *args, **kwargs: services.append((args, kwargs)))
    monkeypatch.delenv('KOMA_GITHUB_PROXY', raising=False)
    monkeypatch.delenv('HF_ENDPOINT', raising=False)
    monkeypatch.delenv('PIP_INDEX_URL', raising=False)
    monkeypatch.setattr(bootstrap, '_has_configured_pip_index', lambda env: False)
    bootstrap.main(['--provider', 'amd', '--instance-type', 'gpu', '--work', str(tmp_path),
                    '--builtin-models', '--model-source', 'kaggle'])
    assert setup[0][1]['env']['KOMA_MODEL_SOURCE'] == 'kaggle'
    assert services[1][0][3]['KOMA_UNET'] == 'Moss-大师pornmasterMoss_v1_int8_convrot.safetensors'


def test_startup_timeout_stops_owned_process_and_removes_pid(tmp_path, monkeypatch):
    process = SimpleNamespace(pid=4242, poll=lambda: None)
    stopped = []
    monkeypatch.setattr(start_services.subprocess, 'Popen', lambda *a, **k: process)
    monkeypatch.setattr(start_services, 'healthy', lambda _: False)
    monkeypatch.setattr(start_services.time, 'sleep', lambda _: None)
    monkeypatch.setattr(start_services, 'stop_process', stopped.append)
    with pytest.raises(RuntimeError, match='timed out'):
        start_services.start('gpu', ['fake'], tmp_path, {}, 'http://localhost', work=tmp_path)
    assert stopped == [process]
    assert not (tmp_path / 'gpu.pid').exists()


def test_tunnel_timeout_cleans_process_and_stale_receipt(tmp_path, monkeypatch):
    (tmp_path / 'cloudflared').write_bytes(b'fake')
    (tmp_path / 'tunnel.json').write_text('{"url":"https://stale.example"}')
    stopped = []
    process = SimpleNamespace(pid=4243, poll=lambda: None)
    monkeypatch.setattr(start_tunnel.shutil, 'which', lambda _: None)
    monkeypatch.setattr(start_tunnel.subprocess, 'Popen', lambda *a, **k: process)
    monkeypatch.setattr(start_tunnel.time, 'sleep', lambda _: None)
    monkeypatch.setattr(start_services, 'stop_process', stopped.append)
    with pytest.raises(RuntimeError, match='timed out'):
        start_tunnel.start_tunnel(tmp_path)
    assert stopped == [process]
    assert not (tmp_path / 'tunnel.json').exists()
    assert not (tmp_path / 'tunnel.pid').exists()


def test_rc_tunnel_auto_installs_from_amd_secret_installer_when_missing(tmp_path, monkeypatch):
    installer = tmp_path / 'install'
    installer.write_text('#!/bin/sh\necho installed\n', encoding='utf-8')
    installed_bin = tmp_path / 'rc-tunnel'
    calls = []
    monkeypatch.setattr(start_tunnel, 'RC_TUNNEL_INSTALLERS', (installer,))
    monkeypatch.setattr(start_tunnel, '_find_rc_tunnel', lambda: str(installed_bin) if installed_bin.exists() else None)
    def fake_run(cmd, output_path, **kwargs):
        calls.append(cmd)
        if str(installer) in cmd:
            installed_bin.write_text('#!/bin/sh\n', encoding='utf-8')
            return 0, 'installed rc-tunnel', None
        if cmd[1] == 'status':
            return 0, 'Status: inactive', None
        if cmd[1] == 'expose':
            return 0, 'Public URL: https://rc-auto99.radeon.firstdg.ai\nFRPC PID: 4321', None
        raise AssertionError(f'unexpected command {cmd}')
    monkeypatch.setattr(start_tunnel, '_run_rc_command', fake_run)
    assert start_tunnel.start_tunnel(tmp_path) is None
    assert str(installer) in calls[0]
    assert [c[1] for c in calls[1:]] == ['status', 'expose']
    assert json.loads((tmp_path / 'tunnel.json').read_text(encoding='utf-8'))['url'] == 'https://rc-auto99.radeon.firstdg.ai'


def test_rc_tunnel_reuses_active_port_8000_without_restarting(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(start_tunnel.shutil, 'which', lambda name: '/usr/local/bin/rc-tunnel' if name == 'rc-tunnel' else None)
    def fake_run(cmd, output_path, **kwargs):
        calls.append(cmd)
        assert cmd == ['/usr/local/bin/rc-tunnel', 'status']
        out = chr(10).join([
            '\x1b[32mStatus: active\x1b[0m',
            'Local port: 8000',
            'Public URL: \x1b[1mhttps://rc-abc123.radeon.firstdg.ai\x1b[0m',
            'FRPC PID: 9876',
        ])
        return 0, out, None
    monkeypatch.setattr(start_tunnel, '_run_rc_command', fake_run)
    handle = start_tunnel.start_tunnel(tmp_path)
    assert handle is None
    assert calls == [['/usr/local/bin/rc-tunnel', 'status']]
    receipt = json.loads((tmp_path / 'tunnel.json').read_text(encoding='utf-8'))
    assert receipt['url'] == 'https://rc-abc123.radeon.firstdg.ai'
    assert (tmp_path / 'tunnel.pid').read_text(encoding='utf-8') == '9876'


@pytest.mark.parametrize('code, status', [(0, 'Status: inactive'), (1, 'rc-tunnel: no active tunnel')])
def test_rc_tunnel_exposes_new_port_8000_and_records_frpc_pid(tmp_path, monkeypatch, code, status):
    calls = []
    monkeypatch.setattr(start_tunnel.shutil, 'which', lambda name: '/usr/local/bin/rc-tunnel' if name == 'rc-tunnel' else None)
    def fake_run(cmd, output_path, **kwargs):
        calls.append(cmd)
        if cmd[1] == 'status':
            return code, status, None
        if cmd[1] == 'expose':
            out = chr(10).join([
                'Tunnel started!',
                'URL: https://rc-new789.radeon.firstdg.ai',
                'FRPC PID: 5544',
            ])
            return 0, out, None
        raise AssertionError(f'unexpected command {cmd}')
    monkeypatch.setattr(start_tunnel, '_run_rc_command', fake_run)
    handle = start_tunnel.start_tunnel(tmp_path)
    assert handle is None
    assert calls == [
        ['/usr/local/bin/rc-tunnel', 'status'],
        ['/usr/local/bin/rc-tunnel', 'expose', '--port', '8000'],
    ]
    receipt = json.loads((tmp_path / 'tunnel.json').read_text(encoding='utf-8'))
    assert receipt['url'] == 'https://rc-new789.radeon.firstdg.ai'
    assert (tmp_path / 'tunnel.pid').read_text(encoding='utf-8') == '5544'


@pytest.mark.parametrize('code, status', [
    (0, 'Status: active\nLocal port: 8888\nPublic URL: https://rc-old.radeon.firstdg.ai'),
    (0, 'Status: active\nPublic URL: https://rc-old.radeon.firstdg.ai'),
    (0, 'Status: active\nLocal port: 8000'),
    (0, 'Status: active\nLocal port: 8000\nlocalhost:8888\nhttps://rc-old.radeon.firstdg.ai'),
    (0, 'Status: active\nLocal port: 8000\nhttps://rc-old.radeon.firstdg.ai\nhttps://rc-new.radeon.firstdg.ai'),
    (0, 'Status: inactive\nStatus: active\nLocal port: 8000\nhttps://rc-old.radeon.firstdg.ai'),
    (0, 'Status: inactive\nPublic URL: https://rc-old.radeon.firstdg.ai'),
    (0, 'Status: active\nLocal port: 8000\nhttps://rc-old.radeon.firstdg.ai.invalid'),
    (1, 'Status: active\nLocal port: 8000\nhttps://rc-old.radeon.firstdg.ai'),
    (1, 'status unavailable'),
    (1, 'No tunnel status available'),
    (1, 'Not running as root'),
    (None, 'not running'),
])
def test_rc_tunnel_preserves_unconfirmed_or_foreign_tunnel(tmp_path, monkeypatch, code, status):
    calls = []
    monkeypatch.setattr(start_tunnel, '_ensure_rc_tunnel', lambda _: 'rc-tunnel')
    def fake_run(cmd, output_path, **kwargs):
        calls.append(cmd)
        return code, status, None
    monkeypatch.setattr(start_tunnel, '_run_rc_command', fake_run)
    receipt, pid = tmp_path / 'tunnel.json', tmp_path / 'tunnel.pid'
    receipt.write_text('existing')
    pid.write_text('1111')
    with pytest.raises(RuntimeError, match='rc-tunnel'):
        start_tunnel.start_tunnel(tmp_path)
    assert calls == [['rc-tunnel', 'status']]
    assert receipt.read_text() == 'existing' and pid.read_text() == '1111'


@pytest.mark.parametrize('code, output, status', [
    (1, 'already running', 'Status: active\nhttps://rc-race.radeon.firstdg.ai'),
    (0, 'already running: https://rc-race.radeon.firstdg.ai', 'Status: active\nLocal port: 8888'),
    (1, 'expose failed', 'Status: inactive'),
    (0, 'started', 'Status: active\nLocal port: 8888\nhttps://rc-race.radeon.firstdg.ai'),
    (None, 'timed out', 'Status: inactive'),
])
def test_rc_tunnel_never_resets_or_retries_ambiguous_expose(tmp_path, monkeypatch, code, output, status):
    calls = []
    monkeypatch.setattr(start_tunnel, '_ensure_rc_tunnel', lambda _: 'rc-tunnel')
    monkeypatch.setattr(start_tunnel.time, 'sleep', lambda _: None)
    def fake_run(cmd, output_path, **kwargs):
        calls.append(cmd[1])
        if cmd[1] == 'status':
            return 0, 'Status: inactive' if len(calls) == 1 else status, None
        assert cmd[1:] == ['expose', '--port', '8000']
        return code, output + ' private-diagnostic', None
    monkeypatch.setattr(start_tunnel, '_run_rc_command', fake_run)
    with pytest.raises(RuntimeError, match='rc-tunnel') as exc:
        start_tunnel.start_tunnel(tmp_path)
    assert 'private-diagnostic' not in str(exc.value)
    assert calls[:3] == ['status', 'expose', 'status'] and calls.count('expose') == 1
    assert not (tmp_path / 'tunnel.json').exists()


def test_rc_tunnel_accepts_delayed_port_confirmed_status(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(start_tunnel, '_ensure_rc_tunnel', lambda _: 'rc-tunnel')
    monkeypatch.setattr(start_tunnel.time, 'sleep', lambda _: None)
    def fake_run(cmd, output_path, **kwargs):
        calls.append(cmd[1])
        if cmd[1] == 'expose':
            return 0, 'starting', None
        assert cmd[1] == 'status'
        if len(calls) < 4:
            return 0, 'No active tunnel', None
        return 0, 'Status: online\n127.0.0.1:8000\nhttps://rc-new.radeon.firstdg.ai', None
    monkeypatch.setattr(start_tunnel, '_run_rc_command', fake_run)
    assert start_tunnel.start_tunnel(tmp_path) is None
    assert calls == ['status', 'expose', 'status', 'status']
    assert json.loads((tmp_path / 'tunnel.json').read_text())['url'] == 'https://rc-new.radeon.firstdg.ai'


def test_rc_tunnel_recovers_when_expose_reports_already_running(tmp_path, monkeypatch):
    calls = []
    status_calls = 0
    monkeypatch.setattr(start_tunnel.shutil, 'which', lambda name: '/usr/local/bin/rc-tunnel' if name == 'rc-tunnel' else None)
    def fake_run(cmd, output_path, **kwargs):
        nonlocal status_calls
        calls.append(cmd)
        if cmd[1] == 'status':
            status_calls += 1
            if status_calls == 1:
                return 1, 'not running', None
            return 0, 'Status: active\nLocal port: 8000\nPublic URL: https://rc-race.radeon.firstdg.ai\nFRPC PID: 7788', None
        if cmd[1] == 'expose':
            return 1, 'a tunnel process is already running with PID 7788; run rc-tunnel stop first', None
        raise AssertionError(f'unexpected command {cmd}')
    monkeypatch.setattr(start_tunnel, '_run_rc_command', fake_run)
    assert start_tunnel.start_tunnel(tmp_path) is None
    assert [c[1] for c in calls] == ['status', 'expose', 'status']
    assert json.loads((tmp_path / 'tunnel.json').read_text(encoding='utf-8'))['url'] == 'https://rc-race.radeon.firstdg.ai'
    assert (tmp_path / 'tunnel.pid').read_text(encoding='utf-8') == '7788'


def test_run_rc_command_does_not_hang_when_background_child_inherits_stdio(tmp_path):
    """Real subprocess regression test for the pipe-EOF deadlock caused by background frpc."""
    import time
    pid_file = tmp_path / 'child.pid'
    script = tmp_path / 'fake_rc_tunnel.py'
    script.write_text(
        'import subprocess, sys\n'
        'from pathlib import Path\n'
        f'child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])\n'
        f'Path({str(pid_file)!r}).write_text(str(child.pid))\n'
        'print("Public URL: https://rc-noblk.radeon.firstdg.ai", flush=True)\n'
        'print(f"FRPC PID: {child.pid}", flush=True)\n',
        encoding='utf-8',
    )
    started = time.monotonic()
    code, output, live_proc = start_tunnel._run_rc_command(
        [sys.executable, str(script)], tmp_path / 'tunnel.log', timeout=10.0, wait_for_url=True
    )
    elapsed = time.monotonic() - started
    try:
        assert code == 0
        assert live_proc is None
        assert elapsed < 4.0, f'_run_rc_command blocked on inherited grandchild stdio ({elapsed:.2f}s)'
        parsed = start_tunnel._parse_rc_tunnel_output(output)
        assert parsed['url'] == 'https://rc-noblk.radeon.firstdg.ai'
        assert parsed['pid'] == int(pid_file.read_text(encoding='utf-8'))
    finally:
        if pid_file.exists():
            try:
                os.kill(int(pid_file.read_text(encoding='utf-8')), 9 if os.name == 'posix' else 15)
            except OSError:
                pass


def test_run_rc_command_handles_foreground_process_printing_url(tmp_path):
    import time
    script = tmp_path / 'fake_fg_rc_tunnel.py'
    script.write_text(
        'import time\n'
        'print("Public URL: https://rc-fg123.radeon.firstdg.ai", flush=True)\n'
        'time.sleep(30)\n',
        encoding='utf-8',
    )
    started = time.monotonic()
    code, output, live_proc = start_tunnel._run_rc_command(
        [sys.executable, str(script)], tmp_path / 'fg-tunnel.log', timeout=10.0, wait_for_url=True
    )
    elapsed = time.monotonic() - started
    try:
        assert code == 0
        assert live_proc is not None and live_proc.poll() is None
        assert elapsed < 5.0
        assert start_tunnel._parse_rc_tunnel_output(output)['url'] == 'https://rc-fg123.radeon.firstdg.ai'
    finally:
        if live_proc is not None:
            start_services.stop_process(live_proc)


@pytest.mark.parametrize('saved_port', [None, 8189])
def test_bootstrap_reuses_healthy_managed_services_and_rejects_foreign_ports(tmp_path, monkeypatch, capsys, saved_port):
    monkeypatch.setattr(sys, 'platform', 'linux')
    monkeypatch.setitem(sys.modules, 'torch', torch_stub('rocm'))
    class BusyProbe:
        def __enter__(self): return SimpleNamespace(connect_ex=lambda _: 0)
        def __exit__(self, *args): pass
    monkeypatch.setattr(bootstrap.socket, 'socket', lambda: BusyProbe())
    monkeypatch.setattr(bootstrap.importlib.metadata, 'version', lambda _: '2.10.0+rocm7.2')

    # Unmanaged occupied port must still raise.
    with pytest.raises(RuntimeError, match='已占用'):
        bootstrap.main(['--provider', 'amd', '--instance-type', 'gpu', '--work', str(tmp_path)])

    # When our own managed comfy + gateway are alive and healthy, re-running succeeds without setup rerun.
    if saved_port:
        (tmp_path / 'comfy.port').write_text(str(saved_port), encoding='ascii')
    (tmp_path / 'comfy.pid').write_text(str(os.getpid()), encoding='utf-8')
    (tmp_path / 'gateway.pid').write_text(str(os.getpid()), encoding='utf-8')
    (tmp_path / 'access.json').write_text(json.dumps({'api_key': 'k' * 32}), encoding='utf-8')
    (tmp_path / 'setup-state.json').write_text(json.dumps({'status': 'ready'}), encoding='utf-8')
    expected_port = saved_port or 8188
    expected_health = {'http://127.0.0.1:8000/health', f'http://127.0.0.1:{expected_port}/system_stats'}
    monkeypatch.setattr(start_services, 'healthy', lambda url: url in expected_health)
    setup_calls = []
    monkeypatch.setattr(bootstrap.subprocess, 'run', lambda *a, **k: setup_calls.append(a))
    monkeypatch.setattr(start_services, 'start', lambda *a, **k: None)
    monkeypatch.setattr(start_tunnel, 'start_tunnel', lambda w: (w / 'tunnel.json').write_text(json.dumps({'url': 'https://rc-reused.radeon.firstdg.ai'})) and None)
    bootstrap.main(['--provider', 'amd', '--instance-type', 'gpu', '--work', str(tmp_path), '--tunnel', '--print-token'])
    assert setup_calls == []
    assert (tmp_path / 'comfy.port').read_text(encoding='ascii') == str(expected_port)
    out = capsys.readouterr().out
    assert 'koma-node://' in out
    assert json.loads((tmp_path / 'node.json').read_text(encoding='utf-8'))['url'] == 'https://rc-reused.radeon.firstdg.ai'
    monkeypatch.setattr(bootstrap, 'request_json', lambda *args: {'comfy_ready': True, 'unet': 'old-model'})
    with pytest.raises(RuntimeError, match='内置模型'):
        bootstrap.main(['--provider', 'amd', '--work', str(tmp_path), '--builtin-models'])
    assert not setup_calls and (tmp_path / 'node.token').exists()


@pytest.mark.parametrize('ui', [False, True])
def test_workflow_install_converts_ui_using_running_gateway(tmp_path, monkeypatch, ui):
    graph = {'1': {'class_type':'CLIPTextEncode', 'inputs':{'text':'hello'}}}
    path = tmp_path / 'workflow.json'
    path.write_text(json.dumps({'nodes':[], 'links':[]} if ui else graph))
    calls = []
    def request(url, key, body=None):
        calls.append((url, key, body))
        if url.endswith('/convert'):
            return {'bundle': {'format':'koma-workflow/v1', 'workflow':graph, 'sources':{}}}
        if body is None:
            return {'state':'ready'}
        assert body['workflow']['workflow'] == graph
        return {'state':'queued'}
    monkeypatch.setattr(bootstrap, 'request_json', request)
    bootstrap.install_workflow('http://localhost:8000', 'private-key', path)
    assert len(calls) == (3 if ui else 2)
    assert all(key == 'private-key' for _, key, _ in calls)


@pytest.mark.parametrize('backend', ['cpu', 'cuda', 'rocm'])
def test_llama_build_selects_gpu_backend_and_separate_cache(tmp_path, monkeypatch, backend):
    source = tmp_path / 'llama.cpp'
    (source / '.git').mkdir(parents=True)
    commands = []
    monkeypatch.delenv('KOMA_DRIVE_ROOT', raising=False)
    monkeypatch.setattr(start_llm.subprocess, 'run', lambda command, **_: commands.append(command))
    start_llm.install(tmp_path, backend=backend)
    cmake = next(command for command in commands if command[:2] == ['cmake', '-S'])
    assert '-DGGML_HIP=' + ('ON' if backend == 'rocm' else 'OFF') in cmake
    assert '-DGGML_CUDA=' + ('ON' if backend == 'cuda' else 'OFF') in cmake
    assert (source / '.koma-revision').read_text(encoding='utf-8').endswith('-' + backend)


def test_llama_clone_uses_github_proxy_only_when_configured(tmp_path, monkeypatch):
    commands = []
    monkeypatch.delenv('KOMA_DRIVE_ROOT', raising=False)
    monkeypatch.delenv('KOMA_GITHUB_PROXY', raising=False)
    def fake_run(command, **kwargs):
        commands.append(command)
        if command[:2] == ['git', 'clone']:
            (tmp_path / 'llama.cpp').mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(start_llm.subprocess, 'run', fake_run)
    start_llm.install(tmp_path, backend='cuda')
    clone_direct = next(c for c in commands if c[:2] == ['git', 'clone'])
    assert 'https://github.com/ggml-org/llama.cpp.git' in clone_direct

    commands.clear()
    work2 = tmp_path / 'domestic'
    def fake_run2(command, **kwargs):
        commands.append(command)
        if command[:2] == ['git', 'clone']:
            (work2 / 'llama.cpp').mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(start_llm.subprocess, 'run', fake_run2)
    start_llm.install(work2, backend='rocm', env={'KOMA_GITHUB_PROXY': 'https://gh-proxy.org'})
    clone_proxy = next(c for c in commands if c[:2] == ['git', 'clone'])
    assert 'https://gh-proxy.org/https://github.com/ggml-org/llama.cpp.git' in clone_proxy


def test_llama_clone_falls_back_to_direct_when_proxy_fails(tmp_path, monkeypatch):
    import subprocess
    clone_urls = []
    monkeypatch.delenv('KOMA_DRIVE_ROOT', raising=False)
    def fake_run(command, **kwargs):
        if command[:2] == ['git', 'clone']:
            clone_urls.append(command[4])
            if command[4].startswith(('https://ghfast.top/', 'https://gh-proxy.org/')):
                raise subprocess.CalledProcessError(128, command)
            (tmp_path / 'llama.cpp').mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(start_llm.subprocess, 'run', fake_run)
    start_llm.install(tmp_path, backend='rocm', env={'KOMA_GITHUB_PROXY': 'https://ghfast.top,https://gh-proxy.org'})
    assert clone_urls == [
        'https://ghfast.top/https://github.com/ggml-org/llama.cpp.git',
        'https://gh-proxy.org/https://github.com/ggml-org/llama.cpp.git',
        'https://github.com/ggml-org/llama.cpp.git',
    ]


def test_resolve_hf_repo_respects_hf_endpoint_when_source_omitted(monkeypatch):
    import asyncio
    import httpx
    import model_cache

    monkeypatch.setenv('HF_ENDPOINT', 'https://hf-mirror.com')
    monkeypatch.setattr(model_cache, 'public_https', lambda url: url)
    seen = []
    real_async_client = httpx.AsyncClient
    def fake_handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, json={'siblings': [{'rfilename': 'demo.gguf', 'size': 1234}]})
    monkeypatch.setattr(model_cache.httpx, 'AsyncClient', lambda **kw: real_async_client(transport=httpx.MockTransport(fake_handler), **kw))

    res_default = asyncio.run(model_cache.resolve_hf_repo('Qwen/Qwen3-8B-GGUF'))
    res_explicit_hf = asyncio.run(model_cache.resolve_hf_repo('Qwen/Qwen3-8B-GGUF', source='huggingface'))
    assert res_default['files'][0]['filename'] == 'demo.gguf'
    assert res_explicit_hf['files'][0]['filename'] == 'demo.gguf'
    assert seen == [
        'https://hf-mirror.com/api/models/Qwen/Qwen3-8B-GGUF?blobs=true',
        'https://huggingface.co/api/models/Qwen/Qwen3-8B-GGUF?blobs=true',
    ]


def test_start_llm_patch_qwen4_vocab_is_idempotent(tmp_path):
    vocab = tmp_path / 'src' / 'llama-vocab.cpp'
    vocab.parent.mkdir(parents=True)
    vocab.write_text(
        '        } else if (\n'
        '            tokenizer_pre == "qwen35") {\n'
        '            pre_type = LLAMA_VOCAB_PRE_TYPE_QWEN35;\n'
        '            clean_spaces = false;\n'
        '        } else if (\n',
        encoding='utf-8',
    )
    assert start_llm._patch_qwen4_vocab(tmp_path) is True
    assert 'tokenizer_pre == "qwen4"' in vocab.read_text(encoding='utf-8')
    assert 'ignore_merges = true;' in vocab.read_text(encoding='utf-8')
    assert start_llm._patch_qwen4_vocab(tmp_path) is False


def test_bootstrap_llm_only_skips_comfy_and_selects_free_llama_port(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, 'platform', 'linux')
    monkeypatch.setitem(sys.modules, 'torch', torch_stub('cpu'))
    fake_bin = tmp_path / 'llama-server'
    fake_bin.write_text('#!/bin/sh\n', encoding='utf-8')
    monkeypatch.setenv('KOMA_LLAMA_SERVER', str(fake_bin))
    monkeypatch.delenv('KOMA_LLAMA_PORT', raising=False)

    class Probe:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def connect_ex(self, addr):
            return 0 if addr[1] == 8090 else 1

    monkeypatch.setattr(bootstrap.socket, 'socket', lambda: Probe())
    monkeypatch.setattr(bootstrap.importlib.metadata, 'version', lambda _: '2.10.0')
    started = []
    monkeypatch.setattr(start_services, 'start', lambda name, cmd, cwd, env, url, **kw: started.append((name, env)))
    bootstrap.main(['--provider', 'modelscope', '--instance-type', 'cpu', '--llm-only', '--work', str(tmp_path), '--print-token'])
    assert [name for name, _ in started] == ['gateway']
    gw_env = started[0][1]
    assert gw_env['KOMA_LLM_ONLY'] == '1'
    assert gw_env['KOMA_LLAMA_PORT'] == '8091'
    assert gw_env['KOMA_LLAMA_SERVER'] == str(fake_bin)
    receipt = json.loads((tmp_path / 'node.json').read_text(encoding='utf-8'))
    assert receipt['capabilities'] == ['llm']
    assert 'koma-node://' in capsys.readouterr().out


def test_bootstrap_preserves_platform_pip_conf_index_url(tmp_path, monkeypatch):
    pip_conf = tmp_path / 'pip.conf'
    pip_conf.write_text('[global]\nindex-url = https://mirrors.cloud.aliyuncs.com/pypi/simple\n', encoding='utf-8')
    assert bootstrap._has_configured_pip_index({'PIP_CONFIG_FILE': str(pip_conf)}) is True

    monkeypatch.setattr(sys, 'platform', 'linux')
    monkeypatch.setitem(sys.modules, 'torch', torch_stub('cpu'))
    probe = SimpleNamespace(connect_ex=lambda _: 1)
    class Probe:
        def __enter__(self): return probe
        def __exit__(self, *args): pass
    monkeypatch.setattr(bootstrap.socket, 'socket', lambda: Probe())
    monkeypatch.setattr(bootstrap.importlib.metadata, 'version', lambda _: '2.10.0')
    setup = []
    monkeypatch.setattr(bootstrap.subprocess, 'run', lambda command, **kwargs: setup.append((command, kwargs)))
    monkeypatch.setattr(start_services, 'start', lambda *args, **kwargs: None)
    monkeypatch.setenv('PIP_CONFIG_FILE', str(pip_conf))
    monkeypatch.delenv('PIP_INDEX_URL', raising=False)
    bootstrap.main(['--provider', 'modelscope', '--instance-type', 'cpu', '--work', str(tmp_path / 'work')])
    assert 'PIP_INDEX_URL' not in setup[0][1]['env']
