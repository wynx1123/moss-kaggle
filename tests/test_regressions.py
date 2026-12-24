"""Offline regressions for the project review; no GPU or external services required."""
from __future__ import annotations

import asyncio
import collections
import hashlib
import importlib
import io
import json
import pathlib
import subprocess
import sys
import threading
import urllib.error
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from download_utils import download
from koma_security import identity_proof, sign_discovery, verify_discovery, verify_identity
from panel.deploy_config import prepare, read_environment
from panel.fix_koma_buffering import apply_config, configure_buffering

ROOT = pathlib.Path(__file__).resolve().parents[1]
KEY = "regression-gateway-key"
KERNEL = "test/moss-kernel"
INSTANCE = "a" * 32


class Reply(io.BytesIO):
    def __init__(self, content=b"", status=200, headers=None):
        super().__init__(content)
        self.status = status
        self.headers = headers or {}


@pytest.fixture
def services(tmp_path, monkeypatch):
    monkeypatch.setenv("KOMA_API_KEY", KEY)
    monkeypatch.setenv("KOMA_GATEWAY_KEY", KEY)
    monkeypatch.setenv("KOMA_PANEL_PASSWORD", "regression-password")
    monkeypatch.setenv("KOMA_SECRET", "regression-secret")
    monkeypatch.setenv("KOMA_OUT_DIR", str(tmp_path / "out"))
    monkeypatch.setenv("KOMA_WF_DIR", str(tmp_path / "wf"))
    monkeypatch.setenv("KOMA_GALLERY_DB", str(tmp_path / "gallery.sqlite3"))
    monkeypatch.setenv("ARTIST_LIBRARY_DB", str(tmp_path / "artists.sqlite3"))
    monkeypatch.setenv("KOMA_IMAGE_CACHE", str(tmp_path / "images"))
    monkeypatch.setenv("KOMA_KERNEL", KERNEL)
    monkeypatch.setenv("KOMA_INSTANCE_ID", INSTANCE)
    # Never touch the real /kaggle/working/STOP; the parent is created on demand.
    monkeypatch.setenv("KOMA_STOP_FILE", str(tmp_path / "runtime" / "STOP"))
    gateway = importlib.import_module("koma_api")
    with patch("threading.Thread.start"):
        panel = importlib.import_module("panel.panel")
    for field, name in (("OUT_DIR", "out"), ("WF_DIR", "wf")):
        directory = tmp_path / name
        directory.mkdir(exist_ok=True)
        monkeypatch.setattr(gateway, field, directory)
    monkeypatch.setattr(gateway, "WF_ACTIVE", gateway.WF_DIR / "_active.txt")
    monkeypatch.setattr(gateway, "GPU_LOCK", asyncio.Semaphore(1))
    monkeypatch.setattr(gateway.ACTIVITY, 'accepting', True)
    monkeypatch.setattr(gateway.ACTIVITY, 'pending', 0)
    monkeypatch.setattr(gateway.ACTIVITY, 'ready', False)
    monkeypatch.setattr(panel, 'fetch_activity', lambda url: None)
    monkeypatch.setattr(gateway, "API_KEY", KEY)
    monkeypatch.setattr(panel, "GATEWAY_KEY", KEY)
    monkeypatch.setattr(panel, "KOMA_API_KEY", "client-key")
    monkeypatch.setattr(panel, "PUSH_RUNNING", False)
    monkeypatch.setattr(panel, "PUSH_OLD_URL", None)
    monkeypatch.setattr(panel, "PUSH_CANCEL", threading.Event())
    from koma_power import PowerStore
    monkeypatch.setattr(panel, 'POWER', PowerStore(tmp_path / 'power.json', KERNEL))
    from panel.workflow_library import WorkflowLibrary
    monkeypatch.setattr(panel, "WORKFLOW_LIBRARY", WorkflowLibrary(tmp_path / "library.json", lambda *a: {"names": []}))
    from panel.artist_library import ArtistLibrary
    from panel.gallery_library import GalleryLibrary
    from panel.image_cache import ImageCache
    from panel.queue_store import QueueStore
    monkeypatch.setattr(panel, "ARTIST_LIBRARY", ArtistLibrary(tmp_path / "artists.sqlite3"))
    monkeypatch.setattr(panel, "GALLERY_LIBRARY", GalleryLibrary(tmp_path / "gallery.sqlite3"))
    monkeypatch.setattr(panel, "IMAGE_CACHE", ImageCache(tmp_path / "images"))
    monkeypatch.setattr(panel, "QUEUE_STORE", QueueStore(tmp_path / "queue.sqlite3"))
    monkeypatch.setitem(panel.CFG, "kernel", KERNEL)
    monkeypatch.setitem(panel.CFG, "force_url", "")
    monkeypatch.setitem(panel.CFG, "runtime_provider", "kaggle")
    # The poller's background recent-results import starts real threads; tests
    # that exercise it reset this marker themselves.
    monkeypatch.setattr(panel, "RECENT_SYNC", {"at": 0.0, "running": True})
    monkeypatch.setattr(panel, "RECENT_IMPORTED", collections.OrderedDict())
    monkeypatch.setattr(gateway, "RECENT_RESULTS", collections.deque(maxlen=gateway.RECENT_RESULTS_LIMIT))
    monkeypatch.setattr(panel, "STATE", {"phase": "off", "kaggle": "RUNNING", "url": None,
        "detail": "", "since": 0, "push_at": 0, "last_error": "", "steps": 8})
    return gateway, panel


def test_gateway_requires_key_at_startup(tmp_path, monkeypatch):
    import os
    env = dict(os.environ)
    env.pop("KOMA_API_KEY", None)
    env.update(KOMA_OUT_DIR=str(tmp_path / "out"), KOMA_WF_DIR=str(tmp_path / "wf"))
    result = subprocess.run([sys.executable, "-c", "import koma_api"], cwd=ROOT, env=env,
                            capture_output=True, text=True, timeout=20)
    assert result.returncode != 0
    assert "KOMA_API_KEY is required" in result.stderr


@pytest.mark.parametrize("method,path,body", [
    ("POST", "/v1/images/generations", {"prompt": "x"}),
    ("POST", "/ai/generate-image", {"input": "x"}),
    ("POST", "/ai/generate-image-stream", {"input": "x"}),
    ("POST", "/shutdown", {}), ("POST", "/workflow/use", {"name": "saved"}),
    ("POST", "/workflow/off", {}), ("POST", "/workflow/check", {}),
    ("POST", "/workflow", {}), ("DELETE", "/workflow/saved", None),
    ("POST", "/warmup", {}), ("GET", "/stats", None), ("GET", "/workflow", None),
])
def test_compute_and_management_reject_anonymous(services, method, path, body):
    gateway, _ = services
    client = TestClient(gateway.app)
    assert client.request(method, path, json=body).status_code == 401


def test_authenticated_workflow_use_and_private_image(services, monkeypatch):
    gateway, _ = services
    client = TestClient(gateway.app)
    headers = {"Authorization": "Bearer " + KEY}
    async def ready(bundle):
        return {"ok": True, "verified": True}
    monkeypatch.setattr(gateway, "workflow_report", ready)
    wf = {"1": {"class_type": "SaveImage", "inputs": {}}}
    assert client.post("/workflow", json={"name": "saved", "workflow": wf, "use": False}, headers=headers).status_code == 200
    assert client.post("/workflow/use", json={"name": "saved"}, headers=headers).status_code == 200
    assert gateway.active_workflow_name() == "saved"
    name = "koma_123_12345678.png"
    (gateway.OUT_DIR / name).write_bytes(b"png")
    assert client.get("/files/" + name).status_code == 401
    assert client.get("/files/" + name, headers=headers).content == b"png"
    assert client.get("/files/sample.png", headers=headers).status_code == 404


@pytest.mark.parametrize("body", [
    {"prompt": "x", "n": "invalid"}, {"prompt": ["x"]}, {"prompt": " "}, [],
    {"prompt": "x", "n": 5}, {"prompt": "x", "n": True},
    {"prompt": "x", "steps": 0}, {"prompt": "x", "steps": 1000000000},
    {"prompt": "x", "size": "1000000x1000000"}, {"prompt": "x", "size": "2048x2048"},
    {"prompt": "x", "width": -1}, {"prompt": "x", "cfg_scale": "nan"},
    {"prompt": "x", "upscale": "false"}, {"prompt": "x", "seed": -1},
    {"prompt": "x", "seed": 2**64 - 1, "n": 2},
    {"prompt": "x", "seeds": [2**64]}, {"prompt": "x", "lora_strength": "bad"},
])
def test_openai_rejects_bad_parameters_before_compute(services, monkeypatch, body):
    gateway, _ = services
    async def unexpected(*args, **kwargs):
        pytest.fail("invalid request reached compute")
    monkeypatch.setattr(gateway, "generate", unexpected)
    response = TestClient(gateway.app).post("/v1/images/generations", json=body,
                                          headers={"Authorization": "Bearer " + KEY})
    assert response.status_code == 422
    assert response.json()["error"]["type"] == "invalid_request_error"


@pytest.mark.parametrize("endpoint", ["/ai/generate-image", "/ai/generate-image-stream"])
@pytest.mark.parametrize("params", [{"width": 999999}, {"steps": "bad"}, {"scale": 13}, {"n_samples": 0}])
def test_nai_rejects_bad_parameters(services, endpoint, params):
    gateway, _ = services
    result = TestClient(gateway.app).post(endpoint, json={"input": "x", "parameters": params},
                                          headers={"Authorization": "Bearer " + KEY})
    assert result.status_code == 422


def test_workflow_defaults_advanced_seed_and_zero_values(services, monkeypatch):
    gateway, _ = services
    captured = []
    async def run(graph, timeout):
        captured.append(graph)
        return b"png"
    monkeypatch.setattr(gateway, "_run_once", run)
    wf = {"1": {"class_type": "KSampler", "inputs": {"steps": "%steps%", "cfg": "%cfg%"}},
          "2": {"class_type": "LoraLoaderModelOnly", "inputs": {"strength_model": "%lora_strength%"}}}
    (gateway.WF_DIR / "template.json").write_text(json.dumps(wf))
    gateway.WF_ACTIVE.write_text("template")
    result = TestClient(gateway.app).post("/v1/images/generations", json={"prompt": "x", "cfg_scale": 0},
                                         headers={"Authorization": "Bearer " + KEY})
    assert result.status_code == 200
    assert captured[0]["1"]["inputs"] == {"steps": gateway.DEF_STEPS, "cfg": 0}
    assert captured[0]["2"]["inputs"]["strength_model"] == gateway.LORA_STR
    asyncio.run(gateway.generate("warmup", "", 768, 768, 8, 1.0, 0))
    assert captured[-1]["1"]["inputs"] == {"steps": 8, "cfg": 1.0}
    advanced = {"1": {"class_type": "KSamplerAdvanced", "inputs": {"noise_seed": 123}}}
    assert gateway.autopatch(advanced, {"%seed%": 456})["1"]["inputs"] == {"noise_seed": 456}


def test_panel_forwards_server_credential_with_separate_client_key(services, monkeypatch):
    gateway, panel = services
    from support.mock_comfy import PNG
    async def run(*args): return PNG
    monkeypatch.setattr(gateway, "_run_once", run)
    real_client = httpx.AsyncClient
    def upstream_client(**kwargs):
        return real_client(transport=httpx.ASGITransport(app=gateway.app), **kwargs)
    monkeypatch.setattr(httpx, "AsyncClient", upstream_client)
    gateway_client = TestClient(gateway.app)
    real_sync_client = httpx.Client
    def upstream_image(request):
        assert request.headers['authorization'] == 'Bearer '+KEY
        assert request.url.host == 'upstream.trycloudflare.com'
        response = gateway_client.get(str(request.url), headers=request.headers)
        return httpx.Response(response.status_code, content=response.content, headers=response.headers)
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: real_sync_client(
        transport=httpx.MockTransport(upstream_image), **kwargs))
    panel.STATE["url"] = "https://upstream.trycloudflare.com"
    client = TestClient(panel.app)
    response = client.post("/api/generate", json={"prompt": "x"}, headers={"Authorization": "Bearer client-key"})
    assert response.status_code == 200
    image_url = response.json()["data"][0]["url"]
    assert image_url.startswith('http://testserver/files/')
    image = client.get(image_url, headers={'Authorization': 'Bearer client-key'})
    assert image.status_code == 200 and image.content == PNG
    response = client.get("/api/up/workflow", headers={"Cookie": "koma_session=" + panel.make_session_token()})
    assert response.status_code == 200
    response = client.post("/api/generate", json={"prompt": "x", "n": "bad"},
                           headers={"Authorization": "Bearer client-key"})
    assert response.status_code == 422


def test_discovery_requires_signature_kernel_time_and_instance():
    message = sign_discovery("https://real.trycloudflare.com", KERNEL, INSTANCE, KEY, now=100000)
    assert verify_discovery(message, KERNEL, KEY, now=100001)
    assert verify_discovery(message, "other/kernel", KEY, now=100001) is None
    assert verify_discovery(message, KERNEL, "wrong-key", now=100001) is None
    assert verify_discovery(message, KERNEL, KEY, now=150000) is None
    assert verify_discovery(message, KERNEL, KEY, now=99000) is None
    assert verify_discovery(message["url"], KERNEL, KEY, now=100001) is None
    assert verify_discovery({**message, "url": "https://attacker.trycloudflare.com"}, KERNEL, KEY, now=100001) is None
    nonce = "b" * 32
    proof = identity_proof(nonce, INSTANCE, KERNEL, KEY)
    assert verify_identity(proof, nonce, KERNEL, KEY, INSTANCE)
    assert not verify_identity(proof, "c" * 32, KERNEL, KEY, INSTANCE)
    assert not verify_identity(proof, nonce, KERNEL, KEY, "d" * 32)


def test_discovery_ignores_unsigned_topic_messages(services, monkeypatch):
    _, panel = services
    signed = sign_discovery("https://real.trycloudflare.com", KERNEL, INSTANCE, KEY)
    lines = [json.dumps({"message": "https://attacker.trycloudflare.com"}),
             json.dumps({"message": json.dumps(signed)})]
    monkeypatch.setattr(panel.urllib.request, "urlopen", lambda *a, **k: Reply("\n".join(lines).encode()))
    assert [item["url"] for item in panel.ntfy_urls()] == [signed["url"]]


def test_health_authenticates_instance_before_readiness(services, monkeypatch):
    _, panel = services
    def fetch(url, **kwargs):
        if "/identity?" in url:
            nonce = url.partition("challenge=")[2]
            return Reply(json.dumps(identity_proof(nonce, INSTANCE, KERNEL, KEY)).encode())
        return Reply(b'{"status":"degraded","comfy_ready":false}')
    monkeypatch.setattr(panel.urllib.request, "urlopen", fetch)
    health = panel.health("https://real.trycloudflare.com", INSTANCE)
    assert health is not None and not panel.is_ready(health)
    assert panel.health("https://real.trycloudflare.com", "c" * 32) is None


def run_one_poll(panel, monkeypatch):
    class PollFinished(BaseException): pass
    monkeypatch.setattr(panel, "kaggle_status", lambda: "RUNNING")
    monkeypatch.setattr(panel, "ntfy_urls", lambda: [])
    monkeypatch.setattr(panel.time, "sleep", lambda seconds: (_ for _ in ()).throw(PollFinished()))
    with pytest.raises(PollFinished):
        panel.poller()


def test_degraded_does_not_become_ready(services, monkeypatch):
    _, panel = services
    panel.STATE.update(phase="deploying", url="https://real.trycloudflare.com")
    monkeypatch.setattr(panel, "health", lambda *a: {"status": "degraded", "comfy_ready": False})
    run_one_poll(panel, monkeypatch)
    assert panel.STATE["phase"] == "deploying"


def test_stopping_does_not_become_ready(services, monkeypatch):
    _, panel = services
    panel.STATE.update(phase="stopping", url="https://real.trycloudflare.com")
    monkeypatch.setattr(panel, "health", lambda *a: {"status": "ok", "comfy_ready": True})
    sent = []
    monkeypatch.setattr(panel, "_shutdown_sync", lambda url: sent.append(url) or True)
    run_one_poll(panel, monkeypatch)
    assert panel.STATE["phase"] == "stopping" and sent == [panel.STATE["url"]]


def test_repeated_on_is_coalesced_and_keeps_old_url(services, monkeypatch):
    _, panel = services
    pending = []
    class DeferredThread:
        def __init__(self, target, args=(), **kwargs): self.target, self.args = target, args
        def start(self): pending.append((self.target, self.args))
    monkeypatch.setattr(panel.threading, "Thread", DeferredThread)
    panel.STATE["url"] = "https://old.trycloudflare.com"
    asyncio.run(panel._handle_power("on"))
    asyncio.run(panel._handle_power("on", force=True))
    assert len(pending) == 1
    assert pending[0][1] == ("https://old.trycloudflare.com",)
    assert panel.PUSH_RUNNING


def test_old_shutdown_must_succeed_before_push(services, monkeypatch):
    _, panel = services
    monkeypatch.setattr(panel, "health", lambda *a: {"status": "ok"})
    monkeypatch.setattr(panel, "_shutdown_sync", lambda url: False)
    monkeypatch.setattr(panel, "push_kernel", lambda: pytest.fail("push must not follow failed shutdown"))
    panel._do_push("https://old.trycloudflare.com")
    assert panel.STATE["phase"] == "error" and not panel.PUSH_RUNNING


def test_old_instance_is_stopped_before_push(services, monkeypatch):
    _, panel = services
    responses = iter([{"status": "ok"}, None])
    monkeypatch.setattr(panel, "health", lambda *a: next(responses))
    events = []
    monkeypatch.setattr(panel, "_shutdown_sync", lambda url: events.append("shutdown") or True)
    monkeypatch.setattr(panel, "push_kernel", lambda: events.append("push") or (True, "ok"))
    panel._do_push("https://old.trycloudflare.com")
    assert events == ["shutdown", "push"]
    assert panel.STATE["phase"] == "booting"


def test_cancel_before_or_during_push_is_preserved(services, monkeypatch):
    _, panel = services
    panel.PUSH_CANCEL.set()
    monkeypatch.setattr(panel, "push_kernel", lambda: pytest.fail("cancelled push was submitted"))
    panel._do_push()
    assert panel.STATE["phase"] == "stopping"
    panel.PUSH_CANCEL.clear()
    def push():
        panel.PUSH_CANCEL.set()
        return True, "ok"
    monkeypatch.setattr(panel, "push_kernel", push)
    panel._do_push()
    assert panel.STATE["phase"] == "stopping"


def test_late_running_status_honors_persistent_shutdown_request(services, monkeypatch):
    _, panel = services
    # A stale COMPLETE response may have shown off before the new run became visible.
    panel.STATE.update(phase="off", url="https://real.trycloudflare.com")
    panel.PUSH_CANCEL.set()
    monkeypatch.setattr(panel, "health", lambda *a: {"status": "ok", "comfy_ready": True})
    stopped = []
    monkeypatch.setattr(panel, "_shutdown_sync", lambda url: stopped.append(url) or True)
    run_one_poll(panel, monkeypatch)
    assert panel.STATE["phase"] == "stopping"
    assert stopped == [panel.STATE["url"]]


def test_shutdown_sends_bearer_only_after_identity_check(services, monkeypatch):
    _, panel = services
    sent = []
    monkeypatch.setattr(panel.httpx, "post", lambda url, **kw: sent.append(kw) or SimpleNamespace(status_code=200))
    monkeypatch.setattr(panel, "health", lambda url: None)
    assert not panel._shutdown_sync("https://fake.trycloudflare.com") and not sent
    monkeypatch.setattr(panel, "health", lambda url: {"status": "ok"})
    assert panel._shutdown_sync("https://real.trycloudflare.com")
    assert sent[0]["headers"]["Authorization"] == "Bearer " + KEY


@pytest.mark.parametrize("initial,status,range_header,body", [
    (b"abcd", 200, "", b"0123456789"),
    (b"0123", 206, "bytes 4-9/10", b"456789"),
    (b"too-long-partial", 200, "", b"0123456789"),
])
def test_resume_handles_full_and_partial_responses(tmp_path, monkeypatch, initial, status, range_header, body):
    dest = tmp_path / "model.bin"
    partial = tmp_path / "model.bin.part"
    partial.write_bytes(initial)
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: Reply(body, status, {"Content-Range": range_header}))
    download("https://stub", dest, 10)
    assert dest.read_bytes() == b"0123456789" and not partial.exists()


def test_completed_partial_is_promoted_without_network(tmp_path, monkeypatch):
    dest = tmp_path / "model.bin"
    data = b"0123456789"
    (tmp_path / "model.bin.part").write_bytes(data)
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: pytest.fail("complete partial was downloaded again"))
    download("https://stub", dest, 10, hashlib.sha256(data).hexdigest())
    assert dest.read_bytes() == data


def test_invalid_range_preserves_partial(tmp_path, monkeypatch):
    dest = tmp_path / "model.bin"
    partial = tmp_path / "model.bin.part"
    partial.write_bytes(b"0123")
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: Reply(b"bad", 206, {"Content-Range": "bytes 2-4/10"}))
    with pytest.raises(ValueError, match="Content-Range"):
        download("https://stub", dest, 10)
    assert partial.read_bytes() == b"0123" and not dest.exists()


def test_416_promotes_complete_unknown_size_with_hash(tmp_path, monkeypatch):
    dest = tmp_path / "model.bin"
    data = b"0123456789"
    (tmp_path / "model.bin.part").write_bytes(data)
    def unavailable(*args, **kwargs):
        raise urllib.error.HTTPError("https://stub", 416, "range", {"Content-Range": "bytes */10"}, None)
    monkeypatch.setattr("urllib.request.urlopen", unavailable)
    download("https://stub", dest, expected_sha=hashlib.sha256(data).hexdigest())
    assert dest.read_bytes() == data


def test_checksum_failure_does_not_publish_corrupt_file(tmp_path, monkeypatch):
    dest = tmp_path / "model.bin"
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: Reply(b"corrupt"))
    with pytest.raises(ValueError, match="SHA256"):
        download("https://stub", dest, 7, "0" * 64)
    assert not dest.exists() and not dest.with_suffix(".bin.part").exists()


NGINX = "server {\n    location ^~ /koma/ {\n        proxy_buffering off;\n        proxy_read_timeout 300s;\n    }\n}\n"


def test_buffer_configuration_is_idempotent():
    once = configure_buffering(NGINX)
    assert configure_buffering(once) == once
    assert once.count("proxy_buffering on;") == 1
    assert "proxy_read_timeout 3700s;" in once
    assert "proxy_send_timeout 3700s;" in once


def test_nginx_site_selection_is_explicit_and_validation_rolls_back(tmp_path, monkeypatch):
    from panel import add_koma_nginx
    conf = tmp_path / 'example.conf'
    original = 'server {\n    server_name studio.example.com;\n    location / {\n    }\n}\n'
    conf.write_text(original, encoding='utf-8')
    monkeypatch.setattr(sys, 'argv', ['add_koma_nginx.py', str(conf), 'other.example.com'])
    with pytest.raises(SystemExit, match='server_name'):
        add_koma_nginx.main()
    assert conf.read_text(encoding='utf-8') == original
    monkeypatch.setattr(sys, 'argv', ['add_koma_nginx.py', str(conf), 'studio.example.com'])
    def reject(cmd, **kwargs):
        assert cmd == ['nginx', '-t'] and kwargs['check']
        assert 'location ^~ /koma/' in conf.read_text(encoding='utf-8')
        raise subprocess.CalledProcessError(1, cmd)
    monkeypatch.setattr(subprocess, 'run', reject)
    with pytest.raises(subprocess.CalledProcessError):
        add_koma_nginx.main()
    assert conf.read_text(encoding='utf-8') == original


def test_nginx_validation_failure_restores_original(tmp_path, monkeypatch):
    conf = tmp_path / "nginx.conf"
    conf.write_text(NGINX)
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=1, stderr="invalid config")
    monkeypatch.setattr("panel.fix_koma_buffering.subprocess.run", run)
    with pytest.raises(RuntimeError, match="校验失败"):
        apply_config(conf)
    assert conf.read_text() == NGINX
    assert calls == [["nginx", "-t"]]


def config_fixture(tmp_path):
    root = tmp_path / "app"
    (root / "batch").mkdir(parents=True)
    (root / "batch/kernel-metadata.json").write_text('{"id":"test/current-kernel"}')
    (root / "koma_security.py").write_text("")
    (root / 'koma_power.py').write_text('')
    (root / "workflow_support.py").write_text("")
    (root / "workflow_library.py").write_text("")
    (root / "panel.py").write_text("")
    return root, root / "panel.env", tmp_path / "existing.service", tmp_path / "staged"


def test_missing_deploy_settings_leave_service_untouched(tmp_path):
    root, env, unit, stage = config_fixture(tmp_path)
    unit.write_text("existing service")
    with pytest.raises(ValueError, match="KOMA_PANEL_PASSWORD"):
        prepare(root, env, unit, stage, {})
    assert unit.read_text() == "existing service" and not stage.exists()


def test_deploy_preserves_settings_reads_metadata_and_rotates_sessions(tmp_path):
    root, env, unit, stage = config_fixture(tmp_path)
    original = 'KOMA_PANEL_PASSWORD="old password"\nKOMA_GATEWAY_KEY="gateway"\nKOMA_SECRET="existing-secret"\n'
    env.write_text(original)
    prepare(root, env, unit, stage, {})
    settings = read_environment(stage / "panel.env")
    assert settings["KOMA_PANEL_PASSWORD"] == "old password"
    assert settings["KOMA_GATEWAY_KEY"] == "gateway"
    assert settings["KOMA_SECRET"] == "existing-secret"
    assert settings["KOMA_KERNEL"] == "test/current-kernel"
    rendered = (stage / "koma-panel.service").read_text()
    assert "--host 127.0.0.1" in rendered and "EnvironmentFile=" in rendered
    assert "old password" not in rendered
    prepare(root, env, unit, stage, {"KOMA_PANEL_PASSWORD": "new password"})
    assert read_environment(stage / "panel.env")["KOMA_SECRET"] != "existing-secret"
    assert env.read_text() == original


def test_deploy_persists_shared_libraries_and_provider_cache_across_updates(tmp_path):
    root, env, unit, stage = config_fixture(tmp_path)
    storage = {
        "ARTIST_LIBRARY_DB": "/srv/koma/shared data/artists.sqlite3",
        "KOMA_GALLERY_DB": "/srv/koma/shared data/gallery.sqlite3",
        "KOMA_IMAGE_CACHE": "/srv/koma/kaggle/images",
        "KOMA_WORKFLOW_LIBRARY": "/srv/koma/kaggle/workflows.json",
        "KOMA_POWER_STATE_FILE": "/srv/koma/kaggle/power.json",
    }
    initial = 'KOMA_PANEL_PASSWORD="password"\nKOMA_GATEWAY_KEY="gateway"\nKOMA_SECRET="secret"\n'
    initial += "".join(f'{key}="{value}"\n' for key, value in storage.items())
    env.write_text(initial, encoding="utf-8")

    prepare(root, env, unit, stage, {})
    settings = read_environment(stage / "panel.env")
    assert {key: settings[key] for key in storage} == storage
    assert env.read_text(encoding="utf-8") == initial  # Preparation leaves the live file intact.

    # The deploy script installs this staged file as the next live environment.
    env.write_bytes((stage / "panel.env").read_bytes())
    unit.write_bytes((stage / "koma-panel.service").read_bytes())
    updated = {**storage, "KOMA_IMAGE_CACHE": "/srv/koma/kaggle/new images"}
    prepare(root, env, unit, tmp_path / "second-stage", {"KOMA_IMAGE_CACHE": updated["KOMA_IMAGE_CACHE"]})
    settings = read_environment(tmp_path / "second-stage/panel.env")
    assert {key: settings[key] for key in updated} == updated


def test_env_values_round_trip_and_reject_newlines(tmp_path):
    root, env, unit, stage = config_fixture(tmp_path)
    password = 'spaces " quotes \\ slash $dollar #hash'
    prepare(root, env, unit, stage, {"KOMA_PANEL_PASSWORD": password, "KOMA_GATEWAY_KEY": KEY})
    assert read_environment(stage / "panel.env")["KOMA_PANEL_PASSWORD"] == password
    with pytest.raises(ValueError, match="换行"):
        prepare(root, env, unit, stage, {"KOMA_PANEL_PASSWORD": "bad\nvalue", "KOMA_GATEWAY_KEY": KEY})


def test_deploy_accepts_full_project_layout(tmp_path):
    root, env, unit, stage = config_fixture(tmp_path)
    (root / "panel.py").unlink()
    (root / "panel").mkdir()
    (root / "panel/panel.py").write_text("")
    (root / "panel/workflow_library.py").write_text("")
    prepare(root, env, unit, stage, {"KOMA_PANEL_PASSWORD": "password", "KOMA_GATEWAY_KEY": KEY})
    assert "uvicorn panel.panel:app" in (stage / "koma-panel.service").read_text()


def test_deploy_missing_entrypoint_does_not_write_settings(tmp_path):
    root, env, unit, stage = config_fixture(tmp_path)
    (root / "panel.py").unlink()
    with pytest.raises(ValueError, match="控制台入口"):
        prepare(root, env, unit, stage, {"KOMA_PANEL_PASSWORD": "password", "KOMA_GATEWAY_KEY": KEY})
    assert not stage.exists()


def test_panel_password_change_rotates_sessions_persists_hash_and_allows_env_reset(services, tmp_path, monkeypatch):
    _, panel = services
    pw_file = tmp_path / ".panel-password.json"
    monkeypatch.setenv("KOMA_PASSWORD_FILE", str(pw_file))
    client = TestClient(panel.app, base_url="http://testserver")

    # Rejects anonymous and bearer-only access.
    assert client.get("/api/auth/password").status_code == 401
    assert client.post(
        "/api/auth/password",
        headers={"Authorization": f"Bearer {panel.KOMA_API_KEY}", "Origin": "http://testserver"},
        json={"current_password": panel.PASSWORD, "new_password": "new-secure-password-1"},
    ).status_code == 401

    old_token = panel.make_session_token()
    cookie_headers = {"Cookie": f"koma_session={old_token}", "Origin": "http://testserver"}
    status = client.get("/api/auth/password", headers={"Cookie": f"koma_session={old_token}"})
    assert status.status_code == 200 and status.json()["editable"] is True and status.json()["overridden"] is False

    # Rejects cross-origin, wrong current password, too-short, mismatched, and identical passwords.
    assert client.post(
        "/api/auth/password",
        headers={"Cookie": f"koma_session={old_token}", "Origin": "https://evil.example"},
        json={"current_password": panel.PASSWORD, "new_password": "new-secure-password-1"},
    ).status_code == 403
    assert client.post(
        "/api/auth/password",
        headers=cookie_headers,
        json={"current_password": "wrong-password", "new_password": "new-secure-password-1"},
    ).status_code == 403
    assert client.post(
        "/api/auth/password",
        headers=cookie_headers,
        json={"current_password": panel.PASSWORD, "new_password": "short"},
    ).status_code == 400
    assert client.post(
        "/api/auth/password",
        headers=cookie_headers,
        json={"current_password": panel.PASSWORD, "new_password": "new-secure-password-1", "confirm_password": "different-password-2"},
    ).status_code == 400
    assert client.post(
        "/api/auth/password",
        headers=cookie_headers,
        json={"current_password": panel.PASSWORD, "new_password": panel.PASSWORD},
    ).status_code == 400

    # Successful update persists salted PBKDF2 hash (not plaintext) and rotates session cookie.
    res = client.post(
        "/api/auth/password",
        headers=cookie_headers,
        json={
            "current_password": panel.PASSWORD,
            "new_password": "new-secure-password-1",
            "confirm_password": "new-secure-password-1",
        },
    )
    assert res.status_code == 200 and res.json()["ok"] is True
    raw_saved = pw_file.read_text(encoding="utf-8")
    assert "new-secure-password-1" not in raw_saved
    assert json.loads(raw_saved)["algorithm"] == "pbkdf2_sha256"

    # Old session token is invalidated; newly issued cookie works.
    assert panel.verify_session_token(old_token) is False
    new_token = res.cookies.get("koma_session")
    assert new_token and panel.verify_session_token(new_token) is True

    # Login accepts new password and rejects old password.
    bad_login = client.post("/login", data={"password": panel.PASSWORD}, follow_redirects=False)
    assert bad_login.status_code == 200 and "密码不正确" in bad_login.text
    good_login = client.post("/login", data={"password": "new-secure-password-1"}, follow_redirects=False)
    assert good_login.status_code == 302 and good_login.cookies.get("koma_session")

    # Changing KOMA_PANEL_PASSWORD in env acts as an emergency reset.
    monkeypatch.setattr(panel, "PASSWORD", "emergency-reset-password")
    assert panel._verify_panel_password("emergency-reset-password") is True
    assert panel._verify_panel_password("new-secure-password-1") is False
