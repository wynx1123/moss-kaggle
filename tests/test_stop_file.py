"""B2: 网关的停止文件必须写到 KOMA_STOP_FILE（运行时守护进程监视的路径），子服务随守护进程退出。"""
import importlib.util
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_regressions import services, KEY  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parents[1]
AUTH = {'Authorization': 'Bearer ' + KEY}


def _idle_gateway(gateway, monkeypatch):
    async def empty_queue():
        return 0
    monkeypatch.setattr(gateway, 'comfy_queue_size', empty_queue)
    gateway.ACTIVITY.mark_ready()
    gateway.ACTIVITY.last -= 10_000
    return TestClient(gateway.app, raise_server_exceptions=False)


def test_idle_shutdown_writes_configured_stop_file(services, monkeypatch, tmp_path):
    gateway, _ = services
    stop = tmp_path / 'colab' / 'koma-runtime' / 'STOP'      # 父目录不存在，和 Colab 上一样
    monkeypatch.setenv('KOMA_STOP_FILE', str(stop))
    response = _idle_gateway(gateway, monkeypatch).post('/shutdown-if-idle', json={'idle_seconds': 60}, headers=AUTH)
    assert response.status_code == 200, response.text
    assert response.json()['stopping'] is True and stop.is_file()
    assert gateway.ACTIVITY.accepting is False
    # 重试（例如上一次响应丢失）仍然成功，不会变成 500 循环
    again = TestClient(gateway.app, raise_server_exceptions=False).post(
        '/shutdown-if-idle', json={'idle_seconds': 60}, headers=AUTH)
    assert again.status_code == 200 and again.json()['stopping'] is True


def test_manual_shutdown_writes_configured_stop_file(services, monkeypatch, tmp_path):
    gateway, _ = services
    stop = tmp_path / 'kaggle' / 'koma-runtime' / 'STOP'
    monkeypatch.setenv('KOMA_STOP_FILE', str(stop))
    response = TestClient(gateway.app, raise_server_exceptions=False).post('/shutdown', headers=AUTH)
    assert response.status_code == 200, response.text
    assert stop.is_file() and gateway.ACTIVITY.accepting is False


def test_cloudflare_runtime_watches_the_stop_file_it_gives_the_gateway():
    source = (ROOT / 'cloudflare/runtime-bootstrap/main.py').read_text(encoding='utf-8')
    assert "KOMA_STOP_FILE=str(work / 'STOP')" in source
    assert "(work / 'STOP').exists()" in source
    gateway = (ROOT / 'koma_api.py').read_text(encoding='utf-8')
    assert not re.search(r"Path\(['\"]/kaggle/working/STOP['\"]\)", gateway), '停止文件路径不能写死'


def _runtime_main():
    specification = importlib.util.spec_from_file_location('koma_runtime_main_test', ROOT / 'cloudflare/runtime-bootstrap/main.py')
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


def _alive(pid):
    try:
        state = Path(f'/proc/{pid}/stat').read_text().split(')')[-1].split()[0]
    except FileNotFoundError:
        return False
    return state != 'Z'


@pytest.mark.skipif(not hasattr(os, 'killpg') or not Path('/proc').is_dir(), reason='needs POSIX process groups')
def test_runtime_exit_stops_service_process_groups(monkeypatch):
    main = _runtime_main()
    # 和 start() 一样以新会话启动；服务再派生一个子进程（类似 ComfyUI / uvicorn 的工作进程）
    service = subprocess.Popen([sys.executable, '-c', 'import subprocess,sys,time;'
                                'p=subprocess.Popen([sys.executable,"-c","import time;time.sleep(60)"]);'
                                'print(p.pid,flush=True);time.sleep(60)'],
                               stdout=subprocess.PIPE, text=True, start_new_session=True)
    child = int(service.stdout.readline())
    finished = subprocess.Popen([sys.executable, '-c', 'pass'], start_new_session=True)
    finished.wait()
    monkeypatch.setattr(main, 'PROCESSES', [finished, service])
    exits = []
    main.exit_runtime(0, _exit=exits.append)
    deadline = time.monotonic() + 5
    while _alive(child) and time.monotonic() < deadline:
        time.sleep(0.05)
    try:
        assert exits == [0]
        assert service.poll() is not None
        assert not _alive(child), '服务派生的子进程也必须结束'
    finally:
        for pid in (service.pid, child):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        service.stdout.close()
