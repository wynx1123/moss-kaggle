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
  MOSS_UNET          default moss_image_sft_int8_convrot.safetensors
  MOSS_CLIP          default qwen3.5_9b_w4a8_gptq.safetensors
  MOSS_VAE           default flux2-vae_small.safetensors
  MOSS_LORA          default MOSS-Image-Anime-LoRA-ComfyUI.safetensors  ("" disables)
  MOSS_LORA_STRENGTH default 1.0
  MOSS_TURBO_LORA    optional second lora (e.g. 4/8-step dmd), "" disables
  MOSS_API_KEY       required bearer token for compute and management requests
  MOSS_DEFAULT_STEPS default 25
  MOSS_DEFAULT_CFG   default 2.5
  MOSS_TIMEOUT       seconds to wait for one image, default 900
"""

from __future__ import annotations

import asyncio
import base64
import collections
import io
import hmac
import json
import os
import random
import re
import time
import uuid
import zipfile
import subprocess
from pathlib import Path
from typing import Annotated, Any, Literal

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StrictBool, StrictStr, ValidationError, model_validator
from moss_security import identity_proof
from moss_progress import ComfyProgress
import anyio
from workflow_support import (MAX_BYTES, WorkflowError, normalize_workflow, inspect_workflow, safe_name, workflow_hash)
from workflow_install import DependencyJob

COMFY = os.environ.get("COMFY_URL", "http://127.0.0.1:8188").rstrip("/")
UNET = os.environ.get("MOSS_UNET", "moss_image_sft_int8_convrot.safetensors")
CLIP = os.environ.get("MOSS_CLIP", "qwen3.5_9b_w4a8_gptq.safetensors")
VAE = os.environ.get("MOSS_VAE", "flux2-vae_small.safetensors")
LORA = os.environ.get("MOSS_LORA", "MOSS-Image-Anime-LoRA-ComfyUI.safetensors")
LORA_STR = float(os.environ.get("MOSS_LORA_STRENGTH", "1.0"))
LORA_CLIP_STR = float(os.environ.get("MOSS_LORA_CLIP", "0.0"))
TURBO = os.environ.get("MOSS_TURBO_LORA", "")
TURBO_STR = float(os.environ.get("MOSS_TURBO_STRENGTH", "1.0"))
UPSCALE_MODEL = os.environ.get("MOSS_UPSCALE_MODEL", "RealESRGAN_x2plus.pth")
UPSCALE_DEFAULT = os.environ.get("MOSS_UPSCALE", "0") == "1"
API_KEY = os.environ.get("MOSS_API_KEY", "").strip()
if not API_KEY:
    raise SystemExit("MOSS_API_KEY is required; refusing to start an unprotected gateway")
INSTANCE_ID = os.environ.get("MOSS_INSTANCE_ID") or uuid.uuid4().hex
KERNEL_ID = os.environ.get("MOSS_KERNEL", "parklijie/moss-anime-api2")
DEF_STEPS = int(os.environ.get("MOSS_DEFAULT_STEPS", "25"))
DEF_CFG = float(os.environ.get("MOSS_DEFAULT_CFG", "2.5"))
TIMEOUT = float(os.environ.get("MOSS_TIMEOUT", "900"))
SAMPLER = os.environ.get("MOSS_SAMPLER", "er_sde")
SCHEDULER = os.environ.get("MOSS_SCHEDULER", "simple")
OUT_DIR = Path(os.environ.get("MOSS_OUT_DIR", "/kaggle/working/api_out"))
OUT_DIR.mkdir(parents=True, exist_ok=True)

WF_DIR = Path(os.environ.get("MOSS_WF_DIR", "/kaggle/working/workflows"))
WF_DIR.mkdir(parents=True, exist_ok=True)
WF_ACTIVE = WF_DIR / "_active.txt"

PLACEHOLDERS = ("%prompt%", "%negative%", "%width%", "%height%", "%seed%", "%steps%", "%cfg%", "%lora_strength%")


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
GPU_LOCK = asyncio.Semaphore(1)
from moss_power import ActivityTracker, ActivityStopping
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
    return api_error(request, f"ComfyUI 请求失败：{str(exc)[:1000]}", 502)


# ------------------------------------------------------------------------ workflow


def _round16(v: int) -> int:
    return max(256, int(round(int(v) / 16.0)) * 16)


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
) -> dict[str, Any]:
    """ComfyUI API-format graph.

    参考用户提供的 MOSS-Image-SFT 工作流：LoraLoader 同时作用于 model/clip、
    VAEDecode 之后接 RealESRGAN 放大，再存图。
    """
    wf: dict[str, Any] = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": UNET, "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": CLIP, "type": "moss_image", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": VAE}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["2", 0]}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["2", 0]}},
        "6": {
            "class_type": "EmptyFlux2LatentImage",
            "inputs": {"width": width, "height": height, "batch_size": 1},
        },
        "7": {
            "class_type": "KSampler",
            "inputs": {
                "seed": seed,
                "steps": steps,
                "cfg": cfg,
                "sampler_name": SAMPLER,
                "scheduler": SCHEDULER,
                "denoise": 1.0,
                "model": ["1", 0],
                "positive": ["4", 0],
                "negative": ["5", 0],
                "latent_image": ["6", 0],
            },
        },
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["3", 0]}},
    }

    model_src: list[Any] = ["1", 0]
    clip_src: list[Any] = ["2", 0]
    nid = 10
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
        "inputs": {"filename_prefix": "moss_api", "images": image_src},
    }
    return wf


# ------------------------------------------------------------------------ comfy io


async def comfy_ready() -> bool:
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.get(f"{COMFY}/system_stats")
            return r.status_code == 200
    except Exception:
        return False


async def _run_once(workflow: dict[str, Any], timeout: float, progress=None) -> bytes:
    def observe(event):
        ENGINE_JOB.update(event, updated_at=time.time())
        if progress:
            progress(event)
    ENGINE_JOB.clear()
    ENGINE_JOB.update(started_at=time.time(), phase='preparing')
    monitor = ComfyProgress(COMFY, workflow, observe)
    try:
        if monitor:
            await monitor.start()
        return await _run_comfy(workflow, timeout, monitor, progress)
    finally:
        if monitor:
            await monitor.stop()


async def _run_comfy(workflow, timeout, monitor, progress) -> bytes:
    async with httpx.AsyncClient(timeout=timeout) as c:
        if progress:
            progress({'source': 'gateway', 'phase': 'submitting', 'current': None, 'total': None, 'percent': None})
        r = await c.post(f"{COMFY}/prompt", json={"prompt": workflow, "client_id": monitor.client_id if monitor else CLIENT_ID})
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
            return await _wait_comfy(c, pid, timeout, monitor, progress)
        except BaseException:
            # Keep GPU_LOCK until this exact prompt is removed or stopped. A
            # timed-out HTTP caller must not leave an orphan consuming GPU.
            await asyncio.shield(_cancel_comfy_prompt(pid))
            raise


async def _cancel_comfy_prompt(pid):
    try:
        async with httpx.AsyncClient(timeout=4) as c:
            (await c.post(COMFY + '/queue', json={'delete': [pid]})).raise_for_status()
            queue = (await c.get(COMFY + '/queue')).json()
            if any(item[1] == pid for item in queue.get('queue_running', [])):
                (await c.post(COMFY + '/interrupt', json={})).raise_for_status()
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                queue = (await c.get(COMFY + '/queue')).json()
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
    """写停止文件，让运行时守护进程退出。路径由启动方通过 MOSS_STOP_FILE 指定
    （Cloudflare 版 Kaggle/Colab 是 <work>/STOP），未设置时沿用 Kaggle 批处理的默认值。"""
    stop = Path(os.environ.get('MOSS_STOP_FILE', '/kaggle/working/STOP'))
    stop.parent.mkdir(parents=True, exist_ok=True)
    stop.write_text(str(time.time()), encoding='utf-8')
    return stop


async def _wait_comfy(c, pid, timeout, monitor, progress):
    deadline = time.monotonic() + timeout
    entry = None
    while time.monotonic() < deadline:
        h = await c.get(f"{COMFY}/history/{pid}")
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
    for node in outputs.values():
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
        f"{COMFY}/view",
        params={"filename": im["filename"], "subfolder": im.get("subfolder", ""), "type": im.get("type", "output")},
    )
    v.raise_for_status()
    if not v.content.startswith(b"\x89PNG\r\n\x1a\n"):
        raise RuntimeError("ComfyUI /view 未返回 PNG 图片")
    return v.content

@ACTIVITY.track
async def generate(prompt: str, negative: str, width: int, height: int, steps: int, cfg: float, seed: int,
                   lora_strength: float | None = None, upscale: bool = False,
                   explicit: dict[str, Any] | None = None, progress=None) -> bytes:
    w, h = _round16(width), _round16(height)

    tpl = load_active_workflow()
    selected_name = active_workflow_name()
    selected_hash = workflow_hash(tpl) if tpl is not None else None
    if tpl is not None:
        params: dict[str, Any] = {"%prompt%": prompt, "%negative%": negative,
                                  "%width%": int(w), "%height%": int(h), "%seed%": int(seed),
                                  "%steps%": steps, "%cfg%": cfg,
                                  "%lora_strength%": LORA_STR if lora_strength is None else float(lora_strength)}
        if explicit:
            params.update(explicit)
        if lora_strength is not None:
            params["%lora_strength%"] = float(lora_strength)
        wf = _sub(tpl, params)
        if not has_placeholders(tpl):
            auto_params = {k: v for k, v in params.items() if k not in {"%steps%", "%cfg%"}}
            auto_params.update(explicit or {})
            wf = autopatch(wf, auto_params)
    else:
        wf = build_workflow(prompt, negative, w, h, steps, cfg, seed, lora_strength, upscale)

    # Bound queue wait as well as execution so a timed-out caller cannot leave
    # an unbounded backlog of jobs starting much later.
    if progress:
        progress({"source": "gateway", "phase": "queued" if GPU_LOCK.locked() else "preparing",
                  "current": None, "total": None, "percent": None})
    async with asyncio.timeout(TIMEOUT), GPU_LOCK:
        STATS["requests"] += 1
        t0 = time.time()
        try:
            png = await _run_once(wf, TIMEOUT, progress) if progress else await _run_once(wf, TIMEOUT)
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


class GenerationParameters(BaseModel):
    model_config = ConfigDict(extra="allow", allow_inf_nan=False)
    width: Dimension = 1024
    height: Dimension = 1024
    steps: Annotated[int, Field(strict=True, ge=1, le=50)] | None = None
    seed: Seed | None = None
    negative_prompt: StrictStr | None = None
    lora_strength: Annotated[float, Field(strict=True, ge=-4, le=4)] | None = None
    upscale: StrictBool = UPSCALE_DEFAULT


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
    name = f"moss_{int(time.time())}_{uuid.uuid4().hex[:8]}.png"
    (OUT_DIR / name).write_bytes(png)
    return name


def image_url(request: Request, name: str) -> str:
    # An authenticated panel may serve the gateway beneath a URL prefix.
    base = request.headers.get('x-moss-public-base', '').rstrip('/')
    if not base.startswith(('https://', 'http://')):
        base = str(request.base_url).rstrip('/')
    return base + '/files/' + name


@app.get("/v1/models")
async def v1_models(request: Request):
    check_auth(request)
    now = int(time.time())
    return {
        "object": "list",
        "data": [
            {"id": "moss-image", "object": "model", "created": now, "owned_by": "openmoss"},
            {"id": "moss-image-anime", "object": "model", "created": now, "owned_by": "openmoss"},
        ],
    }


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
        png = await generate(prompt, negative, width, height, steps, cfg, seed, lora_str, upscale, explicit)
        if resp_fmt == "url":
            name = save_png(png)
            data.append({"url": image_url(request, name), "revised_prompt": prompt,
                         "seed": str(seed)})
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
                png = await generate(body['prompt'].strip(),
                    body['negative_prompt'] if body['negative_prompt'] is not None else DEFAULT_NEG,
                    width, height, steps, cfg, seed, body['lora_strength'], body['upscale'], explicit, progress=emit)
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
        headers={'Cache-Control': 'no-cache, no-transform', 'X-Accel-Buffering': 'no', 'X-Moss-Progress': '1'})


@app.get("/files/{name}")
async def files(name: str):
    p = (OUT_DIR / name).resolve()
    if not p.is_relative_to(OUT_DIR.resolve()) or not p.is_file():
        return JSONResponse({"error": "not found"}, status_code=404)
    return FileResponse(p, media_type="image/png")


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
async def health():
    ok = await comfy_ready()
    metrics = {}
    try:
        metrics = json.loads(Path(os.environ.get('MOSS_STARTUP_METRICS', '/kaggle/working/startup_metrics.json')).read_text())
    except (OSError, ValueError):
        pass
    return {"status": "ok" if ok else "degraded", "comfy": COMFY, "comfy_ready": ok,
            "unet": UNET, "clip": CLIP, "vae": VAE, "lora": LORA, "lora_strength": LORA_STR,
            "lora_clip": LORA_CLIP_STR, "turbo": TURBO,
            "upscale": UPSCALE_DEFAULT, "upscale_model": UPSCALE_MODEL,
            "workflow": active_workflow_name(),
            "workflow_hash": workflow_hash(saved_bundle(active_workflow_name())) if active_workflow_name() else None,
            "steps": DEF_STEPS, "cfg": DEF_CFG, "auth": bool(API_KEY), "startup": metrics}


@app.exception_handler(ActivityStopping)
async def activity_stopping(request: Request, exc: ActivityStopping):
    return api_error(request, str(exc), 503)


@app.get('/activity')
async def activity_state(request: Request):
    check_auth(request)
    queued = await comfy_queue_size()
    if queued is not None and await comfy_ready():
        ACTIVITY.mark_ready()
    snapshot = ACTIVITY.snapshot()
    return {**snapshot, 'ready': snapshot['ready'] and queued is not None,
            'pending': max(snapshot['pending'], queued or 0), 'comfy_jobs': queued}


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
        p = Path(os.environ.get('MOSS_COMFY_LOG', '/kaggle/working/comfy.log'))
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
    queued = await comfy_queue_size()
    if queued is None or queued > 0:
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


async def workflow_report(bundle):
    async with httpx.AsyncClient(timeout=30) as c:
        response = await c.get(f"{COMFY}/object_info")
        response.raise_for_status()
        info = response.json()
    if not isinstance(info, dict):
        raise WorkflowError("ComfyUI object_info 不是节点字典")
    return inspect_workflow(bundle, info)


@app.get("/workflow")
async def wf_list(request: Request):
    check_auth(request)
    name = active_workflow_name()
    return {"active": active_workflow_name(), "names": list_workflows(),
            "workflow_hash": workflow_hash(saved_bundle(name)) if name else None,
            "placeholders": list(PLACEHOLDERS)}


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


INSTALLER = DependencyJob(os.environ.get("MOSS_COMFY_ROOT", "/kaggle/working/ComfyUI"),
                          workflow_report, comfy_queue_size, GPU_LOCK, ACTIVITY,
                          os.environ.get("MOSS_COMFY_PID_FILE"), os.environ.get("MOSS_COMFY_LOG"))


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
    if os.environ.get("MOSS_CLEANUP_RAM_GUARD") != "1":
        return JSONResponse({"error": "当前运行时未配置内存保护维护"}, status_code=409)
    from moss_cleanup_guard import apply_easy_cleanup_guard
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
