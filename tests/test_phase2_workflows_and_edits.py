"""Phase 2 (v2.1) verification: UI-JSON -> API-JSON, Multi-LoRA slots, img2img, inpaint & /v1/images/edits."""
import base64
import json
import httpx
from fastapi.testclient import TestClient

from workflow_support import convert_ui_to_api, extract_lora_slots, inspect_workflow, WorkflowError
from test_regressions import services
import pytest

TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
TINY_PNG_B64 = base64.b64encode(TINY_PNG).decode("ascii")


SAMPLE_OBJECT_INFO = {
    "UNETLoader": {"input": {"required": {"unet_name": [["moss.safetensors"]], "weight_dtype": [["default", "fp8_e4m3fn"]]}}},
    "LoraLoaderModelOnly": {"input": {"required": {"model": ["MODEL"], "lora_name": [["style.safetensors"]], "strength_model": ["FLOAT"]}}},
    "KSampler": {
        "input": {
            "required": {
                "model": ["MODEL"],
                "seed": ["INT", {"control_after_generate": True}],
                "steps": ["INT"],
                "cfg": ["FLOAT"],
                "sampler_name": [["er_sde", "euler"]],
                "scheduler": [["simple", "normal"]],
                "positive": ["CONDITIONING"],
                "negative": ["CONDITIONING"],
                "latent_image": ["LATENT"],
                "denoise": ["FLOAT"],
            }
        }
    },
    "SaveImage": {"input": {"required": {"images": ["IMAGE"], "filename_prefix": ["STRING"]}}},
}


SAMPLE_UI_WORKFLOW = {
    "last_node_id": 6,
    "last_link_id": 3,
    "nodes": [
        {"id": 1, "type": "UNETLoader", "widgets_values": ["moss.safetensors", "default"], "inputs": [], "outputs": [{"name": "MODEL", "links": [1]}]},
        {"id": 2, "type": "Reroute", "inputs": [{"name": "", "link": 1}], "outputs": [{"name": "MODEL", "links": [2]}]},
        {"id": 3, "type": "LoraLoaderModelOnly", "inputs": [{"name": "model", "link": 2}], "widgets_values": ["style.safetensors", 0.75], "outputs": [{"name": "MODEL", "links": [3]}]},
        {"id": 4, "type": "KSampler", "inputs": [{"name": "model", "link": 3}], "widgets_values": [12345, "randomize", 8, 1.5, "er_sde", "simple", 0.9]},
        {"id": 5, "type": "Note", "widgets_values": ["UI comment only"]},
        {"id": 6, "type": "SaveImage", "mode": 4, "widgets_values": ["bypassed"]},
    ],
    "links": [
        [1, 1, 0, 2, 0, "MODEL"],
        [2, 2, 0, 3, 0, "MODEL"],
        [3, 3, 0, 4, 0, "MODEL"],
    ],
}


def test_convert_ui_to_api_resolves_reroute_control_after_generate_and_skips_muted():
    bundle = convert_ui_to_api(SAMPLE_UI_WORKFLOW, SAMPLE_OBJECT_INFO)
    wf = bundle["workflow"]
    assert set(wf.keys()) == {"1", "3", "4"}
    assert wf["3"]["inputs"]["model"] == ["1", 0]
    assert wf["3"]["inputs"]["lora_name"] == "style.safetensors"
    assert wf["3"]["inputs"]["strength_model"] == 0.75
    # Verify "randomize" control_after_generate widget was skipped properly
    assert wf["4"]["inputs"]["seed"] == 12345
    assert wf["4"]["inputs"]["steps"] == 8
    assert wf["4"]["inputs"]["cfg"] == 1.5
    assert wf["4"]["inputs"]["sampler_name"] == "er_sde"
    assert wf["4"]["inputs"]["scheduler"] == "simple"
    assert wf["4"]["inputs"]["denoise"] == 0.9

    slots = extract_lora_slots(bundle)
    assert len(slots) == 1
    assert slots[0]["node_id"] == "3"
    assert slots[0]["lora_name"] == "style.safetensors"
    assert slots[0]["strength_model"] == 0.75

    report = inspect_workflow(bundle, SAMPLE_OBJECT_INFO)
    assert report["lora_slots"] == slots


def test_convert_ui_to_api_rejects_missing_node_type():
    bad = {"nodes": [{"id": 1, "type": "UnknownCustomNode", "widgets_values": []}], "links": []}
    with pytest.raises(WorkflowError, match="UnknownCustomNode"):
        convert_ui_to_api(bad, SAMPLE_OBJECT_INFO)


def test_build_workflow_img2img_inpaint_and_lora_overrides(services):
    gateway, _ = services
    wf_i2i = gateway.build_workflow("p", "n", 768, 768, 8, 1.0, 42, init_image_name="init.png", denoise=0.65)
    assert wf_i2i["60"]["class_type"] == "LoadImage"
    assert wf_i2i["60"]["inputs"]["image"] == "init.png"
    assert wf_i2i["6"]["class_type"] == "VAEEncode"
    assert wf_i2i["7"]["inputs"]["denoise"] == 0.65

    wf_inp = gateway.build_workflow("p", "n", 768, 768, 8, 1.0, 42, init_image_name="init.png", mask_image_name="mask.png", denoise=0.82, grow_mask_by=12)
    assert wf_inp["62"]["class_type"] == "LoadImage"
    assert wf_inp["64"]["class_type"] == "ImageToMask"
    assert wf_inp["6"]["class_type"] == "VAEEncodeForInpaint"
    assert wf_inp["6"]["inputs"]["grow_mask_by"] == 12
    assert wf_inp["7"]["inputs"]["denoise"] == 0.82

    # Multi-LoRA override: disable node 10 and dynamically chain extra LoRA before KSampler
    patched = gateway.apply_lora_overrides(
        wf_i2i,
        [
            {"node_id": "10", "lora_name": gateway.LORA, "strength_model": 1.0, "enabled": False},
            {"lora_name": "dynamic_style.safetensors", "strength_model": 0.6, "strength_clip": 0.2, "enabled": True},
        ],
    )
    if "10" in patched:
        assert patched["10"]["inputs"]["strength_model"] == 0.0
    ks_model = patched["7"]["inputs"]["model"]
    added = patched[ks_model[0]]
    assert added["class_type"] == "LoraLoader"
    assert added["inputs"]["lora_name"] == "dynamic_style.safetensors"
    assert added["inputs"]["strength_model"] == 0.6
    assert added["inputs"]["strength_clip"] == 0.2


def test_gateway_convert_and_images_edits_multipart_and_json(services, monkeypatch):
    gateway, _ = services
    seen = {"uploads": [], "prompts": []}

    def handle(request: httpx.Request):
        if request.url.path == "/object_info":
            return httpx.Response(200, json=SAMPLE_OBJECT_INFO)
        if request.url.path == "/upload/image":
            seen["uploads"].append(request.url.path)
            return httpx.Response(200, json={"name": f"up_{len(seen['uploads'])}.png", "subfolder": "", "type": "input"})
        if request.url.path == "/prompt":
            payload = json.loads(request.content)
            seen["prompts"].append(payload["prompt"])
            return httpx.Response(200, json={"prompt_id": "pid-edit"})
        if request.url.path == "/history/pid-edit":
            return httpx.Response(200, json={"pid-edit": {"status": {"completed": True}, "outputs": {"9": {"images": [{"filename": "out.png", "type": "output"}]}}}})
        if request.url.path == "/view":
            return httpx.Response(200, content=TINY_PNG, headers={"content-type": "image/png"})
        return httpx.Response(404)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handle), **kw))

    client = TestClient(gateway.app)
    auth = {"Authorization": f"Bearer {gateway.API_KEY}"}

    conv = client.post("/workflow/convert", json={"workflow": SAMPLE_UI_WORKFLOW}, headers=auth)
    assert conv.status_code == 200, conv.text
    assert conv.json()["ok"] is True
    assert set(conv.json()["bundle"]["workflow"].keys()) == {"1", "3", "4"}

    # Multipart /v1/images/edits (img2img + mask inpaint)
    edit_mp = client.post(
        "/v1/images/edits",
        headers=auth,
        data={"prompt": "fix eyes", "size": "512x512", "denoise": "0.8", "response_format": "b64_json"},
        files={
            "image": ("init.png", TINY_PNG, "image/png"),
            "mask": ("mask.png", TINY_PNG, "image/png"),
        },
    )
    assert edit_mp.status_code == 200, edit_mp.text
    assert "b64_json" in edit_mp.json()["data"][0]
    assert len(seen["uploads"]) == 2
    assert seen["prompts"][-1]["6"]["class_type"] == "VAEEncodeForInpaint"

    # JSON /v1/images/generations with mode=img2img and dynamic LoRA
    edit_json = client.post(
        "/v1/images/generations",
        headers=auth,
        json={
            "prompt": "relight portrait",
            "mode": "img2img",
            "init_image": "data:image/png;base64," + TINY_PNG_B64,
            "denoise": 0.55,
            "width": 512,
            "height": 512,
            "loras": [{"lora_name": "film.safetensors", "strength_model": 0.7, "enabled": True}],
        },
    )
    assert edit_json.status_code == 200, edit_json.text
    last_graph = seen["prompts"][-1]
    assert last_graph["6"]["class_type"] == "VAEEncode"
    assert last_graph["7"]["inputs"]["denoise"] == 0.55
    tail_id = last_graph["7"]["inputs"]["model"][0]
    assert last_graph[tail_id]["inputs"]["lora_name"] == "film.safetensors"
