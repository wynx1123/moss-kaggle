"""Exercise real HTTP between mock ComfyUI, the gateway and the control panel."""
import io
import os
import pathlib
import socket
import subprocess
import sys
import time
import zipfile

import requests

ROOT = pathlib.Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_real_http_stack(tmp_path):
    comfy_port, gateway_port, panel_port = free_port(), free_port(), free_port()
    gateway_url = f"http://127.0.0.1:{gateway_port}"
    panel_url = f"http://127.0.0.1:{panel_port}"
    common = {k: v for k, v in os.environ.items() if not k.startswith("MOSS_")}
    common.update(PYTHONPATH=os.pathsep.join([str(ROOT), str(ROOT / "tests")]), PYTHONUTF8="1", PYTHONUNBUFFERED="1",
                  MOSS_KERNEL="test/live-stack", KAGGLE_CONFIG_DIR=str(tmp_path / "empty-kaggle"))
    gateway_env = {**common, "MOSS_API_KEY": "live-test-gateway-key",
                   "COMFY_URL": f"http://127.0.0.1:{comfy_port}",
                   "MOSS_OUT_DIR": str(tmp_path / "out"), "MOSS_WF_DIR": str(tmp_path / "wf")}
    panel_env = {**common, "MOSS_API_KEY": "live-test-client-key", "MOSS_GATEWAY_KEY": "live-test-gateway-key",
                 "MOSS_PANEL_PASSWORD": "live-test-password", "MOSS_SECRET": "live-test-secret",
                 "MOSS_FORCE_URL": gateway_url, "MOSS_BASE_PATH": "/moss",
                 "MOSS_WORKFLOW_LIBRARY": str(tmp_path / "library.json"),
                 "MOSS_IMAGE_CACHE": str(tmp_path / "images"),
                 "MOSS_GALLERY_DB": str(tmp_path / "gallery.sqlite3")}
    processes, logs = [], []
    def launch(args, env, name):
        log = (tmp_path / (name + ".log")).open("wb")
        logs.append(log)
        processes.append(subprocess.Popen([sys.executable, *args], cwd=tmp_path, env=env,
                         stdout=log, stderr=subprocess.STDOUT,
                         creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0))
    def wait_ready(url):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            assert all(p.poll() is None for p in processes), "test service exited"
            try:
                response = requests.get(url, timeout=1)
                if response.status_code == 200:
                    return
            except requests.RequestException:
                pass
            time.sleep(0.05)
        raise AssertionError("test service did not start")
    try:
        launch(["-c", f"from support.mock_comfy import H, HTTPServer; HTTPServer(('127.0.0.1',{comfy_port}),H).serve_forever()"], common, "comfy")
        wait_ready(f"http://127.0.0.1:{comfy_port}/system_stats")
        launch(["-m", "uvicorn", "moss_api:app", "--host", "127.0.0.1", "--port", str(gateway_port)], gateway_env, "gateway")
        wait_ready(gateway_url + "/health")
        launch(["-m", "uvicorn", "panel.panel:app", "--host", "127.0.0.1", "--port", str(panel_port)], panel_env, "panel")
        wait_ready(panel_url + "/healthz")
        with requests.Session() as session:
            login = session.post(panel_url + "/login", data={"password": "live-test-password"},
                                 allow_redirects=False, timeout=3)
            assert login.status_code == 302 and login.headers["location"] == "/moss/"
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                status = session.get(panel_url + "/api/status", timeout=3).json()
                if status["url"] == gateway_url:
                    break
                time.sleep(0.05)
            else:
                raise AssertionError("control panel did not authenticate upstream")
            assert session.get(panel_url + "/api/up/workflow", timeout=3).status_code == 200
            graph = {"1": {"class_type": "LoraLoaderModelOnly", "inputs": {"lora_name": "mock-style.safetensors"}},
                     "2": {"class_type": "SaveImage", "inputs": {"filename_prefix": "test"}}}
            uploaded = session.post(panel_url + "/api/workflows", json={"name": "portable", "workflow": graph}, timeout=5)
            assert uploaded.status_code == 200 and uploaded.json()["report"]["ok"]
            assert session.post(panel_url + "/api/workflows/use", json={"name": "portable"}, timeout=5).status_code == 200
            exported = session.get(panel_url + "/api/workflows/export/portable", timeout=3).json()
            assert exported["workflow"] == graph
            # Emulate a Kaggle restart losing its ephemeral workflow selection/files.
            requests.post(gateway_url + "/workflow/off", json={}, headers={"Authorization": "Bearer live-test-gateway-key"}, timeout=3)
            (tmp_path / "wf/portable.json").unlink()
            # Force a fresh panel synchronization without starting a real Kaggle instance.
            sources = {"models": {"loras/mock-style.safetensors": "https://example.com/model"}, "nodes": {}}
            session.post(panel_url + "/api/workflows/sources", json={"name": "portable", "sources": sources}, timeout=5)
            restored = session.post(panel_url + "/api/generate", json={"prompt": "using restored workflow"}, timeout=10)
            assert restored.status_code == 200
            assert (tmp_path / "wf/portable.json").exists()
            requests.post(gateway_url + "/workflow/off", json={}, headers={"Authorization": "Bearer live-test-gateway-key"}, timeout=3)
            (tmp_path / "wf/portable.json").unlink()
            assert session.post(panel_url + "/api/generate", json={"prompt": "same URL restart"}, timeout=10).status_code == 200
            assert (tmp_path / "wf/portable.json").exists()
            assert session.post(panel_url + "/api/workflows/off", json={}, timeout=5).status_code == 200
        assert requests.post(gateway_url + "/v1/images/generations", json={"prompt": "x"}, timeout=3).status_code == 401
        result = requests.post(panel_url + "/api/generate", json={"prompt": "test prompt", "seed": 0},
                               headers={"Authorization": "Bearer live-test-client-key"}, timeout=10)
        assert result.status_code == 200, result.text
        image_url = result.json()["data"][0]["url"]
        assert image_url.startswith(panel_url + '/moss/files/')
        # Production nginx removes /moss before forwarding to the bare panel.
        direct_url = panel_url + image_url.removeprefix(panel_url + '/moss')
        image = requests.get(direct_url, headers={"Authorization": "Bearer live-test-client-key"}, timeout=3)
        assert image.status_code == 200 and image.content.startswith(b"\x89PNG\r\n\x1a\n")
        assert image.headers['cache-control'].startswith('private,')
        assert (tmp_path / 'images' / direct_url.rsplit('/', 1)[-1]).read_bytes() == image.content
        workflow = __import__("json").loads((tmp_path / "last_workflow.json").read_text(encoding="utf-8"))
        assert workflow["prompt"]["7"]["inputs"]["seed"] == 0
        client_headers = {"Authorization": "Bearer live-test-client-key"}
        models = requests.get(panel_url + "/v1/models", headers=client_headers, timeout=3)
        assert models.status_code == 200 and models.json()["object"] == "list"
        standard = requests.post(panel_url + "/v1/images/generations",
                                 json={"prompt": "SDK-shaped request", "n": 2, "seed": "18446744073709551614",
                                       "response_format": "b64_json"}, headers=client_headers, timeout=10)
        assert standard.status_code == 200 and "b64_json" in standard.json()["data"][0]
        assert standard.json()["data"][1]["seed"] == "18446744073709551615"
        nai = requests.post(panel_url + "/ai/generate-image", json={"input": "x", "parameters": {"n_samples": 2}},
                            headers=client_headers, timeout=10)
        assert nai.status_code == 200
        with zipfile.ZipFile(io.BytesIO(nai.content)) as archive:
            assert archive.namelist() == ["image_0.png", "image_1.png"]
        nai_json = requests.post(panel_url + "/ai/generate-image", json={"input": "x"},
                                 headers={**client_headers, "Accept": "application/json"}, timeout=10)
        assert nai_json.status_code == 201 and nai_json.json()["images"][0]["image"]
        with requests.post(panel_url + "/ai/generate-image-stream", json={"input": "x", "parameters": {"stream": "sse"}},
                           headers=client_headers, stream=True, timeout=10) as stream:
            assert stream.headers["content-type"].startswith("text/event-stream")
            lines = list(stream.iter_lines())
            assert b"event: final" in lines
            final = __import__("json").loads(next(line[6:] for line in lines if line.startswith(b"data: ")))
            assert __import__("base64").b64decode(final["image"]).startswith(b"\x89PNG\r\n\x1a\n")
    finally:
        for process in reversed(processes):
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        for log in logs:
            log.close()
