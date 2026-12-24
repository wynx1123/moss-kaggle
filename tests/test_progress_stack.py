"""Verify incremental SSE over actual HTTP/WS sockets through the entire local stack."""
import json
import os
import pathlib
import subprocess
import sys
import time

import requests

from test_live_stack import free_port

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_real_websocket_progress_reaches_panel_before_result(tmp_path, monkeypatch):
    monkeypatch.setenv('NO_PROXY', '127.0.0.1,localhost')
    monkeypatch.setenv('no_proxy', '127.0.0.1,localhost')
    ports = [free_port() for _ in range(3)]
    comfy, gateway, panel = [f'http://127.0.0.1:{p}' for p in ports]
    common = {k: v for k, v in os.environ.items() if not k.startswith('KOMA_')}
    common.update(PYTHONPATH=os.pathsep.join([str(ROOT), str(ROOT / 'tests')]), PYTHONUTF8='1',
                  KOMA_KERNEL='test/progress', KAGGLE_CONFIG_DIR=str(tmp_path / 'empty'),
                  KOMA_POWER_STATE_FILE=str(tmp_path / 'power.json'))
    configs = [
        ('comfy_progress_fixture:app', common, '/system_stats'),
        ('koma_api:app', {**common, 'KOMA_API_KEY': 'stream-gateway', 'COMFY_URL': comfy,
         'KOMA_OUT_DIR': str(tmp_path / 'out'), 'KOMA_WF_DIR': str(tmp_path / 'wf')}, '/health'),
        ('panel.panel:app', {**common, 'KOMA_API_KEY': 'stream-client', 'KOMA_GATEWAY_KEY': 'stream-gateway',
         'KOMA_PANEL_PASSWORD': 'stream-password', 'KOMA_SECRET': 'stream-secret', 'KOMA_FORCE_URL': gateway,
         'KOMA_WORKFLOW_LIBRARY': str(tmp_path / 'library.json'),
         'KOMA_IMAGE_CACHE': str(tmp_path / 'images'),
         'KOMA_GALLERY_DB': str(tmp_path / 'gallery.sqlite3')}, '/healthz')]
    processes, logs = [], []
    try:
        for i, (module, env, health) in enumerate(configs):
            log = (tmp_path / f'service{i}.log').open('wb'); logs.append(log)
            processes.append(subprocess.Popen([sys.executable, '-m', 'uvicorn', module, '--host', '127.0.0.1',
                '--port', str(ports[i])], cwd=tmp_path, env=env, stdout=log, stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0))
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                assert all(p.poll() is None for p in processes), [p.read_text(errors='replace') for p in tmp_path.glob('*.log')]
                try:
                    if requests.get([comfy, gateway, panel][i] + health, timeout=5).status_code == 200: break
                except requests.RequestException: pass
                time.sleep(.05)
            else: raise AssertionError(f'{module} did not respond at {health}: {(tmp_path / f"service{i}.log").read_text(errors="replace")}')
        with requests.Session() as session:
            session.post(panel + '/login', data={'password': 'stream-password'}, timeout=3)
            deadline = time.monotonic() + 10
            while session.get(panel + '/api/status', timeout=3).json().get('url') != gateway:
                assert time.monotonic() < deadline
                time.sleep(.05)
        samples, transports, phases = [], [], []
        with requests.post(panel + '/api/generate-stream', json={'prompt': 'actual protocol events', 'steps': 8},
                           headers={'Authorization': 'Bearer stream-client'}, stream=True, timeout=10) as response:
            assert response.status_code == 200 and response.headers['x-accel-buffering'] == 'no'
            kind, final = None, None
            for line in response.iter_lines(chunk_size=1, decode_unicode=True):
                if line.startswith('event: '): kind = line[7:]
                if not line.startswith('data: '): continue
                packet = json.loads(line[6:])
                if kind == 'progress':
                    phases.append(packet.get('phase')); transports.append(packet.get('transport'))
                    if packet.get('current') is not None: samples.append(packet['current'])
                    if packet.get('current') == 3:
                        state = requests.get(comfy + '/test/state', timeout=2).json()
                        assert not state['complete'], 'Progress was buffered until completion'
                        assert time.time() - state['sent_step_at'] < 1, 'Progress delivery is too slow'
                        assert packet['total'] == 8 and packet['percent'] == 37.5
                if kind == 'error': raise AssertionError(packet)
                if kind == 'final': final = packet
            assert final and final['data'][0]['url'].startswith(panel + '/files/')
            image = requests.get(final['data'][0]['url'], headers={'Authorization': 'Bearer stream-client'}, timeout=2)
            assert image.status_code == 200 and image.content.startswith(b'\x89PNG')
            assert image.headers['cache-control'].startswith('private,')
            assert (tmp_path / 'images' / final['data'][0]['url'].rsplit('/', 1)[-1]).read_bytes() == image.content
        assert 3 in samples and 99 not in samples
        assert 'reconnecting' in transports and transports.count('connected') >= 2
        assert 'decoding' in phases
        assert requests.get(comfy + '/test/state', timeout=2).json()['posts'] == 1
    finally:
        for process in reversed(processes):
            process.terminate()
            try: process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill(); process.wait(timeout=5)
        for log in logs: log.close()
