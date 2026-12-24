"""Native 0-RTT / JSimages cloud gallery connector with 0600 JSON persistence."""
from __future__ import annotations

import base64
import ipaddress
import json
import os
import tempfile
import threading
import urllib.parse
from pathlib import Path

import httpx


CLOUD_PROVIDERS = ("jsimages", "custom")
LINK_FORMATS = ("url", "markdown", "bbcode")
MAX_ENDPOINT_LEN = 512
MAX_CRED_LEN = 512
MAX_URL_LEN = 2048
MAX_DELETE_BATCH = 100

DEFAULT_CONFIG = {
    "enabled": False,
    "provider": "jsimages",
    "endpoint": "",
    "username": "",
    "password": "",
    "auto_sync": False,
    "delete_remote_on_delete": False,
    "link_format": "url",
}


class CloudGalleryError(Exception):
    """Public cloud gallery validation or upstream error without secret leakage."""

    def __init__(self, status: int, message: str):
        self.status = status
        self.message = message
        super().__init__(message)


def _origin_tuple(parsed: urllib.parse.SplitResult) -> tuple[str, str, int]:
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    try:
        port = parsed.port
    except ValueError:
        raise CloudGalleryError(400, "云图床地址端口无效") from None
    if port is None:
        port = 443 if scheme == "https" else 80
    return scheme, host, port


def validate_endpoint(value: str) -> str:
    if not isinstance(value, str):
        raise CloudGalleryError(400, "云图床端点应为有效 URL")
    cleaned = value.strip()
    if not cleaned:
        return ""
    if len(cleaned) > MAX_ENDPOINT_LEN or any(ord(ch) <= 32 for ch in cleaned):
        raise CloudGalleryError(400, "云图床端点 URL 无效")
    try:
        parsed = urllib.parse.urlsplit(cleaned)
    except ValueError:
        raise CloudGalleryError(400, "云图床端点 URL 无效") from None
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme not in ("http", "https"):
        raise CloudGalleryError(400, "云图床端点仅支持 https:// 或本地回环 http:// 地址")
    if not host or parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise CloudGalleryError(400, "云图床端点无效或不能包含 URL 凭据")
    if parsed.query or parsed.fragment:
        raise CloudGalleryError(400, "云图床端点不能包含查询参数或锚点")
    _origin_tuple(parsed)  # Validate port range.

    ip = None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None

    if ip is not None:
        if ip.is_link_local or ip.is_unspecified or ip.is_multicast:
            raise CloudGalleryError(400, "云图床端点不允许指向保留或元数据网段")
        if scheme == "http" and not ip.is_loopback:
            raise CloudGalleryError(400, "非本地回环地址必须使用 https://")
    else:
        if host in ("metadata", "metadata.google.internal"):
            raise CloudGalleryError(400, "云图床端点不允许指向元数据主机")
        if scheme == "http" and host != "localhost":
            raise CloudGalleryError(400, "非本地回环地址必须使用 https://")

    path = parsed.path.rstrip("/")
    return urllib.parse.urlunsplit((scheme, parsed.netloc, path, "", ""))


def _validate_returned_url(candidate: str, endpoint: str) -> str:
    if not isinstance(candidate, str):
        raise CloudGalleryError(502, "云图床返回了无效的图片地址")
    url = candidate.strip()
    if url.startswith("/") and not url.startswith("//"):
        ep = urllib.parse.urlsplit(endpoint)
        url = f"{ep.scheme}://{ep.netloc}{url}"
    if not url or len(url) > MAX_URL_LEN or any(ord(ch) <= 32 for ch in url):
        raise CloudGalleryError(502, "云图床返回了无效的图片地址")
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        raise CloudGalleryError(502, "云图床返回了无效的图片地址") from None
    if (parsed.scheme.lower() not in ("http", "https") or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or "@" in parsed.netloc):
        raise CloudGalleryError(502, "云图床返回了无效的图片地址")
    return url


def _extract_uploaded_url(payload, endpoint: str) -> str:
    candidate = None
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, str) and data.strip():
            candidate = data
        elif isinstance(data, dict):
            candidate = data.get("url") or data.get("src")
        elif isinstance(data, list) and data and isinstance(data[0], dict):
            candidate = data[0].get("src") or data[0].get("url")
        if not candidate:
            candidate = payload.get("url") or payload.get("src")
    elif isinstance(payload, list) and payload and isinstance(payload[0], dict):
        candidate = payload[0].get("src") or payload[0].get("url")
    if not isinstance(candidate, str) or not candidate.strip():
        raise CloudGalleryError(502, "云图床响应中未包含图片地址")
    return _validate_returned_url(candidate, endpoint)


def _basic_auth_headers(username: str, password: str) -> dict[str, str]:
    if not username and not password:
        return {}
    token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {token}"}


class CloudGalleryStore:
    def __init__(self, path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def _read_unlocked(self) -> dict:
        if not self.path.is_file():
            return dict(DEFAULT_CONFIG)
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return dict(DEFAULT_CONFIG)
        if not isinstance(raw, dict):
            return dict(DEFAULT_CONFIG)
        cfg = dict(DEFAULT_CONFIG)
        for key in DEFAULT_CONFIG:
            if key in raw:
                cfg[key] = raw[key]
        return cfg

    def _write_unlocked(self, cfg: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=self.path.parent, prefix=".cloud-gallery-", delete=False, mode="w", encoding="utf-8"
            ) as out:
                temporary = Path(out.name)
                temporary.chmod(0o600)
                json.dump(cfg, out, ensure_ascii=False, indent=2)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temporary, self.path)
            temporary = None
            try:
                self.path.chmod(0o600)
            except OSError:
                pass
        except OSError:
            raise CloudGalleryError(503, "云图床配置保存失败，请稍后重试") from None
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    @staticmethod
    def _to_public(cfg: dict) -> dict:
        return {
            "enabled": bool(cfg.get("enabled", False)),
            "provider": cfg.get("provider") if cfg.get("provider") in CLOUD_PROVIDERS else "jsimages",
            "endpoint": cfg.get("endpoint") or "",
            "username": cfg.get("username") or "",
            "has_password": bool(cfg.get("password")),
            "configured": bool(cfg.get("endpoint")),
            "auto_sync": bool(cfg.get("auto_sync", False)),
            "delete_remote_on_delete": bool(cfg.get("delete_remote_on_delete", False)),
            "link_format": cfg.get("link_format") if cfg.get("link_format") in LINK_FORMATS else "url",
        }

    def public_config(self) -> dict:
        with self._lock:
            return self._to_public(self._read_unlocked())

    def should_auto_sync(self) -> bool:
        with self._lock:
            cfg = self._read_unlocked()
            return bool(cfg.get("enabled") and cfg.get("auto_sync") and cfg.get("endpoint"))

    def should_delete_remote(self) -> bool:
        with self._lock:
            cfg = self._read_unlocked()
            return bool(cfg.get("enabled") and cfg.get("delete_remote_on_delete") and cfg.get("endpoint"))

    def _merge_config(self, base: dict, payload: dict, *, allow_empty_when_enabled: bool = False) -> dict:
        if not isinstance(payload, dict):
            raise CloudGalleryError(400, "云图床配置应为 JSON 对象")
        merged = dict(base)
        for key in ("enabled", "auto_sync", "delete_remote_on_delete"):
            if key in payload and payload[key] is not None:
                if type(payload[key]) is not bool:
                    raise CloudGalleryError(400, f"云图床参数 {key} 应为布尔值")
                merged[key] = payload[key]
        if "provider" in payload and payload["provider"] is not None:
            if payload["provider"] not in CLOUD_PROVIDERS:
                raise CloudGalleryError(400, "云图床 provider 仅支持 jsimages 或 custom")
            merged["provider"] = payload["provider"]
        if "link_format" in payload and payload["link_format"] is not None:
            if payload["link_format"] not in LINK_FORMATS:
                raise CloudGalleryError(400, "云图床链接格式仅支持 url、markdown 或 bbcode")
            merged["link_format"] = payload["link_format"]
        if "endpoint" in payload and payload["endpoint"] is not None:
            merged["endpoint"] = validate_endpoint(payload["endpoint"])
        if "username" in payload and payload["username"] is not None:
            user = payload["username"]
            if not isinstance(user, str) or len(user) > MAX_CRED_LEN or any(ord(ch) < 32 for ch in user):
                raise CloudGalleryError(400, "云图床账号格式无效")
            merged["username"] = user.strip()
        if payload.get("clear_password") is True:
            merged["password"] = ""
        elif "password" in payload and payload["password"] is not None:
            pw = payload["password"]
            if not isinstance(pw, str) or len(pw) > MAX_CRED_LEN or any(ord(ch) < 32 for ch in pw):
                raise CloudGalleryError(400, "云图床密码格式无效")
            if pw:
                merged["password"] = pw
            elif not merged["endpoint"]:
                merged["password"] = ""
        if not allow_empty_when_enabled and merged["enabled"] and not merged["endpoint"]:
            raise CloudGalleryError(400, "启用云图床时必须填写有效端点地址")
        return merged

    def update_config(self, payload: dict) -> dict:
        with self._lock:
            merged = self._merge_config(self._read_unlocked(), payload)
            self._write_unlocked(merged)
            return self._to_public(merged)

    def _active_config(self, override: dict | None = None) -> dict:
        with self._lock:
            cfg = self._read_unlocked()
        if override:
            cfg = self._merge_config(cfg, override, allow_empty_when_enabled=True)
        endpoint = validate_endpoint(cfg.get("endpoint") or "")
        if not endpoint:
            raise CloudGalleryError(400, "云图床尚未配置端点地址")
        cfg["endpoint"] = endpoint
        return cfg

    def test_connection(self, override: dict | None = None) -> dict:
        cfg = self._active_config(override=override)
        endpoint = cfg["endpoint"]
        headers = _basic_auth_headers(cfg.get("username") or "", cfg.get("password") or "")
        try:
            with httpx.Client(timeout=httpx.Timeout(10.0, connect=10.0), follow_redirects=False) as client:
                response = client.get(endpoint + "/", headers=headers)
        except httpx.TimeoutException:
            return {"ok": False, "status": 504, "message": "云图床连接超时"}
        except httpx.RequestError:
            return {"ok": False, "status": 502, "message": "无法连接云图床端点"}
        code = response.status_code
        if 200 <= code < 400:
            return {"ok": True, "status": code, "message": "云图床连接成功"}
        if code in (401, 403):
            return {"ok": False, "status": code, "message": "鉴权失败，请检查账号或密码"}
        return {"ok": False, "status": code, "message": f"云图床返回 HTTP {code}"}

    def push_image(self, png_bytes: bytes, filename: str) -> dict:
        if not isinstance(png_bytes, (bytes, bytearray)) or not png_bytes:
            raise CloudGalleryError(400, "图片内容为空")
        if not isinstance(filename, str) or not filename.strip() or "/" in filename or "\\" in filename:
            raise CloudGalleryError(400, "图片文件名无效")
        cfg = self._active_config()
        endpoint = cfg["endpoint"]
        username = cfg.get("username") or ""
        password = cfg.get("password") or ""
        headers = _basic_auth_headers(username, password)
        form_data = {"_u": username, "_p": password} if (username or password) else {}
        files = {"file": (filename, bytes(png_bytes), "image/png")}
        try:
            with httpx.Client(timeout=httpx.Timeout(30.0, connect=10.0), follow_redirects=False) as client:
                response = client.post(endpoint + "/upload", headers=headers, data=form_data, files=files)
        except httpx.TimeoutException:
            raise CloudGalleryError(504, "云图床上传超时，请重试") from None
        except httpx.RequestError:
            raise CloudGalleryError(502, "无法连接云图床，请稍后重试") from None
        if response.status_code in (401, 403):
            raise CloudGalleryError(502, "云图床鉴权失败，请检查账号或密码")
        if response.status_code >= 400:
            raise CloudGalleryError(502, f"云图床上传失败（HTTP {response.status_code}）")
        try:
            payload = response.json()
        except ValueError:
            raise CloudGalleryError(502, "云图床返回了无效 JSON 响应") from None
        image_url = _extract_uploaded_url(payload, endpoint)
        provider = cfg.get("provider") if cfg.get("provider") in CLOUD_PROVIDERS else "jsimages"
        return {"url": image_url, "provider": provider}

    def delete_remote(self, urls: list[str]) -> dict:
        if not isinstance(urls, list) or not urls or len(urls) > MAX_DELETE_BATCH:
            raise CloudGalleryError(400, f"urls 应为 1–{MAX_DELETE_BATCH} 个地址的列表")
        cfg = self._active_config()
        endpoint = cfg["endpoint"]
        expected_origin = _origin_tuple(urllib.parse.urlsplit(endpoint))
        cleaned_urls: list[str] = []
        for raw in urls:
            if not isinstance(raw, str) or not raw.strip() or len(raw) > MAX_URL_LEN or any(ord(ch) <= 32 for ch in raw):
                raise CloudGalleryError(400, "远程图片地址无效")
            try:
                parsed = urllib.parse.urlsplit(raw)
            except ValueError:
                raise CloudGalleryError(400, "远程图片地址无效") from None
            if (parsed.username is not None or parsed.password is not None or "@" in parsed.netloc
                    or _origin_tuple(parsed) != expected_origin):
                raise CloudGalleryError(400, "远程图片地址与当前云图床端点不匹配")
            cleaned_urls.append(raw)
        headers = _basic_auth_headers(cfg.get("username") or "", cfg.get("password") or "")
        try:
            with httpx.Client(timeout=httpx.Timeout(15.0, connect=10.0), follow_redirects=False) as client:
                response = client.post(endpoint + "/delete-images", json=cleaned_urls, headers=headers)
        except httpx.TimeoutException:
            raise CloudGalleryError(504, "云图床删除超时，请重试") from None
        except httpx.RequestError:
            raise CloudGalleryError(502, "无法连接云图床，请稍后重试") from None
        if response.status_code in (401, 403):
            raise CloudGalleryError(502, "云图床鉴权失败，请检查账号或密码")
        if response.status_code >= 400:
            raise CloudGalleryError(502, f"云图床远程删除失败（HTTP {response.status_code}）")
        return {"ok": True, "deleted": len(cleaned_urls), "urls": cleaned_urls, "status": response.status_code}
