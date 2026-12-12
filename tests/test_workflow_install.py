"""Real boundary cases for dependency downloads, ownership gating and persistence."""
import asyncio
import copy
import json

import httpx
import pytest

import workflow_install as installer
from workflow_support import WorkflowError, normalize_workflow, inspect_workflow, workflow_hash
from panel.workflow_library import WorkflowLibrary, LibraryError
from koma_power import ActivityTracker
from test_workflows import GRAPH, INFO, Gateway
from test_regressions import services, KEY
from fastapi.testclient import TestClient


def test_known_easy_node_and_project_lora_have_automatic_sources():
    graph = {"1": {"class_type": "easy cleanGpuUsed", "inputs": {}},
             "2": {"class_type": "LoraLoaderModelOnly", "inputs": {"lora_name": "moss/细节增强.safetensors"}}}
    report = inspect_workflow(normalize_workflow(graph), {})
    assert report["node_dependencies"][1]["source_url"] == "https://github.com/yolain/ComfyUI-Easy-Use"
    assert report["dependencies"][0]["source_url"].startswith("https://huggingface.co/mossloras/")


@pytest.mark.parametrize("filename", ["../outside", "/root/file", "C:\\file", "nested/../../escape"])
def test_model_install_rejects_paths_outside_models(tmp_path, filename):
    with pytest.raises(WorkflowError):
        installer.model_destination(tmp_path, "loras", filename)


def test_model_symlink_to_dataset_is_reused_without_writing(tmp_path):
    outside = tmp_path / "dataset.safetensors"
    outside.write_bytes(b"x" * 1000)
    root = tmp_path / "ComfyUI"
    (root / "models/loras").mkdir(parents=True)
    target = root / "models/loras/style.safetensors"
    try:
        target.symlink_to(outside)
    except OSError:
        pytest.skip("Windows symlink privilege unavailable")
    assert installer.model_destination(root, "loras", "style.safetensors") == target


def test_unique_basename_is_aliased_without_copying_or_changing_source(tmp_path):
    root = tmp_path / "ComfyUI"
    (root / "models/vae").mkdir(parents=True)
    source = root / "models/vae/flux.safetensors"
    source.write_bytes(b"weights" * 100)
    before = source.read_bytes()
    try:
        result = installer.reuse_model(root, "vae", "moss/flux.safetensors", ["flux.safetensors"])
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows symlink privilege unavailable")
        raise
    destination = root / "models/vae/moss/flux.safetensors"
    assert result == "flux.safetensors" and destination.is_symlink()
    assert destination.resolve() == source.resolve() and source.read_bytes() == before


def test_alias_can_reuse_read_only_dataset_symlink(tmp_path):
    dataset = tmp_path / "dataset/model.safetensors"
    dataset.parent.mkdir()
    dataset.write_bytes(b"dataset" * 100)
    root = tmp_path / "ComfyUI"
    (root / "models/diffusion_models").mkdir(parents=True)
    source = root / "models/diffusion_models/model.safetensors"
    try:
        source.symlink_to(dataset)
        result = installer.reuse_model(root, "diffusion_models", "moss/model.safetensors", ["model.safetensors"])
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows symlink privilege unavailable")
        raise
    assert result == "model.safetensors"
    assert (root / "models/diffusion_models/moss/model.safetensors").resolve() == dataset.resolve()


def test_ambiguous_basename_is_not_automatically_mapped(tmp_path):
    assert installer.reuse_model(tmp_path, "loras", "target/style.safetensors",
                                 ["first/style.safetensors", "second/style.safetensors"]) is None
    assert not (tmp_path / "models/loras/target/style.safetensors").exists()


def test_alias_rejects_an_escaping_candidate(tmp_path):
    with pytest.raises(WorkflowError, match="候选路径"):
        installer.reuse_model(tmp_path, "loras", "nested/style.safetensors", ["../../style.safetensors"])


@pytest.mark.parametrize("url", ["http://github.com/a/b", "https://github.com/a/b/tree/main", "https://example.com/script", "https://github.com/a/b?token=secret"])
def test_node_install_requires_an_https_github_repository(url):
    with pytest.raises(WorkflowError):
        installer.node_repository(url)


def test_scoped_tokens_are_not_sent_to_other_hosts_or_exports(tmp_path):
    access = installer.credentials_clean({"huggingface": "hf_private", "civitai": "cv_private"})
    assert installer.token_headers("https://huggingface.co/a/b", access) == {"Authorization": "Bearer hf_private"}
    assert not installer.token_headers("https://huggingface.co.example.com/file", access)
    gateway = Gateway()
    library = WorkflowLibrary(tmp_path / "library.json", gateway)
    library.upload({"name": "style", "workflow": GRAPH})
    library._credentials(access)
    restored = WorkflowLibrary(library.path, gateway)
    assert restored._credentials() == access
    assert "hf_private" not in json.dumps(restored.export("style"))
    assert "cv_private" not in library.path.read_text()
    restored._credentials({"huggingface": ""})
    assert restored._credentials() == {"civitai": "cv_private"}


def mock_http(monkeypatch, handle):
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handle), **kw))


def test_download_restarts_when_range_is_ignored_and_auth_does_not_cross_hosts(tmp_path, monkeypatch):
    destination = tmp_path / "model.safetensors"
    partial = tmp_path / "model.safetensors.koma-part"
    partial.write_bytes(b"old data")
    calls = []
    def handle(request):
        calls.append(request)
        if request.url.host == "huggingface.co":
            return httpx.Response(302, headers={"location": "https://cdn.example.com/file"})
        return httpx.Response(200, content=b"new model" * 100)
    mock_http(monkeypatch, handle)
    installer.fetch_model("https://huggingface.co/model", destination, {"huggingface": "secret"})
    assert calls[0].headers["authorization"] == "Bearer secret"
    assert "authorization" not in calls[1].headers
    assert destination.read_bytes() == b"new model" * 100
    assert not partial.exists()


def test_download_rejects_login_page_without_replacing_model(tmp_path, monkeypatch):
    mock_http(monkeypatch, lambda request: httpx.Response(200, headers={"content-type": "text/html"}, content=b"login" * 100))
    destination = tmp_path / "model.safetensors"
    with pytest.raises(WorkflowError, match="网页"):
        installer.fetch_model("https://example.com/model", destination, {})
    assert not destination.exists()


def test_download_auth_failure_does_not_echo_url_or_token(tmp_path, monkeypatch):
    mock_http(monkeypatch, lambda request: httpx.Response(403))
    with pytest.raises(WorkflowError) as exc:
        installer.fetch_model("https://civitai.com/file?secret=a", tmp_path / "file", {"civitai": "sensitive"})
    assert "sensitive" not in str(exc.value) and "secret=a" not in str(exc.value)


def test_runtime_confirmation_uses_graph_hash_and_repairs_same_name_tampering(tmp_path):
    class HashedGateway(Gateway):
        def __call__(self, url, method, path, body=None):
            result = super().__call__(url, method, path, body)
            if path == "workflow" and method == "GET":
                result["workflow_hash"] = workflow_hash(self.saved[self.active]) if self.active else None
            return result
    gateway = HashedGateway()
    graph = {"2": GRAPH["2"]}
    library = WorkflowLibrary(tmp_path / "library.json", gateway)
    library.upload({"name": "saved", "workflow": graph})
    library.use("saved", "http://gpu")
    library.sync("http://gpu", "instance")
    assert library.listing("http://gpu")["runtime_verified"]
    gateway.saved["saved"]["workflow"]["2"]["inputs"]["filename_prefix"] = "different"
    library.sync("http://gpu", "instance")
    assert gateway.saved["saved"]["workflow"] == graph
    assert library.listing("http://gpu")["sync_state"] == "active"
    assert library.listing()["sync_state"] == "offline"


def test_installer_keeps_watchdog_admission_open_and_restarts_only_idle(tmp_path, monkeypatch):
    graph = {"1": {"class_type": "easy cleanGpuUsed", "inputs": {}}}
    bundle = normalize_workflow(graph)
    reports = [inspect_workflow(bundle, {}), inspect_workflow(bundle, {"easy cleanGpuUsed": {"input": {}}})]
    activity = ActivityTracker()
    lock = asyncio.Lock()
    calls = []
    async def report(value):
        return reports.pop(0)
    async def queue():
        calls.append("queue")
        return 0
    def node(*args):
        assert lock.locked() and activity.snapshot()["pending"] == 1
        assert activity.snapshot()["accepting"]
    class Process:
        def poll(self):
            return None
    def restart(*args):
        calls.append("restart")
        assert calls[-2] == "queue"
        return Process()
    monkeypatch.setattr(installer, "install_node", node)
    monkeypatch.setattr(installer, "restart_comfy", restart)
    job = installer.DependencyJob(tmp_path, report, queue, lock, activity)
    asyncio.run(job.run(bundle, {}))
    assert job.state["state"] == "ready" and "restart" in calls
    assert activity.snapshot()["pending"] == 0 and activity.snapshot()["accepting"]


def test_installer_does_not_touch_an_external_queued_job(tmp_path, monkeypatch):
    async def queue(): return 1
    async def report(value): raise AssertionError("must not inspect/install while busy")
    job = installer.DependencyJob(tmp_path, report, queue, asyncio.Lock(), ActivityTracker())
    asyncio.run(job.run(normalize_workflow(GRAPH), {}))
    assert job.state["state"] == "error" and "空闲" in job.state["error"]


def test_gateway_install_is_authenticated_and_returns_background_job(services, monkeypatch):
    gateway, _ = services
    monkeypatch.setattr(gateway.INSTALLER, "start", lambda bundle, credentials: {"state": "queued", "workflow_hash": workflow_hash(bundle)})
    client = TestClient(gateway.app)
    assert client.post("/workflow/install", json={"workflow": GRAPH}).status_code == 401
    assert client.get("/workflow/install").status_code == 401
    result = client.post("/workflow/install", json={"workflow": GRAPH}, headers={"Authorization": "Bearer " + KEY})
    assert result.status_code == 200 and result.json()["state"] == "queued"


def test_fetch_model_uses_hf_endpoint_mirror_with_direct_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_ENDPOINT", "https://hf-mirror.com")
    seen_hosts = []
    def handle_fallback(request):
        seen_hosts.append(request.url.host)
        if request.url.host == "hf-mirror.com":
            return httpx.Response(502)
        return httpx.Response(200, content=b"weights" * 100)
    mock_http(monkeypatch, handle_fallback)
    dest = tmp_path / "public.safetensors"
    installer.fetch_model("https://huggingface.co/owner/repo/resolve/main/a.safetensors", dest, {})
    assert seen_hosts == ["hf-mirror.com", "huggingface.co"]
    assert dest.read_bytes() == b"weights" * 100


def test_fetch_model_with_hf_token_bypasses_third_party_mirror(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_ENDPOINT", "https://hf-mirror.com")
    auth_calls = []
    def handle_auth(request):
        auth_calls.append((request.url.host, request.headers.get("authorization")))
        return httpx.Response(200, content=b"private" * 100)
    mock_http(monkeypatch, handle_auth)
    dest = tmp_path / "private.safetensors"
    installer.fetch_model("https://huggingface.co/owner/repo/resolve/main/b.safetensors", dest, {"huggingface": "hf_secret"})
    assert auth_calls == [("huggingface.co", "Bearer hf_secret")]


def test_install_node_uses_github_proxy_for_public_clones_and_falls_back_direct(tmp_path, monkeypatch):
    monkeypatch.setenv("KOMA_GITHUB_PROXY", "https://ghfast.top,https://gh-proxy.org")
    clone_urls = []
    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["git", "clone"]:
            clone_urls.append(cmd[4])
            if cmd[4].startswith(("https://ghfast.top/", "https://gh-proxy.org/")):
                return type("R", (), {"returncode": 1})()
            from pathlib import Path
            Path(cmd[5]).mkdir(parents=True, exist_ok=True)
            return type("R", (), {"returncode": 0})()
        return type("R", (), {"returncode": 0})()
    monkeypatch.setattr(installer.subprocess, "run", fake_run)
    installer.install_node(tmp_path, "https://github.com/yolain/ComfyUI-Easy-Use", {}, tmp_path / "install.log")
    assert clone_urls == [
        "https://ghfast.top/https://github.com/yolain/ComfyUI-Easy-Use.git",
        "https://gh-proxy.org/https://github.com/yolain/ComfyUI-Easy-Use.git",
        "https://github.com/yolain/ComfyUI-Easy-Use.git",
    ]

    # When GitHub token is provided, never route through third-party proxy.
    clone_urls.clear()
    installer.install_node(tmp_path, "https://github.com/owner/private-node", {"github": "ghp_secret"}, tmp_path / "install.log")
    assert clone_urls == ["https://github.com/owner/private-node.git"]
