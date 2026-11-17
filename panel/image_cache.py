"""Private, bounded PNG cache for managed GPU image downloads."""
from __future__ import annotations

import os
import re
import struct
import tempfile
import threading
import zlib
from pathlib import Path

import httpx


PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
MAX_IMAGE_BYTES = 32 * 1024 * 1024
IMAGE_NAME = re.compile(r'moss_[0-9]+_[0-9a-f]{8}\.png', re.ASCII)


class ImageFetchError(Exception):
    """An HTTP status and public message without upstream credentials or paths."""

    def __init__(self, status: int, message: str):
        self.status = status
        self.message = message
        super().__init__(message)


def _valid_png(data: bytes) -> bool:
    """Validate the container without decompressing potentially large pixel data."""
    if not data.startswith(PNG_SIGNATURE):
        return False
    offset, chunks, image_data = 8, 0, False
    while offset + 12 <= len(data):
        size = struct.unpack_from('>I', data, offset)[0]
        end = offset + 12 + size
        if end > len(data):
            return False
        kind = data[offset + 4:offset + 8]
        payload = data[offset + 8:offset + 8 + size]
        crc = struct.unpack_from('>I', data, offset + 8 + size)[0]
        if zlib.crc32(kind + payload) & 0xffffffff != crc:
            return False
        if chunks == 0:
            if kind != b'IHDR' or size != 13:
                return False
            width, height = struct.unpack_from('>II', payload)
            if not width or not height:
                return False
        elif kind == b'IHDR':
            return False
        if kind == b'IDAT' and size:
            image_data = True
        if kind == b'IEND':
            return size == 0 and image_data and end == len(data)
        chunks += 1
        offset = end
    return False


class ImageCache:
    def __init__(self, path):
        self.path = Path(path).resolve()
        try:
            self.path.mkdir(parents=True, exist_ok=True)
            self.path.chmod(0o700)
        except OSError:
            raise ImageFetchError(503, '图片缓存暂不可用') from None
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}

    def _cached(self, target: Path):
        if target.is_symlink():
            raise ImageFetchError(404, '图片不存在')
        try:
            if not target.exists():
                return None
            if not target.is_file() or target.stat().st_size > MAX_IMAGE_BYTES:
                raise ImageFetchError(502, '已缓存图片无效，请重新生成')
            if not _valid_png(target.read_bytes()):
                raise ImageFetchError(502, '已缓存图片无效，请重新生成')
            target.chmod(0o600)
            return target
        except OSError:
            raise ImageFetchError(503, '图片缓存暂不可用') from None

    def _store(self, target: Path, png: bytes):
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.path, prefix='.image-', delete=False) as output:
                temporary = Path(output.name)
                temporary.chmod(0o600)
                output.write(png)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, target)
            temporary = None
            return target
        except OSError:
            raise ImageFetchError(503, '图片缓存暂不可用') from None
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    def discard(self, name):
        if not isinstance(name,str) or len(name)>160 or not IMAGE_NAME.fullmatch(name):
            raise ImageFetchError(404,'图片不存在')
        with self._guard:
            lock = self._locks.setdefault(name,threading.Lock())
        with lock:
            target = self.path/name
            if target.is_symlink():
                raise ImageFetchError(404,'图片不存在')
            try:
                existed = target.is_file()
                target.unlink(missing_ok=True)
                return existed
            except OSError:
                raise ImageFetchError(503,'图片删除暂未完成，请重试') from None

    def fetch(self, url, name, key):
        if not isinstance(name, str) or len(name) > 160 or not IMAGE_NAME.fullmatch(name):
            raise ImageFetchError(404, '图片不存在')
        target = self.path / name
        with self._guard:
            lock = self._locks.setdefault(name, threading.Lock())
        with lock:
            cached = self._cached(target)
            if cached is not None:
                return cached
            if not url:
                raise ImageFetchError(503, '图片未缓存，GPU 尚未就绪')
            try:
                upstream = httpx.URL(url)
                if upstream.scheme not in ('http', 'https') or not upstream.host or upstream.userinfo:
                    raise ValueError
                upstream = upstream.copy_with(path=upstream.path.rstrip('/') + '/files/' + name, query=None, fragment=None)
            except (TypeError, ValueError, httpx.InvalidURL):
                raise ImageFetchError(503, '图片源暂不可用') from None
            headers = {'Authorization': 'Bearer ' + key} if isinstance(key, str) and key else {}
            for attempt in range(2):
                try:
                    with httpx.Client(timeout=httpx.Timeout(12.0, connect=12.0), follow_redirects=False) as client:
                        with client.stream('GET', upstream, headers=headers) as response:
                            if response.status_code == 404:
                                raise ImageFetchError(404, '图片不存在或已过期')
                            if response.status_code >= 500:
                                if attempt == 0:
                                    continue
                                raise ImageFetchError(502, '图片源暂不可用，请稍后重试')
                            if response.status_code != 200:
                                raise ImageFetchError(502, '图片读取失败，请稍后重试')
                            length = response.headers.get('content-length', '')
                            if length.isdigit() and int(length) > MAX_IMAGE_BYTES:
                                raise ImageFetchError(413, '图片超过 32 MB 限制')
                            if response.headers.get('content-type', '').split(';')[0].strip().lower() in ('text/html', 'application/json'):
                                raise ImageFetchError(502, '图片源返回了无效 PNG')
                            png = bytearray()
                            for chunk in response.iter_bytes(chunk_size=64 * 1024):
                                if len(png) + len(chunk) > MAX_IMAGE_BYTES:
                                    raise ImageFetchError(413, '图片超过 32 MB 限制')
                                png.extend(chunk)
                            data = bytes(png)
                            if not _valid_png(data):
                                raise ImageFetchError(502, '图片源返回了无效 PNG')
                            return self._store(target, data)
                except httpx.RequestError as exc:
                    if attempt == 0:
                        continue
                    if isinstance(exc, httpx.TimeoutException):
                        raise ImageFetchError(504, '图片读取超时，请重试') from None
                    raise ImageFetchError(502, '图片连接失败，请重试') from None
