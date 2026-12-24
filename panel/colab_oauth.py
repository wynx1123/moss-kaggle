"""Headless-safe Google Colab OAuth2 PKCE (S256) flow and portable credential exporter.

Uses the same standard installed-app remote-code OAuth2 flow as official
google-colab-cli (`https://sdk.cloud.google.com/applicationdefaultauthcode.html`,
`token_usage=remote`) so authorization works identically on local desktops,
headless Linux VPS, Docker containers, and mobile browsers without requiring a
localhost redirect listener or OS keyring.

No OAuth client secrets are hardcoded in this repository. Client config is
resolved at runtime from:
  1. An explicit request override (optional custom OAuth client JSON)
  2. Environment variable KOMA_COLAB_OAUTH_CLIENT (JSON string or file path)
  3. The installed google-colab-cli package (`colab_cli/oauth_config.json`)
"""
from __future__ import annotations

import base64
import hashlib
from importlib import resources
import json
import os
from pathlib import Path
import secrets
import subprocess
import threading
import time
import urllib.parse

import httpx

PUBLIC_SCOPES = (
    "openid",
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/cloud-platform",
    "https://www.googleapis.com/auth/colaboratory",
    "https://www.googleapis.com/auth/drive.file",
)

DRIVE_READONLY_SCOPE = "https://www.googleapis.com/auth/drive.readonly"

REMOTE_REDIRECT_URI = "https://sdk.cloud.google.com/applicationdefaultauthcode.html"
DEFAULT_AUTH_URI = "https://accounts.google.com/o/oauth2/auth"
DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"
FLOW_TTL_SECONDS = 600
MAX_PENDING_FLOWS = 20


class ColabOAuthError(ValueError):
    """Actionable OAuth2 error safe to return to the web UI (never includes secrets)."""

    def __init__(self, status: int, message: str):
        self.status = status
        self.message = message
        super().__init__(message)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def generate_pkce_pair() -> tuple[str, str]:
    """Generate RFC 7636 PKCE (code_verifier, S256 code_challenge)."""
    verifier = _b64url(secrets.token_bytes(48))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def parse_oauth_client_config(raw: object) -> dict[str, str]:
    """Parse Google OAuth client JSON (supports wrapped `installed`/`web` or flat object)."""
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise ColabOAuthError(400, "OAuth Client JSON 不能为空")
        try:
            data = json.loads(text)
        except ValueError:
            raise ColabOAuthError(400, "OAuth Client JSON 格式无效") from None
    elif isinstance(raw, dict):
        data = raw
    else:
        raise ColabOAuthError(400, "OAuth Client 配置必须是 JSON 对象")

    if not isinstance(data, dict):
        raise ColabOAuthError(400, "OAuth Client 配置必须是 JSON 对象")

    inner = data.get("installed") or data.get("web") or data
    if not isinstance(inner, dict):
        raise ColabOAuthError(400, "OAuth Client 配置缺少 installed/web 字段")

    client_id = str(inner.get("client_id") or "").strip()
    client_secret = str(inner.get("client_secret") or "").strip()
    auth_uri = str(inner.get("auth_uri") or DEFAULT_AUTH_URI).strip()
    token_uri = str(inner.get("token_uri") or DEFAULT_TOKEN_URI).strip()
    if not client_id or not client_secret:
        raise ColabOAuthError(400, "OAuth Client 配置缺少 client_id 或 client_secret")
    for uri, label in ((auth_uri, "auth_uri"), (token_uri, "token_uri")):
        parsed = urllib.parse.urlsplit(uri)
        if parsed.scheme != "https" or not parsed.netloc:
            raise ColabOAuthError(400, f"OAuth {label} 必须为有效的 https:// 地址")
    return {
        "client_id": client_id,
        "client_secret": client_secret,
        "auth_uri": auth_uri,
        "token_uri": token_uri,
    }


def _find_installed_colab_cli_oauth_json() -> Path | None:
    try:
        res = resources.files("colab_cli").joinpath("oauth_config.json")
        if res.is_file():
            return Path(str(res))
    except Exception:
        pass

    # Fallback: check uv tool installation directory (common on Windows / Linux dev hosts).
    candidates: list[Path] = []
    try:
        tool_root = Path(subprocess.check_output(["uv", "tool", "dir"], text=True, timeout=5).strip())
        candidates.append(tool_root / "google-colab-cli")
    except Exception:
        pass
    for base in (
        Path.home() / ".local/share/uv/tools/google-colab-cli",
        Path(os.environ.get("APPDATA", "")) / "uv/tools/google-colab-cli" if os.environ.get("APPDATA") else None,
        Path("/opt/venv"),
    ):
        if base and base.is_dir():
            candidates.append(base)

    for root in candidates:
        for match in root.glob("**/colab_cli/oauth_config.json"):
            if match.is_file():
                return match
    return None


def resolve_oauth_client(override: object | None = None) -> tuple[dict[str, str], str]:
    """Return (parsed_client_config, source_label) without hardcoding secrets."""
    if override is not None and (not isinstance(override, str) or override.strip()):
        return parse_oauth_client_config(override), "custom"

    env_val = (os.environ.get("KOMA_COLAB_OAUTH_CLIENT") or "").strip()
    if env_val:
        if env_val.startswith("{"):
            return parse_oauth_client_config(env_val), "env"
        path = Path(env_val)
        if path.is_file():
            return parse_oauth_client_config(path.read_text(encoding="utf-8-sig")), "env_file"
        raise ColabOAuthError(500, "KOMA_COLAB_OAUTH_CLIENT 指向的文件不存在")

    installed = _find_installed_colab_cli_oauth_json()
    if installed is not None:
        return parse_oauth_client_config(installed.read_text(encoding="utf-8-sig")), "colab_cli"

    raise ColabOAuthError(
        400,
        "当前环境未检测到 google-colab-cli OAuth 客户端配置；请安装 google-colab-cli==0.8.0、设置 KOMA_COLAB_OAUTH_CLIENT，或在高级选项中粘贴 OAuth Client JSON",
    )


def probe_oauth_client_availability() -> tuple[bool, str]:
    try:
        _, source = resolve_oauth_client()
        return True, source
    except ColabOAuthError:
        return False, ""


def extract_authorization_code(raw: object) -> str:
    """Accept either a bare Google authorization code or a full pasted redirect URL."""
    if not isinstance(raw, str):
        raise ColabOAuthError(400, "请粘贴 Google 页面显示的授权码")
    text = raw.strip()
    if not text:
        raise ColabOAuthError(400, "请粘贴 Google 页面显示的授权码")
    if len(text) > 2048 or any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise ColabOAuthError(400, "授权码格式无效")
    if "://" in text or "code=" in text:
        parsed = urllib.parse.urlsplit(text)
        query = urllib.parse.parse_qs(parsed.query)
        if query.get("code") and query["code"][0].strip():
            text = query["code"][0].strip()
        else:
            # Handle bare query string like `code=4/0A...&scope=...`
            bare = urllib.parse.parse_qs(text.lstrip("?"))
            if bare.get("code") and bare["code"][0].strip():
                text = bare["code"][0].strip()
    if not text or any(ch.isspace() for ch in text):
        raise ColabOAuthError(400, "未能从输入中解析出有效授权码，请完整复制 Google 页面展示的 Code")
    return text


def build_authorization_url(
    client: dict[str, str],
    *,
    code_challenge: str,
    state: str,
    redirect_uri: str = REMOTE_REDIRECT_URI,
    include_drive_readonly: bool = False,
) -> str:
    scopes = (*PUBLIC_SCOPES, DRIVE_READONLY_SCOPE) if include_drive_readonly else PUBLIC_SCOPES
    params = {
        "response_type": "code",
        "client_id": client["client_id"],
        "redirect_uri": redirect_uri,
        "scope": " ".join(scopes),
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "access_type": "offline",
        "prompt": "consent",
        "token_usage": "remote",
    }
    return f"{client['auth_uri']}?{urllib.parse.urlencode(params)}"


def extract_email_from_id_token(id_token: object) -> str:
    """Best-effort decode of the Google OIDC id_token JWT payload for display label only."""
    if not isinstance(id_token, str):
        return ""
    parts = id_token.split(".")
    if len(parts) < 2:
        return ""
    payload_b64 = parts[1]
    padded = payload_b64 + "=" * (-len(payload_b64) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        claims = json.loads(raw.decode("utf-8"))
    except Exception:
        return ""
    email = claims.get("email") if isinstance(claims, dict) else ""
    if not isinstance(email, str):
        return ""
    cleaned = email.strip()
    if len(cleaned) > 160 or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        return ""
    return cleaned


def trim_authorized_user(client_id: str, client_secret: str, refresh_token: str) -> dict[str, str]:
    """Minimal portable authorized_user format compatible with Python, Docker, VPS, and Cloudflare."""
    if not client_id or not client_secret or not refresh_token:
        raise ColabOAuthError(502, "Google 未返回可刷新的 refresh_token，请重新授权并确认勾选全部权限")
    return {
        "type": "authorized_user",
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
    }


def _exchange_token_raw(
    *,
    token_uri: str,
    client_id: str,
    client_secret: str,
    code: str,
    code_verifier: str,
    redirect_uri: str = REMOTE_REDIRECT_URI,
    http_post=None,
) -> tuple[dict[str, str], str]:
    payload = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
        "code_verifier": code_verifier,
    }
    try:
        if http_post is not None:
            status_code, body = http_post(token_uri, payload)
        else:
            with httpx.Client(timeout=20.0) as client:
                resp = client.post(
                    token_uri,
                    data=payload,
                    headers={"Accept": "application/json"},
                )
            status_code = resp.status_code
            try:
                body = resp.json()
            except ValueError:
                body = {}
    except httpx.HTTPError:
        raise ColabOAuthError(502, "无法连接 Google OAuth 令牌接口，请检查服务器网络或代理后重试") from None

    if status_code >= 400 or not isinstance(body, dict):
        err = str(body.get("error") or "") if isinstance(body, dict) else ""
        desc = str(body.get("error_description") or "") if isinstance(body, dict) else ""
        if err == "invalid_grant":
            raise ColabOAuthError(400, "授权码无效、已使用或已过期，请重新生成授权链接后再试")
        detail = f"（{err}: {desc}）" if err and desc else (f"（{err}）" if err else f"（HTTP {status_code}）")
        raise ColabOAuthError(502, f"Google 授权码换取令牌失败{detail}")

    refresh_token = str(body.get("refresh_token") or "").strip()
    email = extract_email_from_id_token(body.get("id_token"))
    return trim_authorized_user(client_id, client_secret, refresh_token), email


def exchange_token_http(
    *,
    token_uri: str,
    client_id: str,
    client_secret: str,
    code: str,
    code_verifier: str,
    redirect_uri: str = REMOTE_REDIRECT_URI,
    http_post=None,
) -> dict[str, str]:
    creds, _email = _exchange_token_raw(
        token_uri=token_uri,
        client_id=client_id,
        client_secret=client_secret,
        code=code,
        code_verifier=code_verifier,
        redirect_uri=redirect_uri,
        http_post=http_post,
    )
    return creds


class ColabOAuthFlowStore:
    """In-memory, TTL-bounded, single-use PKCE flow tracker."""

    def __init__(self, ttl_seconds: int = FLOW_TTL_SECONDS):
        self.ttl_seconds = ttl_seconds
        self._lock = threading.Lock()
        self._flows: dict[str, dict] = {}

    def _prune(self, now: float) -> None:
        expired = [fid for fid, entry in self._flows.items() if entry["expires_at"] <= now]
        for fid in expired:
            self._flows.pop(fid, None)
        while len(self._flows) >= MAX_PENDING_FLOWS:
            oldest = min(self._flows, key=lambda fid: self._flows[fid]["expires_at"])
            self._flows.pop(oldest, None)

    def start(self, client_override: object | None = None, *, include_drive_readonly: bool = False) -> dict:
        client, source = resolve_oauth_client(client_override)
        if include_drive_readonly and source == "colab_cli":
            raise ColabOAuthError(
                400,
                "google-colab-cli 默认 OAuth 客户端不被 Google 允许申请 drive.readonly（会触发「已阻止此应用」）；如需全盘只读检索请粘贴自建 Google Cloud OAuth Client JSON，或取消勾选全盘只读权限",
            )
        verifier, challenge = generate_pkce_pair()
        flow_id = secrets.token_urlsafe(24)
        state = secrets.token_urlsafe(16)
        now = time.time()
        auth_url = build_authorization_url(
            client,
            code_challenge=challenge,
            state=state,
            include_drive_readonly=bool(include_drive_readonly),
        )
        with self._lock:
            self._prune(now)
            self._flows[flow_id] = {
                "code_verifier": verifier,
                "state": state,
                "client": client,
                "redirect_uri": REMOTE_REDIRECT_URI,
                "expires_at": now + self.ttl_seconds,
            }
        return {
            "flow_id": flow_id,
            "auth_url": auth_url,
            "redirect_uri": REMOTE_REDIRECT_URI,
            "expires_in": self.ttl_seconds,
            "client_source": source,
        }

    def exchange_with_profile(self, flow_id: object, raw_code: object, *, http_post=None) -> tuple[dict[str, str], str]:
        if not isinstance(flow_id, str) or not flow_id.strip():
            raise ColabOAuthError(400, "缺少授权会话标识 flow_id，请先生成授权链接")
        code = extract_authorization_code(raw_code)
        now = time.time()
        with self._lock:
            self._prune(now)
            # Single-use consumption prevents replay even if exchange fails.
            entry = self._flows.pop(flow_id.strip(), None)
        if entry is None:
            raise ColabOAuthError(400, "授权会话不存在、已使用或已超过 10 分钟，请重新生成授权链接")
        client = entry["client"]
        # Honor test monkeypatching of exchange_token_http while still extracting id_token email in production.
        if http_post is None and exchange_token_http is not _DEFAULT_EXCHANGE_TOKEN_HTTP:
            creds = exchange_token_http(
                token_uri=client["token_uri"],
                client_id=client["client_id"],
                client_secret=client["client_secret"],
                code=code,
                code_verifier=entry["code_verifier"],
                redirect_uri=entry["redirect_uri"],
            )
            return creds, ""
        return _exchange_token_raw(
            token_uri=client["token_uri"],
            client_id=client["client_id"],
            client_secret=client["client_secret"],
            code=code,
            code_verifier=entry["code_verifier"],
            redirect_uri=entry["redirect_uri"],
            http_post=http_post,
        )

    def exchange(self, flow_id: object, raw_code: object, *, http_post=None) -> dict[str, str]:
        creds, _email = self.exchange_with_profile(flow_id, raw_code, http_post=http_post)
        return creds


_DEFAULT_EXCHANGE_TOKEN_HTTP = exchange_token_http


def refresh_access_token(credentials: dict[str, str], *, http_post=None) -> str:
    """Exchange a saved authorized_user refresh_token for a short-lived access_token."""
    if not isinstance(credentials, dict):
        raise ColabOAuthError(400, "缺少 Google OAuth 凭据")
    client_id = str(credentials.get("client_id") or "").strip()
    client_secret = str(credentials.get("client_secret") or "").strip()
    refresh_token = str(credentials.get("refresh_token") or "").strip()
    if not client_id or not refresh_token:
        raise ColabOAuthError(400, "Google OAuth 凭据不完整，请重新授权")
    payload = {
        "grant_type": "refresh_token",
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
    }
    try:
        if http_post is not None:
            status_code, body = http_post(DEFAULT_TOKEN_URI, payload)
        else:
            with httpx.Client(timeout=20.0) as client:
                resp = client.post(DEFAULT_TOKEN_URI, data=payload, headers={"Accept": "application/json"})
            status_code = resp.status_code
            try:
                body = resp.json()
            except ValueError:
                body = {}
    except httpx.HTTPError:
        raise ColabOAuthError(502, "无法连接 Google OAuth 令牌接口，请检查网络后重试") from None
    if status_code >= 400 or not isinstance(body, dict) or not body.get("access_token"):
        err = str(body.get("error") or "") if isinstance(body, dict) else ""
        if err == "invalid_grant":
            raise ColabOAuthError(401, "Google 授权已失效或被撤销，请重新授权 Google 账号")
        raise ColabOAuthError(502, "刷新 Google 访问令牌失败，请稍后重试")
    return str(body["access_token"])


def classify_drive_model(name: str) -> dict[str, str] | None:
    lower = str(name or "").strip().lower()
    if lower.endswith(".safetensors"):
        return {"category": "lora", "category_label": "LoRA", "default_target_dir": "loras"}
    if lower.endswith(".gguf"):
        return {"category": "gguf", "category_label": "模型（GGUF）", "default_target_dir": "diffusion_models"}
    return None


def list_drive_models(
    credentials: dict[str, str],
    *,
    query: str = "",
    category: str = "",
    page_size: int = 100,
    http_post=None,
    http_get=None,
) -> dict:
    """List .safetensors (LoRA) and .gguf (Model) files from Google Drive via OAuth2."""
    access_token = refresh_access_token(credentials, http_post=http_post)
    q_parts = ["trashed = false", "(name contains '.safetensors' or name contains '.gguf')"]
    clean_query = str(query or "").strip()[:120]
    if clean_query:
        escaped = clean_query.replace("\\", "\\\\").replace("'", "\\'")
        q_parts.append(f"name contains '{escaped}'")
    params = {
        "q": " and ".join(q_parts),
        "fields": "files(id,name,size,modifiedTime,mimeType)",
        "pageSize": str(max(1, min(200, int(page_size)))),
        "orderBy": "modifiedTime desc",
        "supportsAllDrives": "true",
        "includeItemsFromAllDrives": "true",
    }
    drive_url = "https://www.googleapis.com/drive/v3/files?" + urllib.parse.urlencode(params)
    headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
    try:
        if http_get is not None:
            status_code, body = http_get(drive_url, headers)
        else:
            with httpx.Client(timeout=20.0) as client:
                resp = client.get(drive_url, headers=headers)
            status_code = resp.status_code
            try:
                body = resp.json()
            except ValueError:
                body = {}
    except httpx.HTTPError:
        raise ColabOAuthError(502, "无法连接 Google Drive API，请检查网络或代理后重试") from None

    if status_code == 401:
        raise ColabOAuthError(401, "Google 访问令牌已过期，请重新授权")
    if status_code == 403:
        msg = json.dumps(body, ensure_ascii=False) if isinstance(body, dict) else ""
        if "insufficient" in msg.lower() or "scope" in msg.lower() or "permission" in msg.lower():
            raise ColabOAuthError(403, "当前 Google 凭据缺少 Drive 只读权限（drive.readonly），请点击「重新授权 Google」以开启云盘模型检索")
        raise ColabOAuthError(403, "Google Drive 拒绝访问，请确认已启用 Drive API 并授予只读权限")
    if status_code >= 400 or not isinstance(body, dict):
        raise ColabOAuthError(502, f"读取 Google Drive 模型列表失败（HTTP {status_code}）")

    raw_files = body.get("files") if isinstance(body.get("files"), list) else []
    items = []
    lora_count = 0
    gguf_count = 0
    want_cat = str(category or "").strip().lower()
    for entry in raw_files:
        if not isinstance(entry, dict):
            continue
        file_id = str(entry.get("id") or "").strip()
        name = str(entry.get("name") or "").strip()
        if not file_id or not name:
            continue
        info = classify_drive_model(name)
        if not info:
            continue
        if info["category"] == "lora":
            lora_count += 1
        elif info["category"] == "gguf":
            gguf_count += 1
        if want_cat in ("lora", "gguf") and info["category"] != want_cat:
            continue
        raw_size = entry.get("size")
        size_int = int(raw_size) if isinstance(raw_size, (int, str)) and str(raw_size).isdigit() else None
        items.append({
            "id": file_id,
            "name": name,
            "size": size_int,
            "modified_time": str(entry.get("modifiedTime") or ""),
            "mime_type": str(entry.get("mimeType") or ""),
            **info,
        })
    return {
        "ok": True,
        "authorized": True,
        "items": items,
        "summary": {"total": lora_count + gguf_count, "lora": lora_count, "gguf": gguf_count},
    }
