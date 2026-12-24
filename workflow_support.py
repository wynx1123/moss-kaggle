"""Portable ComfyUI API workflows, dependency reports and known download sources."""
from __future__ import annotations

import copy
import json
import hashlib
import re
from pathlib import PurePosixPath
from urllib.parse import quote, urlsplit

FORMAT = "koma-workflow/v1"
MAX_BYTES = 2 * 1024 * 1024
PLACEHOLDERS = ("%prompt%", "%negative%", "%width%", "%height%", "%seed%", "%steps%", "%cfg%", "%lora_strength%", "%init_image%", "%mask_image%", "%denoise%")
MODEL_FIELDS = {
    "ckpt_name": "checkpoints", "checkpoint": "checkpoints", "checkpoint_name": "checkpoints",
    "unet_name": "diffusion_models", "diffusion_model": "diffusion_models",
    "clip_name": "text_encoders", "clip_name1": "text_encoders", "clip_name2": "text_encoders",
    "clip_name3": "text_encoders", "vae_name": "vae", "lora_name": "loras",
    "control_net_name": "controlnet", "controlnet_name": "controlnet",
    "style_model_name": "style_models", "clip_vision": "clip_vision", "clip_vision_name": "clip_vision",
}
EXTENSIONS = (".safetensors", ".ckpt", ".pt", ".pth", ".bin", ".gguf", ".onnx")
KNOWN_SOURCES = {
    "text_encoders/qwen3.5_9b_int8_convrot.safetensors": "https://huggingface.co/Comfy-Org/MOSS-Image/resolve/main/text_encoders/qwen3.5_9b_int8_convrot.safetensors",
    "vae/flux2-vae_small.safetensors": "https://huggingface.co/Comfy-Org/MOSS-Image/resolve/main/vae/flux2-vae_small.safetensors",
    "loras/MOSS-Image-Anime-LoRA-ComfyUI.safetensors": "https://huggingface.co/axiomofmind/Moss-image-anime-lora/resolve/main/MOSS-Image-Anime-LoRA-ComfyUI.safetensors",
    "upscale_models/RealESRGAN_x2plus.pth": "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.1/RealESRGAN_x2plus.pth",
}
KNOWN_NODES = {
    "easy cleanGpuUsed": "https://github.com/yolain/ComfyUI-Easy-Use",
    "UnetLoaderGGUF": "https://github.com/city96/ComfyUI-GGUF",
    "DualCLIPLoaderGGUF": "https://github.com/city96/ComfyUI-GGUF",
    "CLIPLoaderGGUF": "https://github.com/city96/ComfyUI-GGUF",
}
_MIRROR = "https://huggingface.co/mossloras/moss-image-lora-archive/resolve/main/"
for _filename, _path in {
    "MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors": "2026-10-22/MOSS-Image/3015496_MOSS-DMD-8-Step---QKV-Forge-Neo-Fix/3422966/MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors",
    "moss_anima_pure_text_slider_rank16.safetensors": "2026-10-18/MOSS-Image/3008688_Moss-Quality-Enhance-Textslider/3414043/moss_anima_pure_text_slider_rank16.safetensors",
    "MOSS_35mm_film_style_v2_000000552.safetensors": "2026-11-03/MOSS-Image/3035672_MOSS-35mm/3449403/MOSS_35mm_film_style_v2_000000552.safetensors",
    "细节增强.safetensors": "2026-10-18/MOSS-Image/3007815_Moss-detail-tweaker/3412961/moss_context_detaile_tweaker_20261018_rank2.safetensors",
    "moss_age_silder_rank2.safetensors": "2026-10-18/MOSS-Image/3008912_Moss-base-age-slider/3414383/moss_age_silder_rank2.safetensors",
    "MOSS_Pretty_AsiaFace_Slider.safetensors": "2026-11-13/MOSS-Image/3049507_MOSS_Pretty_AsiaFace_Slider/3467697/MOSS_Pretty_AsiaFace_Slider.safetensors",
}.items():
    KNOWN_SOURCES["loras/" + _filename] = _MIRROR + _path
    KNOWN_SOURCES["loras/moss/" + _filename] = _MIRROR + _path


def workflow_hash(bundle):
    """Hash actual graph contents, independently of download hints and formatting."""
    graph = bundle["workflow"] if bundle.get("format") == FORMAT else normalize_workflow(bundle)["workflow"]
    return hashlib.sha256(json.dumps(graph, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


class WorkflowError(ValueError):
    pass


def safe_name(name):
    if not isinstance(name, str):
        raise WorkflowError("工作流名称必须是字符串")
    return re.sub(r"[^0-9A-Za-z_.\-\u4e00-\u9fff]+", "_", name.strip())[:60] or "imported"


def safe_url(url):
    if not isinstance(url, str) or len(url) > 2048 or any(c.isspace() for c in url):
        raise WorkflowError("下载来源必须是完整的 HTTP/HTTPS 链接")
    try:
        p = urlsplit(url)
        if p.scheme not in ("https", "http") or not p.hostname or p.username or p.password:
            raise ValueError()
        p.port
    except ValueError:
        raise WorkflowError("下载来源必须是完整的 HTTP/HTTPS 链接（不能包含账号密码）") from None
    return url


def model_folder(class_type, key, value):
    if key in MODEL_FIELDS:
        return MODEL_FIELDS[key]
    if key == "model_name" and "Upscale" in class_type:
        return "upscale_models"
    if isinstance(value, str) and value.lower().endswith(EXTENSIONS):
        # Custom loaders often use different field names. Infer from the loader, not arbitrary text.
        if "lora" in class_type.lower() and key not in ("text", "prompt", "filename_prefix"):
            return "loras"
        if "loader" in class_type.lower() and key not in ("text", "prompt", "filename_prefix"):
            return "unknown"
    return None


def normalize_workflow(value, sources=None):
    if not isinstance(value, dict) or not value:
        raise WorkflowError("工作流必须是非空的 ComfyUI API 节点字典")
    if isinstance(value.get("nodes"), list):
        raise WorkflowError("这是 ComfyUI 界面格式。请启用开发者选项，使用 Export (API) / Save (API Format) 导出；界面格式无法可靠还原自定义节点参数。")
    if value.get("format") == FORMAT:
        sources = value.get("sources", {}) if sources is None else sources
        value = value.get("workflow")
    elif isinstance(value.get("prompt"), dict) and "class_type" not in value["prompt"]:
        value = value["prompt"]  # ComfyUI /prompt request export
    if not isinstance(value, dict) or not value or len(value) > 2000:
        raise WorkflowError("工作流须包含 1–2000 个 API 节点")
    try:
        if len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")) > MAX_BYTES:
            raise WorkflowError("工作流不能超过 2 MB")
    except (TypeError, ValueError, RecursionError) as e:
        raise WorkflowError(str(e)) from None
    graph = copy.deepcopy(value)
    for nid, node in graph.items():
        if not isinstance(nid, str) or not nid or not isinstance(node, dict):
            raise WorkflowError("节点 ID 必须是非空字符串，节点必须是对象")
        if not isinstance(node.get("class_type"), str) or not node["class_type"].strip() or not isinstance(node.get("inputs"), dict):
            raise WorkflowError(f"节点 {nid} 缺少 class_type 或 inputs；请使用 Export (API)")
        for key, val in node["inputs"].items():
            if isinstance(val, list):
                if len(val) != 2 or str(val[0]) not in graph or type(val[1]) is not int or val[1] < 0:
                    raise WorkflowError(f"节点 {nid}.{key} 的连接无效或引用了不存在的节点")
                node["inputs"][key] = [str(val[0]), val[1]]
            if model_folder(node["class_type"], key, val) and isinstance(val, str):
                path = val.replace("\\", "/")
                if path.startswith("/") or re.match(r"^[A-Za-z]:", path) or ".." in path.split("/"):
                    raise WorkflowError(f"节点 {nid}.{key} 应使用 models 目录内的相对文件名")
                node["inputs"][key] = path
    clean_sources = {"models": {}, "nodes": {}}
    if sources is not None:
        if not isinstance(sources, dict) or set(sources) - {"models", "nodes"}:
            raise WorkflowError("sources 仅支持 models、nodes 两个链接字典")
        for kind in clean_sources:
            entries = sources.get(kind, {})
            if not isinstance(entries, dict) or len(entries) > 2000:
                raise WorkflowError("下载来源必须是文件名/节点类型到 URL 的字典")
            for key, url in entries.items():
                clean_sources[kind][key.replace("\\", "/")] = safe_url(url)
    return {"format": FORMAT, "workflow": graph, "sources": clean_sources}


def apply_mappings(bundle, mappings):
    result = copy.deepcopy(bundle)
    if not isinstance(mappings, list) or len(mappings) > 2000:
        raise WorkflowError("模型映射必须是列表")
    for item in mappings:
        if not isinstance(item, dict):
            raise WorkflowError("模型映射必须包含 node_id、input、filename")
        nid, key, filename = item.get("node_id"), item.get("input"), item.get("filename")
        if not isinstance(nid, str) or not isinstance(key, str):
            raise WorkflowError("模型映射的 node_id 和 input 必须是字符串")
        node = result["workflow"].get(nid)
        if not node or key not in node["inputs"] or not model_folder(node["class_type"], key, node["inputs"][key]) or not isinstance(filename, str):
            raise WorkflowError("只能替换已识别的模型输入")
        node["inputs"][key] = filename
    return normalize_workflow(result)


_UI_SKIP_TYPES = {"Note", "MarkdownNote", "Reroute", "PrimitiveNode", "GetNode", "SetNode"}
_WIDGET_TYPES = {"INT", "FLOAT", "STRING", "BOOLEAN", "COMBO"}
_CONTROL_AFTER_VALUES = {"fixed", "increment", "decrement", "randomize"}


def is_ui_workflow(value):
    return isinstance(value, dict) and isinstance(value.get("nodes"), list)


def _is_widget_spec(spec):
    if not isinstance(spec, (list, tuple)) or not spec:
        return False
    first = spec[0]
    if isinstance(first, list):
        return True
    return isinstance(first, str) and first in _WIDGET_TYPES


def convert_ui_to_api(ui_data, object_info, sources=None):
    """Convert ComfyUI LiteGraph UI workflow JSON to normalized API format using live /object_info."""
    if not is_ui_workflow(ui_data):
        raise WorkflowError("输入不是 ComfyUI 界面格式（缺少 nodes 列表）")
    if not isinstance(object_info, dict) or not object_info:
        raise WorkflowError("转换界面工作流需要在线读取 ComfyUI /object_info")

    nodes_by_id = {}
    for node in ui_data.get("nodes") or []:
        if isinstance(node, dict) and node.get("id") is not None:
            nodes_by_id[str(node["id"])] = node

    links_by_id = {}
    for link in ui_data.get("links") or []:
        if isinstance(link, list) and len(link) >= 5:
            links_by_id[link[0]] = (str(link[1]), int(link[2]))

    def resolve_link(link_id, depth=0):
        if depth > 24 or link_id not in links_by_id:
            return None
        origin_id, origin_slot = links_by_id[link_id]
        origin_node = nodes_by_id.get(origin_id)
        if not origin_node or origin_node.get("mode") in (2, 4):
            return None
        otype = origin_node.get("type")
        if otype == "Reroute":
            in_list = origin_node.get("inputs") or []
            if in_list and isinstance(in_list[0], dict) and in_list[0].get("link") is not None:
                return resolve_link(in_list[0]["link"], depth + 1)
            return None
        if otype == "PrimitiveNode":
            vals = origin_node.get("widgets_values") or []
            return ("literal", vals[0] if vals else None)
        return ("link", [origin_id, origin_slot])

    graph = {}
    for node in ui_data.get("nodes") or []:
        if not isinstance(node, dict) or node.get("id") is None:
            continue
        if node.get("mode") in (2, 4):
            continue
        ct = node.get("type")
        if not isinstance(ct, str) or not ct.strip() or ct in _UI_SKIP_TYPES:
            continue
        spec = object_info.get(ct)
        if not isinstance(spec, dict):
            raise WorkflowError(f"无法转换界面工作流：当前 ComfyUI 缺少节点 {ct}，请先安装对应插件或使用 Export (API)")

        inputs_out = {}
        wired_names = set()
        for inp in node.get("inputs") or []:
            if not isinstance(inp, dict) or not inp.get("name"):
                continue
            link_id = inp.get("link")
            if link_id is None:
                continue
            resolved = resolve_link(link_id)
            if resolved is None:
                continue
            kind, target_val = resolved
            inputs_out[inp["name"]] = target_val
            wired_names.add(inp["name"])

        input_spec = spec.get("input") or {}
        ordered_fields = []
        for group in ("required", "optional"):
            grp = input_spec.get(group)
            if isinstance(grp, dict):
                for fname, fspec in grp.items():
                    if _is_widget_spec(fspec):
                        ordered_fields.append((fname, fspec))

        widgets = node.get("widgets_values")
        if isinstance(widgets, dict):
            for fname, _ in ordered_fields:
                if fname not in wired_names and fname in widgets:
                    inputs_out[fname] = widgets[fname]
        elif isinstance(widgets, list):
            wi = 0
            for fname, fspec in ordered_fields:
                if fname in wired_names:
                    continue
                if wi >= len(widgets):
                    break
                inputs_out[fname] = widgets[wi]
                wi += 1
                # ComfyUI appends a UI-only control_after_generate widget after seed/noise_seed inputs.
                meta = fspec[1] if isinstance(fspec, (list, tuple)) and len(fspec) > 1 and isinstance(fspec[1], dict) else {}
                has_ctrl = bool(meta.get("control_after_generate")) or fname in ("seed", "noise_seed")
                if has_ctrl and wi < len(widgets) and isinstance(widgets[wi], str) and widgets[wi] in _CONTROL_AFTER_VALUES:
                    wi += 1

        graph[str(node["id"])] = {"class_type": ct, "inputs": inputs_out}

    if not graph:
        raise WorkflowError("界面工作流中没有可转换的有效节点")
    return normalize_workflow(graph, sources=sources)


def extract_lora_slots(bundle):
    """Return independent LoRA loader slots found in a normalized API workflow."""
    graph = bundle["workflow"] if isinstance(bundle, dict) and bundle.get("format") == FORMAT else bundle
    if not isinstance(graph, dict):
        return []
    slots = []
    for nid, node in graph.items():
        if not isinstance(node, dict):
            continue
        ct = str(node.get("class_type") or "")
        if "lora" not in ct.lower():
            continue
        ins = node.get("inputs")
        if not isinstance(ins, dict):
            continue
        lora_name = ins.get("lora_name")
        if not isinstance(lora_name, str) or not lora_name.strip():
            continue
        sm = ins.get("strength_model", 1.0)
        sc = ins.get("strength_clip")
        slots.append({
            "node_id": str(nid),
            "class_type": ct,
            "lora_name": lora_name,
            "strength_model": float(sm) if isinstance(sm, (int, float)) else 1.0,
            "strength_clip": float(sc) if isinstance(sc, (int, float)) else None,
            "enabled": True,
        })
    return slots


def inspect_workflow(bundle, info=None):
    """info=None means offline/unverified, never a successful environment check."""
    graph, sources = bundle["workflow"], bundle["sources"]
    dependencies, missing_nodes, invalid_inputs, unknown = [], [], [], []
    for nid, node in graph.items():
        ct = node["class_type"]
        spec = info.get(ct) if info is not None else None
        if info is not None and not spec:
            missing_nodes.append(ct)
        inputs = (spec or {}).get("input", {})
        fields = {**inputs.get("required", {}), **inputs.get("optional", {})}
        for key in inputs.get("required", {}):
            if key not in node["inputs"]:
                invalid_inputs.append(f"{nid}.{key}: 缺少必填参数")
        for key, val in node["inputs"].items():
            folder = model_folder(ct, key, val)
            opt = fields.get(key)
            choices = opt[0] if isinstance(opt, (list, tuple)) and opt and isinstance(opt[0], list) else None
            kind = opt[0] if isinstance(opt, (list, tuple)) and opt and isinstance(opt[0], str) else None
            if kind == 'COMBO' and len(opt) > 1 and isinstance(opt[1], dict) and isinstance(opt[1].get('options'), list):
                choices = opt[1]['options']
            placeholder = isinstance(val, str) and val in PLACEHOLDERS
            if not isinstance(val, list) and not placeholder:
                valid_types = {"INT": type(val) is int, "FLOAT": type(val) in (int, float),
                               "STRING": isinstance(val, str), "BOOLEAN": type(val) is bool}
                if kind in valid_types and not valid_types[kind]:
                    invalid_inputs.append(f"{nid}.{key}: 参数类型应为 {kind}")
                if choices is not None and not isinstance(val, (str, int, float, bool)):
                    invalid_inputs.append(f"{nid}.{key}: 参数应是节点的可选值")
            if folder and isinstance(val, str) and val and val.lower() not in {"none", "baked vae", "automatic"}:
                options = [v.replace("\\", "/") for v in choices if isinstance(v, str)] if choices is not None else None
                status = "unknown" if options is None else ("available" if val in options else "missing")
                basename = PurePosixPath(val).name
                candidates = [v for v in options or [] if PurePosixPath(v).name == basename and v != val]
                if status == "unknown":
                    unknown.append(f"{nid}.{key}")
                source = sources["models"].get(f"{folder}/{val}") or sources["models"].get(val)
                source_label = "作者提供的来源（未在线验证）" if source else None
                if not source:
                    source = KNOWN_SOURCES.get(f"{folder}/{val}")
                    source_label = "项目配置来源（未在线验证）" if source else None
                dependencies.append({"node_id": nid, "class_type": ct, "input": key, "filename": val,
                    "folder": folder, "destination": f"ComfyUI/models/{folder}/{val}" if folder != "unknown" else "请查看该自定义节点的模型目录说明",
                    "status": status, "candidates": candidates[:100], "source_url": source,
                    "source_label": source_label,
                    "search_urls": [{"label": "Hugging Face 搜索", "url": "https://huggingface.co/models?search=" + quote(basename)},
                                    {"label": "Civitai 搜索", "url": "https://civitai.com/search/models?query=" + quote(basename)}]})
            elif choices is not None and isinstance(val, (str, int, float)) and val not in choices:
                if not isinstance(val, str) or not any(p in val for p in PLACEHOLDERS):
                    invalid_inputs.append(f"{nid}.{key}: {val} 不在节点的可选值中")
    missing_nodes = sorted(set(missing_nodes))
    warnings = []
    if not any(n["class_type"] in {"SaveImage", "PreviewImage"} or "SaveImage" in n["class_type"] for n in graph.values()):
        warnings.append("未识别到图片输出节点，请确认工作流会输出图像")
    used = [p for p in PLACEHOLDERS if p in json.dumps(graph, ensure_ascii=False)]
    if not used and not any("KSampler" in n["class_type"] for n in graph.values()):
        warnings.append("未找到占位符或 KSampler；界面的提示词、尺寸和种子可能不会生效")
    return {"ok": info is not None and not missing_nodes and not invalid_inputs and not unknown and all(d["status"] == "available" for d in dependencies),
        "verified": info is not None, "nodes": len(graph), "placeholders": used,
        "dependencies": dependencies, "missing_models": sorted({f"{d['input']}={d['filename']}" for d in dependencies if d["status"] == "missing"}),
        "missing_nodes": missing_nodes, "unverified_models": unknown, "invalid_inputs": invalid_inputs, "warnings": warnings,
        "workflow_hash": workflow_hash(bundle), "lora_slots": extract_lora_slots(bundle),
        "node_dependencies": [{"class_type": ct, "source_url": sources["nodes"].get(ct) or KNOWN_NODES.get(ct),
            "source_label": "作者提供的仓库" if sources["nodes"].get(ct) else ("项目识别的节点仓库" if ct in KNOWN_NODES else None),
            "search_url": "https://github.com/search?type=repositories&q=" + quote("ComfyUI " + ct)} for ct in missing_nodes]}
