"""Private, bounded PNG cache for managed GPU image downloads."""
from __future__ import annotations

import io
import os
import re
import struct
import tempfile
import threading
import zlib
from pathlib import Path

import httpx

if __package__:
    from .media_cache import MAX_VIDEO_BYTES, MEDIA_CHUNK_BYTES, MEDIA_NAME, VIDEO_NAME, valid_video_file
else:
    from media_cache import MAX_VIDEO_BYTES, MEDIA_CHUNK_BYTES, MEDIA_NAME, VIDEO_NAME, valid_video_file


PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
MAX_IMAGE_BYTES = 32 * 1024 * 1024
IMAGE_NAME = re.compile(r'koma_[0-9]+_[0-9a-f]{8}\.png', re.ASCII)
THUMB_MAX_EDGE = 512
THUMB_QUALITY = 84
PREVIEW_MAX_EDGE = 1600
PREVIEW_QUALITY = 88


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


def _encode_webp(png_path: Path, max_edge: int, quality: int) -> bytes | None:
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(png_path) as img:
            if img.mode not in ('RGB', 'RGBA'):
                has_alpha = 'A' in img.getbands() or (img.mode == 'P' and 'transparency' in img.info)
                img = img.convert('RGBA' if has_alpha else 'RGB')
            else:
                img = img.copy()
            resample = getattr(getattr(Image, 'Resampling', Image), 'LANCZOS', getattr(Image, 'BICUBIC', 3))
            if max(img.size) > max_edge:
                img.thumbnail((max_edge, max_edge), resample)
            buf = io.BytesIO()
            img.save(buf, format='WEBP', quality=quality, method=4)
            data = buf.getvalue()
            if len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WEBP':
                return data
            return None
    except Exception:
        return None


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

    def has_original(self, name: str) -> bool:
        """Read only local storage. A thumbnail or a partial write is not an original."""
        if not IMAGE_NAME.fullmatch(name):
            return False
        target = self.path / name
        return (not target.is_symlink() and target.is_file()
                and target.stat().st_size <= MAX_IMAGE_BYTES and _valid_png(target.read_bytes()))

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

    def _store(self, target: Path, data: bytes):
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=target.parent, prefix='.image-', delete=False) as output:
                temporary = Path(output.name)
                temporary.chmod(0o600)
                output.write(data)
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

    def _unlink_variants(self, name: str) -> None:
        for subdir in ('.thumbs', '.previews'):
            variant = self.path / subdir / (name + '.webp')
            try:
                if variant.is_symlink():
                    continue
                variant.unlink(missing_ok=True)
            except OSError:
                pass

    def store_png(self, name, data: bytes) -> Path:
        if not isinstance(name, str) or len(name) > 160 or not IMAGE_NAME.fullmatch(name):
            raise ImageFetchError(400, '图片文件名无效')
        if not isinstance(data, (bytes, bytearray)):
            raise ImageFetchError(400, '仅支持有效的 PNG 图片')
        raw = bytes(data)
        if len(raw) > MAX_IMAGE_BYTES:
            raise ImageFetchError(413, '图片超过 32 MB 限制')
        if not _valid_png(raw):
            raise ImageFetchError(400, '仅支持有效的 PNG 图片')
        with self._guard:
            lock = self._locks.setdefault(name, threading.Lock())
        with lock:
            target = self.path / name
            if target.is_symlink():
                raise ImageFetchError(400, '图片路径无效')
            stored = self._store(target, raw)
            self._unlink_variants(name)
            return stored

    def _variant(self, name: str, subdir: str, max_edge: int, quality: int,
                 url=None, key=None) -> tuple[bytes, str]:
        original = self.fetch(url, name, key)
        with self._guard:
            lock = self._locks.setdefault(name, threading.Lock())
        with lock:
            if not original.is_file() or original.is_symlink():
                raise ImageFetchError(404, '图片不存在')
            variant_dir = self.path / subdir
            variant_path = variant_dir / (name + '.webp')
            if variant_path.is_symlink():
                raise ImageFetchError(404, '图片不存在')
            try:
                if variant_path.is_file() and variant_path.stat().st_size > 0:
                    data = variant_path.read_bytes()
                    if len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WEBP':
                        return data, 'image/webp'
            except OSError:
                pass
            webp_data = _encode_webp(original, max_edge=max_edge, quality=quality)
            if webp_data is None:
                try:
                    return original.read_bytes(), 'image/png'
                except OSError:
                    raise ImageFetchError(503, '图片缓存暂不可用') from None
            try:
                variant_dir.mkdir(parents=True, exist_ok=True)
                variant_dir.chmod(0o700)
                self._store(variant_path, webp_data)
            except (OSError, ImageFetchError):
                pass
            return webp_data, 'image/webp'

    def thumbnail(self, name, url=None, key=None) -> tuple[bytes, str]:
        return self._variant(name, '.thumbs', THUMB_MAX_EDGE, THUMB_QUALITY, url=url, key=key)

    def preview(self, name, url=None, key=None) -> tuple[bytes, str]:
        return self._variant(name, '.previews', PREVIEW_MAX_EDGE, PREVIEW_QUALITY, url=url, key=key)

    def discard(self, name):
        if not isinstance(name,str) or len(name)>160 or not MEDIA_NAME.fullmatch(name):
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
                self._unlink_variants(name)
                return existed
            except OSError:
                raise ImageFetchError(503,'图片删除暂未完成，请重试') from None

    def fetch(self, url, name, key):
        if isinstance(name, str) and VIDEO_NAME.fullmatch(name):
            return self._fetch_video(url, name, key)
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

    def commit_video(self, name, temporary):
        if not isinstance(name, str) or not VIDEO_NAME.fullmatch(name):
            raise ImageFetchError(400, '视频文件名无效')
        temporary = Path(temporary)
        target = self.path / name
        if temporary.parent.resolve() != self.path or temporary.is_symlink() or target.is_symlink():
            raise ImageFetchError(400, '视频路径无效')
        if temporary.stat().st_size > MAX_VIDEO_BYTES:
            raise ImageFetchError(413, '视频超过 100 MB 限制')
        if not valid_video_file(temporary, target.suffix):
            raise ImageFetchError(400, '视频容器无效或已损坏，仅支持 MP4 / WebM 视频')
        try:
            temporary.chmod(0o600)
            os.replace(temporary, target)
            return target
        except OSError:
            raise ImageFetchError(503, '视频缓存暂不可用') from None

    def _fetch_video(self, url, name, key):
        target = self.path / name
        with self._guard:
            lock = self._locks.setdefault(name, threading.Lock())
        with lock:
            if target.is_symlink():
                raise ImageFetchError(404, '视频不存在')
            if target.exists():
                if not valid_video_file(target):
                    raise ImageFetchError(502, '已缓存视频无效，请重新生成')
                return target
            if not url:
                raise ImageFetchError(503, '视频未缓存，GPU 尚未就绪')
            try:
                upstream = httpx.URL(url)
                if upstream.scheme not in ('http', 'https') or not upstream.host or upstream.userinfo:
                    raise ValueError
                upstream = upstream.copy_with(path=upstream.path.rstrip('/') + '/files/' + name, query=None, fragment=None)
            except (TypeError, ValueError, httpx.InvalidURL):
                raise ImageFetchError(503, '视频源暂不可用') from None
            headers = {'Authorization': 'Bearer ' + key} if isinstance(key, str) and key else {}
            for attempt in range(2):
                temporary = None
                try:
                    with httpx.Client(timeout=httpx.Timeout(120, connect=12), follow_redirects=False) as client:
                        with client.stream('GET', upstream, headers=headers) as response:
                            if response.status_code == 404:
                                raise ImageFetchError(404, '视频不存在或已过期')
                            if response.status_code >= 500 and attempt == 0:
                                continue
                            if response.status_code != 200:
                                raise ImageFetchError(502, '视频读取失败，请稍后重试')
                            length = response.headers.get('content-length', '').lstrip('0')
                            if re.fullmatch(r'[0-9]+', length) and (len(length) > 9 or int(length) > MAX_VIDEO_BYTES):
                                raise ImageFetchError(413, '视频超过 100 MB 限制')
                            mime = response.headers.get('content-type', '').split(';')[0].strip().lower()
                            if mime in ('text/html', 'application/json'):
                                raise ImageFetchError(502, '视频源返回了无效视频')
                            with tempfile.NamedTemporaryFile(dir=self.path, prefix='.media-', delete=False) as output:
                                temporary = Path(output.name)
                                temporary.chmod(0o600)
                                size = 0
                                for chunk in response.iter_bytes(chunk_size=MEDIA_CHUNK_BYTES):
                                    size += len(chunk)
                                    if size > MAX_VIDEO_BYTES:
                                        raise ImageFetchError(413, '视频超过 100 MB 限制')
                                    output.write(chunk)
                                output.flush()
                                os.fsync(output.fileno())
                            try:
                                return self.commit_video(name, temporary)
                            except ImageFetchError as exc:
                                if exc.status == 400:
                                    raise ImageFetchError(502, '视频源返回了无效视频') from None
                                raise
                except httpx.RequestError as exc:
                    if attempt == 0:
                        continue
                    if isinstance(exc, httpx.TimeoutException):
                        raise ImageFetchError(504, '视频读取超时，请重试') from None
                    raise ImageFetchError(502, '视频连接失败，请重试') from None
                except OSError:
                    raise ImageFetchError(503, '视频缓存暂不可用') from None
                finally:
                    if temporary is not None:
                        temporary.unlink(missing_ok=True)
