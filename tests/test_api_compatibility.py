"""Protocol and backend boundary regressions, without external services or a GPU."""
import asyncio
import base64
import io
import json
import zipfile

import httpx
import pytest
from fastapi.testclient import TestClient

from support.mock_comfy import PNG
from test_regressions import KEY, services

AUTH = {"Authorization": "Bearer " + KEY}
CLIENT_AUTH = {"Authorization": "Bearer client-key"}


def connect_panel(gateway, panel, monkeypatch):
    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real_client(
        transport=httpx.ASGITransport(app=gateway.app), **kw))
    panel.STATE["url"] = "https://test-gateway.trycloudflare.com"
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'kaggle')
    gateway_client = TestClient(gateway.app)
    real_sync_client = httpx.Client
    def gateway_http(request):
        response = gateway_client.request(request.method, str(request.url),
                                          content=request.content, headers=request.headers)
        return httpx.Response(response.status_code, content=response.content, headers=response.headers)
    monkeypatch.setattr(httpx, 'Client', lambda **kw: real_sync_client(
        transport=httpx.MockTransport(gateway_http), **kw))
    async def generate(*args):
        return PNG
    monkeypatch.setattr(gateway, "generate", generate)


def test_standard_protocols_through_panel(services, monkeypatch):
    gateway, panel = services
    connect_panel(gateway, panel, monkeypatch)
    client = TestClient(panel.app)
    for path in ("/v1/models", "/models"):
        assert client.get(path, headers=CLIENT_AUTH).json()["data"][0]["id"] == "moss-image"
    for path in ("/v1/images/generations", "/images/generations"):
        result = client.post(path, json={"prompt": "x"}, headers=CLIENT_AUTH)
        assert result.status_code == 200
        assert base64.b64decode(result.json()["data"][0]["b64_json"]) == PNG
    legacy = client.post("/api/generate", json={"prompt": "x", "response_format": "b64_json"}, headers=CLIENT_AUTH)
    image_url = legacy.json()["data"][0]["url"]
    assert image_url.startswith('http://testserver/files/')
    assert panel.STATE['url'] not in image_url
    image = client.get(image_url, headers=CLIENT_AUTH)
    assert image.status_code == 200 and image.content == PNG
    assert image.headers['cache-control'].startswith('private,')
    zip_result = client.post("/ai/generate-image", json={"input": "x"}, headers=CLIENT_AUTH)
    assert zip_result.headers["content-type"] == "application/zip"
    assert "images.zip" in zip_result.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(zip_result.content)) as archive:
        assert archive.read("image_0.png") == PNG
    json_result = client.post("/ai/generate-image", json={"input": "x", "parameters": {"seed": 0}},
                              headers={**CLIENT_AUTH, "Accept": "application/json"})
    assert json_result.status_code == 201
    assert json_result.json()["images"][0] == {"image": base64.b64encode(PNG).decode(), "index": 0, "seed": 0}
    stream = client.post("/ai/generate-image-stream", json={"input": "x"}, headers=CLIENT_AUTH)
    assert stream.headers["content-type"].startswith("text/event-stream")
    assert stream.headers["x-accel-buffering"] == "no"
    event = json.loads(next(line[6:] for line in stream.text.splitlines() if line.startswith("data: ")))
    assert event["event_type"] == "final" and base64.b64decode(event["image"]) == PNG


@pytest.mark.parametrize("path", ["/v1/models", "/v1/images/generations", "/ai/generate-image", "/ai/generate-image-stream"])
def test_standard_auth_is_json_and_does_not_redirect(services, path):
    _, panel = services
    result = TestClient(panel.app).request("GET" if path.endswith("models") else "POST", path,
                                         json={}, headers={"Authorization": "Bearer wrong"}, follow_redirects=False)
    assert result.status_code == 401 and "location" not in result.headers
    assert result.headers["content-type"] == "application/json"


def test_client_key_cannot_control_panel(services):
    _, panel = services
    client = TestClient(panel.app)
    for path in ("/api/power", "/api/workflows/off", "/api/up/shutdown", "/api/admin/force-power"):
        assert client.post(path, json={}, headers=CLIENT_AUTH).status_code == 401


def test_proxy_preserves_errors_and_requires_workflow_restore(services, monkeypatch):
    gateway, panel = services
    connect_panel(gateway, panel, monkeypatch)
    client = TestClient(panel.app)
    result = client.post("/v1/images/generations", json={"prompt": "x", "n": 5}, headers=CLIENT_AUTH)
    assert result.status_code == 422 and result.json()["error"]["type"] == "invalid_request_error"
    def failed_sync(url):
        raise RuntimeError("missing model")
    monkeypatch.setattr(panel.WORKFLOW_LIBRARY, "sync", failed_sync)
    result = client.post("/ai/generate-image", json={"input": "x"}, headers=CLIENT_AUTH)
    assert result.status_code == 502 and "missing model" in result.json()["message"]


@pytest.mark.parametrize("body", [[], "x", None])
def test_legacy_rejects_non_object_json(services, body):
    _, panel = services
    response = TestClient(panel.app).post("/api/generate", content=json.dumps(body), headers=CLIENT_AUTH)
    assert response.status_code == 422


def test_proxy_timeouts_have_protocol_status(services, monkeypatch):
    _, panel = services
    panel.STATE["url"] = "https://test.invalid"
    real_client = httpx.AsyncClient
    def fail(request):
        raise httpx.ReadTimeout("timeout", request=request)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(fail), **kw))
    response = TestClient(panel.app).get("/v1/models", headers=CLIENT_AUTH)
    assert response.status_code == 504 and response.json()["error"]["type"] == "server_error"


def test_steps_cfg_only_override_when_explicit_and_prompt_tokens_stay_literal(services, monkeypatch):
    gateway, _ = services
    captured = []
    async def run(graph, timeout):
        captured.append(graph)
        return PNG
    monkeypatch.setattr(gateway, "_run_once", run)
    graph = {"1": {"class_type": "KSampler", "inputs": {"steps": 17, "cfg": 4.5, "positive": ["2", 0]}},
             "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "old"}}}
    (gateway.WF_DIR / "custom.json").write_text(json.dumps(graph), encoding="utf-8")
    gateway.WF_ACTIVE.write_text("custom", encoding="utf-8")
    client = TestClient(gateway.app)
    response = client.post("/v1/images/generations", json={"prompt": "literal %seed% and %cfg%"}, headers=AUTH)
    assert response.status_code == 200
    assert captured[-1]["1"]["inputs"]["steps"] == 17
    assert captured[-1]["1"]["inputs"]["cfg"] == 4.5
    assert captured[-1]["2"]["inputs"]["text"] == "literal %seed% and %cfg%"
    response = client.post("/v1/images/generations", json={"prompt": "x", "steps": 8, "cfg_scale": 0}, headers=AUTH)
    assert response.status_code == 200
    assert captured[-1]["1"]["inputs"]["steps"] == 8 and captured[-1]["1"]["inputs"]["cfg"] == 0
    assert gateway._sub("prefix %prompt%", {"%prompt%": "%seed%", "%seed%": 42}) == "prefix %seed%"


@pytest.mark.parametrize("contents", [None, "not json"])
def test_selected_workflow_failure_never_falls_back(services, monkeypatch, contents):
    gateway, _ = services
    gateway.WF_ACTIVE.write_text("broken", encoding="utf-8")
    if contents is not None:
        (gateway.WF_DIR / "broken.json").write_text(contents, encoding="utf-8")
    monkeypatch.setattr(gateway, "build_workflow", lambda *a: pytest.fail("unexpected fallback"))
    response = TestClient(gateway.app).post("/v1/images/generations", json={"prompt": "x"}, headers=AUTH)
    assert response.status_code == 409 and "broken" in response.json()["error"]["message"]


def test_signed_lora_and_exact_seeds(services, monkeypatch):
    gateway, _ = services
    monkeypatch.setattr(gateway, "LORA", "style.safetensors")
    graph = gateway.build_workflow("x", "", 512, 512, 8, 1, 0, -0.5)
    assert graph["10"]["inputs"]["strength_model"] == -0.5
    seeds = []
    async def generate(*args):
        seeds.append(args[6])
        return PNG
    monkeypatch.setattr(gateway, "generate", generate)
    client = TestClient(gateway.app)
    result = client.post("/v1/images/generations", json={"prompt": "x", "seed": "18446744073709551614", "n": 2}, headers=AUTH)
    assert result.status_code == 200 and seeds == [2**64 - 2, 2**64 - 1]
    assert result.json()["data"][1]["seed"] == "18446744073709551615"
    result = client.post("/v1/images/generations", json={"prompt": "x", "seed": 2**64 - 1, "seeds": [1, 2], "n": 2}, headers=AUTH)
    assert result.status_code == 200 and seeds[-2:] == [1, 2]
    for value in ([], [1]):
        assert client.post("/v1/images/generations", json={"prompt": "x", "seeds": value, "n": 2}, headers=AUTH).status_code == 422


@pytest.mark.parametrize("options", [{"image": "abc"}, {"reference_image_multiple": ["abc"]}, {"stream": "msgpack"},
    {"v4_prompt": {"caption": {"char_captions": [{"char_caption": "girl"}]}}}])
def test_nai_rejects_unsupported_operations(services, options):
    gateway, _ = services
    result = TestClient(gateway.app).post("/ai/generate-image", json={"input": "x", "parameters": options}, headers=AUTH)
    assert result.status_code == 422 and result.json()["statusCode"] == 422


def test_comfy_waits_for_final_output(services, monkeypatch):
    gateway, _ = services
    histories = [
        {"p": {"status": {"completed": False, "status_str": "success"},
               "outputs": {"1": {"images": [{"filename": "preview.png", "type": "temp"}]}}}},
        {"p": {"status": {"completed": True, "status_str": "success"},
               "outputs": {"1": {"images": [{"filename": "preview.png", "type": "temp"}]},
                           "2": {"images": [{"filename": "final.png", "type": "output"}]}}}},
    ]
    def handle(request):
        if request.url.path == "/prompt":
            return httpx.Response(200, json={"prompt_id": "p"})
        if request.url.path == "/history/p":
            return httpx.Response(200, json=histories.pop(0))
        assert request.url.params["filename"] == "final.png"
        return httpx.Response(200, content=PNG)
    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handle), **kw))
    async def no_sleep(seconds):
        pass
    monkeypatch.setattr(gateway.asyncio, "sleep", no_sleep)
    assert asyncio.run(gateway._run_once({}, 2)) == PNG and not histories


@pytest.mark.parametrize("failure,status", [(RuntimeError("node failed"), 502), (TimeoutError("timeout"), 504)])
def test_backend_errors_are_json_in_both_protocols(services, monkeypatch, failure, status):
    gateway, _ = services
    async def fail(*args):
        raise failure
    monkeypatch.setattr(gateway, "generate", fail)
    client = TestClient(gateway.app)
    for path, body in (("/v1/images/generations", {"prompt": "x"}), ("/ai/generate-image", {"input": "x"})):
        result = client.post(path, json=body, headers=AUTH)
        assert result.status_code == status
        assert result.headers["content-type"] == "application/json"
    stream = client.post("/ai/generate-image-stream", json={"input": "x"}, headers=AUTH)
    assert "event: error\n" in stream.text


def test_queue_wait_expires_before_submitting_job(services, monkeypatch):
    gateway, _ = services
    monkeypatch.setattr(gateway, "GPU_LOCK", asyncio.Semaphore(0))
    monkeypatch.setattr(gateway, "TIMEOUT", 0.01)
    async def unexpected(*args):
        pytest.fail("expired queued request reached ComfyUI")
    monkeypatch.setattr(gateway, "_run_once", unexpected)
    result = TestClient(gateway.app).post("/v1/images/generations", json={"prompt": "x"}, headers=AUTH)
    assert result.status_code == 504


def test_nginx_stripped_subpath_routes_and_image_urls(services, monkeypatch):
    gateway, panel = services
    connect_panel(gateway, panel, monkeypatch)
    monkeypatch.setattr(panel, "BASE_PATH", "/koma")
    async def nginx(scope, receive, send):
        scope = dict(scope)
        scope["path"] = scope["path"].removeprefix("/koma") or "/"
        scope["raw_path"] = scope["path"].encode()
        await panel.app(scope, receive, send)
    client = TestClient(nginx, base_url="https://panel.example")
    result = client.post("/koma/v1/images/generations", json={"prompt": "x", "response_format": "url"}, headers=CLIENT_AUTH)
    assert result.status_code == 200
    image_url = result.json()["data"][0]["url"]
    assert image_url.startswith('https://panel.example/koma/files/')
    image = client.get(image_url, headers=CLIENT_AUTH)
    assert image.status_code == 200 and image.content == PNG
    assert image.headers['cache-control'].startswith('private,')
    session = {"Cookie": "koma_session=" + panel.make_session_token()}
    assert '<base href="/koma/"' in client.get("/koma/", headers=session).text
    assert client.get("/koma/", follow_redirects=False).headers["location"] == "/koma/login"


def test_sync_restores_missing_file_with_retained_selection(tmp_path):
    from test_workflows import Gateway, GRAPH
    from panel.workflow_library import WorkflowLibrary
    remote = Gateway()
    remote.info["LoraLoaderModelOnly"]["input"]["optional"]["lora_name"][0] = ["artist/style.safetensors"]
    library = WorkflowLibrary(tmp_path / "library.json", remote)
    library.upload({"name": "style", "workflow": GRAPH})
    library.use("style", "http://gateway")
    remote.saved.clear()
    assert remote.active == "style"
    library.sync("http://gateway")
    assert "style" in remote.saved and remote.active == "style"


@pytest.mark.parametrize("mode", ["history_http_error", "node_errors", "empty_outputs", "not_png"])
def test_comfy_boundary_failures_have_useful_errors(services, monkeypatch, mode):
    gateway, _ = services
    def handle(request):
        if request.url.path == "/prompt":
            return httpx.Response(200, json={"prompt_id": "p", "node_errors": {"1": "invalid"} if mode == "node_errors" else {}})
        if request.url.path == "/history/p":
            if mode == "history_http_error":
                return httpx.Response(503, text="backend unavailable")
            outputs = {} if mode == "empty_outputs" else {"1": {"images": [{"filename": "final.png", "type": "output"}]}}
            return httpx.Response(200, json={"p": {"status": {"completed": True}, "outputs": outputs}})
        return httpx.Response(200, content=b"<html>error</html>")
    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handle), **kw))
    with pytest.raises((RuntimeError, httpx.HTTPStatusError)):
        asyncio.run(gateway._run_once({}, 1))


def test_browser_seed_parser_preserves_uint64_and_rejects_partial_numbers():
    import pathlib
    import subprocess
    presets_path = (pathlib.Path(__file__).resolve().parents[1] / "web/src/mossPresets.js").as_uri()
    code = f'''
import {{ parseAndExpandSeeds }} from {presets_path!r};
const expanded = parseAndExpandSeeds('18446744073709551614', 2);
if (expanded[0] !== '18446744073709551614') throw new Error('precision lost');
if (expanded[1] !== '18446744073709551615') throw new Error('increment lost');
for (const seed of ['12xyz', '1.5', '-2', '18446744073709551615']) {{
  let threw = false;
  try {{ parseAndExpandSeeds(seed, 2); }} catch {{ threw = true; }}
  if (!threw) throw new Error('invalid seed accepted: ' + seed);
}}
'''
    result = subprocess.run(["node", "--input-type=module", "-e", code], encoding="utf-8", capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr
