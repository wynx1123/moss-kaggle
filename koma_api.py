#!/usr/bin/env python3
"""
MOSS-Image API gateway.

Exposes two client protocols on top of a local ComfyUI backend:

  1. OpenAI Images API      POST /v1/images/generations
                            GET  /v1/models
  2. NovelAI (NAI) protocol POST /ai/generate-image      -> zip of PNGs
                            POST /ai/generate-image-stream (SSE final image)
                            POST /ai/upscale              -> 501

Extras: /health, /stats, /warmup, /files/{name}

Environment:
  COMFY_URL          default http://127.0.0.1:8188
  KOMA_UNET          default moss_image_sft_int8_convrot.safetensors
  KOMA_CLIP          default qwen3.5_9b_w4a8_gptq.safetensors
  KOMA_VAE           default flux2-vae_small.safetensors
  KOMA_LORA          default MOSS-Image-Anime-LoRA-ComfyUI.safetensors  ("" disables)
  KOMA_LORA_STRENGTH default 1.0
  KOMA_TURBO_LORA    optional second lora (e.g. 4/8-step dmd), "" disables
  KOMA_API_KEY       required bearer token for compute and management requests
  KOMA_DEFAULT_STEPS default 25
  KOMA_DEFAULT_CFG   default 2.5
  KOMA_TIMEOUT       seconds to wait for one image, default 900
"""

from __future__ import annotations

import asyncio
import base64
import collections
from contextlib import asynccontextmanager
from functools import lru_cache
import io
import hmac
import json
import os
import random
import re
import shutil
import stat
import time
import urllib.parse
import uuid
import zipfile
import subprocess
from pathlib import Path
from typing import Annotated, Any, Literal

import httpx
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StrictBool, StrictStr, ValidationError, model_validator
from koma_security import identity_proof
from koma_progress import ComfyProgress
import anyio
from workflow_support import (MAX_BYTES, WorkflowError, convert_ui_to_api, is_ui_workflow, normalize_workflow, inspect_workflow, safe_name, workflow_hash)
from workflow_install import DependencyJob

COMFY = os.environ.get("COMFY_URL", "http://127.0.0.1:8188").rstrip("/")


def _parse_comfy_urls(raw_urls: str, primary: str) -> list[str]:
    urls: list[str] = []
    for part in (raw_urls or "").split(","):
        cleaned = part.strip().rstrip("/")
        if cleaned and cleaned.startswith(("http://127.0.0.1:", "http://localhost:")) and cleaned not in urls:
            urls.append(cleaned)
    if not urls:
        urls.append(primary)
    return urls[:2]


COMFY_URLS: list[str] = _parse_comfy_urls(os.environ.get("COMFY_URLS", ""), COMFY)
COMFY = COMFY_URLS[0]
UNET = os.environ.get("KOMA_UNET", "moss_image_sft_int8_convrot.safetensors")
CLIP = os.environ.get("KOMA_CLIP", "qwen3.5_9b_w4a8_gptq.safetensors")
VAE = os.environ.get("KOMA_VAE", "flux2-vae_small.safetensors")
LORA = os.environ.get("KOMA_LORA", "MOSS-Image-Anime-LoRA-ComfyUI.safetensors")
LORA_STR = float(os.environ.get("KOMA_LORA_STRENGTH", "1.0"))
LORA_CLIP_STR = float(os.environ.get("KOMA_LORA_CLIP", "0.0"))
TURBO = os.environ.get("KOMA_TURBO_LORA", "")
TURBO_STR = float(os.environ.get("KOMA_TURBO_STRENGTH", "1.0"))
UPSCALE_MODEL = os.environ.get("KOMA_UPSCALE_MODEL", "RealESRGAN_x2plus.pth")
UPSCALE_DEFAULT = os.environ.get("KOMA_UPSCALE", "0") == "1"
API_KEY = os.environ.get("KOMA_API_KEY", "").strip()
if not API_KEY:
    raise SystemExit("KOMA_API_KEY is required; refusing to start an unprotected gateway")
INSTANCE_ID = os.environ.get("KOMA_INSTANCE_ID") or uuid.uuid4().hex
KERNEL_ID = os.environ.get("KOMA_KERNEL", "your-username/koma-studio")
DEF_STEPS = int(os.environ.get("KOMA_DEFAULT_STEPS", "25"))
DEF_CFG = float(os.environ.get("KOMA_DEFAULT_CFG", "2.5"))
TIMEOUT = float(os.environ.get("KOMA_TIMEOUT", "900"))
SAMPLER = os.environ.get("KOMA_SAMPLER", "er_sde")
SCHEDULER = os.environ.get("KOMA_SCHEDULER", "simple")
OUT_DIR = Path(os.environ.get("KOMA_OUT_DIR", "/kaggle/working/api_out"))
OUT_DIR.mkdir(parents=True, exist_ok=True)

WF_DIR = Path(os.environ.get("KOMA_WF_DIR", "/kaggle/working/workflows"))
WF_DIR.mkdir(parents=True, exist_ok=True)
WF_ACTIVE = WF_DIR / "_active.txt"

PLACEHOLDERS = ("%prompt%", "%negative%", "%width%", "%height%", "%seed%", "%steps%", "%cfg%", "%lora_strength%", "%init_image%", "%mask_image%", "%denoise%")


def list_workflows() -> list[str]:
    return sorted(p.stem for p in WF_DIR.glob("*.json"))


def active_workflow_name() -> str | None:
    if not WF_ACTIVE.exists():
        return None
    name = WF_ACTIVE.read_text(encoding="utf-8").strip()
    return _safe_name(name)


def load_active_workflow() -> dict | None:
    name = active_workflow_name()
    if not name:
        return None
    try:
        wf = json.loads((WF_DIR / f"{name}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise WorkflowError(f"已选择的工作流 {name} 无法读取，请重新上传或切回内置") from exc
    return normalize_workflow(wf)["workflow"]


def _sub(value: Any, params: dict[str, Any]) -> Any:
    """把 %prompt% 之类的占位符替换成真实值（整值替换保留类型，字符串内替换做拼串）。"""
    if isinstance(value, str):
        for k, v in params.items():
            if value == k:
                return v
        # Replace only tokens in the template, never tokens inside user text.
        return re.sub("|".join(re.escape(k) for k in params),
                      lambda match: str(params[match[0]]), value)
    if isinstance(value, list):
        return [_sub(v, params) for v in value]
    if isinstance(value, dict):
        return {k: _sub(v, params) for k, v in value.items()}
    return value


def has_placeholders(tpl: Any) -> bool:
    raw = json.dumps(tpl, ensure_ascii=False)
    return any(p in raw for p in PLACEHOLDERS)


def _find_node(nodes: dict, pred) -> str | None:
    for nid, node in nodes.items():
        if pred(node):
            return nid
    return None


def autopatch(wf: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    """没有占位符的工作流：自动定位采样器/提示词/latent 节点并注入参数。"""
    nodes = wf
    ks = _find_node(nodes, lambda n: "KSampler" in str(n.get("class_type", "")))
    if not ks:
        return wf
    ins = nodes[ks].setdefault("inputs", {})
    seed_key = "noise_seed" if nodes[ks].get("class_type") == "KSamplerAdvanced" else "seed"
    ins[seed_key] = params.get("%seed%", ins.get(seed_key, 0))
    if "%steps%" in params:
        ins["steps"] = params["%steps%"]
    if "%cfg%" in params:
        ins["cfg"] = params["%cfg%"]
    if "%denoise%" in params and params["%denoise%"] is not None:
        ins["denoise"] = float(params["%denoise%"])

    if params.get("%init_image%"):
        load_id = _find_node(nodes, lambda n: str(n.get("class_type", "")) == "LoadImage")
        if load_id:
            nodes[load_id].setdefault("inputs", {})["image"] = params["%init_image%"]

    for key, pkey in (("positive", "%prompt%"), ("negative", "%negative%")):
        link = ins.get(key)
        if isinstance(link, list) and link and str(link[0]) in nodes:
            tnode = nodes[str(link[0])]
            if "CLIPTextEncode" in str(tnode.get("class_type", "")):
                tnode.setdefault("inputs", {})["text"] = params.get(pkey, "")

    lat = ins.get("latent_image")
    if isinstance(lat, list) and lat and str(lat[0]) in nodes:
        li = nodes[str(lat[0])].setdefault("inputs", {})
        if "width" in li:
            li["width"] = params.get("%width%", li["width"])
        if "height" in li:
            li["height"] = params.get("%height%", li["height"])
    return wf

CLIENT_ID = uuid.uuid4().hex
GPU_LOCK = asyncio.Semaphore(len(COMFY_URLS))
_COMFY_PORT_BUSY: set[str] = set()
_COMFY_PORT_PICK_LOCK = asyncio.Lock()


@asynccontextmanager
async def _acquire_comfy_port():
    llm = globals().get('LLM_MANAGER')
    if llm and not llm.image_allowed():
        if os.environ.get('KOMA_LLM_AUTO_YIELD', '1') == '1' and llm.active_chats == 0 and llm.phase == 'ready':
            await llm.stop()
        else:
            raise InputError('当前处于大模型独占模式，请先停止 LLM 再运行图像或视频')
    async with GPU_LOCK:
        if llm and not llm.image_allowed():
            raise InputError('大模型正在切换独占模式，请稍后重试')
        # Keep dynamic monkeypatches of COMFY working in single-port tests.
        ports = COMFY_URLS if len(COMFY_URLS) > 1 else [COMFY]
        chosen = ports[0]
        async with _COMFY_PORT_PICK_LOCK:
            for candidate in ports:
                if candidate not in _COMFY_PORT_BUSY:
                    chosen = candidate
                    break
            _COMFY_PORT_BUSY.add(chosen)
        try:
            cache = globals().get('MODEL_CACHE')
            if cache:
                cache.active_jobs += 1
            yield chosen
        finally:
            if cache:
                cache.active_jobs -= 1
            async with _COMFY_PORT_PICK_LOCK:
                _COMFY_PORT_BUSY.discard(chosen)
from koma_power import ActivityTracker, ActivityStopping
ACTIVITY = ActivityTracker()
STATS = {"requests": 0, "images": 0, "errors": 0, "last_error": None, "last_seconds": None}
ENGINE_JOB = {}

app = FastAPI(title="MOSS-Image gateway", version="1.0")


# ----------------------------------------------------------------------------- auth


def check_auth(request: Request) -> None:
    got = request.headers.get("authorization", "")
    token = got[7:].strip() if got.lower().startswith("bearer ") else got.strip()
    if not API_KEY or not hmac.compare_digest(token.encode(), API_KEY.encode()):
        raise AuthError()


class AuthError(Exception):
    pass


def api_error(request: Request, message: str, status: int, error_type: str = "server_error"):
    if request.url.path.startswith("/ai/"):
        body = {"statusCode": status, "message": message}
    else:
        body = {"error": {"message": message, "type": error_type}}
    return JSONResponse(body, status_code=status)


@app.exception_handler(AuthError)
async def _auth_err(request: Request, exc: AuthError):
    return api_error(request, "invalid api key", 401, "invalid_request_error")


@app.exception_handler(TimeoutError)
@app.exception_handler(httpx.TimeoutException)
async def _timeout_err(request: Request, exc: Exception):
    return api_error(request, "生成超时，请降低步数/尺寸或稍后重试", 504)


@app.exception_handler(httpx.HTTPError)
@app.exception_handler(RuntimeError)
@app.exception_handler(json.JSONDecodeError)
async def _backend_err(request: Request, exc: Exception):
    return api_error(request, '引擎请求失败，请检查运行时与工作流状态', 502)


# ------------------------------------------------------------------------ workflow


def _round16(v: int) -> int:
    return max(256, int(round(int(v) / 16.0)) * 16)


def _next_node_id(wf: dict[str, Any]) -> int:
    highest = 0
    for key in wf:
        if isinstance(key, str) and key.isdigit():
            highest = max(highest, int(key))
    return highest + 1


_CIVITAI_NAME = re.compile(r"(?:.*/)?civ_[0-9]+_[0-9]+_([0-9a-f]{12})\.safetensors", re.I)
_BASE_LOADERS = {"UNETLoader": "unet_name", "CheckpointLoader": "ckpt_name", "CheckpointLoaderSimple": "ckpt_name"}


def _lora_filename(value):
    if not isinstance(value, str) or len(value) > 260 or value != value.strip():
        return ""
    name = value.replace("\\", "/")
    if (not name.lower().endswith(".safetensors") or re.search(r"[:\x00-\x1f]", name)
            or any(not part or part.startswith(".") for part in name.split("/"))):
        return ""
    return name


def _lora_options(info, loader="LoraLoaderModelOnly"):
    inputs = info.get(loader, {}).get("input", {})
    spec = inputs.get("required", {}).get("lora_name") or inputs.get("optional", {}).get("lora_name")
    if not isinstance(spec, list) or not spec:
        return None
    choices = spec[0]
    if choices == "COMBO" and len(spec) > 1 and isinstance(spec[1], dict):
        choices = spec[1].get("options")
    if not isinstance(choices, list):
        return None
    return {name for value in choices if (name := _lora_filename(value))}


def _lora_enabled(node):
    for flags in (node, node.get("_meta"), node.get("flags"), node.get("inputs")):
        if not isinstance(flags, dict):
            continue
        if (flags.get("mode", 0) not in (0, "0") or not flags.get("enabled", True)
                or any(flags.get(key) for key in ("disabled", "muted", "bypass", "bypassed"))):
            return False
    return True


def _lora_source(graph, link, port=0):
    if not isinstance(link, list) or len(link) != 2 or type(link[1]) is not int or link[1] != port:
        return None
    node = graph.get(str(link[0]))
    return node if node and _lora_enabled(node) else None


def _lora_output_uses(graph, output, sampler_id):
    if not _lora_enabled(output):
        return False
    link = output["inputs"].get("images")
    seen = set()
    while node := _lora_source(graph, link):
        node_id = str(link[0])
        if node_id in seen:
            return False
        seen.add(node_id)
        kind, inputs = node["class_type"], node["inputs"]
        if kind in ("VAEDecode", "VAEDecodeTiled"):
            vae = inputs.get("vae")
            loader = _lora_source(graph, vae) or _lora_source(graph, vae, 2)
            if not loader or (loader["class_type"], vae[1]) not in (
                    ("VAELoader", 0), ("CheckpointLoader", 2), ("CheckpointLoaderSimple", 2)):
                return False
            return inputs.get("samples") == [sampler_id, 0]
        if kind == "ImageUpscaleWithModel":
            loader = _lora_source(graph, inputs.get("upscale_model"))
            if not loader or loader["class_type"] != "UpscaleModelLoader":
                return False
        elif kind not in ("ImageScale", "ImageScaleBy", "ImageScaleToTotalPixels", "ImageCrop", "ImageSharpen"):
            return False
        link = inputs.get("image")
    return False


def _lora_sampling_enabled(graph, sampler):
    inputs = sampler["inputs"]
    steps = inputs.get("steps")
    if not _lora_enabled(sampler) or type(steps) is not int or steps <= 0:
        return False
    latent = _lora_source(graph, inputs.get("latent_image"))
    if not latent or latent["class_type"] not in ("EmptyLatentImage", "EmptySD3LatentImage", "EmptyFlux2LatentImage",
                                                "VAEEncode", "VAEEncodeForInpaint", "VAEEncodeTiled", "LoadLatent"):
        return False
    if sampler["class_type"] == "KSampler":
        denoise = inputs.get("denoise")
        return type(denoise) in (int, float) and 0 < denoise <= 1
    start, end = inputs.get("start_at_step"), inputs.get("end_at_step")
    return type(start) is int and type(end) is int and 0 <= start < min(steps, end)


def _lora_clip_path(graph, link):
    loaders = set()
    while node := _lora_source(graph, link, 1):
        if node["class_type"] in ("CheckpointLoader", "CheckpointLoaderSimple"):
            return loaders
        node_id = str(link[0])
        if node["class_type"] != "LoraLoader" or node_id in loaders:
            return None
        loaders.add(node_id)
        link = node["inputs"].get("clip")
    node = _lora_source(graph, link)
    if node and node["class_type"] in ("CLIPLoader", "DualCLIPLoader", "TripleCLIPLoader", "QuadrupleCLIPLoader"):
        return loaders
    return None


def _lora_weight(value):
    return type(value) in (int, float) and -4 <= value <= 4


def _lora_output_ids(graph):
    return {key for key, node in graph.items() if node['class_type'] == 'SaveImage'} or {
        key for key, node in graph.items() if node['class_type'] == 'PreviewImage'}


def _lora_branch(graph):
    samplers = [(node_id, node) for node_id, node in graph.items()
                if "KSampler" in node["class_type"] or node["class_type"].startswith("SamplerCustom")]
    if not samplers:
        return "", [], False, "工作流缺少 KSampler 采样器"
    if len(samplers) != 1 or samplers[0][1]["class_type"] not in ("KSampler", "KSamplerAdvanced"):
        return "", [], False, "仅支持单个标准 KSampler 或 KSamplerAdvanced 采样分支"
    sampler_id, sampler = samplers[0]
    outputs = _lora_output_ids(graph)
    if not outputs or not all(_lora_output_uses(graph, graph[key], sampler_id) for key in outputs):
        return "", [], False, "无法确认采样器经 VAE 解码后连接到有效的图像输出"
    if not _lora_sampling_enabled(graph, sampler):
        return "", [], False, "采样器已停用、采样区间无效或缺少有效的潜空间输入"
    clips, paths = [], []
    for key in ("positive", "negative"):
        encoder = _lora_source(graph, sampler["inputs"].get(key))
        if not encoder or encoder["class_type"] != "CLIPTextEncode":
            return "", [], False, "无法确认采样器的正负提示词编码分支"
        clip = encoder["inputs"].get("clip")
        path = _lora_clip_path(graph, clip)
        if path is None:
            return "", [], False, "无法确认提示词编码器连接到有效的 CLIP 输出"
        clips.append(clip)
        paths.append(path)
    can_clip = clips[0] == clips[1]
    active = []
    seen = set()
    link = sampler["inputs"].get("model")
    while node := _lora_source(graph, link):
        node_id = str(link[0])
        if node_id in seen:
            break
        seen.add(node_id)
        kind, inputs = node["class_type"], node["inputs"]
        if kind in _BASE_LOADERS:
            if not (paths[0] | paths[1]) <= seen:
                return "", [], False, "CLIP 与模型分支使用了不同的 LoRA 节点"
            base = inputs.get(_BASE_LOADERS[kind])
            if isinstance(base, str) and base.strip() and not re.search(r"%[^%]+%", base):
                return base.replace("\\", "/"), active[::-1], can_clip, ""
            break
        if kind not in ("LoraLoader", "LoraLoaderModelOnly"):
            break
        name = inputs.get("lora_name")
        if not isinstance(name, str) or not name.strip() or re.search(r"%[^%]+%", name):
            break
        model_weight = inputs.get("strength_model")
        clip_weight = inputs.get("strength_clip", 0 if kind == "LoraLoaderModelOnly" else None)
        if not _lora_weight(model_weight) or not _lora_weight(clip_weight):
            return "", [], False, "LoRA 模型与 CLIP 权重须为 -4 到 4 的有效数字"
        if (kind == "LoraLoader" and not any(node_id in path for path in paths)
                and _lora_clip_path(graph, inputs.get("clip")) is None):
            return "", [], False, "LoRA 的 CLIP 输入无效或已停用"
        if clip_weight and not all(node_id in path for path in paths):
            return "", [], False, "LoRA 的 CLIP 权重未连接到正负提示词编码器"
        if model_weight or clip_weight:
            active.append((node_id, inputs))
        link = inputs.get("model")
    return "", [], False, "无法沿采样器的模型连线确认底模与 LoRA 挂载位置"


def _lora_stat(path):
    details = path.stat()
    if not stat.S_ISREG(details.st_mode):
        raise OSError("LoRA 文件无效")
    return details.st_size, details.st_dev, details.st_ino, details.st_mtime_ns, details.st_ctime_ns


@lru_cache(maxsize=256)
def _lora_digest(path, signature):
    from model_cache import digest
    value = digest(path)
    if _lora_stat(path) != signature:
        raise OSError("LoRA 校验期间文件发生变化")
    return value


def _installed_loras(files, choices):
    root = MODEL_CACHE.comfy_root / "models" / "loras"
    pending = {item["sha256"]: item for item in files}
    matches = {}
    sizes = {item["size"] for item in files}
    filenames = {item["filename"].rsplit("/", 1)[-1] for item in files}
    prefixes = {value[:12] for value in pending}

    def preferred(name):
        match = _CIVITAI_NAME.fullmatch(name)
        return name.rsplit("/", 1)[-1] in filenames or (match and match[1].lower() in prefixes)

    candidates = sorted(choices, key=lambda name: (not preferred(name), name)) if files else []
    remaining = 48
    for name in candidates[:8192]:
        if not pending or remaining <= 0:
            break
        path = root / name
        try:
            signature = _lora_stat(path)
            if signature[0] not in sizes and not preferred(name):
                continue
            remaining -= 1
            value = _lora_digest(path, signature)
        except OSError:
            continue
        if value in pending:
            matches[value] = name
            del pending[value]
    return [{"sha256": item["sha256"], "lora_name": matches.get(item["sha256"], ""),
             "available": item["sha256"] in matches} for item in files]


def _managed_loras(context, loras, template):
    expected = {}
    if context is not None:
        if context.get("instance") != CLIENT_ID:
            raise WorkflowError("LoRA 核验节点已切换或重启，请重新检查")
        if context.get("workflow_hash", "") != (workflow_hash(template) if template else ""):
            raise WorkflowError("LoRA 所用工作流已变更，请重新检查")
        files = context.get("files")
        if not isinstance(files, list) or not 1 <= len(files) <= 16:
            raise WorkflowError("LoRA 核验记录应含 1–16 个文件")
        for item in files:
            name = _lora_filename(item.get("lora_name")) if isinstance(item, dict) else ""
            value = item.get("sha256") if name else None
            if not name or name in expected or not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", value):
                raise WorkflowError("LoRA 核验记录的文件名或 SHA256 无效")
            expected[name] = value.lower()
    managed = {}
    for item in loras or []:
        if not item.get("enabled", True):
            continue
        name = _lora_filename(item.get("lora_name"))
        match = _CIVITAI_NAME.fullmatch(name)
        if name not in expected and not match:
            continue
        if not item.get("strength_model", 1):
            if item.get("strength_clip"):
                raise WorkflowError("Civitai LoRA 的模型权重为 0，无法单独应用 CLIP 权重")
            continue
        original = (template or {}).get(item.get('node_id'), {})
        inherited = (original.get('class_type') in ('LoraLoader', 'LoraLoaderModelOnly')
                     and _lora_filename(original['inputs'].get('lora_name')) == name)
        if name in managed or (context is not None and name not in expected and not inherited):
            raise WorkflowError("Civitai LoRA 重复或未经本节点核验，请重新检查")
        if match and name in expected and not expected[name].startswith(match[1].lower()):
            raise WorkflowError("LoRA 文件名与核验记录的 SHA256 不一致，请重新检查")
        managed[name] = (item, expected.pop(name) if name in expected else match[1].lower())
    if expected:
        raise WorkflowError("LoRA 核验记录与当前启用的槽位不一致，请重新检查")
    return managed


def _check_managed_loras(graph, managed, original_ids, context, info):
    base, active, can_clip, reason = _lora_branch(graph)
    if reason:
        raise WorkflowError(reason)
    if context is not None and context.get("base_name") != base:
        raise WorkflowError("LoRA 核验后的实际底模已变更，请重新检查")
    options = {loader: _lora_options(info, loader) or set() for loader in ("LoraLoaderModelOnly", "LoraLoader")}
    for name, (item, expected) in managed.items():
        slot = item.get("node_id")
        applied = next(((node_id, inputs) for node_id, inputs in active
                        if (node_id == slot if slot else node_id not in original_ids)
                        and inputs["lora_name"] == name), None)
        if not applied:
            raise WorkflowError("LoRA 没有挂载到最终采样分支，请检查工作流及锁定值")
        node_id, inputs = applied
        strength_clip = item.get("strength_clip") or 0
        if (inputs.get("strength_model") != item.get("strength_model", 1)
                or inputs.get("strength_clip", 0) != strength_clip or (strength_clip and not can_clip)):
            raise WorkflowError("LoRA 权重未生效，请检查工作流锁定值和 CLIP 连线")
        if name not in options[graph[node_id]["class_type"]]:
            raise WorkflowError("当前 ComfyUI 无法加载所选 LoRA，请重新检查")
        path = MODEL_CACHE.comfy_root / "models" / "loras" / name
        try:
            value = _lora_digest(path, _lora_stat(path))
        except OSError:
            raise WorkflowError("LoRA 文件不可用，请重新检查") from None
        if not value.startswith(expected):
            raise WorkflowError("LoRA 文件的 SHA256 不符，请重新检查")


def apply_lora_overrides(wf: dict[str, Any], loras: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Update independent LoRA slots by node_id and dynamically chain extra enabled LoRAs before KSampler."""
    if not loras:
        return wf
    extra: list[dict[str, Any]] = []
    for item in loras:
        nid = item.get("node_id")
        enabled = item.get("enabled", True)
        name = str(item.get("lora_name") or "").strip().replace("\\", "/")
        sm = float(item.get("strength_model", 1.0))
        sc = item.get("strength_clip")
        if nid and str(nid) in wf and "lora" in str(wf[str(nid)].get("class_type", "")).lower():
            ins = wf[str(nid)].setdefault("inputs", {})
            if not enabled:
                ins["strength_model"] = 0.0
                if "strength_clip" in ins:
                    ins["strength_clip"] = 0.0
            else:
                if name:
                    ins["lora_name"] = name
                ins["strength_model"] = sm
                if sc is not None and "strength_clip" in ins:
                    ins["strength_clip"] = float(sc)
        elif enabled and name and sm != 0:
            extra.append({"lora_name": name, "strength_model": sm, "strength_clip": float(sc) if sc is not None else 0.0})

    if not extra:
        return wf

    ks = _find_node(wf, lambda n: "KSampler" in str(n.get("class_type", "")))
    if not ks:
        return wf
    ks_inputs = wf[ks].setdefault("inputs", {})
    model_src = ks_inputs.get("model")
    if not isinstance(model_src, list) or len(model_src) != 2:
        return wf

    # Locate clip source from positive CLIPTextEncode if available for full LoraLoader chaining.
    clip_nodes: list[str] = []
    clip_src = None
    for cond_key in ("positive", "negative"):
        ref = ks_inputs.get(cond_key)
        if isinstance(ref, list) and ref and str(ref[0]) in wf:
            cnode = wf[str(ref[0])]
            if "CLIPTextEncode" in str(cnode.get("class_type", "")) and isinstance(cnode.get("inputs", {}).get("clip"), list):
                clip_nodes.append(str(ref[0]))
                if clip_src is None:
                    clip_src = cnode["inputs"]["clip"]

    nid = _next_node_id(wf)
    for item in extra:
        if item["strength_clip"] != 0 and clip_src is not None:
            wf[str(nid)] = {
                "class_type": "LoraLoader",
                "inputs": {
                    "lora_name": item["lora_name"],
                    "strength_model": item["strength_model"],
                    "strength_clip": item["strength_clip"],
                    "model": model_src,
                    "clip": clip_src,
                },
            }
            model_src = [str(nid), 0]
            clip_src = [str(nid), 1]
        else:
            wf[str(nid)] = {
                "class_type": "LoraLoaderModelOnly",
                "inputs": {
                    "lora_name": item["lora_name"],
                    "strength_model": item["strength_model"],
                    "model": model_src,
                },
            }
            model_src = [str(nid), 0]
        nid += 1

    ks_inputs["model"] = model_src
    if clip_src is not None and any(item["strength_clip"] for item in extra):
        for cn in clip_nodes:
            wf[cn]["inputs"]["clip"] = clip_src
    return wf


def _detect_fallback_checkpoint() -> str | None:
    """When on-demand boot has no MOSS UNet on disk, auto-pick a downloaded SDXL/SD checkpoint."""
    cache = globals().get("MODEL_CACHE")
    comfy_root = getattr(cache, "comfy_root", None) if cache is not None else None
    if not comfy_root:
        return None
    models_root = Path(comfy_root) / "models"
    if not models_root.is_dir():
        return None
    for folder in ("diffusion_models", "unet"):
        if (models_root / folder / UNET).exists():
            return None
    ckpt_dir = models_root / "checkpoints"
    if not ckpt_dir.is_dir():
        return None
    candidates = [
        p for p in ckpt_dir.iterdir()
        if p.is_file() and p.suffix.lower() in (".safetensors", ".ckpt")
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0].name


def _build_checkpoint_workflow(
    ckpt_name: str,
    prompt: str,
    negative: str,
    width: int,
    height: int,
    steps: int,
    cfg: float,
    seed: int,
    upscale: bool = False,
    init_image_name: str | None = None,
    mask_image_name: str | None = None,
    denoise: float | None = None,
    grow_mask_by: int = 6,
) -> dict[str, Any]:
    eff_denoise = 1.0 if not init_image_name else float(denoise if denoise is not None else (0.85 if mask_image_name else 0.72))
    eff_steps = steps if steps >= 12 else 24
    eff_cfg = cfg if cfg > 1.5 else 6.5
    wf: dict[str, Any] = {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ckpt_name}},
        "2": {"class_type": "CLIPSetLastLayer", "inputs": {"clip": ["1", 1], "stop_at_clip_layer": -2}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["2", 0]}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["2", 0]}},
        "7": {
            "class_type": "KSampler",
            "inputs": {
                "seed": seed,
                "steps": eff_steps,
                "cfg": eff_cfg,
                "sampler_name": "euler_ancestral",
                "scheduler": "normal",
                "denoise": eff_denoise,
                "model": ["1", 0],
                "positive": ["4", 0],
                "negative": ["5", 0],
                "latent_image": ["6", 0],
            },
        },
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["1", 2]}},
    }
    if init_image_name and mask_image_name:
        wf["60"] = {"class_type": "LoadImage", "inputs": {"image": init_image_name}}
        wf["61"] = {"class_type": "ImageScale", "inputs": {"image": ["60", 0], "upscale_method": "lanczos", "width": width, "height": height, "crop": "center"}}
        wf["62"] = {"class_type": "LoadImage", "inputs": {"image": mask_image_name}}
        wf["63"] = {"class_type": "ImageScale", "inputs": {"image": ["62", 0], "upscale_method": "nearest-exact", "width": width, "height": height, "crop": "center"}}
        wf["64"] = {"class_type": "ImageToMask", "inputs": {"image": ["63", 0], "channel": "red"}}
        wf["6"] = {"class_type": "VAEEncodeForInpaint", "inputs": {"pixels": ["61", 0], "vae": ["1", 2], "mask": ["64", 0], "grow_mask_by": int(grow_mask_by)}}
    elif init_image_name:
        wf["60"] = {"class_type": "LoadImage", "inputs": {"image": init_image_name}}
        wf["61"] = {"class_type": "ImageScale", "inputs": {"image": ["60", 0], "upscale_method": "lanczos", "width": width, "height": height, "crop": "center"}}
        wf["6"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["61", 0], "vae": ["1", 2]}}
    else:
        wf["6"] = {"class_type": "EmptyLatentImage", "inputs": {"width": width, "height": height, "batch_size": 1}}

    image_src: list[Any] = ["8", 0]
    nid = 10
    if upscale and UPSCALE_MODEL:
        wf[str(nid)] = {"class_type": "UpscaleModelLoader", "inputs": {"model_name": UPSCALE_MODEL}}
        up_model = [str(nid), 0]
        nid += 1
        wf[str(nid)] = {"class_type": "ImageUpscaleWithModel", "inputs": {"upscale_model": up_model, "image": image_src}}
        image_src = [str(nid), 0]
        nid += 1
    wf[str(nid)] = {"class_type": "SaveImage", "inputs": {"filename_prefix": "koma_api", "images": image_src}}
    return wf


def build_workflow(
    prompt: str,
    negative: str,
    width: int,
    height: int,
    steps: int,
    cfg: float,
    seed: int,
    lora_strength: float | None = None,
    upscale: bool = False,
    init_image_name: str | None = None,
    mask_image_name: str | None = None,
    denoise: float | None = None,
    grow_mask_by: int = 6,
) -> dict[str, Any]:
    """ComfyUI API-format graph supporting txt2img, img2img and mask inpaint."""
    fallback_ckpt = _detect_fallback_checkpoint()
    if fallback_ckpt:
        return _build_checkpoint_workflow(
            fallback_ckpt, prompt, negative, width, height, steps, cfg, seed,
            upscale=upscale, init_image_name=init_image_name, mask_image_name=mask_image_name,
            denoise=denoise, grow_mask_by=grow_mask_by,
        )
    eff_denoise = 1.0 if not init_image_name else float(denoise if denoise is not None else (0.85 if mask_image_name else 0.72))
    wf: dict[str, Any] = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": UNET, "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": CLIP, "type": "moss_image", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": VAE}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["2", 0]}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["2", 0]}},
        "7": {
            "class_type": "KSampler",
            "inputs": {
                "seed": seed,
                "steps": steps,
                "cfg": cfg,
                "sampler_name": SAMPLER,
                "scheduler": SCHEDULER,
                "denoise": eff_denoise,
                "model": ["1", 0],
                "positive": ["4", 0],
                "negative": ["5", 0],
                "latent_image": ["6", 0],
            },
        },
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["3", 0]}},
    }

    nid = 10
    if init_image_name and mask_image_name:
        wf["60"] = {"class_type": "LoadImage", "inputs": {"image": init_image_name}}
        wf["61"] = {"class_type": "ImageScale", "inputs": {"image": ["60", 0], "upscale_method": "lanczos", "width": width, "height": height, "crop": "center"}}
        wf["62"] = {"class_type": "LoadImage", "inputs": {"image": mask_image_name}}
        wf["63"] = {"class_type": "ImageScale", "inputs": {"image": ["62", 0], "upscale_method": "nearest-exact", "width": width, "height": height, "crop": "center"}}
        wf["64"] = {"class_type": "ImageToMask", "inputs": {"image": ["63", 0], "channel": "red"}}
        wf["6"] = {"class_type": "VAEEncodeForInpaint", "inputs": {"pixels": ["61", 0], "vae": ["3", 0], "mask": ["64", 0], "grow_mask_by": int(grow_mask_by)}}
    elif init_image_name:
        wf["60"] = {"class_type": "LoadImage", "inputs": {"image": init_image_name}}
        wf["61"] = {"class_type": "ImageScale", "inputs": {"image": ["60", 0], "upscale_method": "lanczos", "width": width, "height": height, "crop": "center"}}
        wf["6"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["61", 0], "vae": ["3", 0]}}
    else:
        wf["6"] = {
            "class_type": "EmptyFlux2LatentImage",
            "inputs": {"width": width, "height": height, "batch_size": 1},
        }

    model_src: list[Any] = ["1", 0]
    clip_src: list[Any] = ["2", 0]
    strength = LORA_STR if lora_strength is None else lora_strength
    if LORA and strength != 0:
        if LORA_CLIP_STR != 0:
            wf[str(nid)] = {
                "class_type": "LoraLoader",
                "inputs": {"lora_name": LORA, "strength_model": strength,
                           "strength_clip": LORA_CLIP_STR, "model": model_src, "clip": clip_src},
            }
            clip_src = [str(nid), 1]
        else:
            wf[str(nid)] = {
                "class_type": "LoraLoaderModelOnly",
                "inputs": {"lora_name": LORA, "strength_model": strength, "model": model_src},
            }
        model_src = [str(nid), 0]
        nid += 1
    if TURBO and TURBO_STR != 0:
        wf[str(nid)] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"lora_name": TURBO, "strength_model": TURBO_STR, "model": model_src},
        }
        model_src = [str(nid), 0]
        nid += 1

    wf["7"]["inputs"]["model"] = model_src
    wf["4"]["inputs"]["clip"] = clip_src
    wf["5"]["inputs"]["clip"] = clip_src

    image_src: list[Any] = ["8", 0]
    if upscale and UPSCALE_MODEL:
        wf[str(nid)] = {"class_type": "UpscaleModelLoader", "inputs": {"model_name": UPSCALE_MODEL}}
        up_model = [str(nid), 0]
        nid += 1
        wf[str(nid)] = {
            "class_type": "ImageUpscaleWithModel",
            "inputs": {"upscale_model": up_model, "image": image_src},
        }
        image_src = [str(nid), 0]
        nid += 1

    wf[str(nid)] = {
        "class_type": "SaveImage",
        "inputs": {"filename_prefix": "koma_api", "images": image_src},
    }
    return wf


# ------------------------------------------------------------------------ comfy io


async def comfy_ready(comfy_url: str | None = None) -> bool:
    target = (comfy_url or COMFY).rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.get(f"{target}/system_stats")
            return r.status_code == 200
    except Exception:
        return False


async def _comfy_gpu_info(comfy_url: str | None = None) -> dict[str, Any]:
    target = (comfy_url or COMFY).rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=4) as c:
            r = await c.get(f"{target}/system_stats")
            if r.status_code != 200:
                return {}
            data = r.json()
        out: dict[str, Any] = {}
        system_info = data.get("system") if isinstance(data, dict) else None
        if isinstance(system_info, dict):
            pt_ver = str(system_info.get("pytorch_version") or "").strip()
            if pt_ver:
                out["pytorch_version"] = pt_ver[:60]
        devices = data.get("devices") if isinstance(data, dict) else None
        if isinstance(devices, list) and devices and isinstance(devices[0], dict):
            dev = devices[0]
            name = str(dev.get("name") or "").strip()
            if dev.get("type") == "cpu" or name.lower() == "cpu":
                # ComfyUI reports system RAM as vram_total for CPU devices.
                return {**out, "gpu_name": "CPU", "vram_total_gb": 0, "vram_free_gb": 0}
            vram_total = dev.get("vram_total")
            vram_free = dev.get("vram_free")
            if name:
                out["gpu_name"] = name[:120]
            if isinstance(vram_total, (int, float)) and vram_total > 0:
                out["vram_total_gb"] = round(float(vram_total) / (1024 ** 3), 2)
            if isinstance(vram_free, (int, float)) and vram_free >= 0:
                out["vram_free_gb"] = round(float(vram_free) / (1024 ** 3), 2)
        return out
    except Exception:
        pass
    return {}


async def _run_once(workflow: dict[str, Any], timeout: float, progress=None, comfy_url: str | None = None, output_ids=None) -> bytes:
    target = (comfy_url or COMFY).rstrip("/")
    def observe(event):
        ENGINE_JOB.update(event, updated_at=time.time())
        if progress:
            progress(event)
    ENGINE_JOB.clear()
    ENGINE_JOB.update(started_at=time.time(), phase='preparing', comfy=target)
    monitor = ComfyProgress(target, workflow, observe)
    try:
        if monitor:
            await monitor.start()
        return await _run_comfy(workflow, timeout, monitor, progress, comfy_url=target, output_ids=output_ids)
    finally:
        if monitor:
            await monitor.stop()


async def _run_comfy(workflow, timeout, monitor, progress, comfy_url: str | None = None, output_ids=None) -> bytes:
    target = (comfy_url or COMFY).rstrip("/")
    async with httpx.AsyncClient(timeout=timeout) as c:
        if progress:
            progress({'source': 'gateway', 'phase': 'submitting', 'current': None, 'total': None, 'percent': None})
        r = await c.post(f"{target}/prompt", json={"prompt": workflow, "client_id": monitor.client_id if monitor else CLIENT_ID})
        if r.status_code != 200:
            raise RuntimeError(f"comfy /prompt {r.status_code}: {r.text[:800]}")
        result = r.json()
        if not isinstance(result, dict) or not isinstance(result.get("prompt_id"), str):
            raise RuntimeError("ComfyUI /prompt 没有返回 prompt_id")
        if result.get("node_errors"):
            raise RuntimeError(f"ComfyUI 工作流校验失败：{json.dumps(result['node_errors'])[:900]}")
        pid = result["prompt_id"]
        ENGINE_JOB.update(prompt_id=pid, phase='queued', submitted_at=time.time())
        if progress:
            progress({"source": "comfy-http", "phase": "queued", "prompt_id": pid,
                      "current": None, "total": None, "percent": None})
        if monitor:
            monitor.bind(pid)

        try:
            return await _wait_comfy(c, pid, timeout, monitor, progress, comfy_url=target, output_ids=output_ids)
        except BaseException:
            # Keep GPU_LOCK until this exact prompt is removed or stopped. A
            # timed-out HTTP caller must not leave an orphan consuming GPU.
            await asyncio.shield(_cancel_comfy_prompt(pid, comfy_url=target))
            raise


async def _cancel_comfy_prompt(pid, comfy_url: str | None = None):
    target = (comfy_url or COMFY).rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=4) as c:
            (await c.post(target + '/queue', json={'delete': [pid]})).raise_for_status()
            queue = (await c.get(target + '/queue')).json()
            if any(item[1] == pid for item in queue.get('queue_running', [])):
                (await c.post(target + '/interrupt', json={})).raise_for_status()
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                queue = (await c.get(target + '/queue')).json()
                if not any(item[1] == pid for key in ('queue_running', 'queue_pending') for item in queue[key]):
                    ENGINE_JOB.update(phase='stopped', stopped_at=time.time())
                    return
                await asyncio.sleep(.25)
    except Exception:
        pass
    # An unresponsive engine cannot safely accept another job. The independent
    # notebook/VPS guards finish shutdown instead of building another backlog.
    with ACTIVITY.lock:
        ACTIVITY.accepting = False
    ENGINE_JOB.update(phase='stop_unconfirmed', stopped_at=time.time())
    write_stop_file()


def write_stop_file() -> Path:
    """写停止文件，让运行时守护进程退出。路径由启动方通过 KOMA_STOP_FILE 指定
    （Cloudflare 版 Kaggle/Colab 是 <work>/STOP），未设置时沿用 Kaggle 批处理的默认值。"""
    stop = Path(os.environ.get('KOMA_STOP_FILE', '/kaggle/working/STOP'))
    stop.parent.mkdir(parents=True, exist_ok=True)
    stop.write_text(str(time.time()), encoding='utf-8')
    return stop


async def _wait_comfy(c, pid, timeout, monitor, progress, comfy_url: str | None = None, output_ids=None):
    target = (comfy_url or COMFY).rstrip("/")
    deadline = time.monotonic() + timeout
    entry = None
    while time.monotonic() < deadline:
        h = await c.get(f"{target}/history/{pid}")
        h.raise_for_status()
        data = h.json()
        if not isinstance(data, dict):
            raise RuntimeError("ComfyUI /history 返回格式错误")
        if pid in data:
            entry = data[pid]
            if not isinstance(entry, dict) or not isinstance(entry.get("status"), dict):
                raise RuntimeError("ComfyUI history 缺少执行状态")
            st = entry.get("status", {})
            if st.get("status_str") == "error":
                msgs = st.get("messages", [])
                raise RuntimeError(f"comfy error: {json.dumps(msgs)[:900]}")
            if st.get("completed") is True:
                break
        if progress and not monitor.connected:
            progress({"source": "comfy-history", "phase": "waiting", "prompt_id": pid,
                      "current": None, "total": None, "percent": None})
        await asyncio.sleep(0.4)
    else:
        raise TimeoutError("generation timed out inside ComfyUI")

    if not entry:
        raise TimeoutError("generation timed out")

    imgs = []
    outputs = entry.get("outputs") or {}
    if not isinstance(outputs, dict):
        raise RuntimeError("ComfyUI outputs 返回格式错误")
    for node_id, node in outputs.items():
        if output_ids is not None and node_id not in output_ids:
            continue
        if not isinstance(node, dict) or not isinstance(node.get("images", []), list):
            raise RuntimeError("ComfyUI images 返回格式错误")
        imgs.extend(node.get("images") or [])
    if not imgs:
        raise RuntimeError("ComfyUI returned no images")
    if any(not isinstance(i, dict) or not isinstance(i.get("filename"), str) for i in imgs):
        raise RuntimeError("ComfyUI 图片信息缺少 filename")
    # 优先取 SaveImage 落到 output 目录的图，避免 PreviewImage 的临时图抢先
    saved = [i for i in imgs if i.get("type") == "output"] or imgs
    im = saved[-1]
    if progress:
        progress({"source": "comfy-history", "phase": "retrieving", "prompt_id": pid,
                  "current": None, "total": None, "percent": None})
    v = await c.get(
        f"{target}/view",
        params={"filename": im["filename"], "subfolder": im.get("subfolder", ""), "type": im.get("type", "output")},
    )
    v.raise_for_status()
    if not v.content.startswith(b"\x89PNG\r\n\x1a\n"):
        raise RuntimeError("ComfyUI /view 未返回 PNG 图片")
    return v.content

MAX_INPUT_IMAGE_BYTES = 12 * 1024 * 1024


def _decode_input_image(value: str, label: str = "image") -> tuple[bytes, str]:
    raw_str = value.strip()
    if raw_str.startswith("data:"):
        comma = raw_str.find(",")
        if comma < 0:
            raise InputError(f"{label} data URL 格式无效")
        raw_str = raw_str[comma + 1:]
    if len(raw_str) > MAX_INPUT_IMAGE_BYTES * 4 // 3 + 32:
        raise InputError(f"{label} 不能超过 12 MB")
    try:
        data = base64.b64decode(raw_str, validate=True)
    except Exception:
        raise InputError(f"{label} 不是有效的 Base64 图像数据") from None
    if not data or len(data) > MAX_INPUT_IMAGE_BYTES:
        raise InputError(f"{label} 为空或超过 12 MB")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return data, "png"
    if data.startswith(b"\xff\xd8\xff"):
        return data, "jpg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return data, "webp"
    raise InputError(f"{label} 须为 PNG / JPEG / WebP 图片")


async def _upload_comfy_image(raw_bytes: bytes, ext: str, prefix: str) -> str:
    filename = f"koma_{prefix}_{uuid.uuid4().hex[:10]}.{ext}"
    mime = "image/png" if ext == "png" else ("image/jpeg" if ext == "jpg" else "image/webp")
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(
            f"{COMFY}/upload/image",
            files={"image": (filename, raw_bytes, mime)},
            data={"overwrite": "true", "type": "input"},
        )
        resp.raise_for_status()
        payload = resp.json()
    name = payload.get("name") if isinstance(payload, dict) else None
    if not isinstance(name, str) or not name.strip():
        raise RuntimeError("ComfyUI /upload/image 未返回文件名")
    sub = payload.get("subfolder") if isinstance(payload, dict) else ""
    return f"{sub}/{name}" if isinstance(sub, str) and sub.strip() else name


@ACTIVITY.track
async def generate(prompt: str, negative: str, width: int, height: int, steps: int, cfg: float, seed: int,
                   lora_strength: float | None = None, upscale: bool = False,
                   explicit: dict[str, Any] | None = None, progress=None,
                   init_image: str | None = None, mask_image: str | None = None,
                   denoise: float | None = None, grow_mask_by: int = 6,
                   loras: list[dict[str, Any]] | None = None,
                   lora_context: dict | None = None,
                   workflow_values: dict | None = None,
                   workflow_bundle: dict | None = None, workflow_name: str | None = None) -> bytes:
    w, h = _round16(width), _round16(height)

    init_name: str | None = None
    mask_name: str | None = None
    if init_image:
        init_bytes, init_ext = _decode_input_image(init_image, "参考图")
        init_name = await _upload_comfy_image(init_bytes, init_ext, "init")
    if mask_image:
        mask_bytes, mask_ext = _decode_input_image(mask_image, "蒙版图")
        mask_name = await _upload_comfy_image(mask_bytes, mask_ext, "mask")

    eff_denoise = float(denoise) if denoise is not None else (0.85 if mask_name else (0.72 if init_name else 1.0))

    tpl = normalize_workflow(workflow_bundle)['workflow'] if workflow_bundle else None
    if tpl is None and lora_context is None:
        tpl = load_active_workflow()
    managed = _managed_loras(lora_context, loras, tpl)
    if workflow_values and tpl is not None:
        from workflow_forms import apply_workflow_values
        async with httpx.AsyncClient(timeout=20) as client:
            reply = await client.get(COMFY+'/object_info')
            reply.raise_for_status()
        tpl = apply_workflow_values({'workflow': tpl}, reply.json(), workflow_values)['workflow']
    selected_name = workflow_name if workflow_bundle or lora_context is not None else active_workflow_name()
    selected_hash = workflow_hash(tpl) if tpl is not None else None
    if tpl is not None:
        params: dict[str, Any] = {"%prompt%": prompt, "%negative%": negative,
                                  "%width%": int(w), "%height%": int(h), "%seed%": int(seed),
                                  "%steps%": steps, "%cfg%": cfg,
                                  "%lora_strength%": LORA_STR if lora_strength is None else float(lora_strength),
                                  "%init_image%": init_name or "",
                                  "%mask_image%": mask_name or "",
                                  "%denoise%": eff_denoise}
        if explicit:
            params.update(explicit)
        if lora_strength is not None:
            params["%lora_strength%"] = float(lora_strength)
        wf = _sub(tpl, params)
        if not has_placeholders(tpl):
            auto_params = {k: v for k, v in params.items() if k not in {"%steps%", "%cfg%"}}
            if denoise is None and not init_name:
                auto_params.pop("%denoise%", None)
            auto_params.update(explicit or {})
            wf = autopatch(wf, auto_params)
    else:
        wf = build_workflow(prompt, negative, w, h, steps, cfg, seed, lora_strength, upscale,
                            init_image_name=init_name, mask_image_name=mask_name,
                            denoise=eff_denoise, grow_mask_by=grow_mask_by)

    original_ids = set(wf) if managed else None
    if managed and any(item.get("strength_clip") for item, _ in managed.values()) and not _lora_branch(wf)[2]:
        raise WorkflowError("工作流不能安全地挂载 CLIP 权重，请将该权重设为 0")
    wf = apply_lora_overrides(wf, loras)
    locked_values = (workflow_bundle or {}).get('locked_values', {})
    if locked_values:
        from workflow_forms import apply_workflow_values
        async with httpx.AsyncClient(timeout=20) as client:
            reply = await client.get(COMFY+'/object_info')
            reply.raise_for_status()
        wf = apply_workflow_values({'workflow': wf}, reply.json(), locked_values)['workflow']

    # Bound queue wait as well as execution so a timed-out caller cannot leave
    # an unbounded backlog of jobs starting much later.
    if progress:
        progress({"source": "gateway", "phase": "queued" if GPU_LOCK.locked() else "preparing",
                  "current": None, "total": None, "percent": None})
    async with asyncio.timeout(TIMEOUT), _acquire_comfy_port() as comfy_port:
        if managed:
            info = await _comfy_object_info(comfy_port)
            await asyncio.to_thread(_check_managed_loras, wf, managed, original_ids, lora_context, info)
        STATS["requests"] += 1
        t0 = time.time()
        try:
            run_options = {"comfy_url": comfy_port} if len(COMFY_URLS) > 1 else {}
            if managed:
                run_options["output_ids"] = _lora_output_ids(wf)
            png = await _run_once(wf, TIMEOUT, progress, **run_options) if progress else await _run_once(wf, TIMEOUT, **run_options)
            STATS["images"] += 1
            STATS["last_seconds"] = round(time.time() - t0, 2)
            STATS["last_workflow"] = selected_name
            STATS["last_workflow_hash"] = selected_hash
            return png
        except BaseException as e:
            STATS["errors"] += 1
            STATS["last_error"] = (str(e) or type(e).__name__)[:400]
            raise


# --------------------------------------------------------------------- openai api

DEFAULT_NEG = "nsfw, worst quality, bad anatomy, lowres, blurry, watermark, text, jpeg artifact"


def parse_size(size: str | None) -> tuple[int, int]:
    if not size:
        return 1024, 1024
    s = size.lower().replace(" ", "")
    if s in {"1024", "512", "768"}:
        return int(s), int(s)
    match = re.fullmatch(r"([0-9]{1,4})x([0-9]{1,4})", s)
    if not match:
        raise ValueError("size 必须是 宽x高，例如 1024x1024")
    return int(match[1]), int(match[2])


MAX_PIXELS = 1536 * 1536
MAX_SEED = 2**64 - 1


def decimal_seed(value):
    # Decimal strings let browser clients preserve integers above 2**53.
    return int(value) if isinstance(value, str) and re.fullmatch(r"[0-9]{1,20}", value) else value


Seed = Annotated[int, Field(strict=True, ge=0, le=MAX_SEED), BeforeValidator(decimal_seed)]
Dimension = Annotated[int, Field(strict=True, ge=256, le=2048)]


class InputError(ValueError):
    pass


@app.exception_handler(InputError)
async def _input_error(request: Request, exc: InputError):
    return api_error(request, str(exc), 422, "invalid_request_error")


def validate_dimensions(width: int, height: int) -> None:
    if not 256 <= width <= 2048 or not 256 <= height <= 2048:
        raise ValueError("宽高必须在 256–2048 范围内")
    if _round16(width) * _round16(height) > MAX_PIXELS:
        raise ValueError(f"生成尺寸不能超过 {MAX_PIXELS} 像素")


class LoraOverride(BaseModel):
    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)
    node_id: StrictStr | None = None
    lora_name: Annotated[StrictStr, Field(max_length=260)] = ""
    strength_model: Annotated[float, Field(ge=-4, le=4)] = 1.0
    strength_clip: Annotated[float, Field(ge=-4, le=4)] | None = None
    enabled: StrictBool = True

    @model_validator(mode="after")
    def validate_lora_path(self):
        name = self.lora_name.replace("\\", "/").strip()
        if name and (name.startswith("/") or re.match(r"^[A-Za-z]:", name) or ".." in name.split("/")):
            raise ValueError("lora_name 必须是 loras 目录内的相对文件名")
        self.lora_name = name
        return self


class GenerationParameters(BaseModel):
    model_config = ConfigDict(extra="allow", allow_inf_nan=False)
    width: Dimension = 1024
    height: Dimension = 1024
    steps: Annotated[int, Field(strict=True, ge=1, le=50)] | None = None
    seed: Seed | None = None
    negative_prompt: StrictStr | None = None
    lora_strength: Annotated[float, Field(strict=True, ge=-4, le=4)] | None = None
    upscale: StrictBool = UPSCALE_DEFAULT
    mode: Literal["txt2img", "img2img", "inpaint"] = "txt2img"
    init_image: StrictStr | None = None
    mask_image: StrictStr | None = None
    denoise: Annotated[float, Field(ge=0.05, le=1.0)] | None = None
    grow_mask_by: Annotated[int, Field(ge=0, le=64)] = 6
    loras: Annotated[list[LoraOverride], Field(max_length=16)] | None = None
    lora_context: dict[str, Any] | None = None
    workflow_values: dict[str, Any] | None = None
    workflow_bundle: dict[str, Any] | None = None
    workflow_name: StrictStr | None = None

    @model_validator(mode="before")
    @classmethod
    def validate_managed_weights(cls, raw):
        if not isinstance(raw, dict) or not isinstance(raw.get("loras"), list):
            return raw
        for item in raw["loras"]:
            if not isinstance(item, dict) or item.get("enabled") is False:
                continue
            name = _lora_filename(item.get("lora_name"))
            if raw.get("lora_context") is None and not _CIVITAI_NAME.fullmatch(name):
                continue
            clip = item.get("strength_clip")
            if not _lora_weight(item.get("strength_model", 1)) or (clip is not None and not _lora_weight(clip)):
                raise ValueError("LoRA 模型与 CLIP 权重须为 -4 到 4 的有效数字")
        return raw


class OpenAIRequest(GenerationParameters):
    prompt: Annotated[StrictStr, Field(max_length=20000)]
    n: Annotated[int, Field(strict=True, ge=1, le=4)] = 1
    size: StrictStr | None = None
    cfg_scale: Annotated[float, Field(strict=True, ge=0, le=12)] | None = None
    guidance_scale: Annotated[float, Field(strict=True, ge=0, le=12)] | None = None
    seeds: Annotated[list[Seed], Field(max_length=4)] | None = None
    response_format: Literal["url", "b64_json"] = "b64_json"
    output_format: Literal["png"] = "png"
    background: Literal["auto", "opaque"] = "auto"
    stream: Literal[False] = False

    @model_validator(mode="after")
    def validate_request(self):
        if not self.prompt.strip():
            raise ValueError("prompt is required")
        width, height = parse_size(self.size) if self.size is not None else (self.width, self.height)
        validate_dimensions(width, height)
        if self.seeds is not None and len(self.seeds) != self.n:
            raise ValueError("seeds 必须为每张图片提供一个种子，长度应等于 n")
        if self.seeds is None and self.seed is not None and self.seed + self.n - 1 > MAX_SEED:
            raise ValueError("seed + n 超出种子范围")
        if self.mode == "img2img" and not self.init_image:
            raise ValueError("img2img 模式需要提供 init_image")
        if self.mode == "inpaint" and (not self.init_image or not self.mask_image):
            raise ValueError("inpaint 模式需要提供 init_image 和 mask_image")
        return self


class NAIParameters(GenerationParameters):
    n_samples: Annotated[int, Field(strict=True, ge=1, le=4)] = 1
    scale: Annotated[float, Field(strict=True, ge=0, le=12)] | None = None
    uc: StrictStr | None = None
    stream: Literal["sse"] | None = None

    @model_validator(mode="after")
    def validate_request(self):
        validate_dimensions(self.width, self.height)
        if self.seed is not None and self.seed + self.n_samples - 1 > MAX_SEED:
            raise ValueError("seed + n_samples 超出种子范围")
        extra = self.model_extra or {}
        for key in ("image", "mask", "reference_image", "reference_image_multiple", "characterPrompts",
                    "director_reference_images", "controlnet_condition"):
            if extra.get(key):
                raise ValueError(f"当前 MOSS 部署不支持 {key}")
        for key in ("v4_prompt", "v4_negative_prompt"):
            value = extra.get(key)
            caption = value.get("caption") if isinstance(value, dict) else None
            if isinstance(caption, dict) and caption.get("char_captions"):
                raise ValueError("当前 MOSS 部署不支持角色分区提示词")
        return self


class NAIRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    input: Annotated[StrictStr, Field(max_length=20000)] | None = None
    prompt: Annotated[StrictStr, Field(max_length=20000)] | None = None
    action: Literal["generate"] = "generate"
    parameters: NAIParameters = Field(default_factory=NAIParameters)

    @model_validator(mode="after")
    def validate_prompt(self):
        if not (self.input or self.prompt or "").strip():
            raise ValueError("input is required")
        return self


async def validated_body(request: Request, schema: type[BaseModel]) -> dict:
    try:
        raw = await request.json()
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise InputError("请求体必须是 JSON 对象") from exc
    try:
        return schema.model_validate(raw).model_dump()
    except ValidationError as exc:
        messages = [f"{'.'.join(map(str, e['loc'])) or 'body'}: {e['msg']}" for e in exc.errors()]
        raise InputError("; ".join(messages[:5])) from exc


def save_png(png: bytes) -> str:
    name = f"koma_{int(time.time())}_{uuid.uuid4().hex[:8]}.png"
    (OUT_DIR / name).write_bytes(png)
    return name


def image_url(request: Request, name: str) -> str:
    # An authenticated panel may serve the gateway beneath a URL prefix.
    base = request.headers.get('x-koma-public-base', '').rstrip('/')
    if not base.startswith(('https://', 'http://')):
        base = str(request.base_url).rstrip('/')
    return base + '/files/' + name


@app.get("/v1/models")
async def v1_models(request: Request):
    check_auth(request)
    now = int(time.time())
    models = []
    if os.environ.get('KOMA_LLM_ONLY') != '1':
        models.extend([
            {"id": "moss-image", "object": "model", "created": now, "owned_by": "openmoss"},
            {"id": "moss-image-anime", "object": "model", "created": now, "owned_by": "openmoss"},
        ])
    manager = globals().get('LLM_MANAGER')
    if manager and manager.status()['running']:
        models.append({"id": manager.config['model'], "object": "model", "created": now,
                       "owned_by": manager.config.get('engine', 'llama.cpp'),
                       "context_length": manager.config.get('context_length')})
    return {"object": "list", "data": models}


@app.post("/v1/images/generations")
@app.post("/images/generations")
async def images_generations(request: Request):
    check_auth(request)
    body = await validated_body(request, OpenAIRequest)
    prompt = (body.get("prompt") or "").strip()
    if not prompt:
        return JSONResponse({"error": {"message": "prompt is required", "type": "invalid_request_error"}}, status_code=400)

    n = max(1, min(int(body.get("n") or 1), 4))
    size = body.get("size") or f"{body.get('width', 1024)}x{body.get('height', 1024)}"
    width, height = parse_size(size)
    steps = body["steps"] if body["steps"] is not None else DEF_STEPS
    cfg = next((body[k] for k in ("cfg_scale", "guidance_scale") if body[k] is not None), DEF_CFG)
    negative = body["negative_prompt"] if body["negative_prompt"] is not None else DEFAULT_NEG
    lora_str = body.get("lora_strength")
    upscale = bool(body.get("upscale", UPSCALE_DEFAULT))
    resp_fmt = (body.get("response_format") or "b64_json").lower()

    seeds = body.get("seeds")
    explicit = {}
    if body["steps"] is not None:
        explicit["%steps%"] = steps
    if body["cfg_scale"] is not None or body["guidance_scale"] is not None:
        explicit["%cfg%"] = cfg
    data = []
    for i in range(n):
        if isinstance(seeds, list) and i < len(seeds):
            seed = int(seeds[i])
        elif body.get("seed") is not None:
            seed = int(body["seed"]) + i
        else:
            seed = random.randint(0, 2**31 - 1)
        extra_kwargs = {}
        if body.get("init_image"):
            extra_kwargs["init_image"] = body["init_image"]
        if body.get("mask_image"):
            extra_kwargs["mask_image"] = body["mask_image"]
        if body.get("denoise") is not None:
            extra_kwargs["denoise"] = body["denoise"]
        if body.get("grow_mask_by") not in (None, 6):
            extra_kwargs["grow_mask_by"] = body["grow_mask_by"]
        if body.get("loras"):
            extra_kwargs["loras"] = body["loras"]
        if body.get("lora_context") is not None:
            extra_kwargs["lora_context"] = body["lora_context"]
        if body.get('workflow_values'):
            extra_kwargs['workflow_values'] = body['workflow_values']
        if body.get('workflow_bundle'):
            extra_kwargs.update(workflow_bundle=body['workflow_bundle'],workflow_name=body.get('workflow_name') or body.get('wf'))
        png = await generate(
            prompt, negative, width, height, steps, cfg, seed, lora_str, upscale, explicit, **extra_kwargs
        )
        if resp_fmt == "url":
            name = save_png(png)
            data.append({"url": image_url(request, name), "revised_prompt": prompt,
                         "seed": str(seed)})
        else:
            data.append({"b64_json": base64.b64encode(png).decode(), "revised_prompt": prompt, "seed": str(seed)})
    return {"created": int(time.time()), "data": data}


@app.post("/v1/images/edits")
@app.post("/images/edits")
async def images_edits(request: Request):
    """OpenAI-compatible image editing (img2img & mask inpaint) accepting multipart/form-data or JSON."""
    check_auth(request)
    ctype = (request.headers.get("content-type") or "").lower()
    if "multipart/form-data" in ctype:
        form = await request.form()
        image_field = form.get("image") or form.get("image[]")
        if image_field is None or not hasattr(image_field, "read"):
            raise InputError("multipart 请求缺少 image 文件")
        img_bytes = await image_field.read()
        if len(img_bytes) > MAX_INPUT_IMAGE_BYTES:
            raise InputError("参考图不能超过 12 MB")
        init_b64 = base64.b64encode(img_bytes).decode("ascii")
        mask_b64 = None
        mask_field = form.get("mask")
        if mask_field is not None and hasattr(mask_field, "read"):
            m_bytes = await mask_field.read()
            if len(m_bytes) > MAX_INPUT_IMAGE_BYTES:
                raise InputError("蒙版图不能超过 12 MB")
            if m_bytes:
                mask_b64 = base64.b64encode(m_bytes).decode("ascii")
        raw_payload: dict[str, Any] = {
            "prompt": str(form.get("prompt") or ""),
            "mode": "inpaint" if mask_b64 else "img2img",
            "init_image": init_b64,
            "mask_image": mask_b64,
            "response_format": str(form.get("response_format") or "b64_json"),
        }
        if form.get("size"):
            raw_payload["size"] = str(form.get("size"))
        if form.get("n"):
            raw_payload["n"] = int(str(form.get("n")))
        if form.get("steps"):
            raw_payload["steps"] = int(str(form.get("steps")))
        if form.get("cfg_scale"):
            raw_payload["cfg_scale"] = float(str(form.get("cfg_scale")))
        if form.get("denoise"):
            raw_payload["denoise"] = float(str(form.get("denoise")))
        if form.get("grow_mask_by"):
            raw_payload["grow_mask_by"] = int(str(form.get("grow_mask_by")))
        if form.get("negative_prompt"):
            raw_payload["negative_prompt"] = str(form.get("negative_prompt"))
        if form.get("seed"):
            raw_payload["seed"] = str(form.get("seed"))
        try:
            body = OpenAIRequest.model_validate(raw_payload).model_dump()
        except ValidationError as exc:
            messages = [f"{'.'.join(map(str, e['loc'])) or 'body'}: {e['msg']}" for e in exc.errors()]
            raise InputError("; ".join(messages[:5])) from exc
    else:
        body = await validated_body(request, OpenAIRequest)
        if not body.get("init_image"):
            raise InputError("edits 接口需要提供 init_image")

    prompt = (body.get("prompt") or "").strip()
    n = max(1, min(int(body.get("n") or 1), 4))
    size = body.get("size") or f"{body.get('width', 1024)}x{body.get('height', 1024)}"
    width, height = parse_size(size)
    steps = body["steps"] if body["steps"] is not None else DEF_STEPS
    cfg = next((body[k] for k in ("cfg_scale", "guidance_scale") if body[k] is not None), DEF_CFG)
    negative = body["negative_prompt"] if body["negative_prompt"] is not None else DEFAULT_NEG
    resp_fmt = (body.get("response_format") or "b64_json").lower()
    explicit = {}
    if body["steps"] is not None:
        explicit["%steps%"] = steps
    if body["cfg_scale"] is not None or body["guidance_scale"] is not None:
        explicit["%cfg%"] = cfg
    data = []
    for i in range(n):
        seed = int(body["seeds"][i]) if isinstance(body.get("seeds"), list) and i < len(body["seeds"]) else (
            int(body["seed"]) + i if body.get("seed") is not None else random.randint(0, 2**31 - 1)
        )
        png = await generate(
            prompt, negative, width, height, steps, cfg, seed, body.get("lora_strength"),
            bool(body.get("upscale", UPSCALE_DEFAULT)), explicit,
            init_image=body.get("init_image"), mask_image=body.get("mask_image"),
            denoise=body.get("denoise"), grow_mask_by=body.get("grow_mask_by", 6),
            loras=body.get("loras"),
            lora_context=body.get("lora_context"),
            workflow_values=body.get('workflow_values'),
            workflow_bundle=body.get('workflow_bundle'), workflow_name=body.get('workflow_name') or body.get('wf'),
        )
        if resp_fmt == "url":
            name = save_png(png)
            data.append({"url": image_url(request, name), "revised_prompt": prompt, "seed": str(seed)})
        else:
            data.append({"b64_json": base64.b64encode(png).decode(), "revised_prompt": prompt, "seed": str(seed)})
    return {"created": int(time.time()), "data": data}


BACKGROUND_GENERATIONS: set[asyncio.Task] = set()

# 最近结束的实时进度任务（成功含图片文件名，失败含原因），有上限。浏览器断线后
# GPU 仍会跑完当前图片：面板通过 /recent-results 取回结果写入图库，避免丢图。
RECENT_RESULTS_LIMIT = 50
RECENT_RESULTS: collections.deque = collections.deque(maxlen=RECENT_RESULTS_LIMIT)


def remember_result(job_id: str, **values) -> None:
    """每个任务只记录一次（第一次的结局为准）。只在事件循环线程调用。"""
    if any(item['job_id'] == job_id for item in RECENT_RESULTS):
        return
    RECENT_RESULTS.append({'job_id': job_id, 'finished_at': time.time(), **values})


@app.get('/recent-results')
async def recent_results(request: Request):
    check_auth(request)
    return {'items': list(reversed(RECENT_RESULTS)), 'limit': RECENT_RESULTS_LIMIT}


@app.post("/generate-stream")
async def images_progress_stream(request: Request):
    """Single-image SSE: actual ComfyUI events, then the verified PNG's URL."""
    check_auth(request)
    body = await validated_body(request, OpenAIRequest)
    if body['n'] != 1:
        raise InputError("实时进度接口每次生成一张；多张请顺序提交")
    width, height = parse_size(body['size']) if body['size'] else (body['width'], body['height'])
    steps = body['steps'] if body['steps'] is not None else DEF_STEPS
    cfg = next((body[k] for k in ('cfg_scale', 'guidance_scale') if body[k] is not None), DEF_CFG)
    seed = int(body['seeds'][0]) if body['seeds'] else int(body['seed']) if body['seed'] is not None else random.randint(0, 2**31 - 1)
    explicit = {}
    if body['steps'] is not None:
        explicit['%steps%'] = steps
    if body['cfg_scale'] is not None or body['guidance_scale'] is not None:
        explicit['%cfg%'] = cfg
    job_id = uuid.uuid4().hex

    async def stream():
        events = asyncio.Queue(maxsize=64)
        connected = True
        submission_started = False
        seq = 0

        def emit(data, kind='progress'):
            nonlocal seq, submission_started
            if data.get('phase') == 'submitting':
                submission_started = True
            if not connected:
                return
            seq += 1
            item = {**data, 'job_id': job_id, 'seq': seq, 'at': time.time()}
            if events.full():
                events.get_nowait()  # A slow reader sees fresh state, never an unbounded backlog.
            events.put_nowait((kind, item))

        meta = {'prompt': body['prompt'].strip(), 'seed': str(seed), 'steps': steps, 'size': f'{width}x{height}',
                'upscale': bool(body['upscale'])}
        if body['negative_prompt'] is not None:
            meta['neg'] = body['negative_prompt']

        async def work():
            try:
                extra_kwargs = {"progress": emit}
                if body.get('init_image'):
                    extra_kwargs['init_image'] = body['init_image']
                if body.get('mask_image'):
                    extra_kwargs['mask_image'] = body['mask_image']
                if body.get('denoise') is not None:
                    extra_kwargs['denoise'] = body['denoise']
                if body.get('grow_mask_by') not in (None, 6):
                    extra_kwargs['grow_mask_by'] = body['grow_mask_by']
                if body.get('loras'):
                    extra_kwargs['loras'] = body['loras']
                if body.get('lora_context') is not None:
                    extra_kwargs['lora_context'] = body['lora_context']
                if body.get('workflow_values'):
                    extra_kwargs['workflow_values'] = body['workflow_values']
                if body.get('workflow_bundle'):
                    extra_kwargs.update(workflow_bundle=body['workflow_bundle'],workflow_name=body.get('workflow_name') or body.get('wf'))
                png = await generate(body['prompt'].strip(),
                    body['negative_prompt'] if body['negative_prompt'] is not None else DEFAULT_NEG,
                    width, height, steps, cfg, seed, body['lora_strength'], body['upscale'], explicit, **extra_kwargs)
                # 不论浏览器是否仍连接都保存：GPU 已经跑完，断线不能丢图（emit 在断线后不再推送）。
                emit({'source': 'gateway', 'phase': 'publishing', 'current': None, 'total': None, 'percent': None})
                name = save_png(png)
                remember_result(job_id, status='complete', name=name, **meta)
                emit({'source': 'gateway', 'data': [{'url': image_url(request, name),
                      'revised_prompt': body['prompt'].strip(), 'seed': str(seed)}]}, 'final')
            except Exception as exc:
                message = str(exc)[:1000] or type(exc).__name__
                remember_result(job_id, status='error', message=message)
                emit({'source': 'gateway', 'message': message}, 'error')

        task = asyncio.create_task(work())
        BACKGROUND_GENERATIONS.add(task)
        task.add_done_callback(BACKGROUND_GENERATIONS.discard)
        try:
            yield ': connected\n\n'
            while True:
                try:
                    kind, item = await asyncio.wait_for(events.get(), timeout=10)
                except TimeoutError:
                    yield ': keep-alive\n\n'
                    continue
                yield f'event: {kind}\ndata: {json.dumps(item, ensure_ascii=False)}\n\n'
                if kind in {'final', 'error'}:
                    return
        finally:
            # Disconnecting cannot safely interrupt a shared ComfyUI GPU. Drain
            # the accepted job with its existing timeout and keep GPU_LOCK held
            # until completion. The browser won't submit any following images.
            connected = False
            if not submission_started:
                task.cancel()
                with anyio.CancelScope(shield=True):
                    await asyncio.gather(task, return_exceptions=True)
                remember_result(job_id, status='error', message='连接断开时任务尚未提交给引擎，已取消；可以重新生成')

    return StreamingResponse(stream(), media_type='text/event-stream',
        headers={'Cache-Control': 'no-cache, no-transform', 'X-Accel-Buffering': 'no', 'X-Koma-Progress': '1'})


@app.get("/files/{name}")
async def files(name: str, request: Request):
    check_auth(request)
    p = (OUT_DIR / name).resolve()
    if not p.is_relative_to(OUT_DIR.resolve()) or not p.is_file():
        return JSONResponse({"error": "not found"}, status_code=404)
    from video_support import MEDIA_NAME, MIMES
    if not MEDIA_NAME.fullmatch(name):
        return JSONResponse({"error": "not found"}, status_code=404)
    if request.query_params.get('format') == 'webp' and p.suffix == '.png':
        from PIL import Image
        def preview():
            output = io.BytesIO()
            with Image.open(p) as image:
                image.thumbnail((512, 512))
                image.save(output, format='WEBP', quality=82)
            return output.getvalue()
        return Response(await asyncio.to_thread(preview), media_type='image/webp')
    return FileResponse(p, media_type=MIMES.get(p.suffix, 'application/octet-stream'))


# ------------------------------------------------------------------------ nai api

NAI_DEFAULT_UC = "lowres, bad anatomy, bad hands, text, error, missing finger, extra digits, fewer digits, " \
                 "cropped, worst quality, low quality, normal quality, jpeg artifacts, signature, watermark, " \
                 "username, blurry"


@app.post("/ai/generate-image")
async def nai_generate_image(request: Request):
    check_auth(request)
    body = await validated_body(request, NAIRequest)
    prompt = (body.get("input") or body.get("prompt") or "").strip()
    if not prompt:
        return JSONResponse({"status": 400, "message": "input is required"}, status_code=400)

    p = body.get("parameters") or {}
    width = int(p.get("width") or 1024)
    height = int(p.get("height") or 1024)
    steps = p["steps"] if p["steps"] is not None else DEF_STEPS
    scale = p.get("scale")
    cfg = float(scale) if scale is not None else DEF_CFG

    negative = next((p[k] for k in ("negative_prompt", "uc") if p[k] is not None), NAI_DEFAULT_UC)
    n = max(1, min(int(p.get("n_samples") or 1), 4))
    seed = p.get("seed")
    seed = seed if seed is not None else random.randint(0, 2**31 - 1)
    lora_str = p.get("lora_strength")
    upscale = bool(p.get("upscale", UPSCALE_DEFAULT))

    buf = io.BytesIO()
    explicit = {}
    if p["steps"] is not None:
        explicit["%steps%"] = steps
    if p["scale"] is not None:
        explicit["%cfg%"] = cfg
    images = []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for i in range(n):
            png = await generate(prompt, negative, width, height, steps, cfg, seed + i, lora_str, upscale, explicit)
            z.writestr(f"image_{i}.png", png)
            if "application/json" in request.headers.get("accept", ""):
                images.append({"image": base64.b64encode(png).decode(), "index": i, "seed": seed + i})
    if images:
        return JSONResponse({"images": images}, status_code=201)
    headers = {"Content-Disposition": 'attachment; filename="images.zip"'}
    return Response(content=buf.getvalue(), media_type="application/zip", headers=headers)


@app.post("/ai/generate-image-stream")
async def nai_stream(request: Request):
    """SSE final-image adapter; comments keep the connection alive while waiting."""
    check_auth(request)
    body = await validated_body(request, NAIRequest)
    prompt = (body.get("input") or body.get("prompt") or "").strip()
    p = body.get("parameters") or {}
    if p["n_samples"] != 1:
        raise InputError("流式接口当前只支持 n_samples=1")
    steps = p["steps"] if p["steps"] is not None else DEF_STEPS
    cfg = p["scale"] if p["scale"] is not None else DEF_CFG
    explicit = {}
    if p["steps"] is not None:
        explicit["%steps%"] = steps
    if p["scale"] is not None:
        explicit["%cfg%"] = cfg
    from fastapi.responses import StreamingResponse

    async def gen():
        task = asyncio.create_task(generate(
            prompt, next((p[k] for k in ("negative_prompt", "uc") if p[k] is not None), NAI_DEFAULT_UC),
            p["width"], p["height"], steps, cfg,
            p["seed"] if p["seed"] is not None else random.randint(0, 2**31 - 1),
            p["lora_strength"], p["upscale"], explicit,
        ))
        try:
            yield ": connected\n\n"
            while not task.done():
                done, _ = await asyncio.wait({task}, timeout=10)
                if not done:
                    yield ": keep-alive\n\n"
            png = task.result()
            item = {"event_type": "final", "gen_id": 0, "samp_ix": 0,
                    "image": base64.b64encode(png).decode()}
            yield f"event: final\ndata: {json.dumps(item)}\n\n"
        except Exception as exc:
            item = {"event_type": "error", "message": str(exc)[:1000]}
            yield f"event: error\ndata: {json.dumps(item)}\n\n"
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/ai/upscale")
async def nai_upscale(request: Request):
    check_auth(request)
    return api_error(request, "upscale is not supported by this deployment", 501)


# --------------------------------------------------------------------------- misc

@app.get("/identity")
async def identity(challenge: str):
    try:
        return identity_proof(challenge, INSTANCE_ID, KERNEL_ID, API_KEY)
    except ValueError as exc:
        raise InputError(str(exc)) from exc


@app.get("/health")
@app.get("/probe")
async def health():
    llm_only = os.environ.get('KOMA_LLM_ONLY') == '1'
    llm_ready = bool(globals().get('LLM_MANAGER') and LLM_MANAGER.status()['running'])
    image_allowed = not llm_only and (not globals().get('LLM_MANAGER') or LLM_MANAGER.image_allowed())
    comfy_ok = image_allowed and await comfy_ready()
    ok = comfy_ok or llm_ready
    gpu_task = _comfy_gpu_info() if ok and not llm_only else asyncio.sleep(0, result={})
    sys_task = asyncio.to_thread(_system_probe_metrics)
    queue_task = _comfy_queue_counts() if comfy_ok else asyncio.sleep(0, result=(None, None))
    gpu_info, system_metrics, (queue_running, queue_pending) = await asyncio.gather(gpu_task, sys_task, queue_task)
    merged_gpu = {**{k: v for k, v in system_metrics.items() if k in (
        'gpu_name', 'vram_total_gb', 'vram_used_gb', 'vram_free_gb', 'gpu_arch',
        'compute_capability', 'gpu_backend', 'driver_version',
        'bf16_supported', 'fp8_supported', 'fp16_supported', 'int8_supported',
    )}, **gpu_info}
    if merged_gpu.get('vram_total_gb') is not None and merged_gpu.get('vram_free_gb') is not None:
        merged_gpu['vram_used_gb'] = round(max(0, merged_gpu['vram_total_gb'] - merged_gpu['vram_free_gb']), 2)
    metrics = {}
    try:
        metrics = json.loads(Path(os.environ.get('KOMA_STARTUP_METRICS', '/kaggle/working/startup_metrics.json')).read_text())
    except (OSError, ValueError):
        pass
    return {"status": "ok" if ok else "degraded", "comfy": COMFY, "comfy_ready": comfy_ok,
            "llm_ready": llm_ready, "capabilities": (['image','video'] if comfy_ok else []) + (['llm'] if llm_ready else []),
            "comfy_ports": list(COMFY_URLS), "max_concurrency": len(COMFY_URLS),
            "cached_models": [item["name"] for item in MODEL_CACHE.status().get("items", [])] if globals().get("MODEL_CACHE") else [],
            "loaded_llm": LLM_MANAGER.config.get("model") if llm_ready else None,
            **system_metrics,
            "queue_running": queue_running, "queue_pending": queue_pending,
            **merged_gpu,
            "unet": UNET, "clip": CLIP, "vae": VAE, "lora": LORA, "lora_strength": LORA_STR,
            "lora_clip": LORA_CLIP_STR, "turbo": TURBO,
            "upscale": UPSCALE_DEFAULT, "upscale_model": UPSCALE_MODEL,
            "workflow": active_workflow_name(),
            "workflow_hash": workflow_hash(saved_bundle(active_workflow_name())) if active_workflow_name() else None,
            "steps": DEF_STEPS, "cfg": DEF_CFG, "auth": bool(API_KEY), "startup": metrics}


_STATIC_HW_CACHE: dict[str, Any] | None = None


def _cuda_arch_details(compute_cap: str) -> dict[str, Any]:
    parts = [p for p in str(compute_cap or '').strip().split('.') if p.isdigit()]
    if len(parts) < 2:
        return {}
    major, minor = int(parts[0]), int(parts[1])
    arch_map = {
        (6, 0): 'Pascal (sm_60)',
        (6, 1): 'Pascal (sm_61)',
        (7, 0): 'Volta (sm_70)',
        (7, 5): 'Turing (sm_75)',
        (8, 0): 'Ampere (sm_80)',
        (8, 6): 'Ampere (sm_86)',
        (8, 9): 'Ada Lovelace (sm_89)',
        (9, 0): 'Hopper (sm_90)',
        (10, 0): 'Blackwell (sm_100)',
        (12, 0): 'Blackwell (sm_120)',
    }
    arch = arch_map.get((major, minor), f'CUDA sm_{major}{minor}')
    return {
        'compute_capability': f'{major}.{minor}',
        'gpu_arch': arch,
        'gpu_backend': 'cuda',
        'fp16_supported': major >= 6,
        'int8_supported': (major, minor) >= (7, 5),
        'bf16_supported': major >= 8,
        'fp8_supported': (major, minor) >= (8, 9),
    }


def _static_hardware_info() -> dict[str, Any]:
    global _STATIC_HW_CACHE
    if _STATIC_HW_CACHE is not None:
        return dict(_STATIC_HW_CACHE)
    info: dict[str, Any] = {}
    cores = os.cpu_count()
    if cores:
        info['cpu_cores'] = int(cores)
    try:
        cpuinfo = Path('/proc/cpuinfo')
        if cpuinfo.is_file():
            for line in cpuinfo.read_text(encoding='utf-8', errors='ignore').splitlines():
                if line.lower().startswith('model name') and ':' in line:
                    info['cpu_model'] = line.split(':', 1)[1].strip()[:120]
                    break
    except OSError:
        pass
    # Detect AMD ROCm architecture when running on ROCm nodes
    try:
        kfd = Path('/sys/class/kfd/kfd/topology/nodes')
        if kfd.is_dir():
            for prop in sorted(kfd.glob('*/properties')):
                text = prop.read_text(encoding='utf-8', errors='ignore')
                if 'gfx_target_version' in text and 'simd_count 0' not in text:
                    for line in text.splitlines():
                        if line.startswith('marketing_name ') and not info.get('gpu_name'):
                            info['gpu_name'] = line.split(' ', 1)[1].strip()[:120]
                        elif line.startswith('gfx_target_version '):
                            ver = line.split(' ', 1)[1].strip()
                            if ver.isdigit() and int(ver) > 0:
                                major = int(ver) // 10000
                                minor = (int(ver) % 10000) // 100
                                patch = int(ver) % 100
                                gfx = f'gfx{major}{minor}{patch}'
                                info['gpu_backend'] = 'rocm'
                                info['gpu_arch'] = f'RDNA 3 ({gfx})' if major == 11 else f'ROCm ({gfx})'
                                info['fp16_supported'] = True
                                info['int8_supported'] = True
                                info['bf16_supported'] = major >= 11 or (major == 9 and minor >= 0)
                                info['fp8_supported'] = major >= 12 or (major == 9 and minor >= 4)
                    break
    except OSError:
        pass
    _STATIC_HW_CACHE = dict(info)
    return info


def _nvidia_smi_probe() -> dict[str, Any]:
    if not shutil.which('nvidia-smi'):
        return {}
    try:
        out = subprocess.check_output(
            [
                'nvidia-smi',
                '--query-gpu=name,compute_cap,driver_version,memory.total,memory.used,memory.free',
                '--format=csv,noheader,nounits',
            ],
            stderr=subprocess.DEVNULL,
            timeout=2.5,
            text=True,
        ).strip()
        first = out.splitlines()[0] if out else ''
        parts = [p.strip() for p in first.split(',')]
        if len(parts) < 6:
            return {}
        name, cc, driver, mem_total, mem_used, mem_free = parts[:6]
        result: dict[str, Any] = {}
        if name:
            result['gpu_name'] = name[:120]
        if driver:
            result['driver_version'] = driver[:40]
        result.update(_cuda_arch_details(cc))
        try:
            total_gb = round(float(mem_total) / 1024.0, 2)
            used_gb = round(float(mem_used) / 1024.0, 2)
            free_gb = round(float(mem_free) / 1024.0, 2)
            if total_gb > 0:
                result['vram_total_gb'] = total_gb
                result['vram_used_gb'] = max(0.0, used_gb)
                result['vram_free_gb'] = max(0.0, free_gb)
        except ValueError:
            pass
        return result
    except Exception:
        return {}


def _system_probe_metrics() -> dict[str, Any]:
    metrics: dict[str, Any] = _static_hardware_info()
    metrics.update(_nvidia_smi_probe())
    try:
        import psutil
        memory = psutil.virtual_memory()
        metrics.update(cpu_percent=round(float(psutil.cpu_percent(interval=None)), 1),
                       ram_used_gb=round((memory.total - memory.available) / 1024 ** 3, 2),
                       ram_free_gb=round(memory.available / 1024 ** 3, 2),
                       ram_total_gb=round(memory.total / 1024 ** 3, 2))
    except (ImportError, OSError, AttributeError, ValueError):
        pass
    try:
        usage = shutil.disk_usage(os.environ.get('KOMA_DISK_PATH', '/'))
        metrics.update(disk_free_gb=round(usage.free / 1024 ** 3, 2),
                       disk_total_gb=round(usage.total / 1024 ** 3, 2))
    except (OSError, ValueError):
        pass
    return metrics


async def _comfy_queue_counts() -> tuple[int | None, int | None]:
    try:
        async with httpx.AsyncClient(timeout=2) as client:
            response = await client.get(COMFY.rstrip('/') + '/queue')
            response.raise_for_status()
            queue = response.json()
        running, pending = queue.get('queue_running'), queue.get('queue_pending')
        if isinstance(running, list) and isinstance(pending, list):
            return len(running), len(pending)
    except (httpx.HTTPError, ValueError, AttributeError):
        pass
    return None, None


_HOP_HEADERS = frozenset({
    "host", "authorization", "cookie", "connection", "keep-alive", "proxy-authenticate",
    "proxy-authorization", "te", "trailers", "transfer-encoding", "upgrade", "content-length",
})


def _validate_comfy_subpath(subpath: str) -> str:
    cleaned = (subpath or "").lstrip("/")
    if "\\" in cleaned or any(ord(c) < 32 or ord(c) == 127 for c in cleaned):
        raise InputError("无效的 ComfyUI 代理路径")
    if any(seg == ".." for seg in cleaned.split("/")):
        raise InputError("无效的 ComfyUI 代理路径")
    return cleaned


@app.websocket("/comfy/ws")
async def comfy_ws_proxy(websocket: WebSocket):
    got = websocket.headers.get("authorization", "")
    token = got[7:].strip() if got.lower().startswith("bearer ") else got.strip()
    if not API_KEY or not hmac.compare_digest(token.encode(), API_KEY.encode()):
        await websocket.close(code=4401)
        return
    await websocket.accept()
    try:
        import websockets
    except ImportError:
        await websocket.close(code=1011, reason="websockets package unavailable")
        return
    upstream_base = COMFY.replace("http://", "ws://", 1).replace("https://", "wss://", 1)
    qs = websocket.url.query
    upstream_url = f"{upstream_base}/ws" + (f"?{qs}" if qs else "")
    try:
        async with websockets.connect(upstream_url, max_size=32 * 1024 * 1024) as up_ws:
            async def c2u():
                try:
                    while True:
                        msg = await websocket.receive()
                        if msg.get("type") == "websocket.disconnect":
                            break
                        if msg.get("text") is not None:
                            await up_ws.send(msg["text"])
                        elif msg.get("bytes") is not None:
                            await up_ws.send(msg["bytes"])
                except WebSocketDisconnect:
                    pass

            async def u2c():
                async for data in up_ws:
                    if isinstance(data, bytes):
                        await websocket.send_bytes(data)
                    else:
                        await websocket.send_text(data)

            t1 = asyncio.create_task(c2u())
            t2 = asyncio.create_task(u2c())
            done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
    except Exception:
        try:
            await websocket.close(code=1011)
        except Exception:
            pass


@app.api_route("/comfy", methods=["GET", "HEAD"])
@app.api_route("/comfy/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "HEAD"])
async def comfy_http_proxy(request: Request, path: str = ""):
    check_auth(request)
    cleaned = _validate_comfy_subpath(path)
    target = f"{COMFY}/{cleaned}" if cleaned else f"{COMFY}/"
    if request.url.query:
        target = f"{target}?{request.url.query}"
    req_headers = {k: v for k, v in request.headers.items() if k.lower() not in _HOP_HEADERS}
    body = await request.body() if request.method in ("POST", "PUT", "DELETE") else None
    try:
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=False) as client:
            resp = await client.request(request.method, target, content=body, headers=req_headers)
    except httpx.HTTPError as exc:
        return JSONResponse({"error": f"无法连接本地 ComfyUI：{str(exc)[:200]}"}, status_code=502)
    resp_headers = {
        k: v for k, v in resp.headers.items()
        if k.lower() not in _HOP_HEADERS and k.lower() not in ("content-encoding", "set-cookie")
    }
    resp_headers["Cache-Control"] = "no-store"
    resp_headers["X-Content-Type-Options"] = "nosniff"
    return Response(content=resp.content, status_code=resp.status_code, headers=resp_headers)


@app.exception_handler(ActivityStopping)
async def activity_stopping(request: Request, exc: ActivityStopping):
    return api_error(request, str(exc), 503)


@app.get('/activity')
async def activity_state(request: Request):
    check_auth(request)
    llm = LLM_MANAGER.status()
    llm['mode'] = llm['config']['mode']
    llm_only = os.environ.get('KOMA_LLM_ONLY') == '1' or not LLM_MANAGER.image_allowed()
    queued = 0 if llm_only else await comfy_queue_size()
    if llm_only and llm['running'] or not llm_only and queued is not None and await comfy_ready():
        ACTIVITY.mark_ready()
    snapshot = ACTIVITY.snapshot()
    return {**snapshot, 'ready': snapshot['ready'] and queued is not None,
            'pending': max(snapshot['pending'], queued or 0, llm['active_chats']), 'comfy_jobs': queued, 'llm': llm}


@app.get('/diagnostics')
async def engine_diagnostics(request: Request):
    check_auth(request)
    async with httpx.AsyncClient(timeout=5) as c:
        queue = (await c.get(COMFY + '/queue')).json()
        system = (await c.get(COMFY + '/system_stats')).json()
    # Queue graphs contain user prompts; expose only IDs and node classes.
    jobs = {k: [{'prompt_id': item[1], 'nodes': {nid: n.get('class_type') for nid, n in item[2].items()}}
                for item in queue.get(k, [])] for k in ('queue_running', 'queue_pending')}
    def read_engine():
        p = Path(os.environ.get('KOMA_COMFY_LOG', '/kaggle/working/comfy.log'))
        if p.is_file():
            with p.open('rb') as f:
                f.seek(max(0, p.stat().st_size - 16000))
                tail = f.read().decode('utf-8', 'replace').replace(API_KEY, '<redacted>')
        else:
            tail = ''
        try:
            gpu = subprocess.run(['nvidia-smi', '--query-gpu=index,name,utilization.gpu,memory.used,memory.total',
                                  '--format=csv,noheader'], capture_output=True, text=True, timeout=4).stdout
        except (OSError, subprocess.TimeoutExpired):
            gpu = 'unavailable'
        return tail, gpu
    tail, gpu = await asyncio.to_thread(read_engine)
    return {'job': dict(ENGINE_JOB), 'queue': jobs, 'system': system, 'gpu': gpu, 'comfy_log_tail': tail,
            'stats': dict(STATS), 'activity': ACTIVITY.snapshot()}


async def comfy_queue_size():
    try:
        async with httpx.AsyncClient(timeout=4) as client:
            response = await client.get(COMFY + '/queue')
            response.raise_for_status()
            queue = response.json()
        if not isinstance(queue, dict) or any(not isinstance(queue.get(k), list) for k in ('queue_running', 'queue_pending')):
            return None
        return len(queue['queue_running']) + len(queue['queue_pending'])
    except (httpx.HTTPError, ValueError):
        return None


@app.post('/shutdown-if-idle')
async def idle_shutdown(request: Request):
    check_auth(request)
    body = await request.json()
    seconds = body.get('idle_seconds') if isinstance(body, dict) else None
    if type(seconds) is not int or not 1 <= seconds <= 86400:
        raise InputError('idle_seconds 必须为 1–86400 的整数')
    llm = LLM_MANAGER.status()
    llm_only = os.environ.get('KOMA_LLM_ONLY') == '1' or not LLM_MANAGER.image_allowed()
    queued = 0 if llm_only else await comfy_queue_size()
    if llm_only and llm['running']:
        ACTIVITY.mark_ready()
    if queued is None or queued > 0 or llm['active_chats']:
        return JSONResponse({'stopping': False, 'comfy_jobs': queued, **ACTIVITY.snapshot()}, status_code=409)
    if not ACTIVITY.stop_if_idle(seconds):
        return JSONResponse({'stopping': False, **ACTIVITY.snapshot()}, status_code=409)
    write_stop_file()
    return {'stopping': True, **ACTIVITY.snapshot()}


@app.post("/shutdown")
async def shutdown(request: Request):
    """给保活循环发停止信号，让 Kaggle 批处理任务自行退出、释放 GPU。"""
    check_auth(request)
    with ACTIVITY.lock:
        ACTIVITY.accepting = False
    write_stop_file()
    return {"ok": True, "message": "shutdown requested"}


# ------------------------------------------------------------------ workflow io

def _safe_name(name: str) -> str:
    return safe_name(name)


@app.exception_handler(WorkflowError)
async def workflow_error(request: Request, exc: WorkflowError):
    if request.url.path.startswith(("/v1/", "/images/", "/ai/")):
        return api_error(request, str(exc), 409, "invalid_request_error")
    return JSONResponse({"error": str(exc)}, status_code=400)


async def workflow_body(request):
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MAX_BYTES:
            raise WorkflowError("上传内容不能超过 2 MB")
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise WorkflowError("请求不是合法 JSON") from None
    if not isinstance(body, dict):
        raise WorkflowError("请求必须是 JSON 对象")
    return body


def saved_bundle(name):
    p = WF_DIR / f"{_safe_name(name)}.json"
    if not p.exists():
        raise WorkflowError("没有这个工作流")
    return normalize_workflow(json.loads(p.read_text(encoding="utf-8")))


async def _comfy_object_info(comfy_url):
    async with httpx.AsyncClient(timeout=30) as c:
        response = await c.get(f"{comfy_url}/object_info")
        response.raise_for_status()
        info = response.json()
    if not isinstance(info, dict):
        raise WorkflowError("ComfyUI object_info 不是节点字典")
    return info


async def workflow_report(bundle):
    return inspect_workflow(bundle, await _comfy_object_info(COMFY))


def _lora_workflow_status(bundle, info):
    report = inspect_workflow(bundle, info)
    for key, label in (("missing_nodes", "缺少节点"), ("missing_models", "缺少模型"),
                       ("unverified_models", "无法确认模型"), ("invalid_inputs", "工作流参数无效")):
        if report[key]:
            detail = " ".join(report[key][0].split())[:120]
            return False, f"{label} {detail}"
    return report["ok"], "" if report["ok"] else "无法确认工作流依赖"


@app.post("/loras/check")
async def check_loras(request: Request):
    check_auth(request)
    body = await workflow_body(request)
    files = body.get("files")
    if not isinstance(files, list) or len(files) > 16:
        raise WorkflowError("LoRA 核验最多支持 16 个文件")
    for item in files:
        if (not isinstance(item, dict) or not _lora_filename(item.get("filename"))
                or not isinstance(item.get("sha256"), str) or not re.fullmatch(r"[a-fA-F0-9]{64}", item["sha256"])
                or type(item.get("size")) is not int or not 1 <= item["size"] <= 500 * 1024**3):
            raise WorkflowError("LoRA 文件须提供相对 .safetensors 文件名、完整 SHA256 和字节数")
        item["filename"] = _lora_filename(item["filename"])
        item["sha256"] = item["sha256"].lower()
    supplied = body.get("workflow")
    steps = body.get("steps", DEF_STEPS)
    if type(steps) is not int or not 1 <= steps <= 50:
        raise WorkflowError("步数须为 1 到 50 的整数")
    bundle = normalize_workflow(supplied) if supplied is not None else None
    values = body.get("workflow_values", {})
    locked = supplied.get("locked_values", {}) if bundle else {}
    if not isinstance(values, dict) or not isinstance(locked, dict):
        raise WorkflowError("工作流表单与锁定值须为字典")
    info = await _comfy_object_info(COMFY)
    if bundle:
        from workflow_forms import apply_workflow_values
        template_hash = workflow_hash(bundle)
        if values:
            bundle = apply_workflow_values(bundle, info, values)
        graph = _sub(bundle["workflow"], {"%lora_strength%": LORA_STR, "%steps%": steps, "%denoise%": 1.0})
        if locked:
            graph = apply_workflow_values({"workflow": graph}, info, locked)["workflow"]
    else:
        template_hash = ""
        graph = build_workflow("", "", 1024, 1024, steps, DEF_CFG, 0)
    effective = {**bundle, "workflow": graph} if bundle else normalize_workflow(graph)
    workflow_ready, workflow_reason = _lora_workflow_status(effective, info)
    base, active, can_clip, reason = _lora_branch(graph)
    choices = _lora_options(info)
    if choices is None and not reason:
        reason = "ComfyUI 未提供 LoraLoaderModelOnly 的 LoRA 文件列表"
    items = await asyncio.to_thread(_installed_loras, files, choices or set())
    return {"ok": True, "instance": CLIENT_ID, "base_name": base, "workflow_hash": template_hash,
            "workflow_ready": workflow_ready, "workflow_reason": workflow_reason,
            "active_loras": [inputs["lora_name"] for _, inputs in active], "can_append": not reason,
            "can_clip": not reason and can_clip and _lora_options(info, "LoraLoader") is not None,
            "reason": reason, "free_bytes": shutil.disk_usage(MODEL_CACHE.root).free, "items": items}


@app.get("/workflow")
async def wf_list(request: Request):
    check_auth(request)
    name = active_workflow_name()
    return {"active": active_workflow_name(), "names": list_workflows(),
            "workflow_hash": workflow_hash(saved_bundle(name)) if name else None,
            "placeholders": list(PLACEHOLDERS)}


@app.post("/workflow/convert")
async def wf_convert(request: Request):
    """Convert ComfyUI LiteGraph UI JSON to normalized API bundle using live ComfyUI /object_info."""
    check_auth(request)
    body = await workflow_body(request)
    raw_wf = body.get("workflow") if "workflow" in body else body
    if not is_ui_workflow(raw_wf):
        raise WorkflowError("输入不是 ComfyUI 界面格式（UI JSON）")
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            response = await c.get(f"{COMFY}/object_info")
            response.raise_for_status()
            info = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        return JSONResponse({"error": f"无法读取 ComfyUI /object_info：{exc}"}, status_code=502)
    bundle = convert_ui_to_api(raw_wf, info, sources=body.get("sources"))
    return {"ok": True, "bundle": bundle, "report": inspect_workflow(bundle, info)}


@app.post("/workflow")
async def wf_upload(request: Request):
    check_auth(request)
    body = await workflow_body(request)
    bundle = normalize_workflow(body.get("workflow"), body.get("sources"))
    wf = bundle["workflow"]
    name = _safe_name(body.get("name") or "imported")
    if type(body.get("use", True)) is not bool:
        raise WorkflowError("use 必须是布尔值")
    report = None
    if body.get("use", True):
        try:
            report = await workflow_report(bundle)
        except (httpx.HTTPError, ValueError) as e:
            return JSONResponse({"error": f"无法校验 ComfyUI：{e}"}, status_code=502)
        if not report["ok"]:
            return JSONResponse({"error": "工作流依赖未就绪，请先保存并补齐依赖", "report": report}, status_code=409)
    p = WF_DIR / f"{name}.json"
    # Do not overwrite the selected workflow with unchecked contents.
    if name == active_workflow_name() and report is None:
        return JSONResponse({"error": "正在使用的工作流请先切回内置，或使用其他名称保存"}, status_code=409)
    temporary = p.with_suffix(".tmp")
    temporary.write_text(json.dumps(bundle, ensure_ascii=False, indent=1), encoding="utf-8")
    temporary.replace(p)
    if report is not None:
        WF_ACTIVE.write_text(name, encoding="utf-8")
    return {"ok": True, "name": name, "active": active_workflow_name(), "workflow_hash": workflow_hash(bundle),
            "placeholders": has_placeholders(wf), "nodes": len(wf)}


@app.post("/workflow/use")
async def wf_use(request: Request):
    check_auth(request)
    body = await workflow_body(request)
    name = _safe_name(body.get("name") or "")
    if not (WF_DIR / f"{name}.json").exists():
        return JSONResponse({"error": "没有这个工作流"}, status_code=404)
    try:
        report = await workflow_report(saved_bundle(name))
    except (httpx.HTTPError, ValueError) as e:
        return JSONResponse({"error": f"无法校验 ComfyUI：{e}"}, status_code=502)
    if not report["ok"]:
        return JSONResponse({"error": "依赖未就绪，未切换工作流", "report": report}, status_code=409)
    WF_ACTIVE.write_text(name, encoding="utf-8")
    return {"ok": True, "active": name, "workflow_hash": workflow_hash(saved_bundle(name))}


@app.post("/workflow/off")
async def wf_off(request: Request):
    check_auth(request)
    if WF_ACTIVE.exists():
        WF_ACTIVE.unlink()
    return {"ok": True, "active": None}


@app.delete("/workflow/{name}")
async def wf_delete(name: str, request: Request):
    check_auth(request)
    n = _safe_name(name)
    p = WF_DIR / f"{n}.json"
    if not p.exists():
        return JSONResponse({"error": "not found"}, status_code=404)
    p.unlink()
    if WF_ACTIVE.exists() and WF_ACTIVE.read_text(encoding="utf-8").strip() == n:
        WF_ACTIVE.unlink()
    return {"ok": True, "names": list_workflows()}


@app.post("/workflow/check")
async def wf_check(request: Request):
    """拿 ComfyUI 的 /object_info 校验节点类型和模型文件是否都在这台机器上。"""
    check_auth(request)
    body = await workflow_body(request)
    name = body.get("name") or active_workflow_name()
    if "workflow" in body:
        bundle = normalize_workflow(body["workflow"], body.get("sources"))
    elif name:
        bundle = saved_bundle(name)
    else:
        return JSONResponse({"error": "没有可校验的工作流"}, status_code=400)
    try:
        report = await workflow_report(bundle)
    except Exception as e:
        return JSONResponse({"error": f"取不到 ComfyUI object_info: {e}"}, status_code=502)
    return {**report, "active": active_workflow_name()}


@app.get("/workflow/export/{name}")
async def wf_export(name: str, request: Request):
    check_auth(request)
    return saved_bundle(name)


INSTALLER = DependencyJob(os.environ.get("KOMA_COMFY_ROOT", "/kaggle/working/ComfyUI"),
                          workflow_report, comfy_queue_size, GPU_LOCK, ACTIVITY,
                          os.environ.get("KOMA_COMFY_PID_FILE"), os.environ.get("KOMA_COMFY_LOG"))


@app.post("/workflow/install")
async def wf_install(request: Request):
    check_auth(request)
    body = await workflow_body(request)
    bundle = normalize_workflow(body["workflow"], body.get("sources")) if "workflow" in body else saved_bundle(body.get("name") or active_workflow_name() or "")
    return INSTALLER.start(bundle, body.get("credentials"))


@app.get("/workflow/install")
async def wf_install_status(request: Request):
    check_auth(request)
    return INSTALLER.snapshot()


@app.post("/engine/reload")
async def reload_engine(request: Request):
    """Reload a managed Colab engine only after accepted generation has drained."""
    check_auth(request)
    if os.environ.get("KOMA_CLEANUP_RAM_GUARD") != "1":
        return JSONResponse({"error": "当前运行时未配置内存保护维护"}, status_code=409)
    from koma_cleanup_guard import apply_easy_cleanup_guard
    from workflow_install import restart_comfy
    with ACTIVITY.job():
        async with GPU_LOCK:
            if await comfy_queue_size() != 0:
                return JSONResponse({"error": "ComfyUI 外部队列仍有任务，暂不重启"}, status_code=409)
            await asyncio.to_thread(apply_easy_cleanup_guard, INSTALLER.root)
            process = await asyncio.to_thread(restart_comfy, INSTALLER.root, INSTALLER.pid_file,
                                              INSTALLER.log_file, ("--cache-none",))
            for _ in range(180):
                if process.poll() is not None:
                    return JSONResponse({"error": "ComfyUI 重启失败，请检查日志"}, status_code=502)
                await asyncio.sleep(1)
                if await comfy_ready():
                    return {"ok": True, "cache": "ram-pressure", "cleanup_ram_guard": True}
            return JSONResponse({"error": "ComfyUI 重启等待超时"}, status_code=504)


@app.get("/stats")
async def stats(request: Request):
    check_auth(request)
    return STATS


@app.post("/warmup")
async def warmup(request: Request):
    check_auth(request)
    t0 = time.time()
    png = await generate("an anime girl with silver hair standing on a rooftop at dusk, cinematic lighting",
                         DEFAULT_NEG, 768, 768, DEF_STEPS, DEF_CFG, 12345)
    name = save_png(png)
    return {"ok": True, "seconds": round(time.time() - t0, 2), "file": name, "bytes": len(png)}


@app.get("/")
async def root():
    return {
        "name": "MOSS-Image gateway",
        "openai": {
            "endpoint": "/v1/images/generations",
            "example": {
                "model": "moss-image",
                "prompt": "anime girl, cherry blossoms, cinematic",
                "n": 1,
                "size": "1024x1024",
                "response_format": "b64_json",
            },
        },
        "novelai": {
            "endpoint": "/ai/generate-image",
            "example": {
                "input": "1girl, silver hair, night city",
                "model": "nai-diffusion-4-5-full",
                "action": "generate",
                "parameters": {"width": 832, "height": 1216, "scale": 3, "steps": 28, "n_samples": 1,
                               "seed": 12345, "uc": "lowres, bad anatomy"},
            },
        },
        "health": "/health",
    }


import sys as _sys
from media_runtime import attach_media as _attach_media
_attach_media(_sys.modules[__name__])
from model_cache import attach_cache as _attach_cache
from llm_runtime import attach_llm as _attach_llm
_attach_cache(_sys.modules[__name__])
_attach_llm(_sys.modules[__name__])
from workflow_forms import attach_forms as _attach_forms
_attach_forms(_sys.modules[__name__])

if os.environ.get("KOMA_ENABLE_JOBS") == "1":
    from gateway_jobs import attach_jobs as _attach_jobs
    _attach_jobs(_sys.modules[__name__])
