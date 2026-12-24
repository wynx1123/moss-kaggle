#!/usr/bin/env python3
"""Koma 控制台：手机/电脑打开网页 → 登录 / 开机 / 关机 / 生图 / 管理。

跑在常驻 VPS 上，负责：
  * 登录鉴权：cookie session（HMAC-SHA256，stdlib 实现），生图协议白名单额外支持 Bearer
  * 调 Kaggle CLI 启动 batch kernel（开机）
  * 调 Kaggle 机器上的 /shutdown 释放 GPU（关机）
  * 反向代理生成请求，避免浏览器跨域
  * /admin 管理面板与 /api/admin/* 运维接口

环境变量：
  KOMA_PANEL_PASSWORD  必填，控制台登录密码；未设置时拒绝启动
  KOMA_SECRET          可选，session 签名密钥；未设置则随机生成并持久化到 ~/koma/.secret
  KOMA_API_KEY         可选，设置后标准生图接口及 /api/generate 额外接受 Bearer
  KOMA_PROXY_TIMEOUT   上游读取超时秒数，默认 3700（4 张各 900 秒加转发余量）
  KOMA_GATEWAY_KEY     网关鉴权与发现消息签名密钥；兼容旧配置时回退到 KOMA_API_KEY
  KOMA_KERNEL / KOMA_NTFY / KOMA_BATCH_DIR / KAGGLE_CONFIG_DIR / KOMA_FORCE_URL 语义不变
"""
from __future__ import annotations

import base64
import asyncio
import collections
import email.parser
import email.policy
import hashlib
import hmac
import html
import io
import json
import gzip
import logging
import os
import pathlib
import platform
import re
import struct
import secrets
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import zipfile

import httpx
import anyio
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from koma_security import verify_discovery, verify_identity
from koma_power import PowerStore, power_proof, policy_proof, validate_policy
from workflow_support import MAX_BYTES, WorkflowError, normalize_workflow
if __package__:
    from .workflow_library import WorkflowLibrary, LibraryError
    from .artist_library import ArtistLibrary, ArtistLibraryConflict
    from .image_cache import ImageCache, ImageFetchError, MAX_IMAGE_BYTES, _valid_png
    from .gallery_library import (
        GalleryLibrary, GalleryError, GalleryNotFoundError, GalleryConflictError,
        _metadata as _gallery_metadata,
    )
    from .cloud_gallery import CloudGalleryStore, CloudGalleryError
    from .colab_oauth import ColabOAuthError, ColabOAuthFlowStore, probe_oauth_client_availability
    from .queue_store import QueueError, QueueStore, validate_media_asset
    from .video_constraints import get_video_capabilities, validate_video_request
    from .media_cache import MAX_VIDEO_BYTES, MEDIA_CHUNK_BYTES, MEDIA_NAME, VIDEO_NAME, media_mime, valid_video_file
    from .engine_setup import (
        ACCELERATORS as _ENGINE_ACCELERATORS,
        DEFAULT_MODEL_DATASET as _DEFAULT_MODEL_DATASET,
        EngineSetupError,
        EngineSetupStore,
        PROVIDERS as _ENGINE_PROVIDERS,
        validate_account_label,
        validate_colab_credentials,
        validate_force_url,
        validate_kaggle_credentials,
        validate_min_vram_gb,
        validate_public_url,
        validate_slug,
    )
    from .callback_tunnel import CallbackTunnelError, CallbackTunnelManager, is_quick_tunnel_url
    from .amd_managed import AmdManagedError, AmdManagedManager
else:
    from workflow_library import WorkflowLibrary, LibraryError
    from artist_library import ArtistLibrary, ArtistLibraryConflict
    from image_cache import ImageCache, ImageFetchError, MAX_IMAGE_BYTES, _valid_png
    from gallery_library import (
        GalleryLibrary, GalleryError, GalleryNotFoundError, GalleryConflictError,
        _metadata as _gallery_metadata,
    )
    from cloud_gallery import CloudGalleryStore, CloudGalleryError
    from colab_oauth import ColabOAuthError, ColabOAuthFlowStore, probe_oauth_client_availability
    from queue_store import QueueError, QueueStore, validate_media_asset
    from video_constraints import get_video_capabilities, validate_video_request
    from media_cache import MAX_VIDEO_BYTES, MEDIA_CHUNK_BYTES, MEDIA_NAME, VIDEO_NAME, media_mime, valid_video_file
    from engine_setup import (
        ACCELERATORS as _ENGINE_ACCELERATORS,
        DEFAULT_MODEL_DATASET as _DEFAULT_MODEL_DATASET,
        EngineSetupError,
        EngineSetupStore,
        PROVIDERS as _ENGINE_PROVIDERS,
        validate_account_label,
        validate_colab_credentials,
        validate_force_url,
        validate_kaggle_credentials,
        validate_min_vram_gb,
        validate_public_url,
        validate_slug,
    )
    from callback_tunnel import CallbackTunnelError, CallbackTunnelManager, is_quick_tunnel_url
    from amd_managed import AmdManagedError, AmdManagedManager

PANEL_VERSION = "3.0.0"
PROXY_TIMEOUT = float(os.environ.get("KOMA_PROXY_TIMEOUT", "3700"))
BASE = pathlib.Path(__file__).parent
CFG = {
    "kernel": os.environ.get("KOMA_KERNEL", ""),
    "ntfy": os.environ.get("KOMA_NTFY") or "koma-" + secrets.token_hex(16),
    "batch_dir": os.environ.get("KOMA_BATCH_DIR", "/opt/koma/batch"),
    "kaggle_cfg": os.environ.get("KAGGLE_CONFIG_DIR", "/root/.kaggle"),
    "page_title": "Koma 生图",
    "force_url": os.environ.get("KOMA_FORCE_URL", "").strip(),
    "runtime_provider": os.environ.get("KOMA_RUNTIME_PROVIDER", "kaggle"),
    "runtime_url": os.environ.get("KOMA_RUNTIME_URL", ""),
}

# ---------------------------------------------------------------- 鉴权常量

SESSION_COOKIE = "koma_session"
SESSION_TTL = 30 * 24 * 3600          # 2592000 秒 = 30 天
LOGIN_MAX_FAILS = 5                   # 同一 IP 连续失败次数上限
LOGIN_LOCK_SECONDS = 60               # 触发上限后锁定秒数

STARTED_AT = time.time()

# ---------------------------------------------------------------- 日志：内存环形缓冲

LOG_BUFFER: collections.deque[str] = collections.deque(maxlen=200)


class _MemoryLogHandler(logging.Handler):
    """把 INFO 及以上的日志收进内存环形缓冲，供 /api/admin/info 读取。"""

    def emit(self, record: logging.LogRecord) -> None:  # noqa: D102 - logging API
        try:
            LOG_BUFFER.append(self.format(record))
        except Exception:
            pass


def _setup_logging() -> logging.Logger:
    logger = logging.getLogger("koma.panel")
    logger.setLevel(logging.INFO)
    if not any(isinstance(h, _MemoryLogHandler) for h in logger.handlers):
        fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
        mem = _MemoryLogHandler()
        mem.setLevel(logging.INFO)
        mem.setFormatter(fmt)
        logger.addHandler(mem)
        # 标准输出/错误保持可用：VPS 上 journalctl -u koma-panel 照样能看到
        stream = logging.StreamHandler()
        stream.setLevel(logging.INFO)
        stream.setFormatter(fmt)
        logger.addHandler(stream)
        logger.propagate = False
    return logger


log = _setup_logging()

# ---------------------------------------------------------------- 启动前校验

PASSWORD = os.environ.get("KOMA_PANEL_PASSWORD", "")
if not PASSWORD:
    log.warning("环境变量 KOMA_PANEL_PASSWORD 未设置，拒绝启动（不允许空密码兜底）")
    raise SystemExit(2)


def _load_secret() -> bytes:
    """KOMA_SECRET 优先；否则生成 32 字节随机密钥并持久化到 ~/koma/.secret。"""
    env_secret = (os.environ.get("KOMA_SECRET") or "").strip()
    if env_secret:
        log.info("使用环境变量 KOMA_SECRET 作为会话签名密钥")
        return env_secret.encode("utf-8")

    path = pathlib.Path(os.environ.get("KOMA_SECRET_FILE") or pathlib.Path.home() / "moss" / ".secret")
    try:
        if path.is_file():
            data = path.read_text(encoding="utf-8").strip()
            if data:
                log.info("复用已持久化的会话签名密钥：%s", path)
                return data.encode("utf-8")
        path.parent.mkdir(parents=True, exist_ok=True)
        data = secrets.token_urlsafe(32)          # 32 字节随机熵
        path.write_text(data + "\n", encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except Exception:
            pass
        log.info("已生成会话签名密钥并保存到：%s", path)
        return data.encode("utf-8")
    except Exception as e:                        # 磁盘只读 / 无 home 等：降级为临时密钥
        log.warning("会话签名密钥无法持久化（%s），本次使用临时密钥，重启后 cookie 会失效", e)
        return secrets.token_bytes(32)


KOMA_API_KEY = (os.environ.get("KOMA_API_KEY") or "").strip()
GATEWAY_KEY = (os.environ.get("KOMA_GATEWAY_KEY") or KOMA_API_KEY).strip()
if not GATEWAY_KEY:
    raise SystemExit("KOMA_GATEWAY_KEY is required for authenticated upstream access")
SESSION_SECRET = _load_secret()

# 反向代理前缀，例如 "/koma"；nginx 把 /koma/ 剥掉后转发到这里，
# 浏览器侧靠 HTML 里的 <base href="__BASE__/"> 生成带前缀的 URL。
BASE_PATH = (os.environ.get("KOMA_BASE_PATH") or "").rstrip("/")
if BASE_PATH and not BASE_PATH.startswith("/"):
    BASE_PATH = "/" + BASE_PATH


_HTML_ASSETS = {
    "studio.css": "studio.css", "studio.js": "studio.js",
    "studio-app.css": "studio-app.css", "studio-app.js": "studio-app.js",
    "power_controls.js": "power_controls.js", "runtime_switch.js": "runtime_switch.js",
    "progress.js": "progress.js", "prompt-library.js": "prompt_library.js",
    "artist_library.js": "artist_library.js", "workflow_install.js": "workflow_install.js",
}
_ASSET_REVISIONS: dict[pathlib.Path, tuple[tuple[int, int], str]] = {}
_ASSET_REVISION_LOCK = threading.Lock()
_ASSET_TAG = re.compile(r"<(?:script|link)\b[^>]*>", re.IGNORECASE)
_ASSET_URL = re.compile(r'''(\b(?:src|href)\s*=\s*)(["'])(.*?)\2''', re.IGNORECASE)


def _asset_revision(filename: str) -> str | None:
    path = BASE / filename
    try:
        with _ASSET_REVISION_LOCK:
            stat = path.stat()
            signature = (stat.st_mtime_ns, stat.st_size)
            cached = _ASSET_REVISIONS.get(path)
            if cached and cached[0] == signature:
                return cached[1]
            revision = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
            _ASSET_REVISIONS[path] = (signature, revision)
            return revision
    except OSError:
        return None


def _revise_asset_tag(tag: re.Match) -> str:
    def revise(match: re.Match) -> str:
        try:
            url = urllib.parse.urlsplit(html.unescape(match[3]))
        except ValueError:
            return match[0]
        if url.scheme or url.netloc:
            return match[0]
        filename = next((filename for route, filename in _HTML_ASSETS.items()
                         if url.path in (route, "./" + route, "/" + route, BASE_PATH + "/" + route)), None)
        revision = _asset_revision(filename) if filename else None
        if not revision:
            return match[0]
        query = [(key, value) for key, value in urllib.parse.parse_qsl(url.query, keep_blank_values=True)
                 if key != "koma_rev"]
        query.append(("koma_rev", revision))
        revised = urllib.parse.urlunsplit(url._replace(query=urllib.parse.urlencode(query)))
        return match[1] + match[2] + html.escape(revised, quote=True) + match[2]
    return _ASSET_URL.sub(revise, tag[0])


def _html(name: str) -> str:
    page = (BASE / name).read_text(encoding="utf-8").replace("__BASE__", BASE_PATH)
    return _ASSET_TAG.sub(_revise_asset_tag, page)

# ---------------------------------------------------------------- state

LOCK = threading.Lock()
PUSH_RUNNING = False
CANCEL_QUEUE_RUNNING = False
PUSH_OLD_URL = None
PUSH_CANCEL = threading.Event()
POWER = PowerStore(os.environ.get('KOMA_POWER_STATE_FILE', str(BASE / 'workflow_data' / 'power.json')), CFG['kernel'])
if POWER.snapshot()['desired'] == 'off':
    PUSH_CANCEL.set()
STATE = {
    "phase": "stopping" if PUSH_CANCEL.is_set() else "checking",
    "kaggle": "UNKNOWN",     # RUNNING / COMPLETE / ERROR / QUEUED ...
    "url": None,
    "detail": "",
    "since": 0.0,            # 阶段开始时间
    "push_at": POWER.snapshot().get('push_at', 0.0),
    "last_error": "",
    "steps": 8,
    "kaggle_failures": 0,    # 连续 UNKNOWN / ERR:* 次数
    "queue_cancel_active": False,
}

_HEALTH_LOCK = threading.Lock()
UPSTREAM_HEALTH = {
    "ok": None,              # None=还没检查过，True/False=最近一次结果
    "at": 0.0,
    "at_text": "",
    "detail": "尚未检查",
    "url": "",
}

# 登录失败计数：ip -> {"count": 连续失败次数, "until": 锁定到期时间}
LOGIN_FAILS: dict[str, dict] = {}
LOGIN_LOCK = threading.Lock()

app = FastAPI(title="MOSS control panel")


# ---------------------------------------------------------------- logging helpers

def _set(_unless_stopping=False, **kw):
    """Update STATE. Poller inferences pass _unless_stopping=True: a saved stop
    request must win and is checked under the same lock as request_stop/off."""
    with LOCK:
        if _unless_stopping and (PUSH_CANCEL.is_set() or STATE["phase"] == "stopping"):
            return False
        old_phase = STATE["phase"]
        changed_phase = bool(kw.get("phase")) and kw["phase"] != old_phase
        STATE.update(kw)
        if changed_phase:
            STATE["since"] = time.time()
        detail = kw.get("detail")
    if changed_phase:
        log.info("状态 %s → %s%s", old_phase, kw["phase"], ("：" + detail) if detail else "")
    return True


def _note_health(ok: bool, url: str, detail: str = ""):
    """记录上游最近一次健康检查结果（只在结果变化时打日志，避免刷屏）。"""
    with _HEALTH_LOCK:
        prev = UPSTREAM_HEALTH.get("ok")
        UPSTREAM_HEALTH.update({
            "ok": bool(ok),
            "at": time.time(),
            "at_text": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
            "detail": detail or ("健康检查通过" if ok else "健康检查失败"),
            "url": url,
        })
    if prev is not None and prev != bool(ok):
        if ok:
            log.info("上游健康检查恢复正常：%s", url)
        else:
            log.warning("上游健康检查失败：%s（%s）", url, detail or "-")


# ---------------------------------------------------------------- auth: token

def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


_PW_PBKDF2_ITERS = 310_000
_PW_CACHE_LOCK = threading.Lock()
_PW_CACHE: dict[str, object] = {"path": None, "sig": None, "record": None}


def _env_password_digest() -> str:
    return hashlib.sha256(PASSWORD.encode("utf-8")).hexdigest()


def _panel_password_file() -> pathlib.Path:
    explicit = (os.environ.get("KOMA_PASSWORD_FILE") or "").strip()
    if explicit:
        return pathlib.Path(explicit)
    gallery_path = globals().get("_GALLERY_DB_PATH")
    if isinstance(gallery_path, pathlib.Path):
        return gallery_path.parent / ".panel-password.json"
    return BASE / "workflow_data" / ".panel-password.json"


def _load_password_record() -> dict | None:
    path = _panel_password_file()
    try:
        st = path.stat()
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        with _PW_CACHE_LOCK:
            if _PW_CACHE["path"] == path:
                _PW_CACHE["sig"] = None
                _PW_CACHE["record"] = None
        return None
    with _PW_CACHE_LOCK:
        if _PW_CACHE["path"] == path and _PW_CACHE["sig"] == sig:
            rec = _PW_CACHE["record"]
        else:
            rec = None
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if (isinstance(data, dict)
                        and data.get("algorithm") == "pbkdf2_sha256"
                        and isinstance(data.get("salt"), str) and data["salt"]
                        and isinstance(data.get("hash"), str) and data["hash"]
                        and isinstance(data.get("iterations"), int) and data["iterations"] >= 100_000):
                    rec = data
            except (OSError, ValueError):
                rec = None
            _PW_CACHE["path"] = path
            _PW_CACHE["sig"] = sig
            _PW_CACHE["record"] = rec
    if rec is None:
        return None
    if rec.get("source_env_digest") and rec["source_env_digest"] != _env_password_digest():
        return None
    return rec


def _save_password_record(new_password: str) -> dict:
    path = _panel_password_file()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    salt = secrets.token_bytes(16)
    derived = hashlib.pbkdf2_hmac("sha256", new_password.encode("utf-8"), salt, _PW_PBKDF2_ITERS)
    record = {
        "version": 1,
        "algorithm": "pbkdf2_sha256",
        "iterations": _PW_PBKDF2_ITERS,
        "salt": salt.hex(),
        "hash": derived.hex(),
        "session_epoch": secrets.token_urlsafe(16),
        "source_env_digest": _env_password_digest(),
        "updated_at": int(time.time()),
    }
    fd, tmp_name = tempfile.mkstemp(prefix="." + path.name + "-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(record, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(tmp_name, 0o600)
        except OSError:
            pass
        os.replace(tmp_name, path)
    finally:
        pathlib.Path(tmp_name).unlink(missing_ok=True)
    with _PW_CACHE_LOCK:
        _PW_CACHE["path"] = None
        _PW_CACHE["sig"] = None
        _PW_CACHE["record"] = None
    return record


def _verify_panel_password(candidate: object) -> bool:
    if not isinstance(candidate, str) or not candidate:
        return False
    rec = _load_password_record()
    if rec is not None:
        try:
            salt = bytes.fromhex(rec["salt"])
            expected = bytes.fromhex(rec["hash"])
            derived = hashlib.pbkdf2_hmac("sha256", candidate.encode("utf-8"), salt, int(rec["iterations"]))
            return hmac.compare_digest(derived, expected)
        except (ValueError, TypeError):
            return False
    return hmac.compare_digest(candidate.encode("utf-8"), PASSWORD.encode("utf-8"))


def _signing_key() -> bytes:
    rec = _load_password_record()
    epoch = rec.get("session_epoch") if rec else None
    if isinstance(epoch, str) and epoch:
        return hmac.new(SESSION_SECRET, f"pw-epoch:{epoch}".encode("utf-8"), hashlib.sha256).digest()
    return SESSION_SECRET


def _sign(ts_bytes: bytes) -> bytes:
    return hmac.new(_signing_key(), ts_bytes, hashlib.sha256).digest()


def make_session_token(expiry: int | None = None) -> str:
    """token = base64url(expiry_ts) + "." + base64url(hmac_sha256(secret, expiry_ts))"""
    exp = int(expiry if expiry is not None else time.time() + SESSION_TTL)
    ts = str(exp).encode("ascii")
    return f"{_b64u_encode(ts)}.{_b64u_encode(_sign(ts))}"


def verify_session_token(token: str | None) -> bool:
    if not token or token.count(".") != 1:
        return False
    ts_part, sig_part = token.split(".", 1)
    try:
        ts_bytes = _b64u_decode(ts_part)
        sig = _b64u_decode(sig_part)
        expiry = int(ts_bytes.decode("ascii"))
    except Exception:
        return False
    if not hmac.compare_digest(sig, _sign(ts_bytes)):
        return False
    return expiry > int(time.time())


def _cookie_from_header(header: str, name: str) -> str | None:
    """手写 cookie 解析兜底：畸形 cookie 也不能让请求 500。"""
    for part in (header or "").split(";"):
        key, sep, value = part.strip().partition("=")
        if sep and key.strip() == name:
            return value.strip().strip('"')
    return None


def _session_token(request: Request) -> str | None:
    try:
        token = request.cookies.get(SESSION_COOKIE)
    except Exception:                     # Starlette 的 cookie 解析异常时回退
        token = None
    if token:
        return token
    return _cookie_from_header(request.headers.get("cookie", ""), SESSION_COOKIE)


def _session_valid(request: Request) -> bool:
    return verify_session_token(_session_token(request))


def _bearer_ok(request: Request) -> bool:
    """生图协议白名单使用，且必须显式设置了 KOMA_API_KEY。"""
    if not KOMA_API_KEY:
        return False
    auth = request.headers.get("authorization", "") or ""
    parts = auth.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return False
    return hmac.compare_digest(parts[1].strip().encode("utf-8"), KOMA_API_KEY.encode("utf-8"))


# ---------------------------------------------------------------- auth: 防爆破

LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def _client_ip(request: Request) -> str:
    """登录限流用的真实来源 IP。

    面板只监听 127.0.0.1，前面是本机 nginx（再前面是 Cloudflare），
    所以只有来自 loopback 的请求才采信代理头，避免外部伪造绕过限流。
    """
    try:
        peer = request.client.host if request.client else "unknown"
    except Exception:
        peer = "unknown"
    if peer in LOOPBACK:
        for header in ("cf-connecting-ip", "x-real-ip", "x-forwarded-for"):
            val = (request.headers.get(header) or "").split(",")[0].strip()
            if val:
                return val
    return peer


def _login_locked_for(ip: str) -> int:
    now = time.time()
    with LOGIN_LOCK:
        rec = LOGIN_FAILS.get(ip)
        if not rec:
            return 0
        until = float(rec.get("until") or 0.0)
        if until > now:
            return max(1, int(until - now + 0.999))
        if until:                          # 锁定已到期，清零重新计数
            LOGIN_FAILS.pop(ip, None)
        return 0


def _login_ok(ip: str) -> None:
    with LOGIN_LOCK:
        LOGIN_FAILS.pop(ip, None)


def _login_failed(ip: str) -> bool:
    """记一次失败；返回本轮是否触发锁定。"""
    now = time.time()
    with LOGIN_LOCK:
        if len(LOGIN_FAILS) > 1000:               # 粗粒度防内存膨胀
            for k in [k for k, v in LOGIN_FAILS.items() if float(v.get("until") or 0) < now]:
                LOGIN_FAILS.pop(k, None)
        rec = LOGIN_FAILS.setdefault(ip, {"count": 0, "until": 0.0})
        rec["count"] = int(rec.get("count") or 0) + 1
        if rec["count"] >= LOGIN_MAX_FAILS:
            rec["count"] = 0
            rec["until"] = now + LOGIN_LOCK_SECONDS
            return True
        return False


# ---------------------------------------------------------------- auth: 页面

_FALLBACK_LOGIN = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Koma Studio · 登录</title></head>
<body style="font-family:sans-serif;background:#0b0f16;color:#e8eef8;padding:24px">
<h1>Koma 控制台</h1><form method="post" action="/login">
<input type="password" name="password" placeholder="密码" autofocus>
<button type="submit">登录</button></form></body></html>"""


def _login_page(error: str = "", status_code: int = 200) -> HTMLResponse:
    try:
        page = _html("login.html")
    except Exception:
        page = _FALLBACK_LOGIN
    block = f'<div class="err">{html.escape(error)}</div>' if error else ""
    return HTMLResponse(page.replace("{{ERROR}}", block), status_code=status_code,
                        headers={"Cache-Control": "no-store"})


async def _read_form(request: Request) -> dict[str, str]:
    """application/x-www-form-urlencoded 手动解析（不引入 python-multipart）。"""
    try:
        raw = (await request.body()).decode("utf-8", "replace")
        return {k: (v[-1] if v else "") for k, v in
                urllib.parse.parse_qs(raw, keep_blank_values=True).items()}
    except Exception:
        return {}


async def _read_json(request: Request) -> dict:
    try:
        data = await request.json()
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise HTTPException(422, "请求体必须是合法 JSON 对象") from exc
    if not isinstance(data, dict):
        raise HTTPException(422, "请求体必须是 JSON 对象")
    return data


# ---------------------------------------------------------------- middleware

APPEARANCE_ASSETS = {
    "/studio.css": ("studio.css", "text/css"),
    "/studio.js": ("studio.js", "text/javascript"),
    "/wallpapers/anime.webp": ("wallpapers/anime.webp", "image/webp"),
    "/wallpapers/mist.svg": ("wallpapers/mist.svg", "image/svg+xml"),
    "/wallpapers/dusk.svg": ("wallpapers/dusk.svg", "image/svg+xml"),
}
PUBLIC_PATHS = {"/login", "/favicon.ico", "/healthz", "/api/power-state", "/api/power-policy", "/api/bootstrap-key", *APPEARANCE_ASSETS}
CLIENT_PATHS = {"/api/generate", "/api/generate-stream", "/v1/models", "/models", "/v1/images/generations", "/images/generations",
                "/v1/chat/completions", "/chat/completions",
                "/v1/images/edits", "/images/edits",
                "/ai/generate-image", "/ai/generate-image-stream", "/ai/upscale"}


def client_error(request: Request, message: str, status: int, report=None):
    if request.url.path in {"/api/generate", "/api/generate-stream"}:
        body = {"error": message}
    elif request.url.path.startswith("/ai/"):
        body = {"message": message, "statusCode": status}
    else:
        body = {"error": {"message": message, "type": "invalid_request_error" if status < 500 else "server_error"}}
    if report is not None:
        body["report"] = report
    return JSONResponse(body, status_code=status)


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path.rstrip("/") or "/"
    if path.startswith(('/api/video/', '/api/studio/', '/api/auth/')) or path in ('/api/gallery/media', '/api/workflows/credentials'):
        if not _session_valid(request):
            return JSONResponse({'error': 'unauthorized'}, status_code=401,
                                headers={'Cache-Control': 'no-store'})
        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            try:
                _verify_media_origin(request)
            except EngineSetupError as exc:
                return JSONResponse({'error': exc.message}, status_code=exc.status,
                                    headers={'Cache-Control': 'no-store'})
        response = await call_next(request)
        response.headers['Cache-Control'] = 'no-store'
        return response
    image_download = request.method == 'GET' and bool(re.fullmatch(r'/files/koma_[0-9]{1,13}_[0-9a-f]{8}\.(png|mp4|webm)',path))
    if path in PUBLIC_PATHS:
        return await call_next(request)
    if _session_valid(request):
        return await call_next(request)
    if (path in CLIENT_PATHS or image_download) and _bearer_ok(request):
        return await call_next(request)
    if image_download and request.headers.get('authorization'):
        return client_error(request,'invalid api key',401)
    if (path in CLIENT_PATHS and path not in {"/api/generate", "/api/generate-stream"}) or path.startswith(("/v1/", "/images/", "/ai/")):
        return client_error(request, "invalid api key", 401)
    if path == "/api" or path.startswith("/api/"):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return RedirectResponse(url=(BASE_PATH + "/login") if BASE_PATH else "/login", status_code=302)


# ---------------------------------------------------------------- kaggle side

def _kaggle_api_token_from_cfg() -> str:
    """Detect modern Kaggle Bearer tokens (KGAT_...) stored in kaggle.json or env."""
    env_tok = (os.environ.get("KAGGLE_API_TOKEN") or "").strip()
    if env_tok:
        return env_tok
    try:
        cfg_file = pathlib.Path(CFG["kaggle_cfg"]) / "kaggle.json"
        if cfg_file.is_file():
            data = json.loads(cfg_file.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                tok = str(data.get("token") or data.get("api_token") or "").strip()
                if tok:
                    return tok
                key = str(data.get("key") or "").strip()
                if key.startswith("KGAT_"):
                    return key
    except (OSError, ValueError):
        pass
    return ""


def _env() -> dict:
    e = dict(os.environ)
    e["KAGGLE_CONFIG_DIR"] = CFG["kaggle_cfg"]
    token = _kaggle_api_token_from_cfg()
    if token:
        e["KAGGLE_API_TOKEN"] = token
    e["PYTHONUTF8"] = "1"
    e["PATH"] = e.get("PATH", "") + os.pathsep + "/usr/local/bin"
    return e


def kaggle_status() -> str:
    try:
        r = subprocess.run(["kaggle", "kernels", "status", CFG["kernel"]],
                           capture_output=True, text=True, timeout=20, env=_env())
        output = (r.stdout or "") + (r.stderr or "")
        m = re.search(r'status "([A-Za-z._]+)"', output)
        if m:
            return m.group(1).split(".")[-1].upper()
        if r.returncode and not re.search(r'\b404\b|not found', output, re.IGNORECASE):
            if re.search(r'could not find kaggle\.json|follow the instructions to authenticate', output, re.IGNORECASE):
                return "ERR:未配置 Kaggle 凭据（kaggle.json），请在 GPU 引擎页配置"
            if re.search(r'\b403\b|forbidden', output, re.IGNORECASE):
                # Kaggle returns 403 (not 404) when querying status of a private kernel slug
                # that has never been pushed yet. Verify credentials via quota API first.
                quota = kaggle_quota()
                if quota is not None:
                    with LOCK:
                        STATE['quota'] = quota
                    return "NOT_FOUND"
                return "ERR:Kaggle 凭据鉴权失败（403），请检查 API Token 或重新导入 kaggle.json"
            # 认证失败、限流、网络错误等：不能当作「没有运行记录」。
            lines = [line.strip() for line in output.splitlines() if line.strip()]
            return "ERR:" + (lines[-1] if lines else f"kaggle CLI 退出码 {r.returncode}")[:60]
        if r.returncode:
            return "NOT_FOUND"
        return "UNKNOWN"
    except FileNotFoundError:
        return "ERR:未安装 kaggle CLI，请先安装 kaggle 包"
    except Exception as e:
        return "ERR:" + str(e)[:60]


def kaggle_quota() -> dict | None:
    # Run in an isolated process so SDK authentication cannot alter panel state.
    code = '''import json
from kaggle.api.kaggle_api_extended import KaggleApi
from kagglesdk.kernels.types.kernels_api_service import ApiGetAcceleratorQuotaStatisticsRequest
api=KaggleApi();api.authenticate()
with api.build_kaggle_client() as client:
    q=client.kernels.kernels_api_client.get_accelerator_quota_statistics(ApiGetAcceleratorQuotaStatisticsRequest()).gpu_quota
print(json.dumps({name:getattr(q,name).total_seconds() for name in ['time_used','time_reserved','total_time_allowed']}))
'''
    try:
        r = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=35, env=_env())
        if r.returncode:
            return None
        data = json.loads(r.stdout.strip().splitlines()[-1])
        if set(data) != {'time_used', 'time_reserved', 'total_time_allowed'} or any(type(v) not in (int, float) or not 0 <= v < 1e9 for v in data.values()):
            return None
        return data
    except Exception:
        return None


def cancel_queued_kernel() -> tuple[bool, str]:
    """Supersede a stuck QUEUED Kaggle GPU run with a private CPU-only no-op notebook (0s GPU)."""
    try:
        slug = CFG['kernel']
        if '/' not in slug:
            raise ValueError('Kaggle Kernel 格式无效')
        title = slug.split('/', 1)[1]
        quota = kaggle_quota()
        if quota is None:
            raise ValueError('无法核实 Kaggle GPU 额度，为防误操作已取消占位推送')
        if quota.get('time_reserved', 0) > 0:
            raise ValueError('Kaggle 已预留 GPU 额度（实例可能已开始运行），请等待实例退出或到 Kaggle 点 Cancel Run')
        placeholder_nb = {
            'cells': [
                {
                    'cell_type': 'code',
                    'execution_count': None,
                    'metadata': {},
                    'outputs': [],
                    'source': ['print("Koma Studio: queued GPU run cancelled by CPU placeholder")\n'],
                }
            ],
            'metadata': {
                'kernelspec': {'display_name': 'Python 3', 'language': 'python', 'name': 'python3'},
                'language_info': {'name': 'python'},
            },
            'nbformat': 4,
            'nbformat_minor': 5,
        }
        metadata = {
            'id': slug,
            'title': title,
            'code_file': 'cancel_placeholder.ipynb',
            'language': 'python',
            'kernel_type': 'notebook',
            'is_private': True,
            'enable_gpu': False,
            'enable_tpu': False,
            'enable_internet': False,
            'keywords': [],
            'dataset_sources': [],
            'kernel_sources': [],
            'competition_sources': [],
            'model_sources': [],
        }
        with tempfile.TemporaryDirectory(prefix='koma-cancel-') as tmp:
            temp = pathlib.Path(tmp)
            (temp / 'kernel-metadata.json').write_text(json.dumps(metadata), encoding='utf-8')
            (temp / 'cancel_placeholder.ipynb').write_text(json.dumps(placeholder_nb), encoding='utf-8')
            r = subprocess.run(['kaggle', 'kernels', 'push', '-p', tmp],
                               capture_output=True, text=True, timeout=120, env=_env())
        out = ((r.stdout or '') + (r.stderr or '')).strip()
        ok = r.returncode == 0 and 'successfully pushed' in out.lower()
        return ok, out[-300:]
    except Exception as exc:
        return False, str(exc)[:300]


def push_kernel() -> tuple[bool, str]:
    ticket = secrets.token_hex(32)
    try:
        batch = pathlib.Path(CFG['batch_dir'])
        meta_path = batch / 'kernel-metadata.json'
        if not meta_path.is_file():
            if not ENGINE_SETUP.has_kaggle_credentials(CFG.get('kaggle_cfg')):
                raise ValueError('尚未配置 Kaggle 凭据（kaggle.json），请先在「GPU 引擎 → 凭据与连接配置」保存凭据')
            raise ValueError('尚未生成启动 Notebook（kernel-metadata.json），请在「GPU 引擎 → 凭据与连接配置」填写 Kernel 与公网回连地址并保存')
        metadata = json.loads(meta_path.read_text(encoding='utf-8'))
        if metadata.get('id') != CFG['kernel'] or metadata.get('is_private') is not True:
            raise ValueError('启动 notebook 必须匹配当前 kernel 并保持私有')
        filename = metadata['code_file']
        if pathlib.Path(filename).is_absolute() or '..' in pathlib.Path(filename).parts:
            raise ValueError('invalid notebook path')
        source = (batch / filename).resolve()
        if not source.is_relative_to(batch.resolve()):
            raise ValueError('invalid notebook path')
        notebook = source.read_text(encoding='utf-8')
        if notebook.count('__KOMA_BOOTSTRAP_TICKET__') != 1:
            raise ValueError('请重建 notebook，缺少一次性启动凭证入口')
        with LOCK:
            policy = POWER.snapshot()
            if policy['desired'] != 'on' or PUSH_CANCEL.is_set():
                raise ValueError('开机已取消')
            POWER.update(bootstrap_hash=hashlib.sha256(ticket.encode()).hexdigest(),
                         bootstrap_expires=time.time() + policy['startup_minutes'] * 60)
        quota = kaggle_quota()
        if quota is None:
            raise ValueError('无法核实 Kaggle GPU 额度，已停止提交；请稍后重试')
        available = quota['total_time_allowed'] - quota['time_used'] - quota['time_reserved']
        if available < 180:
            raise ValueError('Kaggle GPU 可用额度不足 3 分钟，已停止开机；请等待额度重置')
        runtime = min(policy['max_runtime_minutes'] * 60, int(available - 60))
        _set(quota={**quota, 'available_seconds': available, 'session_limit_seconds': runtime})
        # The uploaded private notebook contains only a short-lived, one-use ticket.
        with tempfile.TemporaryDirectory(prefix='koma-push-') as tmp:
            temp = pathlib.Path(tmp)
            (temp / 'kernel-metadata.json').write_text(json.dumps(metadata), encoding='utf-8')
            target = temp / filename
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(notebook.replace('__KOMA_BOOTSTRAP_TICKET__', ticket), encoding='utf-8')
            target.chmod(0o600)
            out = ''
            ok = False
            transient_re = re.compile(r'Expecting value|RemoteDisconnected|Connection|timed out|502|503|504', re.IGNORECASE)
            prev_status = STATE.get('kaggle')
            for attempt in range(3):
                if PUSH_CANCEL.is_set() or POWER.snapshot()['desired'] != 'on':
                    raise ValueError('开机已取消')
                r = subprocess.run(["kaggle", "kernels", "push", "-p", tmp,
                                    '--timeout', str(runtime)],
                                   capture_output=True, text=True, timeout=300, env=_env())
                raw_out = ((r.stdout or "") + "\n" + (r.stderr or "")).strip().replace(ticket, '<redacted>')
                clean_lines = [
                    line for line in raw_out.splitlines()
                    if line.strip() and "using an outdated `kaggle`" not in line
                ]
                out = "\n".join(clean_lines) or raw_out
                ok = r.returncode == 0 and "successfully pushed" in raw_out.lower()
                if ok:
                    break
                if not transient_re.search(out):
                    break
                # Kaggle API occasionally returns an empty JSON body even after accepting the push.
                if prev_status not in ('QUEUED', 'RUNNING') and kaggle_status() in ('QUEUED', 'RUNNING'):
                    ok = True
                    out = 'Kaggle 接口返回空响应，但核对内核已进入排队/运行状态'
                    break
                if attempt == 2:
                    break
                time.sleep(2 * (attempt + 1))
        if not ok:
            POWER.update(bootstrap_hash='', bootstrap_expires=0.0)
            if 'Expecting value' in out:
                out = 'Kaggle 推送接口返回空响应（网络代理波动或 Kaggle API 临时异常，请检查代理连接后重试）：' + out
        return ok, out[-400:]
    except Exception as e:
        POWER.update(bootstrap_hash='', bootstrap_expires=0.0, awaiting_run=False)
        return False, str(e).replace(ticket, '<redacted>')[:300]


# ---------------------------------------------------------------- tunnel side

def ntfy_urls() -> list[dict]:
    try:
        req = urllib.request.Request(
            f"https://ntfy.sh/{CFG['ntfy']}/json?poll=1&since=12h",
            headers={"Accept": "text/plain"})
        with urllib.request.urlopen(req, timeout=15) as r:
            body = r.read().decode("utf-8", "replace")
    except Exception:
        return []
    out: list[dict] = []
    for line in body.splitlines():
        try:
            msg = json.loads(json.loads(line).get("message", ""))
        except Exception:
            continue
        verified = verify_discovery(msg, CFG["kernel"], GATEWAY_KEY)
        if verified:
            out.append(verified)
    return out


def _expected_gateway_kernel() -> str:
    if CFG.get("runtime_provider") == "colab":
        if str(CFG.get("kernel") or "").startswith("colab:"):
            return CFG["kernel"]
        session = (os.environ.get("KOMA_COLAB_SESSION") or "koma-colab").strip() or "koma-colab"
        return f"colab:{session}"
    return CFG["kernel"]


def health(url: str, instance: str | None = None) -> dict | None:
    try:
        challenge = secrets.token_hex(16)
        with urllib.request.urlopen(url.rstrip("/") + "/identity?challenge=" + challenge, timeout=10) as r:
            proof = json.loads(r.read())
        if not verify_identity(proof, challenge, _expected_gateway_kernel(), GATEWAY_KEY, instance):
            return None
        with urllib.request.urlopen(url.rstrip("/") + "/health", timeout=10) as r:
            data = json.loads(r.read())
        if isinstance(data, dict):
            data["instance"] = proof["instance"]
            return data
        return None
    except Exception:
        return None


def _deployed_models_from_health(h: dict | None) -> dict:
    if not isinstance(h, dict):
        return {}
    out: dict = {}
    for key in ('unet', 'clip', 'vae', 'lora', 'workflow', 'loaded_llm'):
        val = h.get(key)
        if isinstance(val, str) and val.strip():
            out[key] = val.strip()
    if h.get('turbo') is True:
        out['turbo'] = True
    if type(h.get('steps')) is int and h['steps'] > 0:
        out['steps'] = h['steps']
    return out


def is_ready(data: dict | None) -> bool:
    return bool(data and data.get("status") == "ok" and data.get("comfy_ready") is True)


_GATEWAY_CONTEXT = threading.local()


def gateway_headers() -> dict[str, str]:
    return {"Authorization": "Bearer " + getattr(_GATEWAY_CONTEXT, 'key', GATEWAY_KEY)}


def _shutdown_sync(url: str) -> bool:
    # Prove possession of the gateway key before sending the bearer credential.
    if health(url) is None:
        return False
    return httpx.post(url.rstrip("/") + "/shutdown", headers=gateway_headers(), timeout=20).status_code == 200


def request_stop(reason='手动关机'):
    if CFG.get('runtime_provider') == 'colab' and COLAB_CONTROL:
        COLAB_CONTROL.request('off', reason)
        PUSH_CANCEL.set()
        _set(phase='stopping', detail=reason + '；等待 Colab 确认 GPU 释放')
        return
    with LOCK:
        POWER.update(desired='off', stop_reason=reason, confirmed_at=0.0)
        PUSH_CANCEL.set()
        STATE.update(phase='stopping', since=time.time(), detail=reason + '；停止请求已保存，等待 Kaggle 确认')


def lifecycle_tick(now=None):
    """VPS guard: polls never extend the generation idle deadline."""
    if CFG.get('runtime_provider') == 'colab' and not COLAB_CONTROL:
        return  # Colab owns the VM; killing the gateway does not release its GPU.
    now = time.time() if now is None else now
    policy = POWER.snapshot()
    boot = policy.get('boot_at', 0)
    if PUSH_CANCEL.is_set() or STATE['phase'] == 'off':
        return
    if boot and now - boot >= policy['max_runtime_minutes'] * 60:
        request_stop('达到最长运行时间')
        return
    startup_phase = STATE.get('runtime_phase', STATE['phase']) if COLAB_CONTROL and CFG.get('runtime_provider') == 'colab' else STATE['phase']
    if boot and STATE.get('ever_ready_boot_at') != boot and startup_phase in {'booting', 'deploying'} and now - boot >= policy['startup_minutes'] * 60:
        request_stop('启动 / 排队超时')
        return
    can_inspect_degraded = CFG.get('runtime_provider') == 'colab' and COLAB_CONTROL and STATE['phase'] == 'deploying'
    if (STATE['phase'] != 'ready' and not can_inspect_degraded) or not STATE.get('url'):
        return
    url = STATE['url']
    try:
        info = fetch_activity(url)
        if not isinstance(info, dict) or type(info.get('pending')) is not int or type(info.get('idle_seconds')) not in (int, float):
            raise ValueError('invalid gateway activity')
        with LOCK:
            STATE['activity'] = {**info, 'checked_at': now, 'instance_url': url}
        seconds = policy['idle_minutes'] * 60
        if info.get('accepting') is False:
            request_stop('实例已开始关机')
        elif seconds and STATE['phase'] == 'ready' and info.get('ready') and info['pending'] == 0 and info['idle_seconds'] >= seconds:
            if conditional_idle_stop(url, seconds):
                request_stop(f"空闲 {policy['idle_minutes']} 分钟自动关机")
    except (httpx.HTTPError, ValueError, TypeError):
        with LOCK:
            STATE['activity'] = None


def fetch_activity(url):
    response = httpx.get(url.rstrip('/') + '/activity', headers=gateway_headers(), timeout=5)
    response.raise_for_status()
    return response.json()


def conditional_idle_stop(url, seconds):
    response = httpx.post(url.rstrip('/') + '/shutdown-if-idle', headers=gateway_headers(),
                          json={'idle_seconds': seconds}, timeout=5)
    return response.status_code == 200 and response.json().get('stopping') is True


def _workflow_call(url, method, path, body=None):
    target = url.rstrip("/") + "/" + path
    last_exc = None
    for attempt in range(3):
        try:
            with httpx.Client(timeout=40) as client:
                r = client.request(method, target, json=body, headers=gateway_headers())
            data = r.json()
            if r.status_code >= 400:
                raise LibraryError(str(data.get("error", "上游工作流请求失败")), r.status_code, data.get("report"))
            return data
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadError, httpx.RemoteProtocolError) as exc:
            last_exc = exc
            if attempt < 2:
                time.sleep(0.4 * (attempt + 1))
                continue
        except httpx.HTTPError as exc:
            last_exc = exc
            break
    raise LibraryError(f"无法连接工作流网关：{str(last_exc)[:200]}", 502) from None


WORKFLOW_LIBRARY = WorkflowLibrary(
    os.environ.get("KOMA_WORKFLOW_LIBRARY", str(BASE / "workflow_data" / "library.json")), _workflow_call)
ARTIST_LIBRARY = ArtistLibrary(os.environ.get('ARTIST_LIBRARY_DB', str(BASE / 'workflow_data' / 'artists.sqlite3')))
IMAGE_CACHE = ImageCache(os.environ.get('KOMA_IMAGE_CACHE', str(BASE / 'workflow_data' / 'images')))
_GALLERY_DB_PATH = pathlib.Path(os.environ.get('KOMA_GALLERY_DB', str(BASE / 'workflow_data' / 'gallery.sqlite3')))
GALLERY_LIBRARY = GalleryLibrary(_GALLERY_DB_PATH)
CLOUD_GALLERY = CloudGalleryStore(
    os.environ.get('KOMA_CLOUD_GALLERY_CONFIG', str(_GALLERY_DB_PATH.parent / 'cloud_gallery.json')))
_ENGINE_DATA_DIR = pathlib.Path(os.environ.get('KOMA_DATA_DIR') or _GALLERY_DB_PATH.parent)
_ENGINE_SETUP_FILE = pathlib.Path(os.environ['KOMA_ENGINE_SETUP_FILE']) if os.environ.get('KOMA_ENGINE_SETUP_FILE') else None
ENGINE_SETUP = EngineSetupStore(_ENGINE_DATA_DIR, _ENGINE_SETUP_FILE)
CALLBACK_TUNNEL = CallbackTunnelManager(_ENGINE_DATA_DIR)
AMD_MANAGED = AmdManagedManager(_ENGINE_DATA_DIR, BASE.parent)
COLAB_OAUTH_FLOWS = ColabOAuthFlowStore()
QUEUE_STORE = QueueStore(os.environ.get('KOMA_QUEUE_DB', str(_GALLERY_DB_PATH.parent / 'queue.sqlite3')))
QUEUE_STORE.recover_orphaned_running()
if __package__:
    from .studio import install_routes as _install_studio_routes, StudioError
else:
    from studio import install_routes as _install_studio_routes, StudioError
STUDIO = _install_studio_routes(sys.modules[__name__])
QUEUE_WAKE = threading.Event()
_QUEUE_CANCEL_EVENTS: dict[str, threading.Event] = {}
_QUEUE_CANCEL_LOCK = threading.Lock()

COLAB_CONTROL = None


def _direct_runtime() -> bool:
    return CFG.get('runtime_provider') in {'amd', 'modelscope', 'local'}


def _runtime_managed() -> bool:
    return not _direct_runtime() and (CFG.get('runtime_provider') != 'colab' or bool(COLAB_CONTROL))


def _gallery_provider() -> str:
    # Standalone workspaces have isolated storage. Keep the existing default
    # gallery/queue namespace without confusing it with the actual GPU host.
    return 'kaggle' if _direct_runtime() else CFG.get('runtime_provider', 'kaggle')


def _is_single_panel_editable() -> bool:
    if _direct_runtime():
        return False
    try:
        links = json.loads(os.environ.get('KOMA_PROVIDER_LINKS', '{}'))
    except ValueError:
        links = {}
    return not bool(links)


def _reset_colab_control() -> None:
    global COLAB_CONTROL
    if COLAB_CONTROL is not None and hasattr(COLAB_CONTROL, 'stop_worker'):
        try:
            COLAB_CONTROL.stop_worker()
        except Exception:
            pass
    COLAB_CONTROL = None


def _ensure_colab_idle_for_account_change() -> None:
    with LOCK:
        is_colab = CFG.get('runtime_provider') == 'colab'
        phase = STATE.get('phase', 'off')
    if is_colab and COLAB_CONTROL is not None and phase in ('booting', 'deploying', 'ready', 'stopping'):
        raise EngineSetupError(409, f'当前 Colab GPU 处于「{phase}」状态，请先关机后再切换或删除活动账号')


def _activate_colab_control() -> bool:
    global COLAB_CONTROL
    if COLAB_CONTROL is not None:
        return True
    google_path = ENGINE_SETUP.google_json_path()
    colab_cli = ENGINE_SETUP.find_colab_cli()
    if google_path is None or not colab_cli:
        return False
    colab_dir = ENGINE_SETUP.data_dir / 'colab'
    colab_dir.mkdir(parents=True, exist_ok=True)
    saved = ENGINE_SETUP.load_state()
    os.environ['GOOGLE_APPLICATION_CREDENTIALS'] = str(google_path)
    os.environ.setdefault('KOMA_COLAB_STATE', str(colab_dir / 'state.json'))
    os.environ.setdefault('KOMA_COLAB_PYTHON', sys.executable)
    os.environ['KOMA_COLAB_CLI'] = colab_cli
    os.environ['KOMA_COLAB_AUTH'] = 'adc'
    os.environ['KOMA_COLAB_ACCESS_FILE'] = str(ENGINE_SETUP.prepare_colab_access(GATEWAY_KEY))
    os.environ.setdefault('KOMA_COLAB_CLI_CONFIG', str(colab_dir / 'cli-config'))
    os.environ.setdefault('KOMA_COLAB_OUTPUT_DIR', str(colab_dir / 'deployment'))
    os.environ['KOMA_COLAB_MODEL_DATASET'] = (
        saved.get('model_dataset') or os.environ.get('KOMA_MODEL_DATASET') or _DEFAULT_MODEL_DATASET
    )
    if os.environ['KOMA_COLAB_MODEL_DATASET'] != _DEFAULT_MODEL_DATASET:
        kaggle = ENGINE_SETUP.kaggle_json_path(CFG.get('kaggle_cfg'))
        os.environ['KOMA_COLAB_KAGGLE_CONFIG'] = str(kaggle) if kaggle else ''
    else:
        os.environ.pop('KOMA_COLAB_KAGGLE_CONFIG', None)
    if saved.get('colab_accelerator'):
        os.environ['KOMA_COLAB_ACCELERATOR'] = saved['colab_accelerator']
    if 'colab_high_ram' in saved:
        os.environ['KOMA_COLAB_HIGH_RAM'] = '1' if saved['colab_high_ram'] else '0'
    if 'colab_auto_queue' in saved:
        os.environ['KOMA_COLAB_AUTO_QUEUE'] = '1' if saved['colab_auto_queue'] else '0'
    if 'colab_min_vram_gb' in saved:
        os.environ['KOMA_COLAB_MIN_VRAM_GB'] = str(int(saved['colab_min_vram_gb'] or 0))
    if 'colab_dual_port' in saved:
        os.environ['KOMA_DUAL_PORT'] = '1' if saved['colab_dual_port'] else '0'
    skip_default_env = (os.environ.get('KOMA_COLAB_SKIP_DEFAULT_MODELS') or '').strip().lower()
    skip_default_models = (
        bool(saved['colab_skip_default_models'])
        if 'colab_skip_default_models' in saved
        else (skip_default_env not in ('0', 'false', 'no', 'off'))
    )
    if skip_default_models:
        os.environ['KOMA_DEPLOY_PROFILE'] = 'on-demand'
    else:
        os.environ['KOMA_DEPLOY_PROFILE'] = (
            'image-lite' if os.environ['KOMA_COLAB_MODEL_DATASET'] == _DEFAULT_MODEL_DATASET else 'hybrid'
        )
    os.environ.setdefault('KOMA_POWER_STATE_FILE', str(POWER.path))
    os.environ['KOMA_GATEWAY_KEY'] = GATEWAY_KEY
    from panel.colab_control import ColabControl
    COLAB_CONTROL = ColabControl(
        os.environ['KOMA_COLAB_STATE'],
        os.environ['KOMA_COLAB_PYTHON'],
        pathlib.Path(__file__).resolve().parents[1],
        POWER,
    )
    return True


def _restore_engine_setup_on_boot() -> None:
    if not _is_single_panel_editable():
        return
    saved = ENGINE_SETUP.load_state()
    saved_kaggle = ENGINE_SETUP.creds_dir / 'kaggle.json'
    if saved_kaggle.is_file():
        CFG['kaggle_cfg'] = str(saved_kaggle.parent)
    if not saved:
        return
    provider = saved.get('runtime_provider')
    if provider in _ENGINE_PROVIDERS and not os.environ.get('KOMA_FORCE_PROVIDER'):
        CFG['runtime_provider'] = provider
    if isinstance(saved.get('kernel'), str) and saved['kernel'].strip():
        CFG['kernel'] = saved['kernel'].strip()
    if saved.get('ntfy') and not os.environ.get('KOMA_NTFY'):
        CFG['ntfy'] = saved['ntfy']
    if isinstance(saved.get('force_url'), str) and not os.environ.get('KOMA_FORCE_URL'):
        CFG['force_url'] = saved['force_url'].strip()
    if CFG.get('runtime_provider') == 'colab':
        _activate_colab_control()


if CFG.get('runtime_provider') == 'colab' and os.environ.get('KOMA_COLAB_STATE'):
    from panel.colab_control import ColabControl
    COLAB_CONTROL = ColabControl(os.environ['KOMA_COLAB_STATE'], os.environ['KOMA_COLAB_PYTHON'],
                                 pathlib.Path(__file__).resolve().parents[1], POWER)
else:
    _restore_engine_setup_on_boot()


# ------------------------------------------------------------------- tunables

def poll_direct_runtime():
    """Observe a Notebook or local gateway without involving a cloud manager."""
    PUSH_CANCEL.clear()
    url = CFG.get('force_url')
    data = health(url) if url else None
    comfy_ready = is_ready(data)
    llm_ready = bool(data and data.get('status') == 'ok' and data.get('llm_ready') is True)
    ready = comfy_ready or llm_ready
    info = data or {}
    detail = ('生图和对话已就绪' if comfy_ready and llm_ready else '生图已就绪' if comfy_ready else
              '对话已就绪' if llm_ready else '网关已连接，等待模型加载' if data else '等待连接本机网关')
    if comfy_ready and CFG.get('runtime_provider') == 'amd' and 'video' in (info.get('capabilities') or []):
        video_model = os.environ.get('KOMA_VIDEO_MODEL', '').strip()
        detail = (video_model + ' ' if video_model else '') + ('视频和对话已就绪' if llm_ready else '视频已就绪')
    if url:
        _note_health(ready, url, detail)
    _set(phase='ready' if ready else 'deploying' if data else 'checking',
         url=url if data else None, detail=detail, kaggle=None,
         llm_ready=llm_ready, comfy_ready=comfy_ready, loaded_llm=info.get('loaded_llm') if llm_ready else None,
         capabilities=info.get('capabilities', []), steps=info.get('steps', 8),
         gpu_accelerator=info.get('gpu_name'), gpu_vram_gb=info.get('vram_total_gb'),
         max_concurrency=info.get('max_concurrency', 1))
    if comfy_ready:
        WORKFLOW_LIBRARY.observe(url, data.get('instance'))


def poll_colab():
    """Observe an existing Colab engine without invoking Kaggle or claiming VM release."""
    managed = COLAB_CONTROL.snapshot() if COLAB_CONTROL else None
    url = managed.get('url') if managed is not None else CFG.get('force_url')
    data = health(url) if url else None
    # Health performs network I/O; re-read power intent afterward in case the
    # user changed it while the gateway response was pending.
    intent = POWER.snapshot()['desired'] if managed is not None else None
    managed_phase = managed.get('phase', 'checking') if managed is not None else None
    if managed is not None:
        # Freshly authorized workspaces have never requested a VM. Allow the
        # first start without fabricating release confirmation for an old VM.
        if (intent == 'unknown' and managed_phase == 'checking' and not url
                and not managed.get('endpoint') and not managed.get('pending_allocation')
                and not managed.get('cleanup_required')):
            managed_phase = 'off'
            managed = {**managed, 'phase': 'off', 'detail': '已连接 Colab，点击开机申请运行时'}
        # Durable user intent wins over a supervisor snapshot from before the
        # request. A live gateway cannot undo off, and old release proof cannot
        # confirm the new on request as off.
        if intent == 'off' and (managed_phase != 'off' or not managed.get('confirmed_at')):
            managed_phase = 'stopping'
        elif intent == 'on' and managed_phase == 'off':
            managed_phase = 'booting'
    comfy_ready = is_ready(data)
    llm_ready = bool(data and data.get('status') == 'ok' and data.get('llm_ready') is True)
    ready = (comfy_ready or llm_ready) and (managed is None or (managed_phase == 'ready' and intent == 'on'))
    if url:
        _note_health(ready, url, 'Colab 引擎就绪' if ready else 'Colab 引擎尚未就绪')
    phase = ('ready' if ready else ('deploying' if managed_phase == 'ready' else managed_phase)) if managed is not None else ('ready' if ready else ('deploying' if url else 'off'))
    if managed is not None:
        if phase == 'off' and intent == 'off':
            POWER.update(confirmed_at=managed.get('confirmed_at', 0))
        if POWER.snapshot()['desired'] == 'off': PUSH_CANCEL.set()
        else: PUSH_CANCEL.clear()
    observer_detail = (
        'Colab 引擎在线；运行时由 Colab 管理' if ready
        else ('等待 Colab 引擎启动' if url else '尚未配置 Colab OAuth 凭据或直连网关地址；请在下方「凭据与连接配置」导入凭据或填写网关 URL')
    )
    _set(kaggle='COLAB', phase=phase, runtime_phase=managed.get('phase') if managed is not None else None, url=url,
         steps=data.get('steps', 8) if data else 8,
         comfy_ready=ready and comfy_ready, llm_ready=ready and llm_ready,
         loaded_llm=data.get('loaded_llm') if ready and llm_ready else None,
         deployed_models=_deployed_models_from_health(data) if ready else {},
         capabilities=data.get('capabilities', ['image', 'video'] if comfy_ready else ['llm']) if ready else [],
         queue_attempt=int(managed.get('queue_attempt') or 0) if managed is not None else 0,
         next_retry_at=float(managed.get('next_retry_at') or 0) if managed is not None else 0.0,
         gpu_accelerator=(data.get('gpu_name') if isinstance(data, dict) and data.get('gpu_name') else (managed.get('gpu_accelerator') if managed is not None else None)),
         gpu_vram_gb=(data.get('vram_total_gb') if isinstance(data, dict) and data.get('vram_total_gb') is not None else (managed.get('gpu_vram_gb') if managed is not None else None)),
         max_concurrency=(int(data.get('max_concurrency') or 1) if isinstance(data, dict) else 1),
         detail=('Colab GPU 在线；ComfyUI 引擎尚未恢复' if managed is not None and managed.get('phase') == 'ready' and not ready else managed.get('detail', '等待 Colab 管理器启动')) if managed is not None else observer_detail)
    if ready and comfy_ready:
        if COLAB_CONTROL:
            WORKFLOW_LIBRARY.sync(url, data.get('instance'))
        else:
            WORKFLOW_LIBRARY.observe(url, data.get('instance'))
    if COLAB_CONTROL:
        lifecycle_tick()
        _maybe_import_recent()


# 过渡阶段每次 poller 循环（约 5 秒）都查 Kaggle，稳定阶段 20 秒一次。
KAGGLE_FAST_PHASES = {'checking', 'booting', 'deploying', 'stopping'}
KAGGLE_FAST_STATUSES = {'QUEUED', 'CANCEL_REQUESTED', 'CANCEL_ACKNOWLEDGED', 'UNKNOWN'}


# 连续这么多次拿不到 Kaggle 状态（UNKNOWN / ERR:*）才判定为出错，避免一次抖动就改状态。
KAGGLE_FAILURE_LIMIT = 3


def _handle_kaggle_unavailable(k: str) -> None:
    """Kaggle 没给出有效状态时，让「检查状态中」有出口，否则开机永远被拒绝。

    只处理 checking：其他阶段已有确定的依据（就绪实例、开机 / 关机流程和超时保护），
    一次 UNKNOWN 不足以推翻。停止请求永远优先（检查与写入在同一把锁内）。
    """
    with LOCK:
        # 与 _handle_power 相同的加锁顺序（LOCK → POWER），开机 / 关机请求不会和这里交错。
        policy = POWER.snapshot()
        if PUSH_RUNNING or PUSH_CANCEL.is_set() or STATE['phase'] != 'checking':
            return
        failures = STATE.get('kaggle_failures', 0)
        awaiting = policy.get('awaiting_run')
        if k == 'UNKNOWN' and policy['desired'] != 'on' and not awaiting:
            # 例如从未推送过的 kernel：`kaggle kernels status` 返回 404，没有运行记录。
            STATE.update(phase='off', url=None, detail='Kaggle 尚无运行记录，可以开机')
        elif failures >= KAGGLE_FAILURE_LIMIT and awaiting and policy['desired'] == 'on':
            # 面板重启前刚推送过：交给 booting 的启动 / 排队超时保护，不重复推送。
            STATE.update(phase='booting', detail='已提交开机，等待 Kaggle 返回运行状态')
        elif failures >= KAGGLE_FAILURE_LIMIT:
            reason = k[4:].strip() if k.startswith('ERR:') else 'Kaggle 没有返回可识别的运行状态'
            reason = reason or 'Kaggle CLI 出错'
            STATE.update(phase='error', detail=f'连续 {failures} 次无法获取 Kaggle 状态：{reason}',
                         last_error=f'Kaggle 状态查询失败：{reason}'[:200])
        else:
            return
        STATE['since'] = time.time()
        new_phase, detail = STATE['phase'], STATE['detail']
    log.info("状态 checking → %s：%s", new_phase, detail)


def _kaggle_poll_interval() -> int:
    with LOCK:
        phase, status, pushing = STATE['phase'], str(STATE['kaggle']), PUSH_RUNNING
    if (pushing or PUSH_CANCEL.is_set() or phase in KAGGLE_FAST_PHASES or status in KAGGLE_FAST_STATUSES
            or status.startswith('ERR:') or POWER.snapshot().get('awaiting_run')):
        return 5
    return 20


def poller():
    last_kaggle = 0.0
    last_ntfy = 0.0
    last_quota = 0.0
    while True:
        try:
            if _direct_runtime():
                poll_direct_runtime()
                continue
            if CFG.get('runtime_provider') == 'colab':
                poll_colab()
                continue
            ready_instance = None
            now = time.time()
            if CFG.get("force_url") and health(CFG["force_url"]) is not None:
                _set(url=CFG["force_url"])
            if now - last_kaggle >= _kaggle_poll_interval():
                last_kaggle = now
                with LOCK:
                    epoch = STATE.get('kaggle_epoch', 0)
                st = kaggle_status()
                with LOCK:
                    # A status fetched while a new version was being pushed may
                    # describe the old run; _do_push bumps the epoch to drop it.
                    if STATE.get('kaggle_epoch', 0) == epoch:
                        STATE['kaggle'] = st
                        # 连续拿不到有效状态（UNKNOWN / ERR:*）的次数；任何有效状态都清零。
                        failed = st == 'UNKNOWN' or str(st).startswith('ERR:')
                        STATE['kaggle_failures'] = STATE.get('kaggle_failures', 0) + 1 if failed else 0

            # 隧道地址随时可能变（重启就是新域名）：从最新往旧找，选第一个还活着的
            if now - last_ntfy > 60 and not CFG.get("force_url") and not PUSH_RUNNING:
                last_ntfy = now
                cands = ntfy_urls()
                if cands:
                    chosen = None
                    for candidate in sorted(cands, key=lambda c: c["issued_at"], reverse=True)[:10]:
                        u = candidate["url"]
                        if is_ready(health(u, candidate["instance"])):
                            chosen = u
                            break
                    if chosen and chosen != STATE["url"]:
                        _set(url=chosen)
                        if STATE["phase"] in ("booting", "deploying"):
                            _set(_unless_stopping=True, phase="ready", detail="已连上可用实例")

            with LOCK:
                k, pushing = STATE["kaggle"], PUSH_RUNNING
            # 推送新版本期间旧实例的 RUNNING/QUEUED 不能当作新运行已被 Kaggle 接收
            if k in {'RUNNING', 'QUEUED'} and not pushing and POWER.snapshot().get('awaiting_run'):
                POWER.update(awaiting_run=False)
            if k == "RUNNING":
                if STATE.get("push_at"):
                    _set(push_at=0.0)
                url = STATE["url"]
                h = health(url) if url else None
                if url:
                    _note_health(is_ready(h), url,
                                 f"steps={h.get('steps')}" if h else "无法连接上游 /health")
                if PUSH_CANCEL.is_set() or STATE["phase"] == "stopping":
                    if h is not None:
                        _set(phase="stopping", detail="无 GPU 占位版本正在收尾（约 15 秒，不消耗 GPU 额度），完成后自动确认关机" if STATE.get("queue_cancel_active") else "已请求关机，等待实例退出")
                        _shutdown_sync(url)
                    else:
                        q_auto = None
                        if now - last_quota >= 15:
                            last_quota = now
                            q_auto = kaggle_quota()
                            if q_auto is not None:
                                with LOCK:
                                    STATE['quota'] = q_auto
                        with LOCK:
                            q_now = q_auto if q_auto is not None else STATE.get('quota')
                            stopping_age = now - float(STATE.get('since') or 0.0)
                            was_cancel = bool(STATE.get('queue_cancel_active'))
                        policy_now = POWER.snapshot()
                        if (isinstance(q_now, dict) and q_now.get('time_reserved') == 0
                                and not PUSH_RUNNING and not policy_now.get('awaiting_run')
                                and stopping_age >= 15):
                            POWER.update(desired='off', confirmed_at=now, bootstrap_hash='', bootstrap_expires=0.0)
                            PUSH_CANCEL.clear()
                            _set(phase="off", url=None, queue_cancel_active=False,
                                 deployed_models={}, loaded_llm=None, comfy_ready=False, llm_ready=False,
                                 detail="网关已停止且 Kaggle GPU 预留额度为 0，已自动确认关机")
                        elif was_cancel:
                            _set(phase="stopping", detail="无 GPU 占位版本正在收尾（约 15 秒，不消耗 GPU 额度），完成后自动确认关机")
                        else:
                            _set(phase="stopping", detail="已请求关机，网关已不可达；正在核验 Kaggle GPU 释放状态（也可点击「立即检测释放状态」）")
                elif pushing:
                    pass  # 正在推送新版本：旧实例的 RUNNING 不代表新实例在部署
                elif is_ready(h):
                    ready_instance = h.get("instance")
                    boot_mark = POWER.snapshot().get('boot_at', 0.0)
                    with LOCK:
                        STATE['startup'] = h.get('startup', {})
                        if boot_mark:
                            STATE['ever_ready_boot_at'] = boot_mark
                    _set(_unless_stopping=True, phase="ready", steps=h.get("steps", STATE["steps"]),
                         comfy_ready=bool(h.get("comfy_ready")),
                         llm_ready=bool(h.get("llm_ready")),
                         loaded_llm=h.get("loaded_llm") if h.get("llm_ready") else None,
                         deployed_models=_deployed_models_from_health(h),
                         capabilities=h.get("capabilities", ["image", "video"]),
                         gpu_accelerator=h.get("gpu_name") or STATE.get("gpu_accelerator"),
                         gpu_vram_gb=h.get("vram_total_gb") if h.get("vram_total_gb") is not None else STATE.get("gpu_vram_gb"),
                         max_concurrency=int(h.get("max_concurrency") or 1),
                         detail="机器就绪，可以出图")
                else:
                    _set(_unless_stopping=True, phase="deploying", detail="机器在跑，正在下载权重 / 起服务")
            elif k in ("QUEUED",):
                old_ok = health(STATE["url"]) if STATE["url"] else None
                if STATE["url"]:
                    _note_health(is_ready(old_ok), STATE["url"],
                                 "旧实例仍可服务" if old_ok else "旧实例不可用")
                if PUSH_CANCEL.is_set() or STATE["phase"] == "stopping":
                    if old_ok is None and now - last_quota >= 20:
                        last_quota = now
                        q = kaggle_quota()
                        if q is not None:
                            with LOCK:
                                STATE['quota'] = q
                    with LOCK:
                        q_now = STATE.get('quota')
                        cancel_active = bool(STATE.get('queue_cancel_active'))
                    if cancel_active:
                        detail = "正在通过无 GPU 占位版本撤销 Kaggle 排队，等待平台完成确认…"
                    elif isinstance(q_now, dict) and q_now.get('time_reserved') == 0:
                        detail = "停止请求已保存；Kaggle 排队尚未撤销，但当前 GPU 预留额度为 0（未消耗 GPU）。可点击「一键撤销排队」或到 Kaggle 右侧「版本列表」点 Cancel Run"
                    else:
                        detail = "停止请求已保存；Kaggle 队列尚未确认撤销。新版实例启动时会立即退出；可到 Kaggle 点 Cancel Run"
                    _set(phase="stopping", detail=detail)
                    # 只有请求停止时才关旧实例；单纯排队不影响正在服务的实例
                    if old_ok is not None:
                        _shutdown_sync(STATE["url"])
                elif pushing:
                    pass
                elif is_ready(old_ok):
                    # phase 保持 ready（旧实例仍可出图），排队由 kaggle=QUEUED 表示，前端显示「新实例排队中」
                    ready_instance = old_ok.get("instance")
                    _set(_unless_stopping=True, phase="ready", steps=old_ok.get("steps", STATE["steps"]),
                         detail="新实例在 Kaggle 排队；当前仍由上一个可用实例出图")
                else:
                    limit = STATE.get('quota', {}).get('session_limit_seconds')
                    suffix = f"（本次最多 {int(limit) // 60} 分钟）" if limit else ''
                    _set(_unless_stopping=True, phase="booting", detail="Kaggle 队列中，等待分配 GPU" + suffix)
            elif k == 'CANCEL_ACKNOWLEDGED':
                policy = POWER.snapshot()
                confirmed = STATE['phase'] == 'off' and policy['desired'] == 'off' and policy.get('confirmed_at')
                quota = None if confirmed or policy['desired'] == 'on' or PUSH_RUNNING else kaggle_quota()
                # Quota I/O can overlap a new on request. Recheck the current
                # intent under the same lock as on/off admission before writing.
                with LOCK:
                    current = POWER.snapshot()
                    old_phase = STATE['phase']
                    if (PUSH_RUNNING or current['desired'] == 'on') and not PUSH_CANCEL.is_set():
                        STATE.update(phase='booting', detail='已提交新开机，等待 Kaggle 刷新运行状态')
                    elif STATE['phase'] == 'off' and current.get('confirmed_at'):
                        pass
                    elif quota is not None and quota['time_reserved'] == 0 and not current.get('awaiting_run'):
                        STATE.update(phase='off', url=None, quota=quota, detail='Kaggle 已取消，GPU 预留额度为 0，已确认停止')
                        POWER.update(desired='off', confirmed_at=now, bootstrap_hash='', bootstrap_expires=0.0)
                    else:
                        STATE.update(phase='stopping', detail='Kaggle 已接收取消请求，等待 GPU 预留额度归零；尚未确认已释放')
                    if old_phase != STATE['phase']:
                        STATE['since'] = now
            elif k in ("COMPLETE", "CANCELLED", "ERROR"):
                policy = POWER.snapshot()
                # Old terminal results do not describe the run we just submitted.
                just_pushed = policy.get('awaiting_run') and policy['desired'] == 'on'
                if PUSH_RUNNING:
                    pass
                elif PUSH_CANCEL.is_set() and POWER.snapshot().get('awaiting_run') and k != 'CANCELLED':
                    _set(phase="stopping", detail="关机请求已记录，等待 Kaggle 刷新新实例状态")
                elif STATE["phase"] == "stopping":
                    q = kaggle_quota()
                    if q is not None and q.get('time_reserved', 0) > 0:
                        _set(phase="stopping", quota=q,
                             detail=f"Kaggle 状态为 {k}，但 GPU 预留额度尚未归零（{int(q['time_reserved'])} 秒），继续等待确认")
                    else:
                        with LOCK:
                            was_cancel = bool(STATE.get('queue_cancel_active'))
                        extra = {'quota': q} if q is not None else {}
                        if was_cancel:
                            msg = "Kaggle 排队已通过无 GPU 占位任务撤销，GPU 预留额度为 0，已确认停止"
                        elif q is not None:
                            msg = f"Kaggle 已确认停止（{k}），当前 GPU 预留额度为 0"
                        else:
                            msg = f"Kaggle 已确认停止（{k}）"
                        _set(phase="off", url=None, queue_cancel_active=False,
                             deployed_models={}, loaded_llm=None, comfy_ready=False, llm_ready=False,
                             detail=msg, **extra)
                        PUSH_CANCEL.clear()
                elif just_pushed:
                    # 刚 push 完，旧版本状态还没刷新，先当启动中
                    _set(_unless_stopping=True, phase="booting", detail="已提交，等待 Kaggle 分配 GPU")
                else:
                    _set(phase="off", deployed_models={}, loaded_llm=None, comfy_ready=False, llm_ready=False, detail=f"机器已停止（{k}）")
                if STATE['phase'] == 'off' and POWER.snapshot()['desired'] != 'off':
                    POWER.update(desired='off', confirmed_at=now)
                elif STATE['phase'] == 'off' and not POWER.snapshot().get('confirmed_at'):
                    POWER.update(confirmed_at=now)
            elif k == 'NOT_FOUND':
                policy = POWER.snapshot()
                just_pushed = policy.get('awaiting_run') and policy['desired'] == 'on'
                with LOCK:
                    push_failed = STATE.get('phase') == 'error' and STATE.get('detail') in ('push 失败', '开机未完成')
                    was_stopping = STATE.get('phase') == 'stopping' or PUSH_CANCEL.is_set()
                    q_now = STATE.get('quota')
                if PUSH_RUNNING or push_failed:
                    pass
                elif just_pushed:
                    _set(_unless_stopping=True, phase="booting", detail="已提交，等待 Kaggle 创建并分配 GPU")
                else:
                    if was_stopping or policy.get('desired') == 'off':
                        POWER.update(desired='off', awaiting_run=False, confirmed_at=now, bootstrap_hash='', bootstrap_expires=0.0)
                        PUSH_CANCEL.clear()
                        msg = (
                            "Kaggle 已确认停止，当前 GPU 预留额度为 0"
                            if isinstance(q_now, dict) and q_now.get('time_reserved') == 0
                            else "Kaggle 已无运行中实例，已确认停止"
                        )
                    else:
                        msg = "Kaggle 凭据有效，Kernel 尚未首次部署；点击「启动 Kaggle 并部署」自动创建"
                    _set(phase="off", url=None, queue_cancel_active=False, last_error="",
                         deployed_models={}, loaded_llm=None, comfy_ready=False, llm_ready=False,
                         detail=msg)
            elif k == 'UNKNOWN' or str(k).startswith('ERR:'):
                _handle_kaggle_unavailable(k)
            lifecycle_tick(now)
            _maybe_import_recent(now)
            if STATE["phase"] == "ready" and STATE.get("url"):
                try:
                    WORKFLOW_LIBRARY.sync(STATE["url"], ready_instance)
                except Exception as exc:
                    WORKFLOW_LIBRARY.last_error = str(exc)[:300]
        except Exception as e:
            _set(last_error=str(e)[:200])
        finally:
            time.sleep(5)


threading.Thread(target=poller, daemon=True).start()


def _queue_snapshot_to_gateway_body(snap: dict) -> dict:
    body: dict = {
        'mode': snap.get('mode') or 'txt2img',
        'prompt': snap.get('prompt') or '',
        'negative_prompt': snap.get('negative_prompt') or '',
        'width': int(snap.get('width') or 1024),
        'height': int(snap.get('height') or 1024),
        'steps': int(snap.get('steps') or 8),
        'cfg_scale': float(snap.get('cfg_scale') if snap.get('cfg_scale') is not None else 1.0),
        'lora_strength': float(snap.get('lora_strength') if snap.get('lora_strength') is not None else 1.0),
        'upscale': bool(snap.get('upscale', False)),
        'n': 1,
        'response_format': 'url',
    }
    for key in ('workflow_bundle', 'workflow_values', 'lora_context'):
        if key in snap:
            body[key] = snap[key]
    if snap.get('init_image'):
        body['init_image'] = snap['init_image']
    if snap.get('mask_image'):
        body['mask_image'] = snap['mask_image']
    if body['mode'] != 'txt2img':
        body['denoise'] = float(snap.get('denoise') if snap.get('denoise') is not None else 0.72)
        body['grow_mask_by'] = int(snap.get('grow_mask_by') if snap.get('grow_mask_by') is not None else 6)
    if isinstance(snap.get('loras'), list) and snap['loras']:
        body['loras'] = snap['loras']
    if snap.get('seed') not in (None, ''):
        try:
            body['seed'] = int(snap['seed'])
        except (TypeError, ValueError):
            pass
    return body


def _execute_queue_job_sync(job: dict, cancel_evt: threading.Event) -> None:
    job_id = job['id']
    snap = job.get('snapshot') or {}
    try:
        if STUDIO.budget_tripped:
            raise StudioError(409, 'CU 预算已达到上限')
        url = STATE.get('url')
        node = None
        requirements = snap.get('route_requirements')
        if STUDIO.uses_pool(snap):
            inferred = {'needs_video': snap.get('job_type') in ('video', 'seedvr2'),
                        'mode': 'video' if snap.get('job_type') in ('video', 'seedvr2') else 'image'}
            req_node_id = (requirements or {}).get('node_id')
            url, headers, node = STUDIO.reserve_gateway(requirements or inferred, job_id, node_id=req_node_id)
            _GATEWAY_CONTEXT.key = headers['Authorization'][7:]
            QUEUE_STORE.update_progress(job_id, {'phase': '派发至 ' + node['name'], 'percent': 5, 'node_id': node['id']})
        if not url:
            QUEUE_STORE.mark_failed(job_id, 'GPU 网关暂不可用，请确认引擎就绪后重试')
            return
        STUDIO.begin_job(job_id, 'video' if snap.get('job_type') in ('video', 'seedvr2') else 'image', node)
        if snap.get('job_type') in ('video', 'seedvr2'):
            _execute_media_queue_job(job, cancel_evt, url)
            return
        gw_body = _queue_snapshot_to_gateway_body(snap)
        headers = {**gateway_headers(), 'Accept': 'text/event-stream, application/json'}
        final_payload = None

        with httpx.Client(timeout=httpx.Timeout(PROXY_TIMEOUT, connect=15.0)) as client:
            used_fallback = False
            inference_started = time.monotonic()
            try:
                with client.stream('POST', url.rstrip('/') + '/generate-stream', json=gw_body, headers=headers) as resp:
                    if resp.status_code in (404, 405):
                        used_fallback = True
                    elif resp.status_code >= 400:
                        detail = resp.read().decode('utf-8', 'replace')[:300]
                        raise RuntimeError(detail or f'网关返回 HTTP {resp.status_code}')
                    else:
                        event_name = 'message'
                        data_lines: list[str] = []
                        for raw_line in resp.iter_lines():
                            if cancel_evt.is_set():
                                QUEUE_STORE.mark_failed(job_id, '', cancelled=True)
                                return
                            line = raw_line.strip('\r')
                            if not line:
                                if data_lines:
                                    raw_data = '\n'.join(data_lines)
                                    data_lines.clear()
                                    try:
                                        parsed = json.loads(raw_data)
                                    except ValueError:
                                        parsed = {}
                                    if event_name == 'progress' and isinstance(parsed, dict):
                                        cur = parsed.get('value') or parsed.get('current') or 0
                                        tot = parsed.get('max') or parsed.get('total') or 0
                                        pct = int(round((cur / tot) * 100)) if tot else (parsed.get('percent') or 15)
                                        QUEUE_STORE.update_progress(job_id, {
                                            'phase': parsed.get('phase') or parsed.get('label') or 'sampling',
                                            'current': cur,
                                            'total': tot,
                                            'percent': max(5, min(99, int(pct))),
                                        })
                                    elif event_name == 'final' and isinstance(parsed, dict):
                                        final_payload = parsed
                                    elif event_name == 'error' and isinstance(parsed, dict):
                                        raise RuntimeError(str(parsed.get('error') or parsed.get('message') or '生成失败'))
                                event_name = 'message'
                                continue
                            if line.startswith('event:'):
                                event_name = line[6:].strip()
                            elif line.startswith('data:'):
                                data_lines.append(line[5:].lstrip())
            except httpx.HTTPError as exc:
                if cancel_evt.is_set():
                    QUEUE_STORE.mark_failed(job_id, '', cancelled=True)
                    return
                raise RuntimeError(f'上游生成连接失败：{str(exc)[:200]}') from None

            if used_fallback:
                if cancel_evt.is_set():
                    QUEUE_STORE.mark_failed(job_id, '', cancelled=True)
                    return
                inference_started = time.monotonic()
                r2 = client.post(url.rstrip('/') + '/v1/images/generations', json=gw_body, headers=gateway_headers())
                if r2.status_code >= 400:
                    raise RuntimeError(r2.text[:300] or f'网关返回 HTTP {r2.status_code}')
                final_payload = r2.json()
            inference_ms = round((time.monotonic() - inference_started) * 1000)

        if cancel_evt.is_set():
            QUEUE_STORE.mark_failed(job_id, '', cancelled=True)
            return

        first = None
        if isinstance(final_payload, dict):
            data_list = final_payload.get('data')
            if isinstance(data_list, list) and data_list:
                first = data_list[0]
            elif final_payload.get('url') or final_payload.get('name'):
                first = final_payload
        if not isinstance(first, dict):
            raise RuntimeError('生成完成但未返回有效图片结果')

        raw_name = first.get('name') or ''
        if not raw_name and isinstance(first.get('url'), str):
            m = _IMAGE_NAME_RE.search(first['url'])
            if m:
                raw_name = m.group(0)

        provider = _gallery_provider()
        result_obj: dict = {
            'inference_ms': inference_ms,
            'node_id': node['id'] if node else 'primary',
            'id': f"{provider}:{raw_name or job_id}",
            'provider': provider,
            'name': raw_name or f'koma_{int(time.time())}_{secrets.token_hex(4)}.png',
            'url': first.get('url') or '',
            'prompt': snap.get('prompt') or '',
            'basePrompt': snap.get('basePrompt') or snap.get('prompt') or '',
            'neg': snap.get('negative_prompt') or '',
            'size': f"{snap.get('width', 1024)}x{snap.get('height', 1024)}",
            'steps': snap.get('steps', 8),
            'seed': str(first.get('seed')) if first.get('seed') is not None else (str(snap.get('seed')) if snap.get('seed') else ''),
            'wf': snap.get('wf'),
            'artist': snap.get('artist'),
            'upscale': bool(snap.get('upscale', False)),
            'favorite': False,
            'project': '',
            'tags': [],
            't': int(time.time() * 1000),
        }

        if raw_name and _IMAGE_NAME_RE.fullmatch(raw_name):
            try:
                path = _fetch_gallery_image(raw_name, url)
                meta = {
                    'prompt': result_obj['prompt'],
                    'basePrompt': result_obj['basePrompt'],
                    'artist': result_obj['artist'],
                    'neg': result_obj['neg'],
                    'size': result_obj['size'],
                    'steps': result_obj['steps'],
                    'seed': result_obj['seed'],
                    'upscale': result_obj['upscale'],
                    't': result_obj['t'],
                }
                for key in ('parent_id', 'operation', 'project', 'tags', 'favorite'):
                    if key in snap:
                        meta[key] = snap[key]
                if result_obj.get('wf'):
                    meta['wf'] = result_obj['wf']
                item = _sync_generated_image(path, _remember_image(path, meta))
                gal = _gallery_item(item)
                result_obj.update({
                    'id': gal.get('id', result_obj['id']),
                    # A fixed-size workflow can override the storyboard's requested dimensions.
                    'size': gal.get('size') or result_obj['size'],
                    'url': gal.get('url', result_obj['url']),
                    'thumbUrl': gal.get('thumbnail_url') or gal.get('url'),
                    'previewUrl': gal.get('preview_url') or gal.get('url'),
                })
            except Exception as exc:
                log.warning('队列成图缓存入库失败（保留结果）：%s', str(exc)[:180])

        QUEUE_STORE.mark_done(job_id, result_obj)
    except Exception as exc:
        if cancel_evt.is_set():
            QUEUE_STORE.mark_failed(job_id, '', cancelled=True)
        else:
            raw_err = str(exc or '').strip()
            low_err = raw_err.lower()
            if 'value_not_in_list' in low_err or 'moss_image_sft' in low_err or 'unet_name' in low_err or 'ckpt_name' in low_err:
                friendly = '节点缺少当前工作流所需的模型文件：请到「模板库」点「启用并前往生图」切换对应工作流，或确认模型已下载完成。'
            elif 'out of memory' in low_err or 'cuda out of memory' in low_err:
                friendly = '显存不足（OOM）：请降低分辨率/步数，或换更轻量的模型（如 Illustrious-XL / NoobAI-XL）。'
            elif 'class_type' in low_err or 'cannot execute' in low_err or 'missing' in low_err:
                friendly = '工作流节点或模型缺失：请检查「工作流」页是否已启用匹配当前已下载模型的工作流。'
            elif 'ssl' in low_err or 'connect' in low_err or 'timeout' in low_err or 'eof' in low_err:
                friendly = '连接云端 GPU 网关超时或网络瞬断，请点「重跑」重试，并确认节点在线。'
            elif raw_err and len(raw_err) <= 180 and 'http://' not in low_err and 'https://' not in low_err and 'bearer' not in low_err:
                friendly = f'任务执行失败：{raw_err}'
            else:
                friendly = '任务执行失败，请检查 GPU、工作流和模型后重试'
            log.warning('队列任务 %s 执行失败：%s', job_id, raw_err[:240])
            QUEUE_STORE.mark_failed(job_id, friendly)
    finally:
        if hasattr(_GATEWAY_CONTEXT, 'key'):
            del _GATEWAY_CONTEXT.key
        STUDIO.job_finished(job_id)
        STUDIO.release_node(job_id)
        with _QUEUE_CANCEL_LOCK:
            _QUEUE_CANCEL_EVENTS.pop(job_id, None)
        QUEUE_WAKE.set()


def _stage_media_asset(client, url, asset, cancel_evt=None):
    asset = validate_media_asset(asset)
    provider, name = asset['provider'], asset['name']
    if provider != _gallery_provider():
        raise QueueError(400, '请先将来源媒体导入当前引擎图库')
    if not GALLERY_LIBRARY.get_item(provider, name) or GALLERY_LIBRARY.is_deleted(provider, name):
        raise QueueError(404, '来源作品不存在或已删除')
    path = _fetch_gallery_image(name)
    def chunks():
        for chunk in _iter_file_chunks(path, 0, path.stat().st_size):
            if cancel_evt is not None and cancel_evt.is_set():
                raise QueueError(409, '任务已取消')
            yield chunk
    response = client.put(url.rstrip('/') + '/media/inputs/' + name, content=chunks(),
                          headers={**gateway_headers(), 'Content-Type': media_mime(name),
                                   'Content-Length': str(path.stat().st_size)})
    if response.status_code >= 400:
        raise QueueError(502, '来源媒体上传 GPU 失败，请稍后重试')
    return asset


_MEDIA_RESULT_FIELDS = ('media_type', 'mime_type', 'duration_sec', 'fps', 'frame_count',
                       'poster_name', 'parent_id', 'operation', 'size', 'seed', 'steps')


def _cache_media_results(payload, url, metadata=None):
    images = payload.get('images') if isinstance(payload, dict) else None
    if not isinstance(images, list) or not 1 <= len(images) <= 64:
        raise QueueError(502, 'GPU 未返回有效媒体结果')
    saved = []
    for result in images:
        if not isinstance(result, dict) or not isinstance(result.get('name'), str) or not MEDIA_NAME.fullmatch(result['name']):
            raise QueueError(502, 'GPU 返回的媒体文件名无效')
        name = result['name']
        meta = {**(metadata or {}), **{key: result[key] for key in _MEDIA_RESULT_FIELDS if key in result}}
        meta = _gallery_metadata(meta)
        poster = meta.get('poster_name')
        if poster:
            _fetch_gallery_image(poster, url)
        path = _fetch_gallery_image(name, url)
        try:
            item = _remember_image(path, meta)
        except GalleryError:
            if GALLERY_LIBRARY.is_deleted(_gallery_provider(), name):
                IMAGE_CACHE.discard(name)
            raise
        saved.append(_gallery_item(item))
    return saved


_VIDEO_POLL_SECONDS = 2


def _cancel_video_receipt(client, endpoint):
    for attempt in range(3):
        try:
            response = client.post(endpoint + '/cancel', headers=gateway_headers(), timeout=10)
            if response.status_code == 200:
                return
            if response.status_code in (401, 403, 409):
                break
        except httpx.RequestError:
            pass
        if attempt < 2:
            time.sleep(.5 * (attempt + 1))
    log.warning('视频任务取消未获节点确认，远端可能仍在执行')


def _run_h3_video_job(client, url, body, cancel_evt):
    """Use a durable receipt so a tunnel timeout cannot replay a long render."""
    job_id = body['job_id']
    receipt_id = hashlib.sha256(job_id.encode()).hexdigest()[:32]
    collection = url.rstrip('/') + '/koma-jobs'
    endpoint = collection + '/' + receipt_id
    submission = {'id': receipt_id, 'protocol': 'media', 'body': body}
    deadline = time.monotonic() + PROXY_TIMEOUT
    submit, accepted, attempts = True, False, 0
    delay = _VIDEO_POLL_SECONDS
    last_progress = None
    while time.monotonic() < deadline:
        if cancel_evt.is_set():
            if attempts:
                _cancel_video_receipt(client, endpoint)
            return None
        try:
            timeout = max(.1, min(15, deadline - time.monotonic()))
            if submit:
                attempts += 1
                response = client.post(collection, json=submission, headers=gateway_headers(), timeout=timeout)
            else:
                response = client.get(endpoint, headers=gateway_headers(), timeout=timeout)
        except httpx.RequestError:
            response = None
        if response is None or response.status_code in (408, 429) or response.status_code >= 500:
            # The gateway may have received the POST before the tunnel failed.
            # Check its receipt first. Never repeat a confirmed submission.
            submit = False
            cancel_evt.wait(min(delay, max(0, deadline - time.monotonic())))
            delay = min(10, delay * 2)
            continue
        if not submit and response.status_code == 404 and not accepted and attempts < 4:
            submit = True
            continue
        if response.status_code != 200:
            raise QueueError(502, '无法确认视频任务，请检查网关任务接口和鉴权')
        receipt = response.json()
        if not isinstance(receipt, dict) or receipt.get('id') != receipt_id:
            raise QueueError(502, '视频任务回执无效')
        accepted, submit = True, False
        phase = receipt.get('phase')
        if phase == 'complete':
            return receipt.get('result')
        if phase == 'error':
            raise QueueError(502, 'GPU 视频生成失败，请检查工作流、模型或显存')
        if phase not in ('queued', 'running'):
            raise QueueError(502, '视频任务状态无效')
        event = receipt.get('progress')
        progress = {'phase': '视频排队中' if phase == 'queued' else '视频生成中'}
        if isinstance(event, dict):
            if isinstance(event.get('phase'), str) and event['phase']:
                progress['phase'] = event['phase'][:64]
            for key in ('current', 'total', 'percent'):
                value = event.get(key)
                if type(value) in (int, float) and 0 <= value <= (100 if key == 'percent' else 10**9):
                    progress[key] = value
        if progress != last_progress:
            QUEUE_STORE.update_progress(job_id, progress)
            last_progress = progress
        delay = _VIDEO_POLL_SECONDS
        cancel_evt.wait(min(delay, max(0, deadline - time.monotonic())))
    raise QueueError(504, '等待视频任务超时')


def _execute_media_queue_job(job, cancel_evt, url):
    snap = job['snapshot']
    body = dict(snap)
    body['job_id'] = job['id']
    body['workflow_bundle'] = snap.get('workflow_bundle') or WORKFLOW_LIBRARY.export(snap['wf'])
    with httpx.Client(timeout=httpx.Timeout(PROXY_TIMEOUT, connect=15), follow_redirects=False) as client:
        assets = [*snap.get('reference_images', [])]
        if snap.get('source_media'):
            assets.append(snap['source_media'])
        seen = set()
        for asset in assets:
            identity = (asset['provider'], asset['name'])
            if identity in seen:
                continue
            _stage_media_asset(client, url, asset, cancel_evt)
            seen.add(identity)
        if cancel_evt.is_set():
            QUEUE_STORE.mark_failed(job['id'], '', cancelled=True)
            return
        QUEUE_STORE.update_progress(job['id'], {'phase': '媒体生成', 'percent': 10})
        inference_started = time.monotonic()
        if snap.get('mode') == 't2v' and snap.get('profile') == 'minimax-h3':
            payload = _run_h3_video_job(client, url, body, cancel_evt)
            if cancel_evt.is_set():
                QUEUE_STORE.mark_failed(job['id'], '', cancelled=True)
                return
        else:
            response = client.post(url.rstrip('/') + '/media/generate', json=body, headers=gateway_headers())
            if response.status_code >= 400:
                raise QueueError(502, 'GPU 媒体生成失败，请检查工作流、模型或显存')
            payload = response.json()
        inference_ms = round((time.monotonic() - inference_started) * 1000)
    metadata = {key: snap[key] for key in ('prompt', 'wf', 'parent_id', 'operation', 'project', 'tags', 'favorite') if key in snap}
    if snap.get('negative_prompt'):
        metadata['neg'] = snap['negative_prompt']
    items = _cache_media_results(payload, url, metadata)
    if cancel_evt.is_set() or (QUEUE_STORE.get_job(job['id']) or {}).get('status') == 'cancelled':
        QUEUE_STORE.mark_failed(job['id'], '', cancelled=True)
        return
    first = {**items[0], 'thumbUrl': items[0]['thumbnail_url'], 'previewUrl': items[0]['preview_url'],
             'images': items, 'job_type': snap['job_type'], 'inference_ms': inference_ms}
    QUEUE_STORE.mark_done(job['id'], first)


def _queue_worker_loop() -> None:
    """Persistent server-side generation queue dispatcher (supports 1 or 2 concurrent slots)."""
    last_autostart = 0.0
    while True:
        try:
            STUDIO.tick()
            if STUDIO.budget_tripped:
                QUEUE_WAKE.wait(2.0)
                QUEUE_WAKE.clear()
                continue
            if not QUEUE_STORE.has_queued():
                QUEUE_WAKE.wait(2.0)
                QUEUE_WAKE.clear()
                continue
            with LOCK:
                phase = STATE.get('phase', 'off')
                url = STATE.get('url')
                max_gw = max(1, min(2, int(STATE.get('max_concurrency') or 1)))
            pending = [item for item in QUEUE_STORE.list_jobs()['items'] if item['status'] == 'queued']
            federation = any(STUDIO.uses_pool(item.get('snapshot', {})) for item in pending)
            if (phase != 'ready' or not url) and not federation:
                policy = POWER.snapshot()
                if policy.get('auto_start') and phase in ('off', 'error') and time.time() - last_autostart > 30:
                    last_autostart = time.time()
                    try:
                        asyncio.run(_handle_power('on'))
                    except Exception:
                        pass
                QUEUE_WAKE.wait(2.0)
                QUEUE_WAKE.clear()
                continue
            node_slots = None
            if federation:
                node_slots = {item['id']: max(1, int(item.get('max_concurrency') or 1))
                              for item in STUDIO.store.listing('nodes')
                              if item.get('enabled', True) and item.get('health', {}).get('online', True)}
                desired_conc = max(1, sum(node_slots.values()))
            else:
                desired_conc = min(QUEUE_STORE.get_concurrency(), max_gw)
            claimed = QUEUE_STORE.claim_next(max_running=desired_conc, federation=federation, node_slots=node_slots)
            if claimed is None:
                QUEUE_WAKE.wait(1.0)
                QUEUE_WAKE.clear()
                continue
            cancel_evt = threading.Event()
            with _QUEUE_CANCEL_LOCK:
                _QUEUE_CANCEL_EVENTS[claimed['id']] = cancel_evt
            threading.Thread(target=_execute_queue_job_sync, args=(claimed, cancel_evt), daemon=True).start()
        except Exception as exc:
            log.warning('服务端任务队列调度循环异常：%s', str(exc)[:200])
            time.sleep(2.0)


if os.environ.get('KOMA_DISABLE_QUEUE_WORKER') != '1':
    threading.Thread(target=_queue_worker_loop, daemon=True).start()


# ---------------------------------------------------------------------- routes

@app.get("/api/status")
def api_status():
    with LOCK:
        s = dict(STATE)
    s["elapsed"] = int(time.time() - s["since"]) if s["since"] else 0
    s["kernel"] = CFG["kernel"]
    s['stop_requested'] = PUSH_CANCEL.is_set()
    s['kaggle_url'] = 'https://www.kaggle.com/code/' + urllib.parse.quote(CFG['kernel'], safe='/')
    s['power_policy'] = {name: POWER.snapshot()[name] for name in ('idle_minutes', 'auto_start', 'startup_minutes', 'max_runtime_minutes')}
    s['runtime_provider'] = CFG.get('runtime_provider', 'kaggle')
    s['runtime_url'] = CFG.get('runtime_url', '')
    s['runtime_managed'] = _runtime_managed()
    s['provider_links'] = json.loads(os.environ.get('KOMA_PROVIDER_LINKS', '{}'))
    s['single_panel_switch'] = _is_single_panel_editable()
    s['comfy_proxy_available'] = bool(s.get('url') and s.get('phase') == 'ready' and s.get('comfy_ready', True))
    s['max_concurrency'] = max(1, min(2, int(s.get('max_concurrency') or 1)))
    if not s['runtime_managed']:
        s['power_policy'].update(auto_start=False, idle_minutes=0)
    if _direct_runtime():
        s['kaggle_url'] = ''
        s['gallery_provider'] = _gallery_provider()
    return s


def _verify_same_origin(req: Request) -> None:
    origin = (req.headers.get('origin') or '').strip()
    if not origin:
        return
    host = (req.headers.get('host') or '').strip().lower()
    parsed = urllib.parse.urlsplit(origin)
    if parsed.scheme not in ('http', 'https') or not host or parsed.netloc.lower() != host:
        raise EngineSetupError(403, '跨站来源请求被拒绝，请在当前控制台页面操作')


def _verify_media_origin(req: Request) -> None:
    try:
        _verify_same_origin(req)
        origin = req.headers.get('origin', '')
        parsed = urllib.parse.urlsplit(origin)
        if (not origin or parsed.scheme not in ('http', 'https') or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or origin != f'{parsed.scheme}://{parsed.netloc}'
                or req.headers.get('sec-fetch-site') == 'cross-site'):
            raise ValueError
    except (EngineSetupError, ValueError):
        raise EngineSetupError(403, '跨站来源请求被拒绝，请在当前控制台页面操作') from None


def _engine_setup_snapshot(editable: bool | None = None) -> dict:
    return ENGINE_SETUP.public_snapshot(
        CFG,
        colab_control=COLAB_CONTROL,
        editable=_is_single_panel_editable() if editable is None else editable,
        callback_tunnel=CALLBACK_TUNNEL,
    )


def _request_local_port(req: Request) -> int:
    server = req.scope.get('server') if hasattr(req, 'scope') else None
    if isinstance(server, (tuple, list)) and len(server) >= 2 and isinstance(server[1], int) and 1 <= server[1] <= 65535:
        return server[1]
    if req.url.port and 1 <= req.url.port <= 65535:
        return req.url.port
    return 8765


def _rebuild_kaggle_batch_for(public_url: str) -> bool:
    if not (ENGINE_SETUP.has_kaggle_credentials(CFG.get('kaggle_cfg')) and CFG.get('kernel') and public_url):
        return False
    saved = ENGINE_SETUP.load_state()
    effective_dataset = saved.get('model_dataset') or os.environ.get('KOMA_MODEL_DATASET') or _DEFAULT_MODEL_DATASET
    ENGINE_SETUP.rebuild_kaggle_batch(
        pathlib.Path(__file__).resolve().parents[1],
        pathlib.Path(CFG['batch_dir']),
        kernel=CFG['kernel'],
        model_dataset=effective_dataset,
        public_url=public_url,
        ntfy=CFG['ntfy'],
    )
    return True


def _ensure_kaggle_callback_ready(local_port: int | None) -> None:
    if not (_is_single_panel_editable() and ENGINE_SETUP.has_kaggle_credentials(CFG.get('kaggle_cfg'))):
        return
    if not CFG.get('kernel'):
        username = ENGINE_SETUP.kaggle_username(CFG.get('kaggle_cfg'))
        if username:
            CFG['kernel'] = f'{username}/koma-studio'
            ENGINE_SETUP.save_state({'kernel': CFG['kernel']})
    if not CFG.get('kernel'):
        return
    saved = ENGINE_SETUP.load_state()
    effective_public_url = saved.get('public_url') or os.environ.get('KOMA_PUBLIC_URL') or ''
    uses_quick_tunnel = not effective_public_url or is_quick_tunnel_url(effective_public_url)
    if uses_quick_tunnel and local_port:
        _set(detail='正在核验或开启本机公网回连隧道…')
        tunnel = CALLBACK_TUNNEL.ensure(local_port)
        new_url = tunnel['url']
        url_changed = new_url != effective_public_url
        effective_public_url = new_url
        if url_changed:
            patch = {'public_url': effective_public_url}
            if not os.environ.get('KOMA_NTFY'):
                patch['ntfy'] = CFG['ntfy']
            ENGINE_SETUP.save_state(patch)
            _set(detail='公网回连隧道已就绪，正在生成自动开机 Notebook…')
            _rebuild_kaggle_batch_for(effective_public_url)
            return
    if effective_public_url:
        batch_dir = pathlib.Path(CFG['batch_dir'])
        meta_path = batch_dir / 'kernel-metadata.json'
        nb_path = batch_dir / 'koma_batch.ipynb'
        rebuild = not (meta_path.is_file() and nb_path.is_file())
        if not rebuild:
            try:
                meta = json.loads(meta_path.read_text(encoding='utf-8'))
                nb_text = nb_path.read_text(encoding='utf-8')
                rebuild = meta.get('id') != CFG['kernel'] or effective_public_url.rstrip('/') not in nb_text
            except (OSError, ValueError):
                rebuild = True
        if rebuild:
            _set(detail='正在生成 Kaggle 自动开机 Notebook…')
            _rebuild_kaggle_batch_for(effective_public_url)


@app.on_event('shutdown')
def _shutdown_callback_tunnel():
    CALLBACK_TUNNEL.stop()


@app.get('/api/engine-setup')
def api_engine_setup_get():
    return _engine_setup_snapshot()


def _connect_amd_managed_node(receipt: dict) -> dict:
    existing_nodes = [n for n in STUDIO.store.listing('nodes') if n.get('provider') == 'amd' and not n.get('managed')]
    target_id = existing_nodes[0]['id'] if existing_nodes else None
    caps = list(receipt.get('capabilities') or ['llm'])
    payload = {
        'name': receipt.get('name') or (existing_nodes[0]['name'] if existing_nodes else 'AMD Radeon Cloud'),
        'provider': 'amd',
        'instance_type': 'gpu',
        'managed': False,
        'url': str(receipt['url']).rstrip('/'),
        'api_key': str(receipt['api_key']),
        'capabilities': caps,
        'deploy_profile': receipt.get('deploy_profile') or ('llm-only' if caps == ['llm'] else 'image-lite'),
        'vram_gb': float(receipt.get('vram_gb') or 48.0),
        'max_concurrency': int(receipt.get('max_concurrency') or (8 if 'llm' in caps else 1)),
        'enabled': True,
    }
    item = STUDIO.store.upsert('nodes', payload, target_id)
    for attempt in range(4):
        try:
            probed = STUDIO.health_node(item)
            if isinstance(probed, dict) and probed.get('item'):
                item = probed['item']
            if isinstance(probed, dict) and probed.get('ok'):
                break
        except Exception:
            pass
        if attempt < 3:
            time.sleep(1.5)
    return item


def _disconnect_amd_managed_node(node_id: str) -> None:
    node = STUDIO.store.get('nodes', node_id)
    if not node:
        return
    try:
        STUDIO.health_node(node)
    except Exception:
        pass


@app.get('/api/amd-managed/status')
async def api_amd_managed_status(refresh: int = 0):
    try:
        data = await asyncio.to_thread(AMD_MANAGED.get_status, bool(refresh))
        return JSONResponse(data, headers={'Cache-Control': 'no-store'})
    except AmdManagedError as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status, headers={'Cache-Control': 'no-store'})


@app.get('/api/amd-managed/catalog')
async def api_amd_managed_catalog(refresh: int = 0):
    try:
        data = await asyncio.to_thread(AMD_MANAGED.get_catalog, bool(refresh))
        return JSONResponse({'ok': True, **data}, headers={'Cache-Control': 'no-store'})
    except AmdManagedError as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status, headers={'Cache-Control': 'no-store'})


@app.post('/api/amd-managed/install-cli')
async def api_amd_managed_install_cli(req: Request):
    try:
        _verify_same_origin(req)
        data = await asyncio.to_thread(AMD_MANAGED.install_cli)
        return JSONResponse(data, headers={'Cache-Control': 'no-store'})
    except (EngineSetupError, AmdManagedError) as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status, headers={'Cache-Control': 'no-store'})


@app.post('/api/amd-managed/login/start')
async def api_amd_managed_login_start(req: Request):
    try:
        _verify_same_origin(req)
        body = await _read_json(req)
        data = await asyncio.to_thread(AMD_MANAGED.start_login, str(body.get('site') or 'china'))
        return JSONResponse(data, headers={'Cache-Control': 'no-store'})
    except (EngineSetupError, AmdManagedError) as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status, headers={'Cache-Control': 'no-store'})


@app.post('/api/amd-managed/logout')
async def api_amd_managed_logout(req: Request):
    try:
        _verify_same_origin(req)
        data = await asyncio.to_thread(AMD_MANAGED.logout)
        return JSONResponse(data, headers={'Cache-Control': 'no-store'})
    except (EngineSetupError, AmdManagedError) as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status, headers={'Cache-Control': 'no-store'})


@app.post('/api/amd-managed/ssh-key')
async def api_amd_managed_ssh_key(req: Request):
    try:
        _verify_same_origin(req)
        data = await asyncio.to_thread(AMD_MANAGED.ensure_ssh_key)
        return JSONResponse(data, headers={'Cache-Control': 'no-store'})
    except (EngineSetupError, AmdManagedError) as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status, headers={'Cache-Control': 'no-store'})


@app.post('/api/amd-managed/ssh-key/import')
async def api_amd_managed_ssh_key_import(req: Request):
    try:
        _verify_same_origin(req)
        body = await _read_json(req)
        data = await asyncio.to_thread(AMD_MANAGED.import_ssh_key, str(body.get('private_key') or ''))
        return JSONResponse(data, headers={'Cache-Control': 'no-store'})
    except (EngineSetupError, AmdManagedError) as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status, headers={'Cache-Control': 'no-store'})


@app.post('/api/amd-managed/config')
async def api_amd_managed_config(req: Request):
    try:
        _verify_same_origin(req)
        body = await _read_json(req)
        cfg = await asyncio.to_thread(AMD_MANAGED.save_config, body)
        return JSONResponse({'ok': True, 'config': cfg}, headers={'Cache-Control': 'no-store'})
    except (EngineSetupError, AmdManagedError) as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status, headers={'Cache-Control': 'no-store'})


@app.post('/api/amd-managed/deploy')
async def api_amd_managed_deploy(req: Request):
    try:
        _verify_same_origin(req)
        body = await _read_json(req)
        data = await asyncio.to_thread(AMD_MANAGED.start_deploy, body, _connect_amd_managed_node)
        return JSONResponse(data, headers={'Cache-Control': 'no-store'})
    except (EngineSetupError, AmdManagedError) as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status, headers={'Cache-Control': 'no-store'})


@app.post('/api/amd-managed/cancel')
async def api_amd_managed_cancel(req: Request):
    try:
        _verify_same_origin(req)
        data = await asyncio.to_thread(AMD_MANAGED.cancel_deploy)
        return JSONResponse(data, headers={'Cache-Control': 'no-store'})
    except (EngineSetupError, AmdManagedError) as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status, headers={'Cache-Control': 'no-store'})


@app.post('/api/amd-managed/destroy')
async def api_amd_managed_destroy(req: Request):
    try:
        _verify_same_origin(req)
        data = await asyncio.to_thread(AMD_MANAGED.destroy_instance, _disconnect_amd_managed_node)
        return JSONResponse(data, headers={'Cache-Control': 'no-store'})
    except (EngineSetupError, AmdManagedError) as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status, headers={'Cache-Control': 'no-store'})


@app.post('/api/engine-setup/callback-tunnel')
async def api_engine_setup_callback_tunnel(req: Request):
    try:
        _verify_same_origin(req)
        if not _is_single_panel_editable():
            raise EngineSetupError(409, '当前为多平台托管配置，请通过公网域名配置回连地址')
        body = await _read_json(req)
        action = str(body.get('action') or 'start').strip().lower()
        if action not in ('start', 'stop'):
            raise EngineSetupError(400, 'action 仅支持 start 或 stop')
        batch_rebuilt = False
        if action == 'stop':
            result = await asyncio.to_thread(CALLBACK_TUNNEL.stop)
            stopped_url = result.get('stopped_url') or ''
            saved = ENGINE_SETUP.load_state()
            if stopped_url and saved.get('public_url') == stopped_url:
                ENGINE_SETUP.save_state({'public_url': ''})
            return JSONResponse({
                'ok': True,
                'tunnel': CALLBACK_TUNNEL.status(),
                'batch_rebuilt': False,
                'status': api_status(),
                'setup': _engine_setup_snapshot(editable=True),
            }, headers={'Cache-Control': 'no-store'})
        port = _request_local_port(req)
        tunnel = await asyncio.to_thread(CALLBACK_TUNNEL.ensure, port)
        pub = validate_public_url(tunnel['url'])
        patch = {'public_url': pub}
        if not os.environ.get('KOMA_NTFY') and CFG.get('kernel'):
            patch['ntfy'] = CFG['ntfy']
        ENGINE_SETUP.save_state(patch)
        if ENGINE_SETUP.has_kaggle_credentials(CFG.get('kaggle_cfg')) and CFG.get('kernel'):
            batch_rebuilt = await asyncio.to_thread(_rebuild_kaggle_batch_for, pub)
        log.info('本地 Kaggle 回连隧道已就绪：%s (batch_rebuilt=%s)', pub, batch_rebuilt)
        return JSONResponse({
            'ok': True,
            'tunnel': tunnel,
            'batch_rebuilt': batch_rebuilt,
            'status': api_status(),
            'setup': _engine_setup_snapshot(editable=True),
        }, headers={'Cache-Control': 'no-store'})
    except EngineSetupError as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status)
    except CallbackTunnelError as exc:
        return JSONResponse({'ok': False, 'error': str(exc)}, status_code=503)


@app.post('/api/engine-setup/provider')
async def api_engine_setup_switch_provider(req: Request):
    global COLAB_CONTROL
    try:
        _verify_same_origin(req)
        if not _is_single_panel_editable():
            raise EngineSetupError(409, '当前为双平台独立部署模式，请通过顶部平台链接直接切换')
        body = await _read_json(req)
        provider = str(body.get('provider') or '').strip().lower()
        if provider not in _ENGINE_PROVIDERS:
            raise EngineSetupError(400, '不支持的 GPU 平台，仅支持 kaggle 或 colab')
        with LOCK:
            current = CFG.get('runtime_provider', 'kaggle')
            cur_phase = STATE.get('phase', 'checking')
            active_managed = (current == 'kaggle' or COLAB_CONTROL is not None)
            if provider != current and active_managed and (PUSH_RUNNING or cur_phase in ('booting', 'deploying', 'ready', 'stopping')):
                raise EngineSetupError(409, f'当前 {current.upper()} 引擎处于「{cur_phase}」状态，请先关机后再切换平台')
            CFG['runtime_provider'] = provider
            STATE.update(
                phase='checking',
                kaggle='COLAB' if provider == 'colab' else 'UNKNOWN',
                url=CFG.get('force_url') or None,
                detail='正在切换至 Colab 引擎…' if provider == 'colab' else '正在切换至 Kaggle 引擎…',
                last_error='',
                kaggle_failures=0,
                since=time.time(),
            )
            STATE['kaggle_epoch'] = STATE.get('kaggle_epoch', 0) + 1
        ENGINE_SETUP.save_state({'runtime_provider': provider})
        if provider == 'colab':
            _activate_colab_control()
            await asyncio.to_thread(poll_colab)
        log.info('已切换当前 GPU 引擎平台：%s', provider)
        return {
            'ok': True,
            'status': api_status(),
            'setup': _engine_setup_snapshot(editable=True),
        }
    except EngineSetupError as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status)


@app.put('/api/engine-setup')
async def api_engine_setup_put(req: Request):
    global COLAB_CONTROL
    try:
        _verify_same_origin(req)
        if not _is_single_panel_editable():
            raise EngineSetupError(409, '当前为多平台托管配置，请通过 server.json 或启动环境变量管理凭据')
        body = await _read_json(req)
        saved_patch: dict = {}
        warnings: list[str] = []
        batch_rebuilt = False
        kaggle_credentials_changed = False

        if 'runtime_provider' in body and body['runtime_provider'] is not None:
            provider = str(body['runtime_provider']).strip().lower()
            if provider not in _ENGINE_PROVIDERS:
                raise EngineSetupError(400, 'runtime_provider 仅支持 kaggle 或 colab')
            CFG['runtime_provider'] = provider
            saved_patch['runtime_provider'] = provider

        kaggle_import = None
        if body.get('clear_kaggle_creds') is True:
            ENGINE_SETUP.clear_kaggle_credentials()
            kaggle_credentials_changed = True
        elif body.get('kaggle_json') is not None and str(body.get('kaggle_json')).strip():
            kaggle_import = body['kaggle_json']
        elif body.get('kaggle_username') or body.get('kaggle_key'):
            kaggle_import = {
                'username': body.get('kaggle_username', ''),
                'key': body.get('kaggle_key', ''),
            }

        if kaggle_import is not None:
            vals = validate_kaggle_credentials(kaggle_import)
            target = ENGINE_SETUP.save_kaggle_credentials(vals)
            kaggle_credentials_changed = True
            CFG['kaggle_cfg'] = str(target.parent)
            current = CFG.get('kernel') or ''
            legacy_default = current.endswith('/moss-anime-api2') and current.split('/')[0] != vals['username']
            if not body.get('kernel') and (current in ('', 'your-username/koma-studio') or legacy_default):
                CFG['kernel'] = f"{vals['username']}/koma-studio"
                saved_patch['kernel'] = CFG['kernel']

        if 'kernel' in body and body['kernel'] is not None and str(body['kernel']).strip():
            kernel = validate_slug(body['kernel'], 'Kaggle Kernel')
            CFG['kernel'] = kernel
            saved_patch['kernel'] = kernel

        if 'model_dataset' in body and body['model_dataset'] is not None and str(body['model_dataset']).strip():
            dataset = (_DEFAULT_MODEL_DATASET if body['model_dataset'] == _DEFAULT_MODEL_DATASET
                       else validate_slug(body['model_dataset'], '模型数据集'))
            saved_patch['model_dataset'] = dataset
            if (COLAB_CONTROL is not None and STATE.get('phase') in ('off', 'error', 'checking')
                    and dataset != os.environ.get('KOMA_COLAB_MODEL_DATASET')):
                _reset_colab_control()

        if 'public_url' in body and body['public_url'] is not None:
            pub = validate_public_url(body['public_url'])
            saved_patch['public_url'] = pub

        if 'force_url' in body and body['force_url'] is not None:
            furl = validate_force_url(body['force_url'])
            CFG['force_url'] = furl
            saved_patch['force_url'] = furl

        if 'colab_accelerator' in body and body['colab_accelerator'] is not None:
            accel = str(body['colab_accelerator']).strip().upper()
            if accel not in _ENGINE_ACCELERATORS:
                raise EngineSetupError(400, 'Colab 加速卡仅支持 T4 / L4 / A100 / H100 / G4 / V100')
            saved_patch['colab_accelerator'] = accel
            if accel:
                os.environ['KOMA_COLAB_ACCELERATOR'] = accel
            if COLAB_CONTROL is not None and STATE.get('phase') in ('off', 'error', 'checking'):
                _reset_colab_control()

        if 'colab_high_ram' in body and body['colab_high_ram'] is not None:
            if not isinstance(body['colab_high_ram'], bool):
                raise EngineSetupError(400, 'colab_high_ram 必须是布尔值')
            saved_patch['colab_high_ram'] = body['colab_high_ram']
            os.environ['KOMA_COLAB_HIGH_RAM'] = '1' if body['colab_high_ram'] else '0'
            if COLAB_CONTROL is not None and STATE.get('phase') in ('off', 'error', 'checking'):
                _reset_colab_control()

        if 'colab_auto_queue' in body and body['colab_auto_queue'] is not None:
            if not isinstance(body['colab_auto_queue'], bool):
                raise EngineSetupError(400, 'colab_auto_queue 必须是布尔值')
            saved_patch['colab_auto_queue'] = body['colab_auto_queue']
            os.environ['KOMA_COLAB_AUTO_QUEUE'] = '1' if body['colab_auto_queue'] else '0'
            if COLAB_CONTROL is not None and STATE.get('phase') in ('off', 'error', 'checking'):
                _reset_colab_control()

        if 'colab_min_vram_gb' in body and body['colab_min_vram_gb'] is not None:
            min_vram = validate_min_vram_gb(body['colab_min_vram_gb'])
            saved_patch['colab_min_vram_gb'] = min_vram
            os.environ['KOMA_COLAB_MIN_VRAM_GB'] = str(min_vram)
            if COLAB_CONTROL is not None and STATE.get('phase') in ('off', 'error', 'checking'):
                _reset_colab_control()

        if 'colab_dual_port' in body and body['colab_dual_port'] is not None:
            if not isinstance(body['colab_dual_port'], bool):
                raise EngineSetupError(400, 'colab_dual_port 必须是布尔值')
            saved_patch['colab_dual_port'] = body['colab_dual_port']
            os.environ['KOMA_DUAL_PORT'] = '1' if body['colab_dual_port'] else '0'
            if COLAB_CONTROL is not None and STATE.get('phase') in ('off', 'error', 'checking'):
                _reset_colab_control()

        if 'colab_skip_default_models' in body and body['colab_skip_default_models'] is not None:
            if not isinstance(body['colab_skip_default_models'], bool):
                raise EngineSetupError(400, 'colab_skip_default_models 必须是布尔值')
            saved_patch['colab_skip_default_models'] = body['colab_skip_default_models']
            os.environ['KOMA_COLAB_SKIP_DEFAULT_MODELS'] = '1' if body['colab_skip_default_models'] else '0'
            if body['colab_skip_default_models']:
                os.environ['KOMA_DEPLOY_PROFILE'] = 'on-demand'
            else:
                ds = saved_patch.get('model_dataset') or os.environ.get('KOMA_COLAB_MODEL_DATASET') or _DEFAULT_MODEL_DATASET
                os.environ['KOMA_DEPLOY_PROFILE'] = 'image-lite' if ds == _DEFAULT_MODEL_DATASET else 'hybrid'
            if COLAB_CONTROL is not None and STATE.get('phase') in ('off', 'error', 'checking'):
                _reset_colab_control()

        if body.get('clear_colab_creds') is True:
            _ensure_colab_idle_for_account_change()
            ENGINE_SETUP.clear_colab_credentials()
            gac = os.environ.get('GOOGLE_APPLICATION_CREDENTIALS', '')
            if gac and pathlib.Path(gac).resolve().is_relative_to(ENGINE_SETUP.creds_dir.resolve()):
                os.environ.pop('GOOGLE_APPLICATION_CREDENTIALS', None)
            _reset_colab_control()
        elif body.get('colab_json') is not None and str(body.get('colab_json')).strip():
            _ensure_colab_idle_for_account_change()
            cvals = validate_colab_credentials(body['colab_json'])
            clabel = validate_account_label(body.get('colab_label'), fallback='') if body.get('colab_label') is not None else ''
            ENGINE_SETUP.save_colab_credentials(cvals, label=clabel)
            _reset_colab_control()  # Force re-activation with fresh credentials.

        if not os.environ.get('KOMA_NTFY') and CFG.get('kernel'):
            saved_patch['ntfy'] = CFG['ntfy']
        state_after = ENGINE_SETUP.save_state(saved_patch) if saved_patch else ENGINE_SETUP.load_state()

        # Rebuild Kaggle batch notebook automatically when credentials + kernel + public URL are ready.
        effective_public_url = state_after.get('public_url') or os.environ.get('KOMA_PUBLIC_URL') or ''
        effective_dataset = state_after.get('model_dataset') or os.environ.get('KOMA_MODEL_DATASET') or _DEFAULT_MODEL_DATASET
        if ENGINE_SETUP.has_kaggle_credentials(CFG.get('kaggle_cfg')) and CFG.get('kernel'):
            if effective_public_url:
                await asyncio.to_thread(
                    ENGINE_SETUP.rebuild_kaggle_batch,
                    pathlib.Path(__file__).resolve().parents[1],
                    pathlib.Path(CFG['batch_dir']),
                    kernel=CFG['kernel'],
                    model_dataset=effective_dataset,
                    public_url=effective_public_url,
                    ntfy=CFG['ntfy'],
                )
                batch_rebuilt = True
            else:
                warnings.append('已保存 Kaggle 凭据；未填公网回连地址，点击「启动 Kaggle 并部署」时将自动开启临时回连隧道')

        if (kaggle_credentials_changed and effective_dataset != _DEFAULT_MODEL_DATASET
                and COLAB_CONTROL is not None and STATE.get('phase') in ('off', 'error', 'checking')):
            _reset_colab_control()
        if ENGINE_SETUP.google_json_path() is not None:
            activated = _activate_colab_control()
            if not activated:
                warnings.append('已保存 Colab 凭据，但未检测到 google-colab-cli（请运行 pip install google-colab-cli==0.8.0）')

        with LOCK:
            STATE.update(
                phase='checking',
                url=CFG.get('force_url') or None,
                last_error='',
                kaggle_failures=0,
                since=time.time(),
            )
            STATE['kaggle_epoch'] = STATE.get('kaggle_epoch', 0) + 1
        if CFG.get('runtime_provider') == 'colab':
            await asyncio.to_thread(poll_colab)

        log.info('已更新单面板引擎配置：provider=%s batch_rebuilt=%s', CFG.get('runtime_provider'), batch_rebuilt)
        return {
            'ok': True,
            'batch_rebuilt': batch_rebuilt,
            'warnings': warnings,
            'status': api_status(),
            'setup': _engine_setup_snapshot(editable=True),
        }
    except EngineSetupError as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status)
    except OSError:
        return JSONResponse({'ok': False, 'error': '引擎配置写入失败，请检查数据目录权限'}, status_code=503)


@app.get('/api/colab-oauth/status')
def api_colab_oauth_status():
    avail, source = probe_oauth_client_availability()
    return JSONResponse(
        {
            'oauth_client_available': avail,
            'client_source': source,
            'configured': ENGINE_SETUP.google_json_path() is not None,
            'editable': _is_single_panel_editable(),
        },
        headers={'Cache-Control': 'no-store'},
    )


@app.post('/api/colab-oauth/start')
async def api_colab_oauth_start(req: Request):
    try:
        _verify_same_origin(req)
        raw = await req.body()
        body = {}
        if raw and raw.strip():
            try:
                parsed = json.loads(raw)
            except (ValueError, UnicodeError):
                return JSONResponse({'ok': False, 'error': '请求体必须是合法 JSON 对象'}, status_code=422)
            if not isinstance(parsed, dict):
                return JSONResponse({'ok': False, 'error': '请求体必须是 JSON 对象'}, status_code=422)
            body = parsed
        started = await asyncio.to_thread(
            COLAB_OAUTH_FLOWS.start,
            body.get('client_config'),
            include_drive_readonly=bool(body.get('drive_readonly')),
        )
        return JSONResponse({'ok': True, **started}, headers={'Cache-Control': 'no-store'})
    except (EngineSetupError, ColabOAuthError) as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status)


@app.post('/api/colab-oauth/exchange')
async def api_colab_oauth_exchange(req: Request):
    global COLAB_CONTROL
    try:
        _verify_same_origin(req)
        body = await _read_json(req)
        flow_id = body.get('flow_id')
        code = body.get('code')
        save_flag = body.get('save', True) is not False
        return_creds = body.get('return_credentials') is True
        label = validate_account_label(body.get('label'), fallback='') if body.get('label') is not None else ''

        credentials, email = await asyncio.to_thread(COLAB_OAUTH_FLOWS.exchange_with_profile, flow_id, code)
        saved = False
        account_info = None
        warnings: list[str] = []
        if save_flag and _is_single_panel_editable():
            activate = body.get('activate', True) is not False
            if activate:
                _ensure_colab_idle_for_account_change()
            upsert_res = ENGINE_SETUP.upsert_colab_account(
                credentials,
                label=label,
                email=email,
                activate=activate,
            )
            account_info = upsert_res['account']
            saved = True
            if activate:
                _reset_colab_control()
                activated = _activate_colab_control()
                if not activated:
                    warnings.append('已保存 Colab OAuth 凭据，但未检测到 google-colab-cli（可下载便携凭据用于 VPS / Cloudflare）')
                if CFG.get('runtime_provider') == 'colab':
                    await asyncio.to_thread(poll_colab)
            log.info('已通过网页 OAuth2 PKCE 完成 Colab 凭据授权并保存')
        else:
            log.info('已通过网页 OAuth2 PKCE 生成便携 Colab 凭据（未覆盖当前运行配置）')

        payload: dict = {
            'ok': True,
            'saved': saved,
            'account': account_info,
            'warnings': warnings,
            'status': api_status(),
            'setup': ENGINE_SETUP.public_snapshot(CFG, colab_control=COLAB_CONTROL, editable=_is_single_panel_editable()),
        }
        if return_creds:
            payload['credentials'] = credentials
        return JSONResponse(payload, headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})
    except (EngineSetupError, ColabOAuthError) as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status)
    except OSError:
        return JSONResponse({'ok': False, 'error': 'Colab 凭据保存失败，请检查数据目录权限'}, status_code=503)


@app.post('/api/colab-oauth/export')
async def api_colab_oauth_export(req: Request):
    try:
        _verify_same_origin(req)
        ip = _client_ip(req)
        wait = _login_locked_for(ip)
        if wait:
            return JSONResponse({'ok': False, 'error': f'密码尝试次数过多，请 {wait} 秒后再试'}, status_code=429)
        body = await _read_json(req)
        password = body.get('password')
        if not _verify_panel_password(password):
            _login_failed(ip)
            return JSONResponse({'ok': False, 'error': '面板密码不正确，拒绝导出凭据'}, status_code=403)
        _login_ok(ip)
        account_id = body.get('account_id')
        creds = ENGINE_SETUP.get_colab_account_credentials(account_id=str(account_id).strip() if account_id else None)
        if creds is None:
            return JSONResponse({'ok': False, 'error': '当前尚未配置 Colab OAuth 凭据，请先完成授权'}, status_code=404)
        log.info('已通过密码复验导出便携 Colab 凭据：%s', ip)
        return Response(
            json.dumps(creds, ensure_ascii=False, indent=2).encode('utf-8'),
            media_type='application/json',
            headers={
                'Content-Disposition': 'attachment; filename="colab-credentials.json"',
                'Cache-Control': 'no-store',
                'X-Content-Type-Options': 'nosniff',
            },
        )
    except (EngineSetupError, ColabOAuthError) as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status)
    except OSError:
        return JSONResponse({'ok': False, 'error': '无法读取已保存的 Colab 凭据文件'}, status_code=503)


@app.get('/api/colab-accounts')
def api_colab_accounts_list():
    data = ENGINE_SETUP.list_colab_accounts()
    return JSONResponse({'ok': True, **data}, headers={'Cache-Control': 'no-store'})


@app.post('/api/colab-accounts')
async def api_colab_accounts_add(req: Request):
    try:
        _verify_same_origin(req)
        if not _is_single_panel_editable():
            raise EngineSetupError(409, '当前为多平台托管配置，请通过环境变量管理凭据')
        body = await _read_json(req)
        creds = validate_colab_credentials(body.get('credentials') or body.get('colab_json'))
        label = validate_account_label(body.get('label'), fallback='') if body.get('label') is not None else ''
        email = str(body.get('email') or '').strip()[:160]
        activate = body.get('activate', True) is not False
        if activate:
            _ensure_colab_idle_for_account_change()
        res = ENGINE_SETUP.upsert_colab_account(creds, label=label, email=email, activate=activate)
        if activate:
            _reset_colab_control()
            _activate_colab_control()
            if CFG.get('runtime_provider') == 'colab':
                await asyncio.to_thread(poll_colab)
        return JSONResponse(
            {
                'ok': True,
                **res,
                'status': api_status(),
                'setup': ENGINE_SETUP.public_snapshot(CFG, colab_control=COLAB_CONTROL, editable=True),
            },
            headers={'Cache-Control': 'no-store'},
        )
    except EngineSetupError as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status)


@app.post('/api/colab-accounts/{account_id}/activate')
async def api_colab_accounts_activate(account_id: str, req: Request):
    try:
        _verify_same_origin(req)
        if not _is_single_panel_editable():
            raise EngineSetupError(409, '当前为多平台托管配置，无法在线切换 Colab 账号')
        _ensure_colab_idle_for_account_change()
        res = ENGINE_SETUP.activate_colab_account(account_id)
        _reset_colab_control()
        _activate_colab_control()
        if CFG.get('runtime_provider') == 'colab':
            await asyncio.to_thread(poll_colab)
        log.info('已切换当前 Colab 账号：%s', account_id)
        return JSONResponse(
            {
                'ok': True,
                **res,
                'status': api_status(),
                'setup': ENGINE_SETUP.public_snapshot(CFG, colab_control=COLAB_CONTROL, editable=True),
            },
            headers={'Cache-Control': 'no-store'},
        )
    except EngineSetupError as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status)


@app.patch('/api/colab-accounts/{account_id}')
async def api_colab_accounts_rename(account_id: str, req: Request):
    try:
        _verify_same_origin(req)
        if not _is_single_panel_editable():
            raise EngineSetupError(409, '当前为多平台托管配置，无法在线修改账号备注')
        body = await _read_json(req)
        res = ENGINE_SETUP.rename_colab_account(account_id, body.get('label', ''))
        return JSONResponse(
            {
                'ok': True,
                **res,
                'setup': ENGINE_SETUP.public_snapshot(CFG, colab_control=COLAB_CONTROL, editable=True),
            },
            headers={'Cache-Control': 'no-store'},
        )
    except EngineSetupError as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status)


@app.delete('/api/colab-accounts/{account_id}')
async def api_colab_accounts_delete(account_id: str, req: Request):
    try:
        _verify_same_origin(req)
        if not _is_single_panel_editable():
            raise EngineSetupError(409, '当前为多平台托管配置，无法在线删除 Colab 账号')
        vault_before = ENGINE_SETUP.list_colab_accounts()
        STUDIO.nodes.guard_account_delete(account_id)
        if vault_before['active_id'] == account_id:
            _ensure_colab_idle_for_account_change()
        res = ENGINE_SETUP.delete_colab_account(account_id)
        if vault_before['active_id'] == account_id:
            if not res['active_id']:
                gac = os.environ.get('GOOGLE_APPLICATION_CREDENTIALS', '')
                if gac and pathlib.Path(gac).resolve().is_relative_to(ENGINE_SETUP.creds_dir.resolve()):
                    os.environ.pop('GOOGLE_APPLICATION_CREDENTIALS', None)
            _reset_colab_control()
            if res['active_id']:
                _activate_colab_control()
            if CFG.get('runtime_provider') == 'colab':
                await asyncio.to_thread(poll_colab)
        log.info('已删除 Colab 账号：%s', account_id)
        return JSONResponse(
            {
                'ok': True,
                **res,
                'status': api_status(),
                'setup': ENGINE_SETUP.public_snapshot(CFG, colab_control=COLAB_CONTROL, editable=True),
            },
            headers={'Cache-Control': 'no-store'},
        )
    except (EngineSetupError, StudioError) as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status)


@app.get('/api/power-state')
def api_power_state(challenge: str, kernel: str):
    # Public challenge-response contains no bearer key. A fresh signed response
    # lets the notebook verify shutdown before the gateway/tunnel even exists.
    if kernel != CFG['kernel']:
        raise HTTPException(404, 'unknown kernel')
    try:
        return JSONResponse(power_proof(challenge, kernel, POWER.snapshot()['desired'], GATEWAY_KEY),
                            headers={'Cache-Control': 'no-store'})
    except ValueError:
        raise HTTPException(422, 'invalid challenge') from None


@app.get('/api/power-policy')
def api_power_policy(challenge: str, kernel: str):
    if kernel != CFG['kernel']:
        raise HTTPException(404, 'unknown kernel')
    try:
        return JSONResponse(policy_proof(challenge, kernel, POWER.snapshot(), GATEWAY_KEY), headers={'Cache-Control': 'no-store'})
    except ValueError:
        raise HTTPException(422, 'invalid challenge') from None


@app.post('/api/bootstrap-key')
async def api_bootstrap_key(req: Request):
    body = await _read_json(req)
    ticket = body.get('ticket')
    if not isinstance(ticket, str) or not re.fullmatch('[a-f0-9]{64}', ticket):
        raise HTTPException(403, 'invalid startup credential')
    with LOCK:
        policy = POWER.snapshot()
        expected = policy.get('bootstrap_hash', '')
        if (body.get('kernel') != CFG['kernel'] or policy['desired'] != 'on' or
                PUSH_CANCEL.is_set() or time.time() >= policy.get('bootstrap_expires', 0) or
                not expected or not hmac.compare_digest(hashlib.sha256(ticket.encode()).hexdigest(), expected)):
            raise HTTPException(403, 'invalid startup credential')
        POWER.update(bootstrap_hash='', bootstrap_expires=0.0)
    return JSONResponse({'key': GATEWAY_KEY}, headers={'Cache-Control': 'no-store'})


@app.get('/api/power-settings')
def power_settings():
    state = POWER.snapshot()
    if _direct_runtime():
        state.update(auto_start=False, idle_minutes=0)
    with LOCK:
        info = STATE.get('activity')
        phase = STATE['phase']
        kaggle = STATE.get('kaggle')
        url = STATE.get('url')
    if not info or info.get('instance_url') != url or time.time() - info.get('checked_at', 0) > 15:
        info = None
    return {'settings': {k: state[k] for k in ('idle_minutes', 'auto_start', 'startup_minutes', 'max_runtime_minutes')},
            'runtime_provider': CFG.get('runtime_provider', 'kaggle'),
            'runtime_managed': _runtime_managed(),
            'runtime_url': CFG.get('runtime_url', ''),
            'activity': info, 'phase': phase, 'kaggle': kaggle, 'stop_reason': state.get('stop_reason'),
            'boot_at': state.get('boot_at'),
            # A local reset also sets confirmed_at so the next start can proceed.
            # It is not proof that the provider released the previous GPU.
            'confirmed': bool(phase == 'off' and state.get('desired') == 'off'
                              and state.get('confirmed_at') and state.get('stop_reason') != '手动确认关机'),
            'confirmed_at': state.get('confirmed_at'), 'startup': STATE.get('startup', {})}


@app.post('/api/power-settings')
async def save_power_settings(request: Request):
    if _direct_runtime():
        raise HTTPException(409, '请在运行实例的平台管理电源')
    if CFG.get('runtime_provider') == 'colab' and not COLAB_CONTROL:
        raise HTTPException(409, 'Colab 会话由 Colab 管理，请在那里设置或断开运行时')
    try:
        values = validate_policy(await _read_json(request))
        POWER.update(**values)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return power_settings()


@app.get('/power_controls.js')
def power_controls_script():
    return Response((BASE / 'power_controls.js').read_bytes(), media_type='text/javascript', headers={'Cache-Control':'no-cache'})


@app.get('/runtime_switch.js')
def runtime_switch_script():
    return Response((BASE / 'runtime_switch.js').read_bytes(), media_type='text/javascript', headers={'Cache-Control':'no-cache'})


@app.get('/artist_library.js')
@app.get('/workflow_install.js')
@app.get('/studio-app.js')
@app.get('/studio-app.css')
@app.get('/manifest.webmanifest')
def extra_studio_script(request: Request):
    name = request.url.path.rsplit('/', 1)[-1]
    path = BASE / name
    if not path.is_file():
        return Response('前端资源未构建，请先运行 npm --prefix web run build', status_code=503)
    media_type = 'text/css' if name.endswith('.css') else ('application/manifest+json' if name.endswith('.webmanifest') else 'text/javascript')
    return Response(path.read_bytes(), media_type=media_type, headers={'Cache-Control': 'no-cache', 'X-Content-Type-Options': 'nosniff'})


@app.api_route('/api/artist-library', methods=['GET', 'PUT'])
async def artist_library_route(request: Request):
    if request.method == 'GET':
        return await asyncio.to_thread(ARTIST_LIBRARY.snapshot)
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MAX_BYTES:
            return JSONResponse({'error': '画师串库不能超过 2 MB'}, status_code=413)
    try:
        body = json.loads(raw)
        if not isinstance(body, dict):
            raise ValueError('请求必须是 JSON 对象')
        return await asyncio.to_thread(ARTIST_LIBRARY.save, body.get('entries'), body.get('revision'))
    except ArtistLibraryConflict as exc:
        return JSONResponse({'error': str(exc)}, status_code=409)
    except (ValueError, TypeError) as exc:
        return JSONResponse({'error': str(exc)}, status_code=400)


@app.get("/api/prompt-library")
def prompt_library(request: Request):
    """Bundled offline prompt packs; licensing and source links travel with the catalog."""
    path = BASE / "prompt_catalog.json"
    if not path.is_file():
        return JSONResponse({"error": "未部署 prompt_catalog.json，请更新控制台数据文件"}, status_code=503)
    body = path.read_bytes()
    if "gzip" in request.headers.get("accept-encoding", ""):
        return Response(gzip.compress(body), media_type="application/json", headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
    return Response(body, media_type="application/json", headers={"Vary": "Accept-Encoding"})


@app.get("/prompt-library.js")
def prompt_library_script():
    path = BASE / "prompt_library.js"
    if not path.is_file():
        return Response("提示词库脚本未部署", status_code=503)
    return Response(path.read_bytes(), media_type="text/javascript")


@app.get('/progress.js')
def progress_script():
    path = BASE / 'progress.js'
    if not path.is_file():
        return Response('实时进度脚本未部署，请更新 progress.js', status_code=503)
    return Response(path.read_bytes(), media_type='text/javascript',
                    headers={'Cache-Control': 'private, max-age=300', 'X-Content-Type-Options': 'nosniff'})


@app.get("/studio.css")
@app.get("/studio.js")
@app.get("/wallpapers/{name}")
def appearance_asset(request: Request):
    asset = APPEARANCE_ASSETS.get(request.url.path)
    if not asset:
        raise HTTPException(404, "外观资源不存在")
    filename, media_type = asset
    path = BASE / filename
    if not path.is_file():
        return Response("外观资源未部署，请更新 panel/ 下的前端文件", status_code=503)
    return Response(path.read_bytes(), media_type=media_type,
                    headers={"Cache-Control": "public, max-age=300", "X-Content-Type-Options": "nosniff"})


@app.get("/healthz")
def healthz():
    return {"ok": True, "version": PANEL_VERSION}


@app.get("/favicon.ico")
def favicon():
    return Response(status_code=204)


_COMFY_HOP_HEADERS = frozenset({
    "host", "authorization", "cookie", "connection", "keep-alive", "proxy-authenticate",
    "proxy-authorization", "te", "trailers", "transfer-encoding", "upgrade", "content-length",
})


def _validate_comfy_proxy_path(path: str) -> str:
    cleaned = (path or "").lstrip("/")
    if "\\" in cleaned or any(ord(c) < 32 or ord(c) == 127 for c in cleaned):
        raise HTTPException(400, "无效的 ComfyUI 代理路径")
    if any(seg == ".." for seg in cleaned.split("/")):
        raise HTTPException(400, "无效的 ComfyUI 代理路径")
    return cleaned


@app.get("/comfy")
async def comfy_proxy_redirect(req: Request):
    if not _session_valid(req):
        return RedirectResponse(url=(BASE_PATH + "/login") if BASE_PATH else "/login", status_code=302)
    return RedirectResponse(url=(BASE_PATH + "/comfy/") if BASE_PATH else "/comfy/", status_code=302)


@app.websocket("/comfy/ws")
async def panel_comfy_ws(websocket: WebSocket):
    token = _cookie_from_header(websocket.headers.get("cookie", ""), SESSION_COOKIE)
    if not verify_session_token(token):
        await websocket.close(code=4401)
        return
    origin = (websocket.headers.get("origin") or "").strip()
    host = (websocket.headers.get("host") or "").strip().lower()
    if origin:
        parsed = urllib.parse.urlsplit(origin)
        if parsed.scheme not in ("http", "https") or not host or parsed.netloc.lower() != host:
            await websocket.close(code=4403)
            return
    url = STATE.get("url")
    if not url:
        await websocket.close(code=1013, reason="GPU offline")
        return
    await websocket.accept()
    try:
        import websockets
    except ImportError:
        await websocket.close(code=1011, reason="websockets unavailable")
        return
    upstream_ws = url.rstrip("/").replace("http://", "ws://", 1).replace("https://", "wss://", 1) + "/comfy/ws"
    if websocket.url.query:
        upstream_ws = f"{upstream_ws}?{websocket.url.query}"
    try:
        async with websockets.connect(
            upstream_ws,
            additional_headers=gateway_headers(),
            max_size=32 * 1024 * 1024,
        ) as up_ws:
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
            _, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
    except Exception:
        try:
            await websocket.close(code=1011)
        except Exception:
            pass


@app.api_route("/comfy/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "HEAD"])
async def panel_comfy_http_proxy(path: str, req: Request):
    if not _session_valid(req):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if req.method not in ("GET", "HEAD"):
        try:
            _verify_same_origin(req)
        except EngineSetupError as exc:
            return JSONResponse({"error": exc.message}, status_code=exc.status)
    cleaned = _validate_comfy_proxy_path(path)
    url = STATE.get("url")
    if not url:
        return JSONResponse({"error": "GPU 引擎尚未就绪，请先开机后再打开 ComfyUI 控制台"}, status_code=503)
    target = f"{url.rstrip('/')}/comfy/{cleaned}" if cleaned else f"{url.rstrip('/')}/comfy/"
    if req.url.query:
        target = f"{target}?{req.url.query}"
    req_headers = {k: v for k, v in req.headers.items() if k.lower() not in _COMFY_HOP_HEADERS}
    req_headers.update(gateway_headers())
    body = await req.body() if req.method in ("POST", "PUT", "DELETE") else None
    try:
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=False) as client:
            resp = await client.request(req.method, target, content=body, headers=req_headers)
    except httpx.HTTPError as exc:
        return JSONResponse({"error": f"ComfyUI 代理请求失败：{str(exc)[:200]}"}, status_code=502)
    resp_headers = {
        k: v for k, v in resp.headers.items()
        if k.lower() not in _COMFY_HOP_HEADERS and k.lower() not in ("content-encoding", "set-cookie")
    }
    resp_headers["Cache-Control"] = "no-store"
    resp_headers["X-Content-Type-Options"] = "nosniff"
    resp_headers["Content-Security-Policy"] = "frame-ancestors 'self'"
    return Response(content=resp.content, status_code=resp.status_code, headers=resp_headers)


@app.api_route("/api/up/{path:path}", methods=["GET", "POST", "DELETE"])
async def upstream(path: str, request: Request):
    """把工作流相关请求转发给 Kaggle 机器上的网关。"""
    if path == "workflow" or path.startswith("workflow/"):
        return await library_route(path.removeprefix("workflow").lstrip("/"), request)
    url = STATE.get("url")
    if not url:
        return JSONResponse({"error": "机器没在跑，先开机"}, status_code=503)
    body = await request.body()
    headers = {"content-type": request.headers.get("content-type", "application/json")}
    headers.update(gateway_headers())
    try:
        async with httpx.AsyncClient(timeout=120) as c:
            r = await c.request(request.method, f"{url.rstrip('/')}/{path}", content=body, headers=headers,
                                params=request.query_params)
        return Response(content=r.content, status_code=r.status_code,
                        media_type=r.headers.get("content-type", "application/json"))
    except Exception as e:
        log.warning("上游代理失败 %s /%s：%s", request.method, path, str(e)[:200])
        return JSONResponse({"error": f"上游请求失败：{str(e)[:200]}"}, status_code=502)


@app.api_route("/api/workflows", methods=["GET", "POST"])
@app.api_route("/api/workflows/{action:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def library_route(action: str = "", request: Request = None):
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MAX_BYTES:
            return JSONResponse({"error": "上传内容不能超过 2 MB"}, status_code=413)
    try:
        body = json.loads(raw) if raw else {}
        if not isinstance(body, dict):
            raise WorkflowError("请求必须是 JSON 对象")
        url = STATE.get("url")
        library = WORKFLOW_LIBRARY
        if request.method == "GET" and not action:
            result = await asyncio.to_thread(library.listing, url)
        elif action == "credentials" and request.method in ("GET", "PUT"):
            def credential_status():
                with library.lock:
                    values = library._credentials(body if request.method == "PUT" else None)
                return {"configured": {name: bool(values.get(name)) for name in ("huggingface", "civitai", "github")}}
            try:
                result = await asyncio.to_thread(credential_status)
            except OSError:
                return JSONResponse({"error": "下载凭据写入失败，请检查数据目录权限"}, status_code=500)
        elif request.method == "POST" and not action:
            result = await asyncio.to_thread(library.upload, body, url)
        elif request.method == "POST" and action == "check":
            result = await asyncio.to_thread(library.check, body, url)
        elif request.method == "POST" and action == "use":
            result = await asyncio.to_thread(library.use, body.get("name") or "", url)
        elif request.method == "POST" and action == "off":
            result = await asyncio.to_thread(library.off, url)
        elif request.method == "POST" and action == "map":
            result = await asyncio.to_thread(library.map_models, body, url)
        elif request.method == "POST" and action == "sources":
            result = await asyncio.to_thread(library.update_sources, body, url)
        elif request.method == "POST" and action == "install":
            result = await asyncio.to_thread(library.install, body, url)
        elif request.method == "GET" and action == "install":
            result = await asyncio.to_thread(library.install_status, url)
        elif request.method == "GET" and action.startswith("export/"):
            result = await asyncio.to_thread(library.export, action[7:])
        elif request.method == "DELETE" and action and "/" not in action:
            result = await asyncio.to_thread(library.delete, action, url)
        else:
            return JSONResponse({"error": "没有这个工作流操作"}, status_code=404)
        return JSONResponse(result)
    except (ValueError, WorkflowError, LibraryError) as exc:
        return JSONResponse({"error": str(exc), "report": getattr(exc, "report", None)}, status_code=getattr(exc, "status", 400))


async def _handle_power(action, force: bool = False, local_port: int | None = None):
    global PUSH_RUNNING, CANCEL_QUEUE_RUNNING, PUSH_OLD_URL
    if _direct_runtime():
        return JSONResponse({'ok': False, 'msg': '请在运行实例的平台管理电源'}, status_code=409)
    if action == 'on' and STUDIO.budget_tripped:
        return JSONResponse({'error': 'CU 预算已达到上限，请调整预算后再继续'}, status_code=409)
    if CFG.get('runtime_provider') == 'colab':
        if COLAB_CONTROL:
            if action not in {'on','off'}: return JSONResponse({'error':'unknown action'}, status_code=400)
            if action == 'on' and STATE['phase'] == 'ready' and not force:
                return {'ok':True, 'msg':'Colab 已在运行'}
            if action == 'on' and not force and STATE['phase'] in ('booting', 'deploying', 'stopping'):
                return {'ok': True, 'msg': '已有电源操作正在进行'}
            if (action == 'on' and os.environ.get('KOMA_COLAB_MODEL_DATASET', _DEFAULT_MODEL_DATASET) != _DEFAULT_MODEL_DATASET
                    and not pathlib.Path(os.environ.get('KOMA_COLAB_KAGGLE_CONFIG', '')).is_file()):
                return JSONResponse({'error': '私有数据集需要 kaggle.json，或切换为公开 Hugging Face 模型'}, status_code=409)
            result = COLAB_CONTROL.request(action)
            if action == 'off': PUSH_CANCEL.set()
            else: PUSH_CANCEL.clear()
            _set(phase='booting' if action == 'on' else 'stopping', detail=result['msg'], since=time.time())
            return result
        return JSONResponse({'ok': False, 'msg': '请在 Colab 中连接或断开运行时；网页操作不会释放 Colab GPU'}, status_code=409)
    if action == "on":
        with LOCK:
            if STATE["phase"] == "ready" and not force:
                return {"ok": True, "msg": "已经在运行"}
            if PUSH_RUNNING or CANCEL_QUEUE_RUNNING or STATE['phase'] == 'stopping' or (not force and STATE["phase"] in {"checking", "booting", "deploying"}):
                return {"ok": True, "msg": "已有电源操作正在进行"}
            POWER.update(desired='on', awaiting_run=False, push_at=0.0, boot_at=time.time(), stop_reason='', confirmed_at=0.0)
            old = STATE.get("url")
            PUSH_OLD_URL = old
            PUSH_RUNNING = True
            PUSH_CANCEL.clear()
            STATE["phase"] = "booting"
            STATE["since"] = time.time()
            STATE["detail"] = "正在推送 Kaggle notebook…"
            STATE["url"] = None
            STATE["queue_cancel_active"] = False
            STATE["ever_ready_boot_at"] = 0.0
        log.info("收到开机指令，准备推送 Kaggle notebook")
        try:
            thread_args = (old,) if local_port is None else (old, local_port)
            threading.Thread(target=_do_push, args=thread_args, daemon=True).start()
        except Exception:
            with LOCK:
                PUSH_RUNNING = False
                PUSH_OLD_URL = None
            _set(phase="error", detail="无法启动推送线程")
            raise
        return {"ok": True, "msg": "开机中：等待 GPU、挂载模型并启动服务；实际耗时会记录"}

    if action == "off":
        with LOCK:
            try:
                POWER.update(desired='off', stop_reason='手动关机', confirmed_at=0.0)
            except OSError as exc:
                return JSONResponse({'ok': False, 'msg': '停止请求无法持久化，请到 Kaggle 点 Cancel Run', 'error': str(exc)[:200]}, status_code=503)
            PUSH_CANCEL.set()
            url = STATE.get("url") or PUSH_OLD_URL
            STATE["phase"] = "stopping"
            STATE["since"] = time.time()
            STATE["detail"] = "停止请求已保存，正在等待 Kaggle 确认停止"
        ok = False
        if url:
            try:
                ok = await asyncio.to_thread(_shutdown_sync, url)
            except Exception as e:
                with LOCK:
                    STATE["last_error"] = str(e)[:200]
        if not ok:
            with LOCK:
                STATE["detail"] = "停止请求已保存，网关暂不可达；新版实例会在启动早期退出。队列未确认撤销，请到 Kaggle 点 Cancel Run"
            log.warning("关机信号没送达：%s", url or "(无上游地址)")
        else:
            log.info("关机信号已送达：%s", url)
        return {"ok": True, "confirmed": False, "stop_requested": True,
                "msg": "关机信号已送达，等待 Kaggle 确认停止" if ok else "停止请求已保存；平台队列尚未确认撤销，可点击「一键撤销排队」或到 Kaggle 点 Cancel Run"}

    if action == "cancel-queue":
        with LOCK:
            if CANCEL_QUEUE_RUNNING:
                return {"ok": True, "confirmed": False, "msg": "正在推送无 GPU 占位版本撤销排队，请稍候"}
            if PUSH_RUNNING:
                return JSONResponse({"ok": False, "msg": "当前正在推送开机任务，请稍后再试"}, status_code=409)
            if STATE.get("url"):
                return JSONResponse({"ok": False, "msg": "当前存在活跃网关地址，请使用正常关机"}, status_code=409)
            if STATE.get("kaggle") != "QUEUED":
                return JSONResponse({"ok": False, "msg": f"当前 Kaggle 状态为 {STATE.get('kaggle')}，仅排队中需要占位撤销"}, status_code=409)
            POWER.update(desired='off', stop_reason='撤销排队', confirmed_at=0.0, awaiting_run=False)
            PUSH_CANCEL.set()
            CANCEL_QUEUE_RUNNING = True
            STATE.update(
                phase="stopping",
                queue_cancel_active=True,
                since=time.time(),
                detail="正在推送无 GPU 占位版本以撤销 Kaggle 排队…",
                last_error="",
            )
        log.info("收到撤销 Kaggle 排队指令，准备推送无 GPU 占位 notebook")
        try:
            threading.Thread(target=_do_cancel_queue, daemon=True).start()
        except Exception:
            with LOCK:
                CANCEL_QUEUE_RUNNING = False
                STATE["queue_cancel_active"] = False
            raise
        return {
            "ok": True,
            "confirmed": False,
            "stop_requested": True,
            "msg": "正在推送无 GPU 占位版本撤销排队（0 秒 GPU 消耗），约 15–30 秒后自动确认关机",
        }

    if action == "confirm-off":
        with LOCK:
            url = STATE.get("url") or PUSH_OLD_URL
        if url:
            try:
                if await asyncio.to_thread(health, url) is not None:
                    await asyncio.to_thread(_shutdown_sync, url)
                    if not force:
                        return {
                            "ok": True,
                            "confirmed": False,
                            "can_force": True,
                            "msg": "实例网关仍在响应，已重新发送关机信号，请等待 10 秒后再点检测",
                        }
            except Exception:
                pass
        if force:
            now = time.time()
            POWER.update(desired='off', awaiting_run=False, stop_reason='手动确认关机',
                         confirmed_at=now, bootstrap_hash='', bootstrap_expires=0.0)
            PUSH_CANCEL.clear()
            _set(phase="off", url=None, queue_cancel_active=False, last_error="",
                 deployed_models={}, loaded_llm=None, comfy_ready=False, llm_ready=False,
                 detail="已手动确认关机并重置状态，可直接重新开机")
            log.info("用户已手动强制重置 Kaggle 状态为已关机")
            return {"ok": True, "confirmed": True, "forced": True, "msg": "已重置为已关机状态，可以直接重新开机"}
        st, q = await asyncio.gather(
            asyncio.to_thread(kaggle_status),
            asyncio.to_thread(kaggle_quota),
        )
        now = time.time()
        with LOCK:
            if q is not None:
                STATE["quota"] = q
            if st and not str(st).startswith("ERR:"):
                STATE["kaggle"] = st
        reserved = q.get("time_reserved") if isinstance(q, dict) else None
        terminal = st in ("COMPLETE", "CANCELLED", "ERROR", "NOT_FOUND", "CANCEL_ACKNOWLEDGED")
        if (terminal and (reserved is None or reserved == 0)) or reserved == 0:
            POWER.update(desired='off', awaiting_run=False, confirmed_at=now,
                         bootstrap_hash='', bootstrap_expires=0.0)
            PUSH_CANCEL.clear()
            msg = "已确认 Kaggle 释放 GPU（预留额度为 0），现在可以重新开机" if reserved == 0 else f"Kaggle 状态为 {st}，已确认关机"
            _set(phase="off", url=None, queue_cancel_active=False, last_error="",
                 deployed_models={}, loaded_llm=None, comfy_ready=False, llm_ready=False,
                 detail=msg)
            return {"ok": True, "confirmed": True, "msg": msg}
        res_text = f"（当前 GPU 预留额度 {max(1, int(reserved // 60))} 分钟）" if isinstance(reserved, (int, float)) and reserved > 0 else ""
        return {
            "ok": True,
            "confirmed": False,
            "can_force": True,
            "msg": f"Kaggle 仍报告状态 {st}{res_text}；如果你已在 Kaggle 确认无运行任务，可点击「强制重置为已关机」",
        }

    return JSONResponse({"error": "unknown action"}, status_code=400)


def _do_cancel_queue():
    global CANCEL_QUEUE_RUNNING
    try:
        ok, out = cancel_queued_kernel()
        with LOCK:
            if ok:
                STATE["kaggle"] = "UNKNOWN"
                STATE["kaggle_epoch"] = STATE.get("kaggle_epoch", 0) + 1
                STATE["detail"] = "已提交无 GPU 占位版本撤销排队（约 15–30 秒后自动确认关机）"
                STATE["last_error"] = ""
            else:
                STATE["queue_cancel_active"] = False
                STATE["last_error"] = out
                STATE["detail"] = "自动撤销排队失败，请到 Kaggle 右侧「版本列表」点 Cancel Run"
        log.info("Kaggle 无 GPU 占位撤销推送完成：成功=%s", ok)
    except Exception as exc:
        with LOCK:
            STATE["queue_cancel_active"] = False
            STATE["last_error"] = str(exc)[:200]
            STATE["detail"] = "自动撤销排队出错，请到 Kaggle 右侧「版本列表」点 Cancel Run"
        log.warning("Kaggle 撤销排队失败：%s", exc)
    finally:
        with LOCK:
            CANCEL_QUEUE_RUNNING = False


@app.post("/api/power")
async def api_power(req: Request):
    body = await _read_json(req)
    action = body.get("action")
    force = bool(body.get("force")) if action == "confirm-off" else False
    return await _handle_power(action, force=force, local_port=_request_local_port(req))


def _do_push(old: str | None = None, local_port: int | None = None):
    global PUSH_RUNNING, PUSH_OLD_URL
    try:
        if old and health(old) is not None:
            _set(detail="发现旧实例，先关机…")
            if not _shutdown_sync(old):
                raise RuntimeError("旧实例关机失败，已取消新实例推送")
            for _ in range(40):
                if health(old) is None:
                    break
                if PUSH_CANCEL.wait(3):
                    break
            else:
                raise RuntimeError("旧实例尚未退出，已取消新实例推送")
        if PUSH_CANCEL.is_set():
            _set(phase="stopping", detail="开机已取消，等待实例停止")
            return
        _ensure_kaggle_callback_ready(local_port)
        if PUSH_CANCEL.is_set():
            _set(phase="stopping", detail="开机已取消，等待实例停止")
            return
        POWER.update(awaiting_run=True, push_at=time.time())
        ok, out = push_kernel()
        with LOCK:
            cancelled = PUSH_CANCEL.is_set()
            if not ok:
                POWER.update(desired='off', awaiting_run=False)
            else:
                # 推送前取到的 Kaggle 状态属于旧版本，作废后立即重新查询
                STATE['kaggle'] = 'UNKNOWN'
                STATE['kaggle_epoch'] = STATE.get('kaggle_epoch', 0) + 1
            STATE.update(phase="stopping" if cancelled else ("booting" if ok else "error"),
                         detail="停止请求已保存，等待 Kaggle 确认；新版实例启动时立即退出" if cancelled else
                         ("已提交，等待 Kaggle 分配 GPU" if ok else "push 失败"),
                         push_at=time.time() if ok else 0.0, last_error="" if ok else out)
        if ok:
            log.info("Kaggle notebook 推送完成：成功=True")
        else:
            log.warning("Kaggle notebook 推送失败：%s", out)
    except Exception as exc:
        if old:
            _set(url=old)
        _set(phase="stopping" if PUSH_CANCEL.is_set() else "error", detail="开机未完成", last_error=str(exc))
        log.warning("开机失败：%s", exc)
    finally:
        with LOCK:
            PUSH_RUNNING = False
            PUSH_OLD_URL = None


_MAX_VIDEO_PREFLIGHT_BYTES = 16 * 1024


@app.get('/api/video/profiles')
def api_video_profiles():
    return JSONResponse({**get_video_capabilities(), 'preflight_only': True},
                        headers={'Cache-Control': 'no-store'})


async def _read_video_json(req: Request):
    content_type = req.headers.get('content-type', '').split(';', 1)[0].strip().lower()
    if content_type != 'application/json':
        raise QueueError(415, '请使用 application/json 请求体')
    length = req.headers.get('content-length', '')
    significant_length = length.lstrip('0')
    if (re.fullmatch(r'[0-9]+', length)
            and (len(significant_length) > 5
                 or int(significant_length or '0') > _MAX_VIDEO_PREFLIGHT_BYTES)):
        raise QueueError(413, '媒体参数请求不能超过 16 KiB')
    raw = bytearray()
    async for chunk in req.stream():
        if len(raw) + len(chunk) > _MAX_VIDEO_PREFLIGHT_BYTES:
            raise QueueError(413, '媒体参数请求不能超过 16 KiB')
        raw.extend(chunk)
    try:
        def invalid_constant(_value):
            raise ValueError('non-finite JSON number')
        body = json.loads(raw.decode('utf-8'), parse_constant=invalid_constant)
        if not isinstance(body, dict):
            raise ValueError('not an object')
    except (ValueError, UnicodeError, RecursionError):
        raise QueueError(400, '请求体必须是合法 JSON 对象') from None
    return body


@app.post('/api/video/validate')
async def api_video_validate(req: Request):
    headers = {'Cache-Control': 'no-store'}
    try:
        body = await _read_video_json(req)
        result = {**validate_video_request(body), 'preflight_only': True}
        return JSONResponse(result, status_code=200 if result['ok'] else 400, headers=headers)
    except QueueError as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status, headers=headers)


def _transient_video_get_error(error):
    # httpx wraps TLS verification errors in ConnectError via the transport.
    cause = error
    while cause is not None:
        if isinstance(cause, ssl.SSLError):
            return False
        cause = cause.__cause__
    return isinstance(error, (httpx.NetworkError, httpx.TimeoutException, httpx.RemoteProtocolError))


def _video_node_json(node_id, path, limit):
    url, headers, node = STUDIO.gateway(node_id=node_id)
    if node and (not node.get('enabled', True) or 'video' not in node.get('capabilities', [])):
        raise StudioError(409, '所选节点未启用视频生成')
    # Both Studio requests have a 20 s timeout. Only retry these read-only
    # lookups, keeping the same node and credentials on each attempt.
    deadline = time.monotonic() + 15
    with httpx.Client(follow_redirects=False) as client:
        for delay in (0, .25, .75):
            if delay:
                time.sleep(delay)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            timeout = httpx.Timeout(min(6, remaining), connect=min(3, remaining))
            try:
                with client.stream('GET', url.rstrip('/') + path, headers=headers, timeout=timeout) as response:
                    if response.status_code in (408, 502, 503, 504):
                        continue
                    if response.status_code != 200:
                        raise QueueError(404 if response.status_code == 404 else 502, '节点未返回所需的视频配置')
                    data = bytearray()
                    for chunk in response.iter_bytes(65536):
                        if time.monotonic() >= deadline:
                            raise QueueError(502, '节点视频配置暂不可用')
                        if len(data) + len(chunk) > limit:
                            raise QueueError(502, '节点视频配置超过大小限制')
                        data.extend(chunk)
                payload = json.loads(data)
                if not isinstance(payload, dict):
                    raise ValueError
                return payload
            except httpx.HTTPError as exc:
                if _transient_video_get_error(exc):
                    continue
                break
            except QueueError:
                raise
            except (ValueError, RecursionError):
                break
    raise QueueError(502, '节点视频配置暂不可用')


def _queue_workflow(snapshot):
    name = snapshot['wf']
    if snapshot.get('job_type') != 'video' or snapshot.get('mode') != 't2v':
        return WORKFLOW_LIBRARY.export(name)
    node_id = (snapshot.get('route_requirements') or {}).get('node_id')
    # The selected node advertises the actual installed weight variant. Do
    # not substitute a same-named local INT8 template for a remote BF16 one.
    if not node_id or node_id == 'primary':
        try:
            return WORKFLOW_LIBRARY.export(name)
        except LibraryError as exc:
            if exc.status != 404 or not STATE.get('url'):
                raise
    path = '/workflow/export/' + urllib.parse.quote(name, safe='')
    raw = _video_node_json(node_id, path, MAX_BYTES)
    try:
        return normalize_workflow(raw)
    except WorkflowError:
        raise QueueError(502, '节点返回的视频工作流格式无效') from None


@app.get('/api/video/capabilities')
async def api_video_capabilities(node_id: str = ''):
    try:
        payload = await asyncio.to_thread(_video_node_json, node_id, '/media/capabilities', 65536)
        return JSONResponse(payload, headers={'Cache-Control': 'no-store'})
    except (StudioError, QueueError) as exc:
        return JSONResponse({'available': False, 'error': exc.message}, status_code=exc.status,
                            headers={'Cache-Control': 'no-store'})


def _video_operation_sync(operation, body):
    url = STATE.get('url')
    if not url:
        raise QueueError(503, 'GPU 尚未就绪')
    allowed = ({'source_media', 'timestamps_sec', 'timestamps', 'tail_frames', 'parent_id'} if operation == 'extract-frames'
               else {'segments', 'overlap_frames', 'fps', 'transition', 'parent_id'})
    if any(key not in allowed for key in body):
        raise QueueError(400, '视频操作包含未支持的字段')
    normalized = dict(body)
    if 'timestamps' in normalized:
        if 'timestamps_sec' in normalized:
            raise QueueError(400, '请只提供一种抽帧时间参数')
        normalized['timestamps_sec'] = normalized.pop('timestamps')
    if operation == 'extract-frames':
        source = validate_media_asset(body.get('source_media'))
        if not VIDEO_NAME.fullmatch(source['name']):
            raise QueueError(400, '抽帧来源应为图库视频')
        assets = [source]
        normalized['source_media'] = source
    else:
        segments = body.get('segments')
        if not isinstance(segments, list) or not 2 <= len(segments) <= 64:
            raise QueueError(400, '拼接需要 2–64 个图库视频分段')
        assets = [validate_media_asset(asset) for asset in segments]
        if any(not VIDEO_NAME.fullmatch(asset['name']) for asset in assets):
            raise QueueError(400, '拼接仅支持图库视频')
        normalized['segments'] = assets
    with httpx.Client(timeout=httpx.Timeout(PROXY_TIMEOUT, connect=15), follow_redirects=False) as client:
        for asset in assets:
            _stage_media_asset(client, url, asset)
        response = client.post(url.rstrip('/') + '/video/' + operation, json=normalized, headers=gateway_headers())
        if response.status_code >= 400:
            raise QueueError(502, 'GPU 视频处理失败，请检查 FFmpeg 与视频参数')
        payload = response.json()
    parent = normalized.get('parent_id') or assets[0]['provider'] + ':' + assets[0]['name']
    items = _cache_media_results(payload, url, {'parent_id': parent, 'operation': 'extract' if operation == 'extract-frames' else 'stitch'})
    return {'ok': True, 'images': items, 'items': items}


@app.post('/api/video/{operation}')
async def api_video_operation(operation: str, req: Request):
    if operation not in ('extract-frames', 'stitch'):
        return JSONResponse({'error': 'Method not allowed' if operation in ('profiles', 'capabilities') else '没有这个视频操作'},
                            status_code=405 if operation in ('profiles', 'capabilities') else 404)
    try:
        body = await _read_video_json(req)
        return await asyncio.to_thread(_video_operation_sync, operation, body)
    except QueueError as exc:
        return JSONResponse({'error': exc.message}, status_code=exc.status)
    except (httpx.HTTPError, ValueError, OSError, sqlite3.Error):
        return JSONResponse({'error': '视频处理暂未完成，请稍后重试'}, status_code=502)


@app.get('/api/queue')
def api_queue_list(limit: int = 100):
    data = QUEUE_STORE.list_jobs(limit=limit)
    data['max_concurrency'] = max(1, min(2, int(STATE.get('max_concurrency') or 1)))
    return JSONResponse(data, headers={'Cache-Control': 'no-store'})


@app.post('/api/queue')
async def api_queue_enqueue(req: Request):
    try:
        _verify_same_origin(req)
        body = await _read_json(req)
        entries = body.get('items') if isinstance(body.get('items'), list) else [body]
        entries = await asyncio.to_thread(STUDIO.queue_parameters, entries)
        created = await asyncio.to_thread(QUEUE_STORE.enqueue, entries, provider=_gallery_provider(),
                                          workflow_resolver=_queue_workflow)
        QUEUE_WAKE.set()
        return JSONResponse({'ok': True, 'items': created, 'queue': QUEUE_STORE.list_jobs()}, headers={'Cache-Control': 'no-store'})
    except (EngineSetupError, QueueError, StudioError) as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status)
    except LibraryError as exc:
        return JSONResponse({'ok': False, 'error': '请先导入所选媒体工作流'}, status_code=exc.status)


@app.put('/api/queue/settings')
async def api_queue_settings(req: Request):
    try:
        _verify_same_origin(req)
        body = await _read_json(req)
        conc = QUEUE_STORE.set_concurrency(body.get('concurrency'))
        QUEUE_WAKE.set()
        return JSONResponse({'ok': True, 'concurrency': conc}, headers={'Cache-Control': 'no-store'})
    except (EngineSetupError, QueueError) as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status)


@app.post('/api/queue/clear')
async def api_queue_clear(req: Request):
    try:
        _verify_same_origin(req)
        removed = QUEUE_STORE.clear_finished()
        return JSONResponse({'ok': True, 'removed': removed, 'queue': QUEUE_STORE.list_jobs()}, headers={'Cache-Control': 'no-store'})
    except (EngineSetupError, QueueError) as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status)


@app.post('/api/queue/{job_id}/cancel')
async def api_queue_cancel(job_id: str, req: Request):
    try:
        _verify_same_origin(req)
        item, was_running = QUEUE_STORE.cancel_job(job_id)
        if was_running:
            with _QUEUE_CANCEL_LOCK:
                evt = _QUEUE_CANCEL_EVENTS.get(job_id)
                if evt is not None:
                    evt.set()
        QUEUE_WAKE.set()
        return JSONResponse({'ok': True, 'item': item}, headers={'Cache-Control': 'no-store'})
    except (EngineSetupError, QueueError) as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status)


@app.post('/api/queue/{job_id}/retry')
async def api_queue_retry(job_id: str, req: Request):
    try:
        _verify_same_origin(req)
        item = QUEUE_STORE.retry_job(job_id, provider=_gallery_provider())
        QUEUE_WAKE.set()
        return JSONResponse({'ok': True, 'item': item}, headers={'Cache-Control': 'no-store'})
    except (EngineSetupError, QueueError) as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status)


@app.delete('/api/queue/{job_id}')
async def api_queue_delete(job_id: str, req: Request):
    try:
        _verify_same_origin(req)
        QUEUE_STORE.delete_job(job_id)
        return JSONResponse({'ok': True, 'deleted_id': job_id}, headers={'Cache-Control': 'no-store'})
    except (EngineSetupError, QueueError) as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status)


@app.post("/api/generate")
async def api_generate(req: Request):
    body = await _read_json(req)
    # Cloudflare 对这条域名的「大响应」只有约 2KB/s，几 MB 的 base64 会直接卡死。
    # 所以无论客户端请求什么格式，都让上游返回图片 URL（指向隧道），浏览器再直连隧道取图，
    # 控制台的响应体只有几十字节。
    # Colab's gateway listens only inside the VM, so return image data through
    # the authenticated panel instead of giving the browser a loopback URL.
    body["response_format"] = "b64_json" if CFG.get("runtime_provider") == "colab" and not COLAB_CONTROL else "url"
    return await proxy_client(req, "/v1/images/generations", json.dumps(body).encode("utf-8"))


@app.post("/api/generate-stream")
async def api_generate_stream(req: Request):
    body = await _read_json(req)
    body['response_format'] = 'url'
    return await proxy_client(req, '/generate-stream', json.dumps(body).encode('utf-8'))


_IMAGE_NAME_RE = MEDIA_NAME
_SINGLE_RANGE_RE = re.compile(r'^\s*bytes=(\d*)-(\d*)\s*$', re.IGNORECASE)
_DATA_URI_RE = re.compile(r'^data:([^;,]+);base64,(.+)$', re.IGNORECASE | re.DOTALL)
_ALLOWED_IMPORT_DATA_MIMES = {'image/png', 'image/jpeg', 'image/jpg', 'image/webp'}
_MAX_IMPORT_BODY_BYTES = 64 * 1024 * 1024
_MAX_IMPORT_FILES = 20
_MAX_ZIP_ITEMS = 100
_MAX_ZIP_TOTAL_BYTES = 256 * 1024 * 1024


def _read_file_slice(path: pathlib.Path, start: int, length: int) -> bytes:
    with path.open('rb') as source:
        source.seek(start)
        return source.read(length)


def _iter_file_chunks(path: pathlib.Path, start: int, length: int, *, remove=False):
    try:
        with path.open('rb') as source:
            source.seek(start)
            remaining = length
            while remaining > 0:
                chunk = source.read(min(remaining, MEDIA_CHUNK_BYTES))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk
    finally:
        if remove:
            path.unlink(missing_ok=True)


def _parse_single_byte_range(header: str, total: int):
    """Parse single RFC 9110 byte range. Returns ('ok', start, end), ('unsatisfiable', 0, 0), or ('ignore', 0, 0)."""
    if not header or ',' in header:
        return 'ignore', 0, 0
    match = _SINGLE_RANGE_RE.match(header)
    if not match:
        return 'ignore', 0, 0
    start_s, end_s = match.groups()
    if not start_s and not end_s:
        return 'ignore', 0, 0
    if total <= 0:
        return 'unsatisfiable', 0, 0
    def bounded_integer(value):
        significant = value.lstrip('0')
        return total + 1 if len(significant) > 20 else int(significant or '0')
    if start_s and end_s:
        start, end = bounded_integer(start_s), bounded_integer(end_s)
        if start > end or start >= total:
            return 'unsatisfiable', 0, 0
        return 'ok', start, min(end, total - 1)
    if start_s:
        start = bounded_integer(start_s)
        if start >= total:
            return 'unsatisfiable', 0, 0
        return 'ok', start, total - 1
    suffix = bounded_integer(end_s)
    if suffix <= 0:
        return 'unsatisfiable', 0, 0
    return 'ok', max(0, total - suffix), total - 1


@app.get('/files/{name}')
async def colab_image(name: str, req: Request):
    if _gallery_provider() not in {'colab','kaggle'} or not _IMAGE_NAME_RE.fullmatch(name):
        raise HTTPException(status_code=404)
    if COLAB_CONTROL or _gallery_provider() == 'kaggle':
        try:
            path = await asyncio.to_thread(_fetch_gallery_image,name)
            try:
                await asyncio.to_thread(_remember_image,path)
            except (ValueError,OSError,sqlite3.Error):
                log.warning('图片已保存，图库索引暂不可用')
            base_headers = {
                'Cache-Control': 'private, max-age=86400',
                'Accept-Ranges': 'bytes',
                'X-Content-Type-Options': 'nosniff',
            }
            range_header = req.headers.get('range')
            if range_header:
                total = path.stat().st_size
                kind, start, end = _parse_single_byte_range(range_header, total)
                if kind == 'unsatisfiable':
                    return Response(status_code=416, headers={**base_headers, 'Content-Range': f'bytes */{total}'})
                if kind == 'ok':
                    length = end - start + 1
                    return StreamingResponse(
                        _iter_file_chunks(path, start, length),
                        status_code=206,
                        media_type=media_mime(name),
                        headers={
                            **base_headers,
                            'Content-Range': f'bytes {start}-{end}/{total}',
                            'Content-Length': str(length),
                        },
                    )
            if VIDEO_NAME.fullmatch(name):
                total = path.stat().st_size
                return StreamingResponse(_iter_file_chunks(path, 0, total), media_type=media_mime(name),
                                         headers={**base_headers, 'Content-Length': str(total)})
            return FileResponse(path, media_type='image/png', headers=base_headers)
        except ImageFetchError as exc:
            return JSONResponse({'error': exc.message}, status_code=exc.status)
    return await proxy_client(req, '/files/' + name, b'')


def _fetch_gallery_image(name, url=None):
    provider=_gallery_provider()
    if GALLERY_LIBRARY.is_deleted(provider,name):
        raise ImageFetchError(404,'作品已删除')
    path=IMAGE_CACHE.fetch(url or STATE.get('url'),name,getattr(_GATEWAY_CONTEXT, 'key', GATEWAY_KEY))
    if GALLERY_LIBRARY.is_deleted(provider,name):
        IMAGE_CACHE.discard(name)
        raise ImageFetchError(404,'作品已删除')
    return path


def _fetch_gallery_variant(name: str, tier: str) -> tuple[bytes, str]:
    provider = _gallery_provider()
    if GALLERY_LIBRARY.is_deleted(provider, name):
        raise ImageFetchError(404, '作品已删除')
    if VIDEO_NAME.fullmatch(name):
        item = GALLERY_LIBRARY.get_item(provider, name)
        if not item:
            raise ImageFetchError(404, '视频不存在')
        poster = item.get('poster_name')
        if poster and not GALLERY_LIBRARY.is_deleted(provider, poster):
            return _fetch_gallery_variant(poster, tier)
        return (b'<svg xmlns="http://www.w3.org/2000/svg" width="512" height="288" viewBox="0 0 512 288">'
                b'<rect width="512" height="288" fill="#171923"/><path d="M220 100v88l76-44z" fill="#d1d5db"/></svg>',
                'image/svg+xml')
    url = STATE.get('url') if (COLAB_CONTROL or provider == 'kaggle') else None
    if tier == 'thumbnail':
        data, media_type = IMAGE_CACHE.thumbnail(name, url=url, key=GATEWAY_KEY)
    else:
        data, media_type = IMAGE_CACHE.preview(name, url=url, key=GATEWAY_KEY)
    if GALLERY_LIBRARY.is_deleted(provider, name):
        IMAGE_CACHE.discard(name)
        raise ImageFetchError(404, '作品已删除')
    return data, media_type


def _gallery_item(item):
    provider = item['provider']
    prefix = BASE_PATH
    if provider != _gallery_provider():
        try:
            links = json.loads(os.environ.get('KOMA_PROVIDER_LINKS', '{}'))
            if not isinstance(links,dict):
                raise ValueError()
            prefix = links.get(provider) or {'kaggle':'/koma/','colab':'/koma-colab/'}[provider]
        except (ValueError, TypeError):
            prefix = {'kaggle':'/koma/','colab':'/koma-colab/'}[provider]
        if not isinstance(prefix,str) or not prefix.startswith('/') or prefix.startswith('//'):
            prefix = {'kaggle':'/koma/','colab':'/koma-colab/'}[provider]
    base = prefix.rstrip('/')
    name = item['name']
    return {
        **item,
        'media_type': 'video' if VIDEO_NAME.fullmatch(name) else 'image',
        'mime_type': media_mime(name),
        'id': provider + ':' + name,
        'url': base + '/files/' + name,
        'thumbnail_url': f'{base}/api/gallery/{provider}/{name}/thumbnail',
        'preview_url': f'{base}/api/gallery/{provider}/{name}/preview',
        **({'poster_url': f'{base}/api/gallery/{provider}/{name}/thumbnail'} if VIDEO_NAME.fullmatch(name) else {}),
    }


def _remember_image(path, metadata=None):
    if VIDEO_NAME.fullmatch(path.name):
        if not valid_video_file(path):
            raise ImageFetchError(502, '视频内容无效')
        return GALLERY_LIBRARY.record(_gallery_provider(), path.name,
                                      {**(metadata or {}), 'media_type': 'video', 'mime_type': media_mime(path.name)})
    with path.open('rb') as source:
        header = source.read(24)
    if len(header) != 24 or not header.startswith(b'\x89PNG\r\n\x1a\n'):
        raise ImageFetchError(502, '图片内容无效')
    width,height = struct.unpack('>II',header[16:24])
    return GALLERY_LIBRARY.record(_gallery_provider(),path.name,
                                  {**(metadata or {}),'size':f'{width}x{height}'})


_SYNC_LOCKS = [threading.Lock() for _ in range(32)]


def _sync_generated_image(path, item):
    if item.get('cloud_url') or VIDEO_NAME.fullmatch(path.name):
        return item
    try:
        if not CLOUD_GALLERY.should_auto_sync():
            return item
        with _SYNC_LOCKS[hash(path.name) % len(_SYNC_LOCKS)]:
            current = GALLERY_LIBRARY.get_item(item['provider'], path.name)
            if not current or current.get('cloud_url'):
                return current or item
            pushed = CLOUD_GALLERY.push_image(path.read_bytes(), path.name)
            return _remember_image(path, {'cloud_url': pushed['url'], 'cloud_provider': pushed['provider'],
                                          'cloud_synced_at': int(time.time() * 1000)})
    except Exception:
        log.warning('云图床自动同步失败，已保留本地图库记录')
        return {**item, 'cloud_sync_failed': True}


def _scan_gallery():
    for path in IMAGE_CACHE.path.glob('koma_*'):
        try:
            if (not path.is_symlink() and path.is_file()
                    and path.stat().st_size <= (MAX_VIDEO_BYTES if VIDEO_NAME.fullmatch(path.name) else 32*1024*1024)
                    and _IMAGE_NAME_RE.fullmatch(path.name)):
                _remember_image(path)
        except (ImageFetchError,ValueError,OSError):
            continue


def _parse_bool_flag(value: str | None) -> bool | None:
    if value is None:
        return None
    cleaned = value.strip().lower()
    if not cleaned:
        return None
    return cleaned in ('1', 'true', 'yes', 'on')


def _parse_batch_items(raw_items) -> list[tuple[str, str]]:
    if not isinstance(raw_items, list) or not raw_items or len(raw_items) > 200:
        raise ValueError('items 应为 1–200 项的非空列表')
    parsed: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    default_provider = _gallery_provider()
    for entry in raw_items:
        if isinstance(entry, str) and ':' in entry:
            provider, name = entry.split(':', 1)
        elif isinstance(entry, dict):
            provider = entry.get('provider') or default_provider
            name = entry.get('name')
        elif isinstance(entry, (list, tuple)) and len(entry) == 2:
            provider, name = entry
        else:
            raise ValueError('批量项目格式无效')
        if provider not in ('colab', 'kaggle') or not isinstance(name, str) or not _IMAGE_NAME_RE.fullmatch(name):
            raise ValueError('批量项目包含无效的图片标识')
        key = (provider, name)
        if key not in seen:
            seen.add(key)
            parsed.append(key)
    return parsed


def _parse_tags_text(values: list[str]) -> list[str]:
    out: list[str] = []
    for raw in values:
        text = raw.strip()
        if not text:
            continue
        if text.startswith('['):
            try:
                loaded = json.loads(text)
            except ValueError:
                raise ValueError('tags JSON 格式无效') from None
            if not isinstance(loaded, list):
                raise ValueError('tags 应为字符串列表')
            out.extend(loaded)
        else:
            out.extend(part.strip() for part in text.split(',') if part.strip())
    return out


def _normalize_import_image_to_png(raw: bytes) -> bytes:
    if not raw:
        raise ImageFetchError(400, '导入图片内容为空')
    if len(raw) > MAX_IMAGE_BYTES:
        raise ImageFetchError(413, '图片超过 32 MB 限制')
    if raw.startswith(b'\x89PNG\r\n\x1a\n'):
        if not _valid_png(raw):
            raise ImageFetchError(400, 'PNG 图片数据无效或已损坏')
        return raw
    is_jpeg = raw.startswith(b'\xff\xd8\xff')
    is_webp = len(raw) >= 12 and raw[:4] == b'RIFF' and raw[8:12] == b'WEBP'
    if not (is_jpeg or is_webp):
        raise ImageFetchError(400, '仅支持导入 PNG、JPEG 或 WebP 图片')
    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise ImageFetchError(400, '当前环境缺少 Pillow，无法转换 JPEG/WebP，请直接上传 PNG') from None
    try:
        with Image.open(io.BytesIO(raw)) as img:
            if img.format not in ('JPEG', 'WEBP'):
                raise ImageFetchError(400, '仅支持导入 PNG、JPEG 或 WebP 图片')
            w, h = img.size
            if not (1 <= w <= 32768 and 1 <= h <= 32768) or w * h > 64_000_000:
                raise ImageFetchError(400, '图片尺寸超出允许范围')
            img = ImageOps.exif_transpose(img)
            if img.mode not in ('RGB', 'RGBA'):
                has_alpha = 'A' in img.getbands() or (img.mode == 'P' and 'transparency' in img.info)
                img = img.convert('RGBA' if has_alpha else 'RGB')
            buf = io.BytesIO()
            img.save(buf, format='PNG')
            converted = buf.getvalue()
    except ImageFetchError:
        raise
    except Exception:
        raise ImageFetchError(400, '图片解码失败，请确认文件为有效的 JPEG 或 WebP') from None
    if len(converted) > MAX_IMAGE_BYTES:
        raise ImageFetchError(413, '转换后的 PNG 图片超过 32 MB 限制')
    if not _valid_png(converted):
        raise ImageFetchError(400, '转换后的 PNG 图片无效')
    return converted


def _decode_json_import_image(value) -> bytes:
    if not isinstance(value, str) or not value.strip():
        raise ImageFetchError(400, 'image 应为非空 base64 字符串或 Data URI')
    cleaned = value.strip()
    if cleaned.lower().startswith('data:'):
        match = _DATA_URI_RE.match(cleaned)
        if not match:
            raise ImageFetchError(400, '仅支持 PNG、JPEG 或 WebP Base64 Data URI')
        mime = match.group(1).strip().lower()
        if mime not in _ALLOWED_IMPORT_DATA_MIMES:
            raise ImageFetchError(400, '仅支持导入 PNG、JPEG 或 WebP 图片')
        b64_text = match.group(2)
    else:
        b64_text = cleaned
    compact = re.sub(r'\s+', '', b64_text)
    if not compact:
        raise ImageFetchError(400, '图片 base64 内容为空')
    try:
        return base64.b64decode(compact, validate=True)
    except ValueError:
        raise ImageFetchError(400, '图片 base64 编码无效') from None


def _parse_multipart_import(content_type: str, body: bytes) -> tuple[list[bytes], dict]:
    if '\r' in content_type or '\n' in content_type:
        raise ImageFetchError(400, '无效的 Content-Type 请求头')
    header = f'Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n'.encode('latin-1', 'ignore')
    msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(header + body)
    if not msg.is_multipart():
        raise ImageFetchError(400, 'multipart 表单格式无效')
    files: list[bytes] = []
    meta: dict = {}
    raw_tags: list[str] = []
    for part in msg.iter_parts():
        field_name = part.get_param('name', header='content-disposition')
        payload = part.get_payload(decode=True) or b''
        if field_name in ('file', 'files', 'files[]'):
            if len(files) >= _MAX_IMPORT_FILES:
                raise ImageFetchError(400, f'单次最多导入 {_MAX_IMPORT_FILES} 张图片')
            files.append(payload)
        elif field_name == 'tags':
            raw_tags.append(payload.decode('utf-8', 'strict'))
        elif field_name in ('project', 'prompt', 'basePrompt', 'neg', 'wf'):
            text = payload.decode('utf-8', 'strict')
            if text or field_name == 'project':
                meta[field_name] = text
    if raw_tags:
        meta['tags'] = _parse_tags_text(raw_tags)
    return files, meta


def _allocate_import_name(provider: str, extension='png') -> str:
    ts = int(time.time())
    for _ in range(16):
        candidate = f'koma_{ts}_{secrets.token_hex(4)}.{extension}'
        if not (IMAGE_CACHE.path / candidate).exists() and not GALLERY_LIBRARY.is_deleted(provider, candidate):
            return candidate
    raise ImageFetchError(503, '无法生成唯一的图片文件名，请重试')


def _import_images_sync(raw_images: list[bytes], metadata: dict, generated=False) -> list[dict]:
    if not raw_images:
        raise ImageFetchError(400, '请提供至少一张图片文件')
    if len(raw_images) > _MAX_IMPORT_FILES:
        raise ImageFetchError(400, f'单次最多导入 {_MAX_IMPORT_FILES} 张图片')
    _gallery_metadata(metadata)  # Validate metadata before writing any files.
    pngs = [_normalize_import_image_to_png(raw) for raw in raw_images]
    provider = _gallery_provider()
    imported: list[dict] = []
    for png_bytes in pngs:
        name = _allocate_import_name(provider)
        path = IMAGE_CACHE.store_png(name, png_bytes)
        item = _remember_image(path, metadata)
        imported.append(_gallery_item(_sync_generated_image(path, item) if generated else item))
    return imported


# ---------------------------------------------------------------- recent results
# 浏览器断线后网关仍会跑完并保存图片，记在「最近完成」列表里（有上限）。面板定期
# 及前端重连时拉取，把图片存入缓存和图库；按 job_id 和文件名去重，重复拉取不会重复入库。
RECENT_RESULT_FIELDS = ('prompt', 'neg', 'seed', 'steps', 'size', 'upscale')
RECENT_IMPORT_LOCK = threading.Lock()
RECENT_IMPORTED: collections.OrderedDict = collections.OrderedDict()   # job_id -> 已处理的条目
RECENT_IMPORTED_LIMIT = 200
RECENT_SYNC = {'at': 0.0, 'running': False}
RECENT_SYNC_SECONDS = 30
_JOB_ID = re.compile(r'[0-9a-f]{32}')
_IMAGE_NAME = re.compile(r'koma_\d{1,13}_[0-9a-f]{8}\.png')


def _recent_gallery_enabled() -> bool:
    return bool(COLAB_CONTROL) or _gallery_provider() == 'kaggle'


def _fetch_recent(url):
    try:
        response = httpx.get(url.rstrip('/') + '/recent-results', headers=gateway_headers(), timeout=8)
        if response.status_code == 404:
            return []       # 旧版网关没有这个接口
        response.raise_for_status()
        items = response.json().get('items')
        return items if isinstance(items, list) else []
    except (httpx.HTTPError, ValueError, AttributeError):
        return []


def _import_recent_item(raw, url):
    """处理一个网关条目；返回给前端的条目，或 None 表示暂时无法处理、下次重试。"""
    job_id = raw.get('job_id')
    if raw.get('status') == 'error':
        message = raw.get('message') if isinstance(raw.get('message'), str) else ''
        return {'job_id': job_id, 'status': 'error', 'message': message[:300] or '生成失败'}
    name = raw.get('name')
    if raw.get('status') != 'complete' or not isinstance(name, str) or not _IMAGE_NAME.fullmatch(name):
        return {'job_id': job_id, 'status': 'error', 'message': '网关返回的结果无效'}
    metadata = {key: raw[key] for key in RECENT_RESULT_FIELDS if raw.get(key) is not None}
    finished = raw.get('finished_at')
    if type(finished) in (int, float) and 0 < finished < 32503680000:
        metadata['t'] = int(finished * 1000)
    try:
        path = _fetch_gallery_image(name, url)
        try:
            item = _remember_image(path, metadata)
        except ValueError:
            item = _remember_image(path)          # 参数不合规时至少保住图片
    except ImageFetchError as exc:
        if exc.status == 404 and GALLERY_LIBRARY.is_deleted(_gallery_provider(), name):
            return {'job_id': job_id, 'status': 'deleted', 'name': name}
        return None
    except ValueError:      # GalleryError：期间被用户删除
        return {'job_id': job_id, 'status': 'deleted', 'name': name}
    except (OSError, sqlite3.Error):
        return None
    return {**_gallery_item(_sync_generated_image(path, item)), 'job_id': job_id, 'status': 'complete'}


def import_recent_results(url=None) -> list[dict]:
    """拉取网关最近完成的任务并入库，返回面板可用的条目（最新在前）。"""
    url = url or STATE.get('url')
    if not url or not _recent_gallery_enabled():
        return []
    raw_items = _fetch_recent(url)
    results = []
    with RECENT_IMPORT_LOCK:
        for raw in raw_items[:100]:
            if not isinstance(raw, dict) or not isinstance(raw.get('job_id'), str) or not _JOB_ID.fullmatch(raw['job_id']):
                continue
            known = RECENT_IMPORTED.get(raw['job_id'])
            if known is not None and known['status'] == 'complete' and GALLERY_LIBRARY.is_deleted(known['provider'], known['name']):
                # 入库后又被用户删除：不能再交给前端补回历史。
                known = RECENT_IMPORTED[raw['job_id']] = {'job_id': raw['job_id'], 'status': 'deleted', 'name': known['name']}
            if known is None:
                known = _import_recent_item(raw, url)
                if known is None:
                    continue
                RECENT_IMPORTED[raw['job_id']] = known
                while len(RECENT_IMPORTED) > RECENT_IMPORTED_LIMIT:
                    RECENT_IMPORTED.popitem(last=False)
            results.append(known)
    return results


def _maybe_import_recent(now=None):
    """poller 调用：就绪时定期在后台线程入库，不阻塞状态轮询。"""
    now = time.time() if now is None else now
    with LOCK:
        url, phase = STATE.get('url'), STATE['phase']
        if (phase != 'ready' or not url or not _recent_gallery_enabled() or RECENT_SYNC['running']
                or now - RECENT_SYNC['at'] < RECENT_SYNC_SECONDS):
            return False
        RECENT_SYNC.update(at=now, running=True)

    def run():
        try:
            import_recent_results(url)
        except Exception as exc:
            log.warning('最近结果入库失败：%s', str(exc)[:200])
        finally:
            with LOCK:
                RECENT_SYNC['running'] = False
    try:
        threading.Thread(target=run, name='koma-recent-results', daemon=True).start()
    except Exception:
        with LOCK:
            RECENT_SYNC['running'] = False
        raise
    return True


@app.get('/api/recent-results')
async def api_recent_results():
    if not _recent_gallery_enabled():
        return {'items': [], 'available': False}
    try:
        items = await asyncio.to_thread(import_recent_results)
    except (OSError, sqlite3.Error):
        return JSONResponse({'error': '图库暂不可用，请稍后重试'}, status_code=503)
    return {'items': items, 'available': True}


@app.get('/api/gallery')
async def gallery_listing(
    limit: int = 200,
    offset: int = 0,
    project: str | None = None,
    tag: str | None = None,
    provider: str | None = None,
    favorite: str | None = None,
    cloud: str | None = None,
    q: str | None = None,
):
    try:
        await asyncio.to_thread(_scan_gallery)
        result = await asyncio.to_thread(
            GALLERY_LIBRARY.listing,
            limit=limit,
            offset=offset,
            project=project,
            tag=tag,
            provider=provider,
            favorite=_parse_bool_flag(favorite),
            cloud=_parse_bool_flag(cloud),
            q=q,
            include_projects=True,
        )
        return {**result,'items':[_gallery_item(item) for item in result['items']]}
    except ValueError as exc:
        return JSONResponse({'error':str(exc)},status_code=400)
    except (OSError,sqlite3.Error):
        return JSONResponse({'error':'图库暂不可用，请稍后重试'},status_code=503)


@app.post('/api/gallery')
async def gallery_save(req: Request):
    body = await _read_json(req)
    name = body.get('name')
    if name is None and isinstance(body.get('url'),str):
        parsed = urllib.parse.urlsplit(body['url'])
        upstream = urllib.parse.urlsplit(STATE.get('url') or '')
        allowed = {req.url.netloc,upstream.netloc}
        if parsed.netloc and parsed.netloc not in allowed:
            return JSONResponse({'error':'请提供当前生成结果的文件名'},status_code=400)
        name = parsed.path.rsplit('/',1)[-1]
    if (not isinstance(name,str) or not _IMAGE_NAME_RE.fullmatch(name)
            or body.get('provider',_gallery_provider()) != _gallery_provider()):
        return JSONResponse({'error':'图片文件名或来源无效'},status_code=400)
    try:
        path = await asyncio.to_thread(_fetch_gallery_image,name)
        item = await asyncio.to_thread(_remember_image,path,body)
        item = await asyncio.to_thread(_sync_generated_image, path, item)
        return {'ok':True,'item':_gallery_item(item)}
    except ImageFetchError as exc:
        return JSONResponse({'error':exc.message},status_code=exc.status)
    except ValueError as exc:
        return JSONResponse({'error':str(exc)},status_code=400)
    except (OSError,sqlite3.Error):
        return JSONResponse({'error':'图库保存暂未完成，请重试'},status_code=503)


@app.get('/api/gallery/projects')
async def gallery_projects_list():
    try:
        await asyncio.to_thread(_scan_gallery)
        projects = await asyncio.to_thread(GALLERY_LIBRARY.list_projects)
        return {'projects': projects}
    except (OSError, sqlite3.Error):
        return JSONResponse({'error': '图库项目读取失败，请稍后重试'}, status_code=503)


@app.post('/api/gallery/projects')
async def gallery_projects_create(req: Request):
    body = await _read_json(req)
    try:
        project = await asyncio.to_thread(GALLERY_LIBRARY.create_project, body.get('name'))
        return {'ok': True, 'project': project}
    except ValueError as exc:
        return JSONResponse({'error': str(exc)}, status_code=400)
    except (OSError, sqlite3.Error):
        return JSONResponse({'error': '项目创建失败，请稍后重试'}, status_code=503)


@app.patch('/api/gallery/projects/{name}')
async def gallery_projects_rename(name: str, req: Request):
    body = await _read_json(req)
    new_name = body.get('new_name') if 'new_name' in body else body.get('name')
    try:
        project = await asyncio.to_thread(GALLERY_LIBRARY.rename_project, name, new_name)
        return {'ok': True, 'project': project}
    except GalleryNotFoundError as exc:
        return JSONResponse({'error': str(exc)}, status_code=404)
    except GalleryConflictError as exc:
        return JSONResponse({'error': str(exc)}, status_code=409)
    except ValueError as exc:
        return JSONResponse({'error': str(exc)}, status_code=400)
    except (OSError, sqlite3.Error):
        return JSONResponse({'error': '项目重命名失败，请稍后重试'}, status_code=503)


@app.delete('/api/gallery/projects/{name}')
async def gallery_projects_delete(name: str):
    try:
        result = await asyncio.to_thread(GALLERY_LIBRARY.delete_project, name)
        return {'ok': True, **result}
    except ValueError as exc:
        return JSONResponse({'error': str(exc)}, status_code=400)
    except (OSError, sqlite3.Error):
        return JSONResponse({'error': '项目删除失败，请稍后重试'}, status_code=503)


def _batch_zip_sync(items: list[tuple[str, str]]) -> pathlib.Path:
    if len(items) > _MAX_ZIP_ITEMS:
        raise ImageFetchError(400, f'单次最多导出 {_MAX_ZIP_ITEMS} 张图片')
    current_provider = _gallery_provider()
    handle = tempfile.NamedTemporaryFile(prefix='koma-gallery-', suffix='.zip', delete=False)
    archive_path = pathlib.Path(handle.name)
    handle.close()
    total_bytes = 0
    written = 0
    try:
        with zipfile.ZipFile(archive_path, 'w', zipfile.ZIP_STORED) as zf:
            for provider, name in items:
                if provider != current_provider:
                    continue
                try:
                    path = _fetch_gallery_image(name)
                    size = path.stat().st_size
                except (ImageFetchError, OSError):
                    continue
                total_bytes += size
                if total_bytes > _MAX_ZIP_TOTAL_BYTES:
                    raise ImageFetchError(413, '导出压缩包超过 256 MB 限制，请分批导出')
                meta = GALLERY_LIBRARY.get_item(provider, name) or {'provider': provider, 'name': name}
                zf.write(path, name)
                zf.writestr(f'{pathlib.Path(name).stem}.json', json.dumps(meta, ensure_ascii=False, indent=2).encode('utf-8'))
                written += 1
        if not written:
            raise ImageFetchError(404, '没有可导出的作品')
        if archive_path.stat().st_size > _MAX_ZIP_TOTAL_BYTES:
            raise ImageFetchError(413, '导出压缩包超过 256 MB 限制，请分批导出')
        return archive_path
    except BaseException:
        archive_path.unlink(missing_ok=True)
        raise


def _batch_delete_sync(items: list[tuple[str, str]], delete_cloud: bool) -> dict:
    current_provider = _gallery_provider()
    deleted = 0
    skipped = 0
    cloud_urls: list[str] = []
    for provider, name in items:
        if provider != current_provider:
            skipped += 1
            continue
        existing = GALLERY_LIBRARY.get_item(provider, name) if delete_cloud else None
        if existing and existing.get('cloud_url'):
            cloud_urls.append(existing['cloud_url'])
        deleted_db = GALLERY_LIBRARY.delete(provider, name)
        removed_disk = IMAGE_CACHE.discard(name)
        if deleted_db or removed_disk:
            deleted += 1
    cloud_deleted = 0
    cloud_error = None
    if delete_cloud and cloud_urls:
        try:
            res = CLOUD_GALLERY.delete_remote(cloud_urls)
            cloud_deleted = res.get('deleted', 0)
        except CloudGalleryError as exc:
            cloud_error = exc.message
    payload = {'ok': True, 'action': 'delete', 'deleted': deleted, 'skipped': skipped, 'cloud_deleted': cloud_deleted}
    if cloud_error:
        payload['cloud_error'] = cloud_error
    return payload


def _batch_cloud_push_sync(items: list[tuple[str, str]]) -> dict:
    # Fail fast when cloud gallery endpoint is not configured.
    if not CLOUD_GALLERY.public_config().get('configured'):
        raise CloudGalleryError(400, '云图床尚未配置端点地址')
    current_provider = _gallery_provider()
    results = []
    errors = []
    for provider, name in items:
        if provider != current_provider:
            errors.append({'provider': provider, 'name': name, 'error': '仅支持推送当前面板来源的图片'})
            continue
        if VIDEO_NAME.fullmatch(name):
            errors.append({'provider': provider, 'name': name, 'error': '当前云图床仅支持 PNG，视频保存在工作台图库'})
            continue
        try:
            path = _fetch_gallery_image(name)
            png_bytes = path.read_bytes()
            pushed = CLOUD_GALLERY.push_image(png_bytes, name)
            synced_at = int(time.time() * 1000)
            updated_item = _remember_image(path, {
                'cloud_url': pushed['url'],
                'cloud_provider': pushed['provider'],
                'cloud_synced_at': synced_at,
            })
            results.append({
                'provider': provider,
                'name': name,
                'ok': True,
                'cloud_url': pushed['url'],
                'cloud_provider': pushed['provider'],
                'cloud_synced_at': synced_at,
                'item': _gallery_item(updated_item),
            })
        except (CloudGalleryError, ImageFetchError, ValueError, OSError, sqlite3.Error) as exc:
            errors.append({'provider': provider, 'name': name, 'error': str(exc)})
    return {
        'ok': len(results) > 0,
        'action': 'cloud_push',
        'pushed': len(results),
        'results': results,
        'errors': errors,
    }


def _batch_tag_sync(items: list[tuple[str, str]], tags, tag_mode: str) -> int:
    validated = _gallery_metadata({'tags': tags}).get('tags', [])
    if tag_mode in ('replace', 'set'):
        return GALLERY_LIBRARY.batch_update(items, tags=validated)
    if tag_mode not in ('add', 'remove'):
        raise ValueError('tag_mode 仅支持 replace、set、add 或 remove')
    updated = 0
    for provider, name in items:
        existing = GALLERY_LIBRARY.get_item(provider, name)
        if not existing:
            continue
        current_tags = list(existing.get('tags') or [])
        if tag_mode == 'add':
            merged = current_tags + validated
        else:
            drop = {t.lower() for t in validated}
            merged = [t for t in current_tags if t.lower() not in drop]
        GALLERY_LIBRARY.record(provider, name, {'tags': merged})
        updated += 1
    return updated


@app.post('/api/gallery/batch')
async def gallery_batch(req: Request):
    body = await _read_json(req)
    action = body.get('action')
    if not isinstance(action, str):
        return JSONResponse({'error': '缺少批量操作类型 action'}, status_code=400)
    try:
        items = _parse_batch_items(body.get('items'))
        if action == 'move':
            project = body.get('project')
            if project is None:
                return JSONResponse({'error': 'move 操作需要提供 project 字段'}, status_code=400)
            if project == '__none__':
                project = ''
            updated = await asyncio.to_thread(GALLERY_LIBRARY.batch_update, items, project=project)
            return {'ok': True, 'action': 'move', 'updated': updated, 'project': project}
        if action == 'tag':
            if 'tags' not in body or body.get('tags') is None:
                return JSONResponse({'error': 'tag 操作需要提供 tags 列表'}, status_code=400)
            tag_mode = body.get('mode') or body.get('tag_mode') or 'replace'
            updated = await asyncio.to_thread(_batch_tag_sync, items, body.get('tags'), tag_mode)
            return {'ok': True, 'action': 'tag', 'updated': updated}
        if action == 'favorite':
            favorite = body.get('favorite')
            if type(favorite) is not bool:
                return JSONResponse({'error': 'favorite 操作需要提供布尔值 favorite'}, status_code=400)
            updated = await asyncio.to_thread(GALLERY_LIBRARY.batch_update, items, favorite=favorite)
            return {'ok': True, 'action': 'favorite', 'updated': updated, 'favorite': favorite}
        if action == 'delete':
            raw_delete_cloud = body.get('delete_cloud')
            if raw_delete_cloud is None:
                delete_cloud = await asyncio.to_thread(CLOUD_GALLERY.should_delete_remote)
            elif type(raw_delete_cloud) is bool:
                delete_cloud = raw_delete_cloud
            else:
                return JSONResponse({'error': 'delete_cloud 应为布尔值'}, status_code=400)
            return await asyncio.to_thread(_batch_delete_sync, items, delete_cloud)
        if action == 'zip':
            zip_path = await asyncio.to_thread(_batch_zip_sync, items)
            filename = f'koma-gallery-{int(time.time())}.zip'
            return StreamingResponse(
                _iter_file_chunks(zip_path, 0, zip_path.stat().st_size, remove=True),
                media_type='application/zip',
                headers={
                    'Content-Disposition': f'attachment; filename="{filename}"',
                    'Cache-Control': 'no-store',
                    'X-Content-Type-Options': 'nosniff',
                    'Content-Length': str(zip_path.stat().st_size),
                },
            )
        if action == 'cloud_push':
            res = await asyncio.to_thread(_batch_cloud_push_sync, items)
            status = 200 if res['pushed'] > 0 else 502
            return JSONResponse(res, status_code=status)
        return JSONResponse({'error': f'不支持的批量操作：{action}'}, status_code=400)
    except CloudGalleryError as exc:
        return JSONResponse({'error': exc.message}, status_code=exc.status)
    except ImageFetchError as exc:
        return JSONResponse({'error': exc.message}, status_code=exc.status)
    except ValueError as exc:
        return JSONResponse({'error': str(exc)}, status_code=400)
    except (OSError, sqlite3.Error):
        return JSONResponse({'error': '批量操作暂未完成，请重试'}, status_code=503)


@app.post('/api/gallery/media')
async def gallery_media_import(req: Request):
    temporary = None
    name = None
    try:
        mime = req.headers.get('content-type', '').split(';')[0].strip().lower()
        if mime not in ('video/mp4', 'video/webm'):
            return JSONResponse({'error': '仅支持原始 MP4 / WebM 视频流'}, status_code=415)
        encoded = req.headers.get('x-koma-metadata', '')
        if len(encoded.encode('utf-8')) > 16 * 1024:
            return JSONResponse({'error': '媒体元数据不能超过 16 KiB'}, status_code=413)
        try:
            raw = urllib.parse.unquote(encoded, encoding='utf-8', errors='strict') if encoded else '{}'
            metadata = json.loads(raw)
            if not isinstance(metadata, dict):
                raise ValueError
            metadata = _gallery_metadata(metadata)
        except (ValueError, UnicodeError, RecursionError):
            return JSONResponse({'error': '媒体元数据格式无效'}, status_code=400)
        if metadata.get('media_type', 'video') != 'video' or metadata.get('mime_type', mime) != mime:
            return JSONResponse({'error': '媒体类型与视频内容不匹配'}, status_code=400)
        poster = metadata.get('poster_name')
        if poster:
            provider = _gallery_provider()
            if not GALLERY_LIBRARY.get_item(provider, poster) or GALLERY_LIBRARY.is_deleted(provider, poster):
                return JSONResponse({'error': '请先将封面 PNG 导入当前图库'}, status_code=400)
            await asyncio.to_thread(IMAGE_CACHE.fetch, None, poster, None)
        declared = req.headers.get('content-length', '').lstrip('0')
        if re.fullmatch(r'[0-9]+', declared) and (len(declared) > 9 or int(declared) > MAX_VIDEO_BYTES):
            return JSONResponse({'error': '视频超过 100 MB 限制'}, status_code=413)
        name = _allocate_import_name(_gallery_provider(), 'mp4' if mime == 'video/mp4' else 'webm')
        with tempfile.NamedTemporaryFile(dir=IMAGE_CACHE.path, prefix='.media-', delete=False) as output:
            temporary = pathlib.Path(output.name)
            temporary.chmod(0o600)
            size = 0
            async for chunk in req.stream():
                size += len(chunk)
                if size > MAX_VIDEO_BYTES:
                    return JSONResponse({'error': '视频超过 100 MB 限制'}, status_code=413)
                await asyncio.to_thread(output.write, chunk)
            await asyncio.to_thread(output.flush)
            await asyncio.to_thread(os.fsync, output.fileno())
        path = await asyncio.to_thread(IMAGE_CACHE.commit_video, name, temporary)
        try:
            item = await asyncio.to_thread(_remember_image, path, {'operation': 'import', **metadata})
        except Exception:
            await asyncio.to_thread(IMAGE_CACHE.discard, name)
            raise
        return {'ok': True, 'items': [_gallery_item(item)]}
    except ImageFetchError as exc:
        return JSONResponse({'error': exc.message}, status_code=exc.status)
    except (ValueError, UnicodeError):
        return JSONResponse({'error': '媒体元数据无效'}, status_code=400)
    except (OSError, sqlite3.Error):
        return JSONResponse({'error': '视频导入暂未完成，请重试'}, status_code=503)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@app.post('/api/gallery/import')
async def gallery_import(req: Request):
    content_type = req.headers.get('content-type', '')
    raw_body = bytearray()
    async for chunk in req.stream():
        raw_body.extend(chunk)
        if len(raw_body) > _MAX_IMPORT_BODY_BYTES:
            return JSONResponse({'error': '导入请求体超过 64 MB 限制'}, status_code=413)
    body_bytes = bytes(raw_body)
    try:
        if content_type.lower().startswith('multipart/form-data'):
            raw_images, meta = await asyncio.to_thread(_parse_multipart_import, content_type, body_bytes)
        else:
            try:
                body = json.loads(body_bytes) if body_bytes else {}
            except (ValueError, UnicodeError):
                return JSONResponse({'error': '请求体必须是合法 JSON 对象'}, status_code=422)
            if not isinstance(body, dict):
                return JSONResponse({'error': '请求体必须是 JSON 对象'}, status_code=422)
            raw_images = []
            if 'image' in body and body['image'] is not None:
                raw_images.append(_decode_json_import_image(body['image']))
            elif isinstance(body.get('images'), list):
                if len(body['images']) > _MAX_IMPORT_FILES:
                    return JSONResponse({'error': f'单次最多导入 {_MAX_IMPORT_FILES} 张图片'}, status_code=400)
                raw_images = [_decode_json_import_image(entry) for entry in body['images']]
            meta = {k: body[k] for k in ('project', 'prompt', 'basePrompt', 'neg', 'wf', 'tags', 'favorite', 'steps', 'seed', 'artist')
                    if k in body and body[k] is not None}
        generated = req.headers.get('X-Koma-Generated') == 'external'
        imported = await asyncio.to_thread(_import_images_sync, raw_images, meta, generated)
        return {'ok': True, 'count': len(imported), 'item': imported[0], 'items': imported}
    except ImageFetchError as exc:
        return JSONResponse({'error': exc.message}, status_code=exc.status)
    except (ValueError, UnicodeDecodeError) as exc:
        return JSONResponse({'error': str(exc)}, status_code=400)
    except (OSError, sqlite3.Error):
        return JSONResponse({'error': '图片导入暂未完成，请重试'}, status_code=503)


@app.delete('/api/gallery/{provider}/{name}')
async def gallery_delete(provider: str,name: str):
    if provider != _gallery_provider() or not _IMAGE_NAME_RE.fullmatch(name):
        raise HTTPException(status_code=404)
    try:
        cloud_url = None
        if await asyncio.to_thread(CLOUD_GALLERY.should_delete_remote):
            existing = await asyncio.to_thread(GALLERY_LIBRARY.get_item, provider, name)
            cloud_url = existing.get('cloud_url') if existing else None
        deleted=await asyncio.to_thread(GALLERY_LIBRARY.delete,provider,name)
        removed=await asyncio.to_thread(IMAGE_CACHE.discard,name)
        if cloud_url:
            try:
                await asyncio.to_thread(CLOUD_GALLERY.delete_remote, [cloud_url])
            except CloudGalleryError as exc:
                log.warning('云图床同步删除失败（已删除本地作品）：%s', exc.message)
        return {'ok':True,'deleted':deleted or removed}
    except ImageFetchError as exc:
        return JSONResponse({'error':exc.message},status_code=exc.status)
    except (OSError,sqlite3.Error):
        return JSONResponse({'error':'图库删除暂未完成，请重试'},status_code=503)


@app.get('/api/gallery/{provider}/{name}/cached')
def gallery_original_cached(provider: str, name: str):
    """Verify the local PNG without ever fetching it from the GPU."""
    if provider != _gallery_provider() or not _IMAGE_NAME.fullmatch(name):
        return JSONResponse({'error': '图片不存在'}, status_code=404)
    try:
        cached = (GALLERY_LIBRARY.get_item(provider, name) is not None
                  and IMAGE_CACHE.has_original(name)
                  and not GALLERY_LIBRARY.is_deleted(provider, name))
    except (ImageFetchError, OSError, sqlite3.Error):
        return JSONResponse({'error': '暂时无法核验原图'}, status_code=503)
    return JSONResponse({'cached': cached}, headers={'Cache-Control': 'no-store'})


@app.get('/api/gallery/{provider}/{name}/thumbnail')
async def gallery_thumbnail(provider: str, name: str):
    if provider != _gallery_provider() or not _IMAGE_NAME_RE.fullmatch(name):
        raise HTTPException(status_code=404)
    try:
        data, media_type = await asyncio.to_thread(_fetch_gallery_variant, name, 'thumbnail')
        return Response(
            data,
            media_type=media_type,
            headers={
                'Cache-Control': 'private, max-age=31536000, immutable',
                'X-Content-Type-Options': 'nosniff',
            },
        )
    except ImageFetchError as exc:
        return JSONResponse({'error': exc.message}, status_code=exc.status)
    except (OSError, sqlite3.Error):
        return JSONResponse({'error': '缩略图读取失败，请重试'}, status_code=503)


@app.get('/api/gallery/{provider}/{name}/preview')
async def gallery_preview(provider: str, name: str):
    if provider != _gallery_provider() or not _IMAGE_NAME_RE.fullmatch(name):
        raise HTTPException(status_code=404)
    try:
        data, media_type = await asyncio.to_thread(_fetch_gallery_variant, name, 'preview')
        return Response(
            data,
            media_type=media_type,
            headers={
                'Cache-Control': 'private, max-age=31536000, immutable',
                'X-Content-Type-Options': 'nosniff',
            },
        )
    except ImageFetchError as exc:
        return JSONResponse({'error': exc.message}, status_code=exc.status)
    except (OSError, sqlite3.Error):
        return JSONResponse({'error': '预览图读取失败，请重试'}, status_code=503)


@app.get('/api/cloud-gallery/config')
async def cloud_gallery_config_get():
    try:
        return await asyncio.to_thread(CLOUD_GALLERY.public_config)
    except CloudGalleryError as exc:
        return JSONResponse({'error': exc.message}, status_code=exc.status)


@app.put('/api/cloud-gallery/config')
async def cloud_gallery_config_put(req: Request):
    body = await _read_json(req)
    try:
        cfg = await asyncio.to_thread(CLOUD_GALLERY.update_config, body)
        return {'ok': True, **cfg}
    except CloudGalleryError as exc:
        return JSONResponse({'error': exc.message}, status_code=exc.status)
    except ValueError as exc:
        return JSONResponse({'error': str(exc)}, status_code=400)


@app.post('/api/cloud-gallery/test')
async def cloud_gallery_test(req: Request):
    raw = await req.body()
    override = None
    if raw and raw.strip():
        try:
            parsed = json.loads(raw)
        except (ValueError, UnicodeError):
            return JSONResponse({'ok': False, 'error': '请求体必须是合法 JSON 对象'}, status_code=422)
        if not isinstance(parsed, dict):
            return JSONResponse({'ok': False, 'error': '请求体必须是 JSON 对象'}, status_code=422)
        override = parsed or None
    try:
        return await asyncio.to_thread(CLOUD_GALLERY.test_connection, override)
    except CloudGalleryError as exc:
        return JSONResponse({'ok': False, 'error': exc.message}, status_code=exc.status)


@app.post('/api/cloud-gallery/push')
async def cloud_gallery_push(req: Request):
    body = await _read_json(req)
    provider = body.get('provider', _gallery_provider())
    name = body.get('name')
    if provider != _gallery_provider() or not isinstance(name, str) or not _IMAGE_NAME_RE.fullmatch(name):
        return JSONResponse({'error': '图片文件名或来源无效'}, status_code=400)
    if VIDEO_NAME.fullmatch(name):
        return JSONResponse({'error': '当前云图床仅支持 PNG，视频保存在工作台图库'}, status_code=400)
    try:
        path = await asyncio.to_thread(_fetch_gallery_image, name)
        png_bytes = await asyncio.to_thread(path.read_bytes)
        pushed = await asyncio.to_thread(CLOUD_GALLERY.push_image, png_bytes, name)
        synced_at = int(time.time() * 1000)
        item = await asyncio.to_thread(_remember_image, path, {
            'cloud_url': pushed['url'],
            'cloud_provider': pushed['provider'],
            'cloud_synced_at': synced_at,
        })
        return {
            'ok': True,
            'url': pushed['url'],
            'cloud_url': pushed['url'],
            'provider': pushed['provider'],
            'cloud_provider': pushed['provider'],
            'cloud_synced_at': synced_at,
            'item': _gallery_item(item),
        }
    except CloudGalleryError as exc:
        return JSONResponse({'error': exc.message}, status_code=exc.status)
    except ImageFetchError as exc:
        return JSONResponse({'error': exc.message}, status_code=exc.status)
    except ValueError as exc:
        return JSONResponse({'error': str(exc)}, status_code=400)
    except (OSError, sqlite3.Error):
        return JSONResponse({'error': '云图床同步失败，请稍后重试'}, status_code=503)


@app.post('/api/cloud-gallery/delete-remote')
async def cloud_gallery_delete_remote(req: Request):
    body = await _read_json(req)
    urls = body.get('urls')
    if urls is None and isinstance(body.get('url'), str):
        urls = [body['url']]
    try:
        result = await asyncio.to_thread(CLOUD_GALLERY.delete_remote, urls)
        cleared = await asyncio.to_thread(GALLERY_LIBRARY.clear_cloud_urls, result['urls'])
        return {'ok': True, 'deleted': result['deleted'], 'cleared': cleared, 'urls': result['urls']}
    except CloudGalleryError as exc:
        return JSONResponse({'error': exc.message}, status_code=exc.status)
    except (OSError, sqlite3.Error):
        return JSONResponse({'error': '云图床删除后更新图库失败，请重试'}, status_code=503)


@app.get("/v1/models")
@app.get("/models")
@app.post("/v1/images/generations")
@app.post("/v1/chat/completions")
@app.post("/chat/completions")
@app.post("/images/generations")
@app.post("/v1/images/edits")
@app.post("/images/edits")
@app.post("/ai/generate-image")
@app.post("/ai/generate-image-stream")
@app.post("/ai/upscale")
async def standard_client(req: Request):
    path = req.url.path
    if path == "/models":
        path = "/v1/models"
    if path == "/chat/completions":
        path = "/v1/chat/completions"
    if path == "/v1/models":
        pool_models = STUDIO.list_pool_models()
        if not STATE.get("url"):
            if pool_models:
                return JSONResponse({"object": "list", "data": pool_models}, status_code=200,
                                    headers={"Cache-Control": "no-store"})
            return await proxy_client(req, path, b"")
        resp = await proxy_client(req, path, b"")
        if pool_models and resp.status_code == 200:
            try:
                payload = json.loads(resp.body)
                if isinstance(payload, dict) and isinstance(payload.get("data"), list):
                    existing = {item.get("id") for item in payload["data"] if isinstance(item, dict)}
                    merged = list(payload["data"]) + [item for item in pool_models if item["id"] not in existing]
                    payload["data"] = merged
                    return JSONResponse(payload, status_code=200, headers={"Cache-Control": "no-store"})
            except (ValueError, TypeError):
                pass
        elif pool_models and resp.status_code >= 500:
            return JSONResponse({"object": "list", "data": pool_models}, status_code=200,
                                headers={"Cache-Control": "no-store"})
        return resp
    if path == '/v1/chat/completions':
        try:
            if __package__:
                from .studio import read_json as _read_studio_json
            else:
                from studio import read_json as _read_studio_json
            return await STUDIO.chat(req, await _read_studio_json(req, 24 * 1024 * 1024))
        except StudioError as exc:
            return client_error(req, exc.message, exc.status)
    return await proxy_client(req, path, await req.body())


async def proxy_client(req: Request, path: str, body: bytes):
    if req.method == 'POST' and STUDIO.budget_tripped:
        return client_error(req, 'CU 预算已达到上限，请调整预算后再继续', 409)
    if req.method == 'POST' and (PUSH_CANCEL.is_set() or STATE.get('phase') == 'stopping'):
        provider = 'Colab' if CFG.get('runtime_provider') == 'colab' else 'Kaggle'
        return client_error(req, f'实例停止中，已拒绝新的生成请求；请等待 {provider} 确认停止', 503)
    url = STATE.get("url")
    if not url:
        return client_error(req, "机器还没启动", 503)
    if req.method == "POST" and path not in ("/ai/upscale", "/v1/chat/completions"):
        try:
            synchronize = WORKFLOW_LIBRARY.sync if _runtime_managed() else WORKFLOW_LIBRARY.observe
            await asyncio.to_thread(synchronize, url)
        except Exception as exc:
            return client_error(req, f"工作流恢复未完成：{exc}", getattr(exc, "status", 502), getattr(exc, "report", None))
    headers = gateway_headers()
    headers["content-type"] = req.headers.get("content-type", "application/json")
    headers["accept"] = req.headers.get("accept", "*/*")
    if _gallery_provider() in {'colab','kaggle'}:
        # Generated URLs must point back through this authenticated panel.
        # Colab's outer proxy omits the scheme; browser POSTs carry its Origin.
        public = urllib.parse.urlsplit(req.headers.get('origin') or str(req.base_url))
        if public.scheme in {'http', 'https'} and public.netloc:
            if CFG.get('runtime_provider') == 'colab' and not COLAB_CONTROL:
                headers['host'] = public.netloc
            headers['x-forwarded-proto'] = public.scheme
            headers['x-koma-public-base'] = public.scheme + '://' + public.netloc + BASE_PATH
    client = httpx.AsyncClient(timeout=httpx.Timeout(PROXY_TIMEOUT, connect=15, pool=15))
    try:
        upstream_request = client.build_request(req.method, url.rstrip("/") + path,
                                                content=body, headers=headers, params=req.query_params)
        response = await client.send(upstream_request, stream=True)
        response_headers = {k: v for k, v in response.headers.items()
                            if k in {"content-type", "content-disposition", "cache-control", "retry-after", "x-accel-buffering", "x-koma-progress"}}
        if response.status_code < 400 and response.headers.get("content-type", "").startswith("text/event-stream"):
            async def stream():
                try:
                    async for chunk in response.aiter_bytes():
                        yield chunk
                finally:
                    with anyio.CancelScope(shield=True):
                        await response.aclose()
                        await client.aclose()
            return StreamingResponse(stream(), status_code=response.status_code, headers=response_headers)
        content = await response.aread()
        await response.aclose()
        await client.aclose()
        if path == '/v1/chat/completions' and response.status_code >= 400:
            return client_error(req, '大模型请求失败，请检查服务与模型配置', response.status_code)
        # Preserve protocol errors and success formats, including NAI 201 JSON/ZIP.
        if response.status_code >= 400 and "json" not in response.headers.get("content-type", ""):
            return client_error(req, f"上游返回 HTTP {response.status_code}：{content[:300].decode('utf-8', 'replace')}",
                                response.status_code)
        return Response(content, status_code=response.status_code, headers=response_headers)
    except Exception as exc:
        await client.aclose()
        log.warning("协议代理失败 %s：%s", path, str(exc)[:200])
        return client_error(req, "上游请求超时" if isinstance(exc, httpx.TimeoutException) else "上游请求失败",
                            504 if isinstance(exc, httpx.TimeoutException) else 502)


# ---------------------------------------------------------------------- 管理接口

@app.get("/api/admin/info")
def api_admin_info():
    with LOCK:
        s = dict(STATE)
    with _HEALTH_LOCK:
        h = dict(UPSTREAM_HEALTH)
    now = time.time()
    return {
        "version": PANEL_VERSION,
        "started_at": STARTED_AT,
        "started_at_text": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(STARTED_AT)),
        "uptime": int(now - STARTED_AT),
        "python": platform.python_version(),
        "python_full": sys.version.replace("\n", " "),
        "platform": platform.platform(),
        "kernel": CFG["kernel"],
        "force_url": CFG["force_url"] or None,
        "phase": s["phase"],
        "upstream_url": s.get("url"),
        "upstream_health": h,
        "api_key_enabled": bool(KOMA_API_KEY),
        "session_ttl": SESSION_TTL,
        "logs": list(LOG_BUFFER)[-100:],
    }


@app.post("/api/admin/force-power")
async def api_admin_force_power(req: Request):
    body = await _read_json(req)
    action = body.get("action")
    log.warning("管理面板触发强制电源操作：%s", action)
    return await _handle_power(action, force=True)


# ---------------------------------------------------------------------- 页面

@app.get("/", response_class=HTMLResponse)
def index():
    return HTMLResponse(_html("index.html"), headers={"Cache-Control": "no-store"})


@app.get("/admin", response_class=HTMLResponse)
@app.get("/admin/", response_class=HTMLResponse)
def admin():
    return HTMLResponse(_html("admin.html"), headers={"Cache-Control": "no-store"})


@app.get("/login", response_class=HTMLResponse)
def login_page():
    return _login_page()


def _colab_iframe_cookie(request: Request) -> bool:
    # Colab's port proxy does not consistently forward the HTTPS scheme.
    return CFG.get("runtime_provider") == "colab" and not COLAB_CONTROL and (
        request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
        or request.headers.get("origin", "").startswith("https://"))


@app.post("/login")
async def login_submit(request: Request):
    ip = _client_ip(request)
    wait = _login_locked_for(ip)
    if wait:
        log.warning("登录被限流：%s 还需等待 %ss", ip, wait)
        return _login_page(f"尝试次数过多，请 {wait} 秒后再试", status_code=429)

    form = await _read_form(request)
    password = form.get("password", "")
    if _verify_panel_password(password):
        _login_ok(ip)
        token = make_session_token()
        resp = RedirectResponse(url=f"{BASE_PATH}/" if BASE_PATH else "/", status_code=302)
        colab_iframe = _colab_iframe_cookie(request)
        resp.set_cookie(SESSION_COOKIE, token, max_age=SESSION_TTL, path="/",
                        httponly=True, samesite="none" if colab_iframe else "lax",
                        secure=colab_iframe)
        if colab_iframe:
            # Colab embeds the panel on another site. Keep its session scoped
            # to that top-level site's cookie partition.
            resp.headers["set-cookie"] += "; Partitioned"
        log.info("登录成功：%s", ip)
        return resp

    locked = _login_failed(ip)
    if locked:
        log.warning("登录失败次数过多，锁定 %s 秒：%s", LOGIN_LOCK_SECONDS, ip)
        return _login_page(f"密码错误次数过多，已锁定 {LOGIN_LOCK_SECONDS} 秒，请稍后再试",
                           status_code=429)
    log.warning("登录失败（密码不正确）：%s", ip)
    return _login_page("密码不正确，请重试")


@app.get("/api/auth/password")
def api_auth_password_status():
    rec = _load_password_record()
    return JSONResponse(
        {
            "ok": True,
            "editable": True,
            "overridden": rec is not None,
            "updated_at": rec.get("updated_at") if rec else None,
            "min_length": 8,
            "max_length": 128,
        },
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@app.post("/api/auth/password")
async def api_auth_password_update(request: Request):
    ip = _client_ip(request)
    wait = _login_locked_for(ip)
    if wait:
        return JSONResponse({"ok": False, "error": f"密码尝试次数过多，请 {wait} 秒后再试"}, status_code=429)
    try:
        body = await _read_json(request)
    except HTTPException as exc:
        return JSONResponse({"ok": False, "error": str(exc.detail)}, status_code=exc.status_code)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "error": "请求格式无效"}, status_code=400)
    current = body.get("current_password")
    new_pw = body.get("new_password")
    confirm = body.get("confirm_password")
    if not isinstance(current, str) or not current:
        return JSONResponse({"ok": False, "error": "请输入当前密码"}, status_code=400)
    if not _verify_panel_password(current):
        locked = _login_failed(ip)
        if locked:
            return JSONResponse({"ok": False, "error": f"当前密码错误次数过多，请 {LOGIN_LOCK_SECONDS} 秒后再试"}, status_code=429)
        return JSONResponse({"ok": False, "error": "当前密码不正确"}, status_code=403)
    if not isinstance(new_pw, str) or not new_pw.strip() or len(new_pw) < 8 or len(new_pw) > 128:
        return JSONResponse({"ok": False, "error": "新密码长度需在 8–128 个字符之间且不能全为空格"}, status_code=400)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in new_pw):
        return JSONResponse({"ok": False, "error": "新密码不能包含控制字符"}, status_code=400)
    if confirm is not None and (not isinstance(confirm, str) or confirm != new_pw):
        return JSONResponse({"ok": False, "error": "两次输入的新密码不一致"}, status_code=400)
    if hmac.compare_digest(new_pw.encode("utf-8"), current.encode("utf-8")):
        return JSONResponse({"ok": False, "error": "新密码不能与当前密码相同"}, status_code=400)
    try:
        record = _save_password_record(new_pw)
    except OSError:
        return JSONResponse({"ok": False, "error": "无法保存新密码，请检查数据目录权限"}, status_code=503)
    _login_ok(ip)
    token = make_session_token()
    resp = JSONResponse(
        {
            "ok": True,
            "overridden": True,
            "updated_at": record["updated_at"],
            "message": "面板密码已更新，其他设备会话已失效",
        },
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )
    colab_iframe = _colab_iframe_cookie(request)
    resp.set_cookie(SESSION_COOKIE, token, max_age=SESSION_TTL, path="/",
                    httponly=True, samesite="none" if colab_iframe else "lax",
                    secure=colab_iframe)
    if colab_iframe:
        resp.headers["set-cookie"] += "; Partitioned"
    log.info("面板密码已更新：%s", ip)
    return resp


@app.api_route("/logout", methods=["GET", "POST"])
def logout(request: Request):
    resp = RedirectResponse(url=f"{BASE_PATH}/login" if BASE_PATH else "/login", status_code=302)
    colab_iframe = _colab_iframe_cookie(request)
    resp.delete_cookie(SESSION_COOKIE, path="/", secure=colab_iframe,
                       httponly=True, samesite="none" if colab_iframe else "lax")
    if colab_iframe:
        resp.headers["set-cookie"] += "; Partitioned"
    log.info("用户退出登录")
    return resp


# ---------------------------------------------------------------------- startup log

log.info("Koma 控制台 v%s 启动：kernel=%s，上游=%s，Bearer 通道=%s",
         PANEL_VERSION, CFG["kernel"], CFG["force_url"] or "(自动发现)",
         "开启" if KOMA_API_KEY else "关闭")
