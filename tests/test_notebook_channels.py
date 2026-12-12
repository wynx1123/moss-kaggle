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
    assert (tmp_path / 'access.json').read_text() == '{}'


@pytest.mark.parametrize('provider,instance,backend', [('modelscope','cpu','cpu'), ('modelscope','gpu','cuda'),
    ('modelscope','amd','rocm'), ('amd','gpu','rocm')])
def test_bootstrap_preserves_platform_torch_and_emits_private_connection(tmp_path, monkeypatch, capsys, provider, instance, backend):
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
    bootstrap.main(['--provider', provider, '--instance-type', instance, '--work', str(tmp_path)])
    receipt = json.loads((tmp_path / 'node.json').read_text())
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
    assert 'torch==2.10.0+rocm7.2' in (tmp_path / 'torch-constraints.txt').read_text()
    assert env['KOMA_DEPLOY_PROFILE'] == 'video'
    assert env['KOMA_GITHUB_PROXY'] == 'https://ghfast.top,https://gh-proxy.org'
    assert env['HF_ENDPOINT'] == 'https://hf-mirror.com'
    assert env['PIP_INDEX_URL'] == 'https://pypi.tuna.tsinghua.edu.cn/simple'
    assert env['GIT_HTTP_LOW_SPEED_LIMIT'] == '1024'
    assert env['GIT_HTTP_LOW_SPEED_TIME'] == '15'
    command = services[0][0][1]
    assert ('--cpu' in command) == (backend == 'cpu')
    assert services[0][1]['work'] == tmp_path
    assert services[1][0][3]['KOMA_ENABLE_JOBS'] == '1'
    assert services[1][0][3]['KOMA_API_KEY'] == receipt['api_key']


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


def test_rc_tunnel_exposes_new_port_8000_and_records_frpc_pid(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(start_tunnel.shutil, 'which', lambda name: '/usr/local/bin/rc-tunnel' if name == 'rc-tunnel' else None)
    def fake_run(cmd, output_path, **kwargs):
        calls.append(cmd)
        if cmd[1] == 'status':
            return 0, 'Status: inactive', None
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


def test_rc_tunnel_stops_wrong_port_before_exposing_8000(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(start_tunnel.shutil, 'which', lambda name: '/usr/local/bin/rc-tunnel' if name == 'rc-tunnel' else None)
    def fake_run(cmd, output_path, **kwargs):
        calls.append(cmd)
        if cmd[1] == 'status':
            out = chr(10).join([
                'Status: active',
                'Local port: 8888',
                'Public URL: https://rc-old.radeon.firstdg.ai',
                'FRPC PID: 1111',
            ])
            return 0, out, None
        if cmd[1] == 'stop':
            return 0, 'Stopped', None
        if cmd[1] == 'expose':
            return 0, 'Exposed: https://rc-8000.radeon.firstdg.ai (FRPC PID: 2222)', None
        raise AssertionError(f'unexpected command {cmd}')
    monkeypatch.setattr(start_tunnel, '_run_rc_command', fake_run)
    assert start_tunnel.start_tunnel(tmp_path) is None
    assert [c[1] for c in calls] == ['status', 'stop', 'expose']
    assert json.loads((tmp_path / 'tunnel.json').read_text(encoding='utf-8'))['url'] == 'https://rc-8000.radeon.firstdg.ai'
    assert (tmp_path / 'tunnel.pid').read_text(encoding='utf-8') == '2222'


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


def test_bootstrap_reuses_healthy_managed_services_and_rejects_foreign_ports(tmp_path, monkeypatch, capsys):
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
    (tmp_path / 'comfy.pid').write_text(str(os.getpid()), encoding='utf-8')
    (tmp_path / 'gateway.pid').write_text(str(os.getpid()), encoding='utf-8')
    (tmp_path / 'access.json').write_text(json.dumps({'api_key': 'k' * 32}), encoding='utf-8')
    (tmp_path / 'setup-state.json').write_text(json.dumps({'status': 'ready'}), encoding='utf-8')
    monkeypatch.setattr(start_services, 'healthy', lambda _: True)
    setup_calls = []
    monkeypatch.setattr(bootstrap.subprocess, 'run', lambda *a, **k: setup_calls.append(a))
    monkeypatch.setattr(start_services, 'start', lambda *a, **k: None)
    monkeypatch.setattr(start_tunnel, 'start_tunnel', lambda w: (w / 'tunnel.json').write_text(json.dumps({'url': 'https://rc-reused.radeon.firstdg.ai'})) and None)
    bootstrap.main(['--provider', 'amd', '--instance-type', 'gpu', '--work', str(tmp_path), '--tunnel', '--print-token'])
    assert setup_calls == []
    out = capsys.readouterr().out
    assert 'koma-node://' in out
    assert json.loads((tmp_path / 'node.json').read_text())['url'] == 'https://rc-reused.radeon.firstdg.ai'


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
    assert (source / '.koma-revision').read_text().endswith('-' + backend)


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
