"""User workflow import, dependency diagnostics, portable export, and restart restoration."""
import copy
import json

import pytest
from fastapi.testclient import TestClient

from workflow_support import FORMAT, WorkflowError, normalize_workflow, inspect_workflow
from panel.workflow_library import WorkflowLibrary, LibraryError
from test_regressions import services, KEY


GRAPH = {
    "1": {"class_type": "LoraLoaderModelOnly", "inputs": {"lora_name": "artist\\style.safetensors", "strength_model": 1}},
    "2": {"class_type": "SaveImage", "inputs": {"filename_prefix": "test"}},
    "3": {"class_type": "CLIPTextEncode", "inputs": {"text": "a sign saying C:\\temp\\images"}},
}
INFO = {
    "LoraLoaderModelOnly": {"input": {"required": {"strength_model": ["FLOAT"]}, "optional": {"lora_name": [["other/style.safetensors"]]}}},
    "SaveImage": {"input": {"required": {"filename_prefix": ["STRING"]}}},
    "CLIPTextEncode": {"input": {"required": {"text": ["STRING"]}}},
}


class Gateway:
    def __init__(self):
        self.info = copy.deepcopy(INFO)
        self.saved, self.active, self.calls = {}, None, []

    def __call__(self, url, method, path, body=None):
        self.calls.append((url, method, path, body))
        if path == "workflow/check":
            return inspect_workflow(normalize_workflow(body["workflow"]), self.info)
        if path == "workflow/off":
            self.active = None
            return {"ok": True}
        if path == "workflow" and method == "GET":
            return {"names": list(self.saved), "active": self.active}
        if path.startswith("workflow/export/"):
            return self.saved[path[16:]]
        if path == "workflow":
            bundle = normalize_workflow(body["workflow"])
            report = inspect_workflow(bundle, self.info)
            if body.get("use") and not report["ok"]:
                raise LibraryError("missing dependencies", 409, report)
            self.saved[body["name"]] = bundle
            if body.get("use"):
                self.active = body["name"]
            return {"ok": True}
        raise AssertionError(path)


def test_paths_are_normalized_without_rewriting_prompt():
    bundle = normalize_workflow(GRAPH)
    assert bundle["workflow"]["1"]["inputs"]["lora_name"] == "artist/style.safetensors"
    assert bundle["workflow"]["3"]["inputs"]["text"] == GRAPH["3"]["inputs"]["text"]
    assert GRAPH["1"]["inputs"]["lora_name"] == "artist\\style.safetensors"


@pytest.mark.parametrize("value", [
    [], {}, {"nodes": [], "links": []}, {"1": {"class_type": "SaveImage", "inputs": []}},
    {"1": {"class_type": 1, "inputs": {}}},
    {"1": {"class_type": "SaveImage", "inputs": {"images": ["404", 0]}}},
    {"1": {"class_type": "SaveImage", "inputs": {"images": ["1", -1]}}},
    {"1": {"class_type": "LoraLoader", "inputs": {"lora_name": "../outside.safetensors"}}},
    {"1": {"class_type": "LoraLoader", "inputs": {"lora_name": "C:\\private\\file.safetensors"}}},
])
def test_bad_imports_have_actionable_errors(value):
    with pytest.raises(WorkflowError):
        normalize_workflow(value)


def test_portable_bundle_and_prompt_wrapper():
    sources = {"models": {"loras/artist/style.safetensors": "https://example.com/author/model"},
               "nodes": {"MissingPlugin": "https://github.com/example/plugin"}}
    bundle = normalize_workflow({"format": FORMAT, "workflow": GRAPH, "sources": sources})
    assert normalize_workflow(bundle) == bundle
    assert normalize_workflow({"prompt": GRAPH, "client_id": "abc"})["workflow"] == bundle["workflow"]
    report = inspect_workflow(bundle, INFO)
    dep = report["dependencies"][0]
    assert dep["source_url"] == sources["models"]["loras/artist/style.safetensors"]
    assert dep["destination"].endswith("models/loras/artist/style.safetensors")
    assert dep["candidates"] == ["other/style.safetensors"]
    assert dep["status"] == "missing" and not report["ok"]


@pytest.mark.parametrize("url", ["javascript:alert(1)", "file:///tmp/model", "https://user:secret@example.com/a", "//example.com/a", "https://example.com/\na"])
def test_sources_cannot_be_script_or_credential_links(url):
    with pytest.raises(WorkflowError):
        normalize_workflow(GRAPH, {"models": {"style.safetensors": url}})


def test_missing_nodes_still_list_model_files_and_invalid_combos():
    graph = copy.deepcopy(GRAPH)
    graph["4"] = {"class_type": "KSampler", "inputs": {"sampler_name": "does-not-exist"}}
    info = {**INFO, "KSampler": {"input": {"required": {"sampler_name": [["euler"]], "steps": ["INT"]}}}}
    del info["LoraLoaderModelOnly"]
    report = inspect_workflow(normalize_workflow(graph), info)
    assert report["missing_nodes"] == ["LoraLoaderModelOnly"]
    assert report["dependencies"][0]["status"] == "unknown"
    assert report["unverified_models"] == ["1.lora_name"]
    assert len(report["invalid_inputs"]) == 2
    assert not report["ok"]


def test_offline_and_unknown_custom_loader_are_never_marked_ready():
    bundle = normalize_workflow(GRAPH)
    report = inspect_workflow(bundle)
    assert not report["ok"] and not report["verified"]
    assert report["dependencies"][0]["status"] == "unknown"
    info = copy.deepcopy(INFO)
    info["LoraLoaderModelOnly"]["input"]["optional"]["lora_name"] = ["STRING"]
    assert not inspect_workflow(bundle, info)["ok"]


def test_offline_save_export_and_collision_do_not_switch_active(tmp_path):
    gateway = Gateway()
    path = tmp_path / "library.json"
    library = WorkflowLibrary(path, gateway)
    result = library.upload({"name": "My style", "workflow": GRAPH})
    assert not result["report"]["verified"] and not gateway.calls
    exported = WorkflowLibrary(path, gateway).export("My_style")
    assert exported["format"] == FORMAT
    with pytest.raises(LibraryError, match="同名"):
        library.upload({"name": "My style", "workflow": GRAPH})
    assert library.listing()["active"] is None
    with pytest.raises(LibraryError) as error:
        library.use("My_style", None)
    assert error.value.status == 503


def test_save_lora_template_without_installing_on_default_gateway(tmp_path, monkeypatch):
    library = WorkflowLibrary(tmp_path / "library.json", Gateway())
    installs = []
    monkeypatch.setattr(library, "_automatic_install", lambda *args: installs.append(args) or True)
    body = {"name": "preview", "workflow": GRAPH, "auto_install": False}
    saved = library.upload(body, "http://first")
    assert not saved["report"]["ok"] and saved["active"] is None and not installs
    with pytest.raises(LibraryError):
        library.upload({**body, "name": "invalid", "auto_install": "false"}, "http://first")
    library.upload({"name": "default", "workflow": GRAPH}, "http://first")
    assert len(installs) == 1


def test_explicit_mapping_and_restart_restore(tmp_path):
    gateway = Gateway()
    path = tmp_path / "library.json"
    library = WorkflowLibrary(path, gateway)
    sources = {"models": {"loras/artist/style.safetensors": "https://example.com/model"}}
    library.upload({"name": "style", "workflow": GRAPH, "sources": sources})
    with pytest.raises(LibraryError) as error:
        library.use("style", "http://first")
    assert error.value.status == 409 and gateway.active is None
    result = library.map_models({"name": "style", "mappings": [{"node_id": "1", "input": "lora_name", "filename": "other/style.safetensors"}]}, "http://first")
    assert result["report"]["ok"]
    assert library.export("style")["sources"]["models"]["loras/other/style.safetensors"] == "https://example.com/model"
    library.use("style", "http://first")
    gateway.saved, gateway.active = {}, None
    restarted = WorkflowLibrary(path, gateway)
    restarted.sync("http://new", "new-instance")
    assert gateway.active == "style"
    assert gateway.saved["style"]["workflow"]["1"]["inputs"]["lora_name"] == "other/style.safetensors"
    calls = len(gateway.calls)
    restarted.sync("http://new")
    assert len(gateway.calls) == calls + 1
    assert gateway.calls[-1][2] == "workflow" and gateway.calls[-1][1] == "GET"
    restarted.sync("http://new", "another-instance")
    assert len(gateway.calls) > calls
    gateway.saved, gateway.active = {}, None
    restarted.sync("http://new", "another-instance")
    assert gateway.active == "style" and "style" in gateway.saved


def test_failed_restore_keeps_saved_selection_and_blocks_default_fallback(tmp_path):
    gateway = Gateway()
    gateway.info["LoraLoaderModelOnly"]["input"]["optional"]["lora_name"][0] = ["artist/style.safetensors"]
    library = WorkflowLibrary(tmp_path / "library.json", gateway)
    library.upload({"name": "style", "workflow": GRAPH})
    library.use("style", "http://first")
    gateway.info["LoraLoaderModelOnly"]["input"]["optional"]["lora_name"][0] = []
    with pytest.raises(LibraryError):
        library.sync("http://new")
    assert library.listing()["active"] == "style" and library.last_error
    assert gateway.active is None
    library.off(None)
    library.sync("http://new")
    assert library.last_error is None


def test_active_workflow_cannot_be_overwritten_or_remapped(tmp_path):
    gateway = Gateway()
    gateway.info["LoraLoaderModelOnly"]["input"]["optional"]["lora_name"][0] = ["artist/style.safetensors"]
    library = WorkflowLibrary(tmp_path / "library.json", gateway)
    library.upload({"name": "style", "workflow": GRAPH})
    library.use("style", "http://first")
    with pytest.raises(LibraryError):
        library.upload({"name": "style", "workflow": GRAPH, "overwrite": True})
    with pytest.raises(LibraryError):
        library.map_models({"name": "style", "mappings": []}, "http://first")
    assert library.listing()["active"] == "style"


def test_sources_update_survives_portable_export(tmp_path):
    library = WorkflowLibrary(tmp_path / "library.json", Gateway())
    library.upload({"name": "style", "workflow": GRAPH})
    sources = {"nodes": {"LoraLoaderModelOnly": "https://example.com/node"}, "models": {"style.safetensors": "https://example.com/model"}}
    library.update_sources({"name": "style", "sources": sources}, None)
    assert normalize_workflow(library.export("style"))["sources"] == sources


def test_corrupt_library_is_never_silently_overwritten(tmp_path):
    path = tmp_path / "library.json"
    path.write_text("damaged")
    library = WorkflowLibrary(path, Gateway())
    with pytest.raises(LibraryError):
        library.upload({"name": "style", "workflow": GRAPH})
    assert path.read_text() == "damaged"


def test_first_upgrade_adopts_existing_gateway_workflows(tmp_path):
    gateway = Gateway()
    gateway.info["LoraLoaderModelOnly"]["input"]["optional"]["lora_name"][0] = ["artist/style.safetensors"]
    gateway.saved["old"] = normalize_workflow(GRAPH)
    gateway.active = "old"
    library = WorkflowLibrary(tmp_path / "library.json", gateway)
    library.sync("http://current")
    assert library.listing()["active"] == "old" and library.listing()["names"] == ["old"]
    assert library.export("old")["workflow"] == normalize_workflow(GRAPH)["workflow"]


@pytest.mark.parametrize("value,kind", [(None, "STRING"), ("bad", "INT"), (True, "FLOAT"), (1, "BOOLEAN")])
def test_invalid_scalar_input_types_block_activation(value, kind):
    graph = {"1": {"class_type": "Example", "inputs": {"value": value}}}
    report = inspect_workflow(normalize_workflow(graph), {"Example": {"input": {"required": {"value": [kind]}}}})
    assert not report["ok"] and report["invalid_inputs"]


def test_panel_routes_allow_offline_save_but_require_session(services):
    _, panel = services
    client = TestClient(panel.app)
    headers = {"Cookie": "koma_session=" + panel.make_session_token()}
    assert client.post("/api/workflows", json={"name": "style", "workflow": GRAPH}).status_code == 401
    r = client.post("/api/workflows", json={"name": "style", "workflow": GRAPH}, headers=headers)
    assert r.status_code == 200 and not r.json()["report"]["verified"]
    assert client.get("/api/up/workflow", headers=headers).json()["names"] == ["style"]
    assert client.get("/api/workflows/export/style", headers=headers).json()["format"] == FORMAT
    assert client.post("/api/workflows/use", json={"name": "style"}, headers=headers).status_code == 503
    assert client.post("/api/workflows", json=[], headers=headers).status_code == 400
    assert client.post("/api/workflows", content=b"x" * (2*1024*1024+1), headers=headers).status_code == 413


def test_gateway_named_check_does_not_switch_and_failed_use_preserves_active(services, monkeypatch):
    gateway, _ = services
    async def report(bundle):
        return inspect_workflow(bundle, INFO)
    monkeypatch.setattr(gateway, "workflow_report", report)
    client = TestClient(gateway.app)
    headers = {"Authorization": "Bearer " + KEY}
    assert client.post("/workflow", json={"name": "old", "workflow": {"2": GRAPH["2"]}}, headers=headers).status_code == 200
    assert client.post("/workflow", json={"name": "style", "workflow": GRAPH, "use": False}, headers=headers).status_code == 200
    checked = client.post("/workflow/check", json={"name": "style"}, headers=headers)
    assert checked.status_code == 200 and not checked.json()["ok"]
    assert gateway.active_workflow_name() == "old"
    assert client.post("/workflow/use", json={"name": "style"}, headers=headers).status_code == 409
    assert gateway.active_workflow_name() == "old"
    assert client.get("/workflow/export/style", headers=headers).json()["format"] == FORMAT
    assert client.get("/workflow/export/style").status_code == 401


def test_panel_generation_stops_when_saved_workflow_restore_fails(services, monkeypatch):
    _, panel = services
    def fail(*args):
        raise LibraryError("缺少 LoRA", 409)
    monkeypatch.setattr(panel.WORKFLOW_LIBRARY, "sync", fail)
    panel.STATE.update(url="http://test", phase="ready")
    r = TestClient(panel.app).post("/api/generate", json={"prompt": "test"}, headers={"Authorization": "Bearer client-key"})
    assert r.status_code == 409 and "LoRA" in r.json()["error"]
