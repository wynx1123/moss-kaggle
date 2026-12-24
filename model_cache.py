"""Integrity checked Drive/Hugging Face/R2 model cache with bounded eviction."""
from __future__ import annotations

import asyncio
import base64
from collections import deque
from contextlib import asynccontextmanager
import hashlib
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import socket
import time
from urllib.parse import quote, urljoin, urlsplit

import httpx
from fastapi import Request
from fastapi.responses import FileResponse, JSONResponse


class CacheError(ValueError):
    pass


def relative_model(value):
    if not isinstance(value, str) or len(value) > 240 or '\\' in value or ':' in value:
        raise CacheError('模型文件名无效')
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or any(not part or part.startswith('.') for part in value.split('/')):
        raise CacheError('模型文件必须位于缓存目录内')
    if path.suffix.lower() not in ('.gguf', '.safetensors', '.pt', '.pth', '.bin', '.onnx', '.ckpt'):
        raise CacheError('不支持的模型扩展名')
    return path.as_posix()


DOWNLOAD_TARGET_DIRS = frozenset({
    'checkpoints', 'loras', 'vae', 'diffusion_models', 'text_encoders',
    'unet', 'clip', 'controlnet', 'upscale_models', 'embeddings', 'llm',
})
_REPO_RE = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')
_REV_RE = re.compile(r'^[A-Za-z0-9_./-]{1,120}$')


def _default_hf_base() -> str:
    raw = (os.environ.get('HF_ENDPOINT') or '').strip().rstrip('/')
    if raw:
        parsed = urlsplit(raw)
        if parsed.scheme == 'https' and parsed.hostname and not parsed.username and not parsed.password:
            return raw
    return 'https://huggingface.co'


def resolve_download_spec(body: dict) -> dict:
    if not isinstance(body, dict):
        raise CacheError('下载请求格式无效')
    raw_source = str(body.get('source') or 'huggingface').strip().lower()
    if raw_source not in ('huggingface', 'hf', 'hf-mirror', 'modelscope', 'url', 'gdrive'):
        raise CacheError('下载来源仅支持 huggingface / hf-mirror / modelscope / url / gdrive')
    source = 'huggingface' if raw_source == 'hf' else raw_source

    raw_url = str(body.get('url') or '').strip()
    repo = str(body.get('repo') or '').strip()
    revision = str(body.get('revision') or '').strip()
    if revision and (not _REV_RE.fullmatch(revision) or '..' in revision):
        raise CacheError('分支/版本 revision 格式无效')

    raw_filename = str(body.get('filename') or '').strip()
    if not raw_filename and source == 'url' and raw_url:
        parsed_path = urlsplit(raw_url).path
        candidate = parsed_path.rstrip('/').rsplit('/', 1)[-1]
        if candidate:
            raw_filename = candidate
    filename = relative_model(raw_filename)
    basename = PurePosixPath(filename).name

    target_dir = str(body.get('target_dir') or '').strip().lower()
    if not target_dir:
        target_dir = 'llm' if basename.lower().endswith('.gguf') else 'loras' if basename.lower().endswith('.safetensors') else 'checkpoints'
    if target_dir not in DOWNLOAD_TARGET_DIRS:
        raise CacheError('目标目录无效，仅支持 ComfyUI 模型目录或 llm')

    if source in ('huggingface', 'hf-mirror', 'modelscope'):
        if not _REPO_RE.fullmatch(repo):
            raise CacheError('仓库名必须为 owner/repository 格式')
        if raw_source == 'hf':
            url = f'{_default_hf_base()}/{repo}/resolve/{revision or "main"}/{quote(filename, safe="/")}'
        elif source == 'huggingface':
            url = f'https://huggingface.co/{repo}/resolve/{revision or "main"}/{quote(filename, safe="/")}'
        elif source == 'hf-mirror':
            url = f'https://hf-mirror.com/{repo}/resolve/{revision or "main"}/{quote(filename, safe="/")}'
        else:
            url = f'https://modelscope.cn/models/{repo}/resolve/{revision or "master"}/{quote(filename, safe="/")}'
    else:
        if not raw_url:
            raise CacheError('直链下载必须提供 HTTPS URL')
        parsed = urlsplit(raw_url)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
            raise CacheError('模型下载必须使用无内嵌凭据的 HTTPS URL')
        if source == 'gdrive' and (parsed.hostname.lower() != 'www.googleapis.com' or not parsed.path.startswith('/drive/v3/files/')):
            raise CacheError('Google Drive 下载地址无效')
        url = raw_url

    sha256 = str(body.get('sha256') or '').strip().lower()
    if sha256 and not re.fullmatch('[a-f0-9]{64}', sha256):
        raise CacheError('模型 SHA256 格式无效')

    token = str(body.get('token') or '').strip()
    if len(token) > 4096 or any(ord(ch) < 32 or ord(ch) == 127 for ch in token):
        raise CacheError('访问令牌格式无效')

    connections = body.get('connections', 128)
    if type(connections) is not int or not 1 <= connections <= 128:
        raise CacheError('下载连接数必须为 1–128 的整数')
    use_proxy = body.get('use_proxy', True)
    if type(use_proxy) is not bool:
        raise CacheError('代理选项必须为布尔值')

    target = '' if target_dir == 'llm' else f'{target_dir}/{basename}'
    return {
        'source': source,
        'repo': repo,
        'revision': revision,
        'filename': filename,
        'basename': basename,
        'target_dir': target_dir,
        'target': target,
        'url': url,
        'sha256': sha256,
        'token': token,
        'connections': connections,
        'use_proxy': use_proxy,
    }


def digest(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def decode_header_text(value, field):
    if not isinstance(value, str) or not re.fullmatch('[A-Za-z0-9_-]{1,1024}', value):
        raise CacheError(f'{field} 编码无效')
    try:
        padding = '=' * (-len(value) % 4)
        decoded = base64.urlsafe_b64decode(value + padding).decode('utf-8')
    except (ValueError, UnicodeDecodeError):
        raise CacheError(f'{field} 编码无效') from None
    if '\x00' in decoded:
        raise CacheError(f'{field} 无效')
    return decoded


def public_https(url):
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
        raise CacheError('模型下载必须使用无内嵌凭据的 HTTPS URL')
    try:
        addresses = socket.getaddrinfo(parsed.hostname, parsed.port or 443, type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(entry[4][0]).is_global for entry in addresses):
            raise CacheError('模型下载不可访问内网地址')
    except (ValueError, OSError):
        raise CacheError('无法解析模型下载主机') from None
    return url


class _RangeUnavailable(CacheError):
    pass


class _ModelTransfer:
    """Bounded parallel ranges in one file, with credential-free checkpoints."""

    parallel_min_bytes = 64 * 1024**2
    block_bytes = 1024**2
    request_bytes = 64 * 1024**2
    range_request_seconds = 60
    retry_delays = (1, 2, 4)

    def __init__(self, cache, spec, record, *, entry_limit=None):
        self.cache, self.spec, self.record = cache, spec, record
        identity = {key: spec[key] for key in ('url', 'filename', 'sha256')}
        self.limit = min(500 * 1024**3, cache.config['max_bytes'])
        if entry_limit is not None:
            # A synchronous fetch must never consume or discard a queued download's checkpoint.
            identity['entry_limit'] = entry_limit
            self.limit = min(self.limit, entry_limit)
        key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        self.work = cache.root / '_downloads' / key
        self.partial = self.work / 'data.part'
        self.checkpoint = self.work / '_state.json'
        self.url = spec['url']
        self.size = None
        self.validator = ''
        self.ranges = []
        self.offsets = []
        self.samples = deque()
        self.last_report = self.last_save = 0
        self.resumable = False
        self.prepared = False

    @asynccontextmanager
    async def response(self, client, headers=None):
        url = self.url
        for _ in range(8):
            await asyncio.to_thread(public_https, url)
            request_headers = {'User-Agent': 'Koma-Studio/1.0', 'Accept-Encoding': 'identity', **(headers or {})}
            if self.spec['token'] and urlsplit(url).netloc == urlsplit(self.spec['url']).netloc:
                request_headers['Authorization'] = 'Bearer ' + self.spec['token']
            async with client.stream('GET', url, headers=request_headers) as response:
                if response.is_redirect:
                    if not response.headers.get('location'):
                        raise CacheError('模型下载重定向缺少目标地址')
                    url = urljoin(url, response.headers['location'])
                    continue
                # Never put a signed CDN URL or token into task errors/checkpoints.
                if response.status_code >= 400:
                    if response.status_code in (401, 403):
                        self.url = self.spec['url']  # Refresh an expired CDN signature on retry.
                    if response.status_code == 404:
                        raise CacheError('远程找不到该模型文件（HTTP 404）')
                    raise httpx.HTTPStatusError(f'模型服务器返回 HTTP {response.status_code}',
                                               request=response.request, response=response)
                length = response.headers.get('content-length')
                if length is not None and (not length.isdigit() or int(length) > self.limit):
                    raise CacheError('模型响应大小超过下载上限或长度无效')
                self.url = url
                self.record['download_host'] = urlsplit(url).hostname
                yield response
                return
        raise CacheError('模型下载重定向过多')

    @staticmethod
    def content_range(response):
        match = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)', response.headers.get('content-range', ''))
        if not match or not 0 <= int(match[1]) <= int(match[2]) < int(match[3]):
            raise CacheError('模型服务器返回了无效 Content-Range')
        return tuple(map(int, match.groups()))

    async def probe(self, client):
        async with self.response(client, {'Range': 'bytes=0-0'}) as response:
            etag = response.headers.get('etag', '')
            self.validator = etag if etag and not etag.startswith('W/') else response.headers.get('last-modified', '')
            if response.status_code == 206:
                first, last, self.size = self.content_range(response)
                if (first, last) != (0, 0):
                    raise CacheError('模型服务器未按请求返回探测范围')
                supports_ranges = True
            elif response.status_code == 200:
                length = response.headers.get('content-length', '')
                self.size = int(length) if length.isdigit() else None
                supports_ranges = False
            else:
                raise CacheError(f'模型服务器返回 HTTP {response.status_code}')
        if self.size is not None and self.size > self.limit:
            raise CacheError('模型文件超过缓存容量上限')
        self.resumable = bool(supports_ranges and (self.validator or self.spec['sha256']))
        connections = self.spec['connections'] if self.resumable and self.size >= self.parallel_min_bytes else 1
        self.record.update(total_bytes=self.size, connections=connections, resumable=self.resumable)
        return self.resumable

    def prepare(self):
        self.prepared = True
        self.work.mkdir(parents=True, exist_ok=True)
        count = self.record['connections']
        self.ranges = [(self.size * i // count, self.size * (i + 1) // count - 1) for i in range(count)]
        self.offsets = [0] * count
        try:
            saved = json.loads(self.checkpoint.read_text(encoding='utf-8'))
            offsets = saved['offsets']
            if (self.resumable and self.partial.is_file() and self.partial.stat().st_size == self.size
                    and saved['size'] == self.size and saved['validator'] == self.validator
                    and len(offsets) == count and all(type(n) is int and 0 <= n <= end - start + 1
                        for n, (start, end) in zip(offsets, self.ranges))):
                self.offsets = offsets
        except (OSError, ValueError, KeyError, TypeError):
            pass
        required = (self.size or self.limit) - sum(self.offsets)
        if shutil.disk_usage(self.cache.root).free - required < self.cache.config['min_free_bytes']:
            raise CacheError('可用磁盘不足，请清理缓存或选择较小模型')
        if not any(self.offsets):
            with self.partial.open('wb') as output:
                if self.size:
                    output.truncate(self.size)
        self.record['resumed_bytes'] = sum(self.offsets)
        self.samples.append((time.monotonic(), sum(self.offsets)))
        self.report(force=True)

    def save(self):
        if not self.resumable or not self.partial.exists():
            return
        temporary = self.checkpoint.with_suffix('.tmp')
        temporary.write_text(json.dumps({'size': self.size, 'validator': self.validator,
                                         'offsets': self.offsets}), encoding='utf-8')
        temporary.replace(self.checkpoint)
        self.last_save = time.monotonic()

    def report(self, *, force=False):
        now = time.monotonic()
        if not force and now - self.last_report < .35:
            return
        total = sum(self.offsets)
        self.samples.append((now, total))
        while len(self.samples) > 2 and self.samples[1][0] < now - 5:
            self.samples.popleft()
        before, previous = self.samples[0]
        speed = max(0, int((total - previous) / max(.05, now - before)))
        self.record.update(downloaded_bytes=total,
                           percent=round(min(99.9, total / self.size * 100), 1) if self.size else 0,
                           speed_bps=speed, eta_seconds=round((self.size - total) / speed) if self.size and speed else None,
                           updated_at=int(time.time() * 1000))
        self.last_report = now
        if now - self.last_save >= 1:
            self.save()

    async def retry(self, operation):
        for attempt in range(len(self.retry_delays) + 1):
            try:
                return await operation()
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code not in (401, 403, 408, 429, 500, 502, 503, 504):
                    raise
                if attempt == len(self.retry_delays):
                    raise
                self.record['retries'] += 1
                await asyncio.sleep(self.retry_delays[attempt])

    async def range(self, client, index):
        start, end = self.ranges[index]

        async def transfer():
            offset = start + self.offsets[index]
            if offset > end:
                return
            request_end = min(end, offset + self.request_bytes - 1)
            headers = {'Range': f'bytes={offset}-{request_end}'}
            if self.validator:
                headers['If-Range'] = self.validator
            async with self.response(client, headers) as response:
                if response.status_code == 200:
                    raise _RangeUnavailable('服务器未保留 Range 支持，回退单连接')
                if response.status_code != 206 or self.content_range(response) != (offset, request_end, self.size):
                    raise CacheError('下载分段范围或文件大小变化，已停止以免损坏模型')
                etag = response.headers.get('etag', '')
                validator = etag if etag and not etag.startswith('W/') else response.headers.get('last-modified', '')
                if self.validator and validator and validator != self.validator:
                    raise CacheError('远程模型版本发生变化，请重新下载')
                with self.partial.open('r+b', buffering=0) as output:
                    output.seek(offset)
                    async for chunk in response.aiter_bytes(self.block_bytes):
                        if start + self.offsets[index] + len(chunk) > request_end + 1:
                            raise CacheError('模型服务器返回的数据超过请求分段')
                        output.write(chunk)
                        self.offsets[index] += len(chunk)
                        self.report()
                if start + self.offsets[index] != request_end + 1:
                    raise httpx.ReadError('模型分段传输提前中断')

        async def attempt():
            before = self.offsets[index]
            try:
                # A stream can trickle forever without hitting the read timeout.
                # Close it periodically and request only the remaining bytes.
                async with asyncio.timeout(self.range_request_seconds):
                    await transfer()
            except TimeoutError:
                if self.offsets[index] == before:
                    raise httpx.ReadTimeout('模型分段连接长时间没有取得进展') from None
                self.record['retries'] += 1
        while start + self.offsets[index] <= end:
            await self.retry(attempt)

    async def single(self, client):
        # Servers without validators/ranges restart safely instead of appending a 200 body.
        self.resumable = False
        self.checkpoint.unlink(missing_ok=True)
        self.record.update(connections=1, resumable=False, resumed_bytes=0)

        async def attempt():
            self.offsets = [0]
            self.samples.clear()
            self.samples.append((time.monotonic(), 0))
            async with self.response(client) as response:
                if response.status_code != 200:
                    raise CacheError('服务器未返回完整模型文件')
                length = response.headers.get('content-length', '')
                size = int(length) if length.isdigit() else self.size
                if size is not None and size > self.limit:
                    raise CacheError('模型文件超过缓存容量上限')
                self.size = size
                self.record['total_bytes'] = size
                with self.partial.open('wb', buffering=0) as output:
                    async for chunk in response.aiter_bytes(self.block_bytes):
                        if self.offsets[0] + len(chunk) > min(self.limit, self.size if self.size is not None else self.limit):
                            raise CacheError('模型下载超过允许大小上限')
                        output.write(chunk)
                        self.offsets[0] += len(chunk)
                        self.report()
                if self.size is not None and self.offsets[0] != self.size:
                    raise httpx.ReadError('模型传输提前中断')
        await self.retry(attempt)

    async def run(self):
        async with httpx.AsyncClient(timeout=httpx.Timeout(connect=15, read=30, write=30, pool=30),
                follow_redirects=False, trust_env=self.spec['use_proxy'],
                limits=httpx.Limits(max_connections=self.spec['connections'], max_keepalive_connections=0)) as client:
            ranged = await self.retry(lambda: self.probe(client))
            # Unknown-length streams are bounded by the cache capacity.
            self.prepare() if self.size is not None else self.work.mkdir(parents=True, exist_ok=True)
            self.prepared = True
            self.record['phase'] = 'downloading'
            try:
                if ranged:
                    tasks = [asyncio.create_task(self.range(client, i)) for i in range(len(self.ranges))]
                    try:
                        await asyncio.gather(*tasks)
                    except BaseException:
                        for task in tasks:
                            task.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
                        raise
                else:
                    await self.single(client)
            except _RangeUnavailable:
                await self.single(client)
            finally:
                self.save()
                self.report(force=True)
        return self.partial, sum(self.offsets)

    def discard(self):
        self.partial.unlink(missing_ok=True)
        self.checkpoint.unlink(missing_ok=True)


class ModelCache:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = asyncio.Lock()
        self.protected = set()
        # During a switch, stop() releases the old engine's normal protections.
        # Keep its files and the verified candidate immutable until commit/rollback.
        self._reserved = set()
        self.active_jobs = 0
        self.comfy_root = Path(os.environ.get('KOMA_COMFY_ROOT', '/content/koma-runtime/ComfyUI'))
        self.prefetch_state = {'phase': 'idle', 'completed': 0}
        self.downloads: dict[str, dict] = {}
        self._download_tasks: dict[str, asyncio.Task] = {}
        self._fetch_destination = None
        self._staging_destinations: set[Path] = set()
        self.fingerprints = {}
        fingerprints_path = self.root / '_fingerprints.json'
        if fingerprints_path.is_file():
            try:
                fingerprints = json.loads(fingerprints_path.read_text(encoding='utf-8'))
            except (OSError, ValueError) as error:
                raise CacheError('已锁定模型指纹文件损坏') from error
            if not isinstance(fingerprints, dict) or any(
                    not isinstance(value, str) or not re.fullmatch('[a-f0-9]{64}', value)
                    for value in fingerprints.values()):
                raise CacheError('已锁定模型指纹文件损坏')
            self.fingerprints = fingerprints
        self.config = {'max_bytes': 100 * 1024**3, 'min_free_bytes': 5 * 1024**3,
                       'drive_root': os.environ.get('KOMA_DRIVE_ROOT', ''), 'entries': [], 'prefetch': True}
        config = self.root / '_config.json'
        if config.is_file():
            try:
                self.configure(json.loads(config.read_text(encoding='utf-8')), persist=False)
            except (ValueError, OSError):
                pass

    def configure(self, value, *, persist=True):
        if isinstance(value, dict):
            value = dict(value)
            for alias, canonical in [('max_gb', 'max_bytes'), ('low_watermark_gb', 'min_free_bytes')]:
                if alias in value:
                    number = value.pop(alias)
                    if type(number) not in (float, int) or not 0 <= number <= 10240:
                        raise CacheError('缓存容量无效')
                    value[canonical] = round(number * 1024**3)
            if 'sources' in value:
                value['entries'] = value.pop('sources')
        if not isinstance(value, dict) or set(value)-set(self.config):
            raise CacheError('缓存配置字段无效')
        result = {**self.config, **value}
        for key in ('max_bytes', 'min_free_bytes'):
            if type(result[key]) is not int or not 0 <= result[key] <= 10 * 1024**4:
                raise CacheError('缓存容量必须为有效字节整数')
        if not isinstance(result['drive_root'], str) or '\x00' in result['drive_root']:
            raise CacheError('Drive 缓存目录无效')
        if type(result['prefetch']) is not bool:
            raise CacheError('启动预取必须为布尔值')
        if not isinstance(result['entries'], list) or len(result['entries']) > 500:
            raise CacheError('缓存模型列表上限为 500')
        for entry in result['entries']:
            self.validate(entry)
        self.config = result
        if persist:
            target = self.root / '_config.json'
            temporary = target.with_suffix('.tmp')
            temporary.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
            temporary.chmod(0o600)
            temporary.replace(target)
        return self.status()

    def validate(self, entry):
        if not isinstance(entry, dict) or set(entry)-{'name', 'source', 'repo', 'filename', 'url', 'sha256', 'size', 'target', 'trust_on_first_use'}:
            raise CacheError('模型来源配置无效')
        name = relative_model(entry.get('name', entry.get('filename')))
        if entry.get('source', 'hf') not in ('hf', 'r2', 'drive', 'local'):
            raise CacheError('来源仅支持 hf / r2 / drive / local')
        if entry.get('target'):
            target = relative_model(entry['target'])
            if target.split('/')[0] not in {'loras','checkpoints','diffusion_models','unet','clip','text_encoders','vae','controlnet','upscale_models','embeddings'} or '/' not in target:
                raise CacheError('目标必须位于受控 ComfyUI 模型分类目录')
        if type(entry.get('trust_on_first_use', False)) is not bool:
            raise CacheError('首次下载指纹选项无效')
        if entry.get('sha256'):
            if not isinstance(entry['sha256'], str) or not re.fullmatch('[a-fA-F0-9]{64}', entry['sha256']):
                raise CacheError('模型 SHA256 格式无效')
        elif not entry.get('trust_on_first_use'):
            raise CacheError('必须提供模型 SHA256，或明确启用首次下载指纹锁定')
        size = entry.get('size', min(50 * 1024**3, self.config['max_bytes']))
        if type(size) is not int or not 1 <= size <= 500 * 1024**3:
            raise CacheError('模型大小无效')
        destination = (self.root / name).resolve()
        if not destination.is_relative_to(self.root.resolve()):
            raise CacheError('模型路径超出缓存目录')
        return destination, size

    def status(self):
        files = []
        for path in self.root.rglob('*'):
            if path.is_file() and not path.name.startswith('_') and not path.name.endswith('.part'):
                files.append({'name': path.relative_to(self.root).as_posix(), 'bytes': path.stat().st_size,
                              'last_used': path.stat().st_mtime, 'protected': self._in_use(path.resolve())})
        return {'config': {**self.config, 'max_gb': self.config['max_bytes']/1024**3,
                           'low_watermark_gb': self.config['min_free_bytes']/1024**3, 'sources': self.config['entries']},
                'items': files, 'bytes': sum(file['bytes'] for file in files),
                'prefetch': self.prefetch_state, 'active_jobs': self.active_jobs,
                'free_bytes': shutil.disk_usage(self.root).free}

    def link_model(self, entry, source):
        if not entry.get('target'):
            return
        self.validate(entry)
        root = (self.comfy_root / 'models').resolve()
        destination = root / entry['target']
        if not destination.parent.resolve().is_relative_to(root):
            raise CacheError('模型链接目标超出 ComfyUI 模型目录')
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            if not os.path.samefile(source, destination):
                raise CacheError('ComfyUI 目标已有其他模型，未覆盖')
            return
        if destination.is_symlink():
            destination.unlink()
        try:
            destination.symlink_to(Path(source).resolve())
        except OSError:
            try:
                os.link(source, destination)
            except OSError:
                raise CacheError('无法链接模型，请让缓存与 ComfyUI 位于可硬链接的磁盘或启用符号链接') from None

    def unlink_model(self, source):
        for entry in self.config['entries']:
            if entry.get('target') and self.validate(entry)[0] == source:
                target = self.comfy_root / 'models' / entry['target']
                if target.exists() and os.path.samefile(source, target):
                    target.unlink()

    async def prefetch(self):
        self.prefetch_state = {'phase': 'running', 'completed': 0}
        try:
            for entry in self.config['entries']:
                await self.fetch(entry)
                self.prefetch_state['completed'] += 1
            self.prefetch_state['phase'] = 'ready'
        except (CacheError, httpx.HTTPError, OSError):
            self.prefetch_state.update(phase='error', error='缓存预取失败，请检查来源、摘要和磁盘水位')
        return self.status()

    def cleanup(self, required_bytes=0):
        if type(required_bytes) is not int or required_bytes < 0:
            raise CacheError('清理容量无效')
        deleted = []
        # Temporary previews are disposable before verified models.
        candidates = sorted((path for path in self.root.rglob('*') if path.is_file() and path.name.endswith('.part')),
                            key=lambda path: path.stat().st_mtime)
        for path in candidates:
            if time.time()-path.stat().st_mtime > 86400:
                path.unlink(); deleted.append(path.name)
        state = self.status()
        for item in sorted(state['items'], key=lambda item: item['last_used']):
            if state['bytes']+required_bytes <= self.config['max_bytes'] and shutil.disk_usage(self.root).free-required_bytes >= self.config['min_free_bytes']:
                break
            path = (self.root / item['name']).resolve()
            if self.active_jobs or self._in_use(path):
                continue
            self.unlink_model(path)
            path.unlink()
            state['bytes'] -= item['bytes']
            deleted.append(item['name'])
        return {'deleted': deleted, **self.status()}

    def _check_download_conflict(self, destination):
        if (self._fetch_destination == destination or destination in self._staging_destinations or any(
                not task.done() and (self.root / self.downloads[key]['basename']).resolve() == destination
                for key, task in self._download_tasks.items())):
            raise CacheError('同名模型正在下载，请等待完成或取消原任务')

    def _in_use(self, path):
        return str(path) in self.protected or str(path) in self._reserved

    def _check_writable(self, path):
        if self._in_use(path):
            raise CacheError('该模型正在使用或切换中，无法覆盖')

    @staticmethod
    def _check_gguf(path):
        with path.open('rb') as model:
            if model.read(4) != b'GGUF':
                raise CacheError('模型内容不是 GGUF 文件，请选择其他版本')

    async def _download_gguf(self, spec, size, progress, destination):
        if self.status()['bytes'] + size > self.config['max_bytes']:
            raise CacheError('缓存容量不足，请提高缓存上限或清理旧模型')
        transfer = _ModelTransfer(self, spec, progress, entry_limit=size)
        progress['phase'] = 'connecting'
        if not transfer.partial.exists() and shutil.disk_usage(self.root).free - size < self.config['min_free_bytes']:
            raise CacheError('可用磁盘不足，请清理缓存或选择较小模型')
        try:
            partial, total = await transfer.run()
            progress.update(phase='verifying', speed_bps=0)
            if total != size or await asyncio.to_thread(digest, partial) != spec['sha256']:
                raise CacheError('模型大小或 SHA256 校验失败，请重新选择版本')
            self._check_gguf(partial)
            async with self.lock:
                self._check_writable(destination)
                destination.parent.mkdir(parents=True, exist_ok=True)
                partial.replace(destination)
        except CacheError:
            transfer.discard()
            raise
        finally:
            if transfer.prepared and not transfer.resumable:
                transfer.discard()
        transfer.discard()

    @asynccontextmanager
    async def stage_gguf(self, spec, size, progress):
        """Verify the selected revision without overwriting a namesake or evicting a running model."""
        sha = spec['sha256']
        fallback = f'gguf/{sha}/{spec["basename"]}'
        if len(fallback) > 240:
            fallback = f'gguf/{sha}.gguf'
        names = dict.fromkeys([spec['filename'], spec['basename'], fallback])
        destination = None
        candidates = []
        candidate_guards = set()
        async with self.lock:
            for name in names:
                path, _ = self.validate({'name': name, 'size': size, 'sha256': sha})
                if not path.exists():
                    if name in (spec['filename'], fallback):
                        destination = destination or path
                    continue
                if not path.is_file() or path.stat().st_size != size:
                    continue
                self._check_download_conflict(path)
                candidates.append(path)
            self._staging_destinations.update(candidates)
            candidate_guards = {str(path) for path in candidates} - self._reserved
            self._reserved.update(candidate_guards)
        try:
            try:
                for path in candidates:
                    progress.update(phase='verifying', speed_bps=0)
                    if await asyncio.to_thread(digest, path) == sha:
                        self._check_gguf(path)
                        destination = path
                        progress['cached'] = True
                        break
            finally:
                self._staging_destinations.difference_update(candidates)
            if not destination:
                raise CacheError('同名缓存文件与模型不匹配，请检查缓存后重试')
            if not progress.get('cached'):
                async with self.lock:
                    self._check_download_conflict(destination)
                    self._check_writable(destination)
                    self._staging_destinations.add(destination)
                try:
                    await self._download_gguf(spec, size, progress, destination)
                finally:
                    self._staging_destinations.discard(destination)
            async with self.lock:
                os.utime(destination, None)
                progress.update(downloaded_bytes=size, speed_bps=0, phase='verified')
                reserved = (self.protected | {str(destination)}) - (self._reserved - candidate_guards)
                self._reserved.difference_update(candidate_guards)
                candidate_guards.clear()
                self._reserved.update(reserved)
        finally:
            self._reserved.difference_update(candidate_guards)
        try:
            yield destination
        finally:
            self._reserved.difference_update(reserved)

    @asynccontextmanager
    async def _fetch_target(self, entry):
        async with self.lock:
            if isinstance(entry, dict) and set(entry) <= {'name'}:
                entry = next((item for item in self.config['entries'] if item.get('name', item.get('filename')) == entry.get('name')), entry)
            destination, limit = self.validate(entry)
            self._check_download_conflict(destination)
            self._fetch_destination = destination
            try:
                yield dict(entry), destination, limit
            finally:
                self._fetch_destination = None

    async def fetch(self, entry):
        async with self._fetch_target(entry) as (entry, destination, limit):
            fingerprint_key = self._fingerprint_key(entry)
            expected_digest = entry.get('sha256', '').lower() or self.fingerprints.get(fingerprint_key, '')
            if destination.exists() and expected_digest and await asyncio.to_thread(digest, destination) == expected_digest:
                os.utime(destination, None)
                self.link_model(entry, destination)
                return {'ok': True, 'cached': True, 'path': str(destination), 'name': destination.relative_to(self.root).as_posix(), 'sha256': expected_digest}
            if destination.exists() and not expected_digest and entry.get('source', 'hf') == 'local' and entry.get('trust_on_first_use'):
                actual_digest = await asyncio.to_thread(digest, destination)
                self._pin_digest(entry, actual_digest)
                os.utime(destination, None)
                self.link_model(entry, destination)
                return {'ok': True, 'cached': True, 'path': str(destination), 'name': destination.relative_to(self.root).as_posix(), 'sha256': actual_digest}
            if limit > self.config['max_bytes']:
                raise CacheError('模型声明大小超过缓存容量上限')
            if entry.get('source', 'hf') == 'local':
                raise CacheError('本地缓存模型不存在或摘要不匹配')
            self._check_writable(destination)
            await asyncio.to_thread(self.cleanup, limit)
            if shutil.disk_usage(self.root).free-limit < self.config['min_free_bytes']:
                raise CacheError('可用磁盘不足，请清理缓存或选择较小模型')
            destination.parent.mkdir(parents=True, exist_ok=True)
            partial = destination.with_suffix(destination.suffix+'.part')
            transfer = None
            try:
                source = entry.get('source', 'hf')
                if source == 'drive':
                    if not self.config['drive_root']:
                        raise CacheError('尚未配置已挂载的 Google Drive 缓存目录')
                    root = Path(self.config['drive_root']).resolve()
                    filename = relative_model(entry.get('filename', entry.get('name')))
                    origin = (root / filename).resolve()
                    if not origin.is_relative_to(root) or not origin.is_file() or origin.stat().st_size > limit:
                        raise CacheError('Drive 缓存文件不存在或大小不符')
                    await asyncio.to_thread(shutil.copyfile, origin, partial)
                else:
                    if source == 'hf':
                        repo = entry.get('repo', '')
                        if not isinstance(repo, str) or not re.fullmatch('[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo):
                            raise CacheError('HF repo 必须为 owner/repository')
                        filename = relative_model(entry.get('filename', entry.get('name')))
                        url = _default_hf_base() + '/' + repo + '/resolve/main/' + quote(filename, safe='/')
                    else:
                        url = entry.get('url', '')
                    spec = resolve_download_spec({'source': 'url', 'url': url,
                                                  'filename': entry.get('name', entry.get('filename')),
                                                  'sha256': expected_digest})
                    transfer = _ModelTransfer(self, spec, {'retries': 0}, entry_limit=limit)
                    partial, _ = await transfer.run()
                actual_digest = await asyncio.to_thread(digest, partial)
                if expected_digest and actual_digest != expected_digest:
                    raise CacheError('模型 SHA256 校验失败')
                if not expected_digest:
                    self._pin_digest(entry, actual_digest)
                partial.replace(destination)
                self.link_model(entry, destination)
                return {'ok': True, 'cached': False, 'path': str(destination), 'name': destination.relative_to(self.root).as_posix(), 'sha256': actual_digest}
            finally:
                if transfer is not None:
                    transfer.discard()
                else:
                    partial.unlink(missing_ok=True)

    def _pin_digest(self, entry, value):
        fingerprints = {**self.fingerprints, self._fingerprint_key(entry): value}
        target = self.root / '_fingerprints.json'
        temporary = target.with_suffix('.tmp')
        temporary.write_text(json.dumps(fingerprints), encoding='utf-8')
        temporary.chmod(0o600)
        temporary.replace(target)
        self.fingerprints = fingerprints

    @staticmethod
    def _fingerprint_key(entry):
        identity = {key: entry.get(key, '') for key in ('source', 'repo', 'filename', 'url')}
        identity['source'] = entry.get('source', 'hf')
        identity['name'] = entry.get('name', entry.get('filename'))
        identity['filename'] = entry.get('filename', identity['name'])
        return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()

    def persist_to_drive(self, name):
        if not self.config['drive_root']:
            raise CacheError('尚未配置已挂载的 Google Drive 缓存目录')
        rel = relative_model(name)
        source = (self.root / rel).resolve()
        if not source.is_relative_to(self.root.resolve()) or not source.is_file():
            raise CacheError('本地缓存中找不到该模型')
        drive_root = Path(self.config['drive_root']).resolve()
        drive_root.mkdir(parents=True, exist_ok=True)
        destination = (drive_root / rel).resolve()
        if not destination.is_relative_to(drive_root):
            raise CacheError('Drive 目标路径超出缓存目录')
        destination.parent.mkdir(parents=True, exist_ok=True)
        source_digest = digest(source)
        if destination.is_symlink():
            raise CacheError('Drive 目标文件不能是符号链接')
        if destination.exists() and destination.is_file() and digest(destination) == source_digest:
            return {'ok': True, 'persisted': True, 'cached': True, 'name': rel, 'path': str(destination), 'sha256': source_digest}
        partial = destination.with_suffix(destination.suffix + '.part')
        try:
            shutil.copyfile(source, partial)
            partial.replace(destination)
        finally:
            partial.unlink(missing_ok=True)
        if digest(destination) != source_digest:
            raise CacheError('Drive 持久化后的模型摘要不一致')
        return {'ok': True, 'persisted': True, 'cached': False, 'name': rel, 'path': str(destination), 'sha256': source_digest}

    async def import_stream(self, name, expected_sha256, expected_size, stream, target=''):
        if not isinstance(expected_sha256, str) or not re.fullmatch('[a-fA-F0-9]{64}', expected_sha256):
            raise CacheError('模型 SHA256 无效')
        if type(expected_size) is not int or expected_size < 1 or expected_size > 500 * 1024**3:
            raise CacheError('模型大小无效')
        rel = relative_model(name)
        configured = next((item for item in self.config['entries']
                           if item.get('name', item.get('filename')) == rel), None)
        entry = dict(configured or {'name': rel, 'source': 'local'})
        configured_sha = str(entry.get('sha256') or '').lower()
        if configured_sha and configured_sha != expected_sha256.lower():
            raise CacheError('R2 模型摘要与节点配置不一致')
        fingerprint_key = self._fingerprint_key(entry)
        pinned_sha = self.fingerprints.get(fingerprint_key, '')
        if pinned_sha and pinned_sha != expected_sha256.lower():
            raise CacheError('R2 模型摘要与已锁定指纹不一致')
        entry.update(name=rel, sha256=expected_sha256.lower(), size=expected_size)
        if target:
            entry['target'] = target
        destination, limit = self.validate(entry)
        if expected_size > limit or expected_size > self.config['max_bytes']:
            raise CacheError('模型声明大小超过缓存容量上限')
        async with self.lock:
            self._check_writable(destination)
            await asyncio.to_thread(self.cleanup, expected_size)
            if shutil.disk_usage(self.root).free - expected_size < self.config['min_free_bytes']:
                raise CacheError('可用磁盘不足，请清理缓存或选择较小模型')
            destination.parent.mkdir(parents=True, exist_ok=True)
            partial = destination.with_suffix(destination.suffix + '.part')
            hasher = hashlib.sha256()
            total = 0
            try:
                with partial.open('wb') as output:
                    async for chunk in stream:
                        if not isinstance(chunk, (bytes, bytearray, memoryview)):
                            raise CacheError('模型导入数据无效')
                        total += len(chunk)
                        if total > expected_size:
                            raise CacheError('模型导入超过声明大小')
                        hasher.update(chunk)
                        output.write(chunk)
                if total != expected_size or hasher.hexdigest() != expected_sha256.lower():
                    raise CacheError('R2 模型摘要或大小校验失败')
                if not configured_sha and not pinned_sha:
                    self._pin_digest(entry, expected_sha256.lower())
                partial.replace(destination)
                self.link_model(entry, destination)
                return {'ok': True, 'cached': False, 'name': rel, 'path': str(destination),
                        'sha256': expected_sha256.lower(), 'bytes': total}
            finally:
                partial.unlink(missing_ok=True)


    def list_downloads(self):
        items = sorted(self.downloads.values(), key=lambda item: item.get('created_at', 0), reverse=True)
        return {'ok': True, 'items': [dict(item) for item in items[:50]]}

    def start_download(self, body: dict):
        spec = resolve_download_spec(body)
        destination = (self.root / spec['basename']).resolve()
        self._check_download_conflict(destination)
        self._check_writable(destination)
        task_id = 'dl_' + secrets.token_hex(8)
        now_ms = int(time.time() * 1000)
        record = {
            'id': task_id,
            'source': spec['source'],
            'repo': spec['repo'],
            'filename': spec['filename'],
            'basename': spec['basename'],
            'target_dir': spec['target_dir'],
            'target': spec['target'],
            'status': 'queued',
            'downloaded_bytes': 0,
            'total_bytes': None,
            'percent': 0.0,
            'speed_bps': 0,
            'connections': 0,
            'requested_connections': spec['connections'],
            'phase': 'connecting',
            'resumed_bytes': 0,
            'retries': 0,
            'eta_seconds': None,
            'sha256': '',
            'path': '',
            'error': '',
            'created_at': now_ms,
            'updated_at': now_ms,
        }
        self.downloads[task_id] = record
        # Keep history bounded
        if len(self.downloads) > 60:
            finished = sorted(
                (k for k, v in self.downloads.items() if v['status'] in ('done', 'failed', 'cancelled')),
                key=lambda k: self.downloads[k].get('created_at', 0),
            )
            for old_id in finished[:max(0, len(self.downloads) - 50)]:
                self.downloads.pop(old_id, None)
                self._download_tasks.pop(old_id, None)
        task = asyncio.create_task(self._run_download(task_id, spec))
        self._download_tasks[task_id] = task
        return {'ok': True, 'task': dict(record)}

    def cancel_download(self, task_id: str):
        record = self.downloads.get(task_id)
        if not record:
            raise CacheError('下载任务不存在')
        task = self._download_tasks.get(task_id)
        if task and not task.done():
            task.cancel()
            record.update(status='cancelled', error='已取消', updated_at=int(time.time() * 1000))
        return {'ok': True, 'task': dict(record)}

    async def _run_download(self, task_id: str, spec: dict):
        record = self.downloads[task_id]
        destination = (self.root / spec['basename']).resolve()
        if not destination.is_relative_to(self.root.resolve()):
            record.update(status='failed', error='模型路径超出缓存目录', updated_at=int(time.time() * 1000))
            return
        transfer = None
        started = time.monotonic()
        try:
            record.update(status='downloading', updated_at=int(time.time() * 1000))
            self.active_jobs += 1
            destination.parent.mkdir(parents=True, exist_ok=True)
            transfer = _ModelTransfer(self, spec, record)
            partial, total = await transfer.run()
            record.update(phase='verifying', speed_bps=0, eta_seconds=None,
                          updated_at=int(time.time() * 1000))
            actual_digest = await asyncio.to_thread(digest, partial)
            if spec['sha256'] and actual_digest != spec['sha256']:
                transfer.discard()
                raise CacheError('模型 SHA256 校验失败，已丢弃损坏的临时文件')
            partial.replace(destination)
            transfer.discard()
            if spec['target']:
                link_entry = {
                    'name': spec['basename'],
                    'source': 'local',
                    'sha256': actual_digest,
                    'size': max(1, total),
                    'target': spec['target'],
                }
                self.link_model(link_entry, destination)
            elapsed = max(0.05, time.monotonic() - started)
            record.update(
                status='done',
                phase='done',
                eta_seconds=0,
                downloaded_bytes=total,
                total_bytes=total,
                percent=100.0,
                speed_bps=int(max(0, total - record.get('resumed_bytes', 0)) / elapsed),
                sha256=actual_digest,
                path=str(destination),
                error='',
                updated_at=int(time.time() * 1000),
            )
        except asyncio.CancelledError:
            record.update(status='cancelled', speed_bps=0, error='已取消；相同来源重新下发可续传', updated_at=int(time.time() * 1000))
        except (CacheError, httpx.HTTPError, OSError) as exc:
            if transfer and isinstance(exc, CacheError):
                transfer.discard()
            error = str(exc) if isinstance(exc, CacheError) else (f'模型服务器返回 HTTP {exc.response.status_code}' if isinstance(exc, httpx.HTTPStatusError) else f'模型下载失败（{type(exc).__name__}），可重新下发续传')
            record.update(status='failed', speed_bps=0, error=error[:300], updated_at=int(time.time() * 1000))
        finally:
            self.active_jobs = max(0, self.active_jobs - 1)
            if transfer and transfer.prepared and not transfer.resumable:
                transfer.discard()


async def resolve_hf_repo(repo, source=''):
    if not isinstance(repo, str) or not re.fullmatch('[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo.strip()):
        raise CacheError('HF repo 必须为 owner/repository')
    repo = repo.strip()
    raw_source = str(source or '').strip().lower()
    if raw_source == 'hf-mirror':
        base = 'https://hf-mirror.com'
    elif raw_source == 'huggingface':
        base = 'https://huggingface.co'
    else:
        base = _default_hf_base()
    url = f'{base}/api/models/{repo}?blobs=true'
    await asyncio.to_thread(public_https, url)
    headers = {'User-Agent': 'Mozilla/5.0 (compatible; Google-Agent; +https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)'}
    async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
        response = await client.get(url, headers=headers)
        if response.status_code == 404:
            raise CacheError('未找到该 Hugging Face 模型仓库')
        response.raise_for_status()
        data = response.json()
    files = []
    for item in data.get('siblings') or []:
        if not isinstance(item, dict):
            continue
        rfilename = item.get('rfilename', '')
        if not rfilename:
            continue
        try:
            rel = relative_model(rfilename)
        except CacheError:
            continue
        lfs = item.get('lfs') if isinstance(item.get('lfs'), dict) else {}
        sha256 = lfs.get('sha256') or ''
        size = lfs.get('size') if isinstance(lfs.get('size'), int) else item.get('size')
        files.append({'filename': rel, 'size': size if isinstance(size, int) and size > 0 else None,
                      'sha256': sha256 if re.fullmatch('[a-fA-F0-9]{64}', str(sha256)) else ''})
    files.sort(key=lambda entry: entry['filename'])
    return {'ok': True, 'repo': repo, 'files': files[:100]}


def attach_cache(gateway):
    manager = ModelCache(Path(os.environ.get('KOMA_MODEL_CACHE', str(gateway.OUT_DIR.parent / 'model-cache'))))
    gateway.MODEL_CACHE = manager

    @gateway.app.on_event('startup')
    async def startup_prefetch():
        if manager.config['prefetch'] and manager.config['entries']:
            await manager.prefetch()

    @gateway.app.exception_handler(CacheError)
    async def error(request: Request, exc: CacheError):
        return JSONResponse({'error': str(exc)}, status_code=400)

    @gateway.app.get('/cache/status')
    async def status(request: Request):
        gateway.check_auth(request)
        return manager.status()

    @gateway.app.post('/cache/config')
    async def config(request: Request):
        gateway.check_auth(request)
        return manager.configure(await gateway.workflow_body(request))

    @gateway.app.post('/cache/fetch')
    async def fetch(request: Request):
        gateway.check_auth(request)
        body = await gateway.workflow_body(request)
        with gateway.ACTIVITY.job():
            if body.get('all') is True:
                return await manager.prefetch()
            return await manager.fetch(body)

    @gateway.app.post('/cache/cleanup')
    async def cleanup(request: Request):
        gateway.check_auth(request)
        async with manager.lock:
            return await asyncio.to_thread(manager.cleanup)

    @gateway.app.post('/cache/persist')
    async def persist(request: Request):
        gateway.check_auth(request)
        body = await gateway.workflow_body(request)
        name = body.get('name', '')
        async with manager.lock:
            return await asyncio.to_thread(manager.persist_to_drive, name)

    @gateway.app.get('/cache/export')
    async def export_cache(request: Request):
        gateway.check_auth(request)
        name = relative_model(request.query_params.get('name', ''))
        source = (manager.root / name).resolve()
        if not source.is_relative_to(manager.root.resolve()) or not source.is_file():
            raise CacheError('本地缓存中找不到该模型')
        checksum = await asyncio.to_thread(digest, source)
        encoded_name = base64.urlsafe_b64encode(name.encode('utf-8')).decode('ascii').rstrip('=')
        return FileResponse(source, media_type='application/octet-stream',
                            headers={'cache-control': 'no-store', 'x-koma-model-name-b64': encoded_name,
                                     'x-koma-sha256': checksum})

    @gateway.app.post('/cache/import')
    async def import_cache(request: Request):
        gateway.check_auth(request)
        name = decode_header_text(request.headers.get('x-koma-model-name-b64', ''), '模型文件名')
        expected_sha256 = request.headers.get('x-koma-sha256', '')
        encoded_target = request.headers.get('x-koma-model-target-b64', '')
        target = decode_header_text(encoded_target, '模型目标路径') if encoded_target else ''
        raw_size = request.headers.get('content-length', '')
        if not raw_size.isdigit():
            raise CacheError('模型导入必须提供 Content-Length')
        return await manager.import_stream(name, expected_sha256, int(raw_size), request.stream(), target)

    @gateway.app.post('/cache/resolve-hf')
    async def resolve_hf(request: Request):
        gateway.check_auth(request)
        body = await gateway.workflow_body(request)
        return await resolve_hf_repo(body.get('repo', ''), body.get('source', ''))

    @gateway.app.post('/cache/download')
    async def start_download(request: Request):
        gateway.check_auth(request)
        body = await gateway.workflow_body(request)
        return manager.start_download(body)

    @gateway.app.get('/cache/downloads')
    async def list_downloads(request: Request):
        gateway.check_auth(request)
        return manager.list_downloads()

    @gateway.app.post('/cache/downloads/{task_id}/cancel')
    async def cancel_download(task_id: str, request: Request):
        gateway.check_auth(request)
        return manager.cancel_download(task_id)
