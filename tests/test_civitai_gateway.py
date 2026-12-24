import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from support.mock_comfy import PNG
from test_regressions import KEY, services
from workflow_support import normalize_workflow, workflow_hash


AUTH = {"Authorization": "Bearer " + KEY}
DATA = b"verified file"
SHA256 = hashlib.sha256(DATA).hexdigest()
FILE = {"sha256": SHA256, "filename": "original.safetensors", "size": len(DATA)}
MANAGED = f"civ_123_456_{SHA256[:12]}.safetensors"


@pytest.fixture
def runtime(services, monkeypatch, tmp_path):
    gateway, _ = services
    root = tmp_path / "ComfyUI"
    directory = root / "models" / "loras"
    directory.mkdir(parents=True)
    monkeypatch.setattr(gateway.MODEL_CACHE, "comfy_root", root)
    monkeypatch.setattr(gateway.MODEL_CACHE, "root", tmp_path)
    monkeypatch.setattr(gateway, "UNET", "default.safetensors")
    monkeypatch.setattr(gateway, "LORA", "anime.safetensors")
    monkeypatch.setattr(gateway, "LORA_STR", 1.0)
    monkeypatch.setattr(gateway, "TURBO", "dmd.safetensors")
    monkeypatch.setattr(gateway, "TURBO_STR", 0.8)
    choices = ["anime.safetensors", "dmd.safetensors"]
    info = {loader: {"input": {"required": {"lora_name": [choices], "strength_model": ["FLOAT"]}}}
            for loader in ("LoraLoaderModelOnly", "LoraLoader")}
    info["CheckpointLoaderSimple"] = {"input": {"required": {"ckpt_name": [["a.ckpt", "b.ckpt", "c.ckpt"]]}}}
    requests, runs, outputs = [], [], []

    def handle(request):
        requests.append(request.url.path)
        assert request.url.path == "/object_info"
        return httpx.Response(200, json=info)

    async def capture(graph, timeout, *args, **kwargs):
        runs.append(graph)
        outputs.append(kwargs.get('output_ids'))
        return PNG

    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: real_client(transport=httpx.MockTransport(handle), **kwargs))
    monkeypatch.setattr(gateway, "_run_once", capture)
    client = TestClient(gateway.app)
    return SimpleNamespace(client=client, gateway=gateway, directory=directory, info=info, choices=choices,
                           requests=requests, runs=runs, outputs=outputs)


def check(runtime, **body):
    result = runtime.client.post("/loras/check", headers=AUTH, json={"files": [], **body})
    assert result.status_code == 200, result.text
    return result.json()


def custom_bundle():
    return normalize_workflow({
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "unrelated.safetensors"}},
        "2": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "a.ckpt"}},
        "3": {"class_type": "LoraLoaderModelOnly", "inputs": {
            "model": ["2", 0], "lora_name": "anime.safetensors", "strength_model": 1}},
        "4": {"class_type": "KSamplerAdvanced", "inputs": {
            "model": ["3", 0], "steps": 10, "start_at_step": 0, "end_at_step": 10,
            "positive": ["positive", 0], "negative": ["negative", 0], "latent_image": ["latent", 0],
            "add_noise": "enable", "noise_seed": 0, "cfg": 1.0, "sampler_name": "euler",
            "scheduler": "simple", "return_with_leftover_noise": "disable"}},
        "5": {"class_type": "LoraLoaderModelOnly", "inputs": {
            "model": ["1", 0], "lora_name": "dmd.safetensors", "strength_model": 1}},
        "clip": {"class_type": "CLIPLoader", "inputs": {"clip_name": "other.safetensors", "type": "stable_diffusion"}},
        "positive": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 1], "text": ""}},
        "negative": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["clip", 0], "text": ""}},
        "latent": {"class_type": "EmptyLatentImage", "inputs": {"width": 512, "height": 512, "batch_size": 1}},
        "decode": {"class_type": "VAEDecode", "inputs": {"samples": ["4", 0], "vae": ["2", 2]}},
        "save": {"class_type": "SaveImage", "inputs": {"images": ["decode", 0], "filename_prefix": "test"}},
    })


def managed_request(runtime, name=MANAGED, bundle=None):
    runtime.choices.append(name)
    (runtime.directory / name).write_bytes(DATA)
    snapshot = check(runtime, workflow=bundle, files=[FILE])
    assert snapshot["items"][0]["lora_name"] == name
    context = {key: snapshot[key] for key in ("instance", "base_name", "workflow_hash")}
    context["files"] = [{"sha256": SHA256, "lora_name": name, "versionId": 123, "fileId": 456}]
    return {"prompt": "landscape", "workflow_bundle": bundle, "lora_context": context,
            "loras": [{"lora_name": name, "strength_model": 0.65}]}


def test_authenticated_probe_reports_enabled_builtin_branch(runtime, monkeypatch):
    assert runtime.client.post("/loras/check", json={"files": []}).status_code == 401
    assert not runtime.requests
    result = check(runtime)
    assert result["ok"] and result["can_append"] and result["can_clip"] and not result["reason"]
    assert result["instance"] == runtime.gateway.CLIENT_ID and not result["workflow_hash"]
    assert result["base_name"] == "default.safetensors"
    assert result["active_loras"] == ["anime.safetensors", "dmd.safetensors"]
    assert not result["workflow_ready"] and "缺少节点" in result["workflow_reason"]
    assert result["free_bytes"] > 0 and result["items"] == []
    monkeypatch.setattr(runtime.gateway, "LORA_STR", 0)
    assert check(runtime)["active_loras"] == ["dmd.safetensors"]


@pytest.mark.parametrize("files", [None, {}, [None], [FILE] * 17, [{**FILE, "sha256": SHA256[:12]}],
                                  [{**FILE, "filename": "../test.safetensors"}], [{**FILE, "filename": "test.ckpt"}],
                                  [{**FILE, "size": True}], [{**FILE, "size": 0}]])
def test_check_rejects_bad_files_before_contacting_comfy(runtime, files):
    response = runtime.client.post("/loras/check", headers=AUTH, json={"files": files})
    assert response.status_code == 400
    assert not runtime.requests


def test_custom_branch_resolves_form_then_locked_values(runtime):
    bundle = custom_bundle()
    values = {"2.ckpt_name": "b.ckpt", "3.strength_model": 0}
    result = check(runtime, workflow=bundle, workflow_values=values)
    assert result["base_name"] == "b.ckpt" and result["active_loras"] == []
    assert result["can_append"] and not result["can_clip"]
    bundle["locked_values"] = {"2.ckpt_name": "c.ckpt", "3.strength_model": 0.5}
    result = check(runtime, workflow=bundle, workflow_values=values)
    assert result["base_name"] == "c.ckpt" and result["active_loras"] == ["anime.safetensors"]
    assert result["workflow_hash"] == workflow_hash(bundle)


@pytest.mark.parametrize("builtin", [True, False])
@pytest.mark.parametrize("modern", [True, False])
def test_workflow_dependencies_are_checked_independently_after_overrides(runtime, builtin, modern):
    gateway = runtime.gateway
    bundle = None if builtin else custom_bundle()
    graph = gateway.build_workflow("", "", 1024, 1024, 25, 1, 0) if builtin else bundle["workflow"]
    for node in graph.values():
        runtime.info.setdefault(node["class_type"], {"input": {"required": {}}})
    runtime.info["UNETLoader"]["input"]["required"]["unet_name"] = [[graph["1"]["inputs"]["unet_name"]]]
    runtime.info["CLIPLoader"]["input"]["required"]["clip_name"] = [[gateway.CLIP if builtin else "other.safetensors"]]
    if builtin:
        runtime.info["VAELoader"]["input"]["required"]["vae_name"] = [[gateway.VAE]]
    else:
        runtime.info["CheckpointLoaderSimple"]["input"]["required"]["ckpt_name"] = [["b.ckpt", "c.ckpt"]]
    if modern:
        for node_class in ("UNETLoader", "CheckpointLoaderSimple", "LoraLoaderModelOnly"):
            fields = runtime.info[node_class]["input"]["required"]
            for key, spec in fields.items():
                if isinstance(spec[0], list):
                    fields[key] = ["COMBO", {"options": spec[0]}]
    assert check(runtime, workflow=bundle)["workflow_ready"] == builtin
    values = {} if builtin else {"2.ckpt_name": "b.ckpt"}
    if not builtin:
        bundle["locked_values"] = {"2.ckpt_name": "c.ckpt"}
    result = check(runtime, workflow=bundle, workflow_values=values)
    assert result["workflow_ready"] and not result["workflow_reason"]
    assert result["base_name"] == (gateway.UNET if builtin else "c.ckpt")
    runtime.info["UNETLoader"]["input"]["required"]["unet_name"] = [[]]
    missing = check(runtime, workflow=bundle, workflow_values=values)
    assert not missing["workflow_ready"] and graph["1"]["inputs"]["unet_name"] in missing["workflow_reason"]
    assert missing["can_append"] and not missing["reason"]
    assert runtime.requests == ["/object_info"] * 3


@pytest.mark.parametrize("mode", ["none", "multiple", "cycle", "missing_loader", "custom"])
def test_no_automatic_append_for_ambiguous_or_missing_graph(runtime, mode):
    bundle = custom_bundle()
    graph = bundle["workflow"]
    if mode == "none":
        graph["4"]["class_type"] = "LatentUpscale"
    elif mode == "multiple":
        graph["6"] = graph["4"]
    elif mode == "cycle":
        graph["3"]["inputs"]["model"] = ["3", 0]
    elif mode == "missing_loader":
        del runtime.info["LoraLoaderModelOnly"]
    else:
        graph["3"]["class_type"] = "ModelMergeSimple"
    result = check(runtime, workflow=bundle)
    assert not result["can_append"] and not result["can_clip"] and result["reason"]


@pytest.mark.parametrize("node_id,changes", [
    ("save", {"mode": 2}), ("decode", {"mode": 4}), ("4", {"_meta": {"disabled": True}}),
    ("4", {"enabled": False}), ("4", {"mode": 2}), ("4", {"mode": 4}), ("3", {"bypass": True}),
    ("2", {"muted": True}), ("positive", {"flags": {"disabled": True}}), ("clip", {"mode": 2}),
    ("latent", {"mode": 4}),
])
def test_disabled_or_bypassed_branches_cannot_run(runtime, node_id, changes):
    bundle = custom_bundle()
    bundle["workflow"][node_id].update(changes)
    result = check(runtime, workflow=bundle)
    assert not result["can_append"] and result["reason"]
    request = managed_request(runtime, bundle=bundle)
    response = runtime.client.post("/v1/images/generations", headers=AUTH, json=request)
    assert response.status_code == 409 and not runtime.runs


@pytest.mark.parametrize("node_id,changes", [
    ("4", {"steps": 0}), ("4", {"start_at_step": 10}), ("4", {"start_at_step": 3, "end_at_step": 2}),
    ("4", {"latent_image": ["2", 0]}), ("4", {"enabled": False}), ("3", {"bypass": True}),
    ("4", {"model": ["3", 1]}), ("3", {"model": ["2", 1]}), ("4", {"positive": ["positive", 1]}),
    ("positive", {"clip": ["2", 0]}), ("negative", {"clip": ["clip", 1]}), ("negative", {"clip": ["3", 1]}),
    ("decode", {"samples": ["latent", 0]}), ("decode", {"samples": ["4", 1]}), ("decode", {"vae": ["2", 1]}),
    ("save", {"images": ["decode", 1]}), ("save", {"images": ["4", 0]}),
    ("3", {"strength_model": True}), ("3", {"strength_model": "0"}), ("3", {"strength_model": ["5", 0]}),
    ("3", {"strength_model": 5}), ("3", {"strength_model": None}), ("3", {"strength_clip": 1}),
])
def test_invalid_sampling_links_and_weights_are_rejected(runtime, node_id, changes):
    bundle = custom_bundle()
    bundle["workflow"][node_id]["inputs"].update(changes)
    result = check(runtime, workflow=bundle)
    assert not result["can_append"] and not result["can_clip"] and result["reason"]


def test_preflight_and_generation_check_real_output_and_sampling_window(runtime):
    bundle = custom_bundle()
    graph = bundle["workflow"]
    output = graph.pop("save")
    assert not check(runtime, workflow=bundle)["can_append"]
    graph["preview"] = {**output, "class_type": "PreviewImage"}
    assert check(runtime, workflow=bundle)["can_append"]
    graph["image"] = {"class_type": "LoadImage", "inputs": {"image": "reference.png"}}
    graph["save"] = {"class_type": "SaveImage", "inputs": {"images": ["image", 0]}}
    assert not check(runtime, workflow=bundle)["can_append"]
    request = managed_request(runtime, bundle=bundle)
    assert runtime.client.post("/v1/images/generations", headers=AUTH, json=request).status_code == 409
    graph["save"] = output
    graph["4"]["inputs"].update(steps="%steps%", start_at_step=3)
    assert check(runtime, workflow=bundle)["can_append"]
    assert not check(runtime, workflow=bundle, steps=3)["can_append"]
    request = managed_request(runtime, bundle=bundle)
    request["steps"] = 3
    assert runtime.client.post("/v1/images/generations", headers=AUTH, json=request).status_code == 409
    assert not runtime.runs


def test_only_verified_sampler_output_is_returned(runtime):
    bundle = custom_bundle()
    bundle['workflow']['other'] = {'class_type': 'SaveImagePlus', 'inputs': {'images': ['source', 0]}}
    bundle['workflow']['source'] = {'class_type': 'LoadImage', 'inputs': {'image': 'source.png'}}
    request = managed_request(runtime, bundle=bundle)
    result = runtime.client.post('/v1/images/generations', headers=AUTH, json=request)
    assert result.status_code == 200, result.text
    assert runtime.outputs == [{'save'}]
    outputs = {key: {'images': [{'filename': name, 'type': 'output'}]} for key, name in (
        ('save', 'generated.png'), ('other', 'source.png'))}

    async def get(url, params=None):
        if url.endswith('/view'):
            assert params['filename'] == 'generated.png'
            return httpx.Response(200, content=PNG, request=httpx.Request('GET', url))
        history = {'job': {'status': {'completed': True}, 'outputs': outputs}}
        return httpx.Response(200, json=history, request=httpx.Request('GET', url))

    def retrieve():
        return asyncio.run(runtime.gateway._wait_comfy(SimpleNamespace(get=get), 'job', 5, None, None,
                                                        output_ids=runtime.outputs[0]))

    assert retrieve() == PNG
    del outputs['save']
    with pytest.raises(RuntimeError, match='no images'):
        retrieve()


def test_inherited_civitai_slot_allows_appending_but_rejects_replacement(runtime):
    bundle = custom_bundle()
    original = b'original lora'
    name = f'civ_111_222_{hashlib.sha256(original).hexdigest()[:12]}.safetensors'
    bundle['workflow']['3']['inputs']['lora_name'] = name
    (runtime.directory / name).write_bytes(original)
    runtime.choices.append(name)
    request = managed_request(runtime, bundle=bundle)
    request['loras'].insert(0, {'node_id': '3', 'lora_name': name, 'strength_model': 0.7})
    result = runtime.client.post('/v1/images/generations', headers=AUTH, json=request)
    assert result.status_code == 200, result.text
    (runtime.directory / name).write_bytes(b'changed')
    assert runtime.client.post('/v1/images/generations', headers=AUTH, json=request).status_code == 409
    request['loras'][0]['lora_name'] = 'civ_222_333_aaaaaaaaaaaa.safetensors'
    result = runtime.client.post('/v1/images/generations', headers=AUTH, json=request)
    assert result.status_code == 409 and '未经本节点核验' in result.text


def test_clip_strength_must_feed_both_encoders_from_the_selected_slot(runtime):
    bundle = custom_bundle()
    graph = bundle["workflow"]
    graph["3"]["class_type"] = "LoraLoader"
    graph["3"]["inputs"].update(clip=["2", 1], strength_clip=0)
    graph["negative"]["inputs"]["clip"] = ["2", 1]
    request = managed_request(runtime, bundle=bundle)
    request["loras"][0].update(node_id="3", strength_clip=0.4)
    result = runtime.client.post("/v1/images/generations", headers=AUTH, json=request)
    assert result.status_code == 409 and "CLIP" in result.json()["error"]["message"] and not runtime.runs
    for key in ("positive", "negative"):
        graph[key]["inputs"]["clip"] = ["3", 1]
    request = managed_request(runtime, bundle=bundle)
    request["loras"][0].update(node_id="3", strength_clip=0.4)
    assert runtime.client.post("/v1/images/generations", headers=AUTH, json=request).status_code == 200
    graph["3"]["inputs"]["clip"] = ["3", 1]
    assert not check(runtime, workflow=bundle)["can_append"]


def test_unmanaged_generations_keep_custom_output_compatibility(runtime):
    bundle = custom_bundle()
    bundle["workflow"]["save"]["class_type"] = "CustomImageWriter"
    payload = {"prompt": "landscape", "workflow_bundle": bundle, "loras": [{"lora_name": "manual.safetensors"}]}
    assert runtime.client.post("/v1/images/generations", headers=AUTH, json=payload).status_code == 200
    assert len(runtime.runs) == 1 and not runtime.requests


@pytest.mark.parametrize("field,value", [("strength_model", True), ("strength_model", "0.5"),
                                         ("strength_clip", False), ("strength_clip", "0.5")])
def test_managed_weights_do_not_coerce_booleans_or_text(runtime, field, value):
    request = managed_request(runtime)
    request["loras"][0][field] = value
    response = runtime.client.post("/v1/images/generations", headers=AUTH, json=request)
    assert response.status_code == 422 and not runtime.runs


@pytest.mark.parametrize("image,mask", [(None, None), ("input.png", None), ("input.png", "mask.png")])
def test_builtin_upscaled_output_reaches_txt2img_img2img_and_inpaint(runtime, monkeypatch, image, mask):
    gateway = runtime.gateway
    monkeypatch.setattr(gateway, "UPSCALE_MODEL", "upscale.pth")
    graph = gateway.build_workflow("", "", 1024, 1024, 20, 1, 0, upscale=True,
                                   init_image_name=image, mask_image_name=mask)
    assert gateway._lora_branch(graph)[0] == gateway.UNET
    upscale = next(node for node in graph.values() if node["class_type"] == "ImageUpscaleWithModel")
    upscale["inputs"]["image"] = ["6", 0]
    assert gateway._lora_branch(graph)[3]


def test_only_enumerated_files_with_matching_full_hash_are_usable(runtime, monkeypatch):
    import model_cache
    real_digest = model_cache.digest
    reads = []

    def count_digest(path):
        reads.append(path.name)
        return real_digest(path)

    monkeypatch.setattr(model_cache, "digest", count_digest)
    (runtime.directory / FILE["filename"]).write_bytes(b"X" * len(DATA))
    renamed = runtime.directory / "moss" / "细节增强.safetensors"
    renamed.parent.mkdir()
    renamed.write_bytes(DATA)
    runtime.choices.extend([FILE["filename"], "../untrusted.safetensors"])
    assert not check(runtime, files=[FILE])["items"][0]["available"]
    runtime.choices.append("moss\\细节增强.safetensors")
    result = check(runtime, files=[{**FILE, "sha256": SHA256.upper()}])
    assert result["items"] == [{"available": True, "sha256": SHA256, "lora_name": "moss/细节增强.safetensors"}]
    assert reads == [FILE["filename"], renamed.name]
    renamed.write_bytes(b"changed size")
    assert not check(runtime, files=[FILE])["items"][0]["available"]


def test_read_only_dataset_links_can_be_reused(runtime, tmp_path):
    target = tmp_path / "dataset.safetensors"
    target.write_bytes(DATA)
    link = runtime.directory / MANAGED
    try:
        link.symlink_to(target)
    except OSError:
        link.hardlink_to(target)
    runtime.choices.append(MANAGED)
    assert check(runtime, files=[FILE])["items"][0]["lora_name"] == MANAGED


def test_context_pins_builtin_and_validates_renamed_file_at_generation(runtime):
    request = managed_request(runtime, "中文别名.safetensors")
    runtime.gateway.WF_ACTIVE.write_text("other-workflow")
    request["loras"][0]["strength_clip"] = 0.4
    result = runtime.client.post("/v1/images/generations", headers=AUTH, json=request)
    assert result.status_code == 200, result.text
    graph = runtime.runs[-1]
    added = graph[graph["7"]["inputs"]["model"][0]]
    assert added["class_type"] == "LoraLoader" and added["inputs"]["strength_clip"] == 0.4
    assert graph["1"]["inputs"]["unet_name"] == "default.safetensors"
    assert runtime.gateway.STATS["last_workflow"] is None


@pytest.mark.parametrize("change", ["node", "workflow", "base", "locked", "file", "missing", "hidden", "hash", "slot", "clip"])
def test_stale_context_cannot_run_on_final_graph(runtime, change):
    request = managed_request(runtime, bundle=custom_bundle())
    if change == "node":
        request["lora_context"]["instance"] = "previous-process"
    elif change == "workflow":
        request["workflow_bundle"]["workflow"]["1"]["inputs"]["unet_name"] = "other.safetensors"
    elif change == "base":
        request["workflow_bundle"]["locked_values"] = {"2.ckpt_name": "c.ckpt"}
    elif change == "locked":
        request["workflow_bundle"]["locked_values"] = {"6.strength_model": 0.2}
    elif change == "file":
        (runtime.directory / MANAGED).write_bytes(b"replaced")
    elif change == "missing":
        (runtime.directory / MANAGED).unlink()
    elif change == "hidden":
        runtime.choices.remove(MANAGED)
    elif change == "hash":
        request["lora_context"]["files"][0]["sha256"] = SHA256[:12] + "0" * 52
    elif change == "slot":
        request["loras"] = []
    else:
        request["loras"][0]["strength_clip"] = 0.5
    result = runtime.client.post("/v1/images/generations", headers=AUTH, json=request)
    assert result.status_code == 409, result.text
    assert not runtime.runs


def test_dynamic_managed_name_protects_generation_without_context(runtime):
    request = managed_request(runtime)
    del request["lora_context"]
    assert runtime.client.post("/v1/images/generations", headers=AUTH, json=request).status_code == 200
    (runtime.directory / MANAGED).write_bytes(b"replaced")
    assert runtime.client.post("/v1/images/generations", headers=AUTH, json=request).status_code == 409
    request["workflow_bundle"] = {"1": {"class_type": "SaveImage", "inputs": {}}}
    assert runtime.client.post("/v1/images/generations", headers=AUTH, json=request).status_code == 409
    assert len(runtime.runs) == 1


def test_stream_preserves_preflight_and_effective_custom_graph(runtime):
    bundle = custom_bundle()
    bundle["locked_values"] = {"2.ckpt_name": "c.ckpt"}
    request = managed_request(runtime, "alias.safetensors", bundle)
    request["workflow_values"] = {"2.ckpt_name": "b.ckpt"}
    response = runtime.client.post("/generate-stream", headers=AUTH, json=request)
    assert "event: final" in response.text
    graph = runtime.runs[0]
    assert graph["2"]["inputs"]["ckpt_name"] == "c.ckpt"
    assert graph[graph["4"]["inputs"]["model"][0]]["inputs"]["lora_name"] == "alias.safetensors"
    assert graph["positive"]["inputs"]["clip"] == ["2", 1]
    assert graph["negative"]["inputs"]["clip"] == ["clip", 0]
    request["lora_context"]["instance"] = "stale"
    response = runtime.client.post("/generate-stream", headers=AUTH, json=request)
    assert "event: error" in response.text and len(runtime.runs) == 1


@pytest.mark.parametrize("workflow,clip_strength", [("anime_8step_2x", 0.35), ("marker_512_test", 0.0)])
def test_shipped_workflows_preserve_original_sampling_and_output_paths(runtime, workflow, clip_strength):
    source = Path(__file__).resolve().parents[1] / "workflows" / f"{workflow}.json"
    bundle = normalize_workflow(json.loads(source.read_text(encoding="utf-8")))
    original = bundle["workflow"]
    report = check(runtime, workflow=bundle)
    assert report["can_append"] and report["can_clip"]
    assert report["base_name"] == original["1"]["inputs"]["unet_name"]
    assert report["active_loras"] == [original[key]["inputs"]["lora_name"] for key in ("4", "5") if key in original]
    request = managed_request(runtime, bundle=bundle)
    request["loras"][0]["strength_clip"] = clip_strength
    request.update(seed=42, size="768x768", negative_prompt="avoid")
    response = runtime.client.post("/v1/images/generations", headers=AUTH, json=request)
    assert response.status_code == 200, response.text
    graph = runtime.runs[0]
    assert len(graph) == len(original) + 1
    sampler = graph["9"]
    added_id, port = sampler["inputs"]["model"]
    assert port == 0 and added_id not in original
    assert sampler["class_type"] == "KSampler"
    assert sampler["inputs"] == {**original["9"]["inputs"], "model": [added_id, 0], "seed": 42}
    added = graph[added_id]
    assert added["class_type"] == ("LoraLoader" if clip_strength else "LoraLoaderModelOnly")
    assert added["inputs"]["model"] == original["9"]["inputs"]["model"]
    assert added["inputs"]["lora_name"] == MANAGED and added["inputs"]["strength_model"] == 0.65
    if clip_strength:
        assert added["inputs"]["clip"] == original["6"]["inputs"]["clip"]
        assert added["inputs"]["strength_clip"] == clip_strength
    for key, text in (("6", "landscape"), ("7", "avoid")):
        clip = [added_id, 1] if clip_strength else original[key]["inputs"]["clip"]
        assert graph[key]["inputs"] == {"text": text, "clip": clip}
    for key in original.keys() - {"6", "7", "8", "9"}:
        assert graph[key] == original[key]
    assert any(node["class_type"] == "SaveImage" for node in graph.values())
    original["9"]["inputs"]["denoise"] = 0
    assert not check(runtime, workflow=bundle)["can_append"]


def test_context_cannot_silently_drop_clip_only_lora(runtime):
    request = managed_request(runtime, "alias.safetensors")
    request["loras"][0].update(strength_model=0, strength_clip=0.25)
    response = runtime.client.post("/v1/images/generations", headers=AUTH, json=request)
    assert response.status_code == 409 and "CLIP" in response.json()["error"]["message"]
    assert not runtime.runs
