"""Integrity checked Drive/Hugging Face/R2 model cache with bounded eviction."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import socket
import time
from urllib.parse import quote, urlsplit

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
    if path.suffix.lower() not in ('.gguf', '.safetensors', '.pt', '.pth', '.bin', '.onnx'):
        raise CacheError('不支持的模型扩展名')
    return path.as_posix()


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


class ModelCache:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = asyncio.Lock()
        self.protected = set()
        self.active_jobs = 0
        self.comfy_root = Path(os.environ.get('KOMA_COMFY_ROOT', '/content/koma-runtime/ComfyUI'))
        self.prefetch_state = {'phase': 'idle', 'completed': 0}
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
                              'last_used': path.stat().st_mtime, 'protected': str(path.resolve()) in self.protected})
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
            if self.active_jobs or str(path) in self.protected:
                continue
            self.unlink_model(path)
            path.unlink()
            state['bytes'] -= item['bytes']
            deleted.append(item['name'])
        return {'deleted': deleted, **self.status()}

    async def fetch(self, entry):
        async with self.lock:
            if isinstance(entry, dict) and set(entry) <= {'name'}:
                entry = next((item for item in self.config['entries'] if item.get('name', item.get('filename')) == entry.get('name')), entry)
            destination, limit = self.validate(entry)
            entry = dict(entry)
            fingerprint_key = self._fingerprint_key(entry)
            expected_digest = entry.get('sha256', '').lower() or self.fingerprints.get(fingerprint_key, '')
            if destination.exists() and expected_digest and await asyncio.to_thread(digest, destination) == expected_digest:
                os.utime(destination, None)
                self.link_model(entry, destination)
                return {'ok': True, 'cached': True, 'path': str(destination), 'name': destination.relative_to(self.root).as_posix(), 'sha256': expected_digest}
            if limit > self.config['max_bytes']:
                raise CacheError('模型声明大小超过缓存容量上限')
            if entry.get('source', 'hf') == 'local':
                raise CacheError('本地缓存模型不存在或摘要不匹配')
            await asyncio.to_thread(self.cleanup, limit)
            if shutil.disk_usage(self.root).free-limit < self.config['min_free_bytes']:
                raise CacheError('可用磁盘不足，请清理缓存或选择较小模型')
            destination.parent.mkdir(parents=True, exist_ok=True)
            partial = destination.with_suffix(destination.suffix+'.part')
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
                        url = 'https://huggingface.co/' + repo + '/resolve/main/' + quote(filename, safe='/')
                    else:
                        url = entry.get('url', '')
                    total = 0
                    async with httpx.AsyncClient(timeout=120, follow_redirects=False) as client:
                        for _ in range(6):
                            await asyncio.to_thread(public_https, url)
                            async with client.stream('GET', url) as response:
                                if response.status_code in (301,302,303,307,308):
                                    from urllib.parse import urljoin
                                    url = urljoin(url, response.headers.get('location', ''))
                                    continue
                                response.raise_for_status()
                                length = response.headers.get('content-length')
                                if length is not None and (not length.isdigit() or int(length) > limit):
                                    raise CacheError('模型响应大小超过下载上限')
                                with partial.open('wb') as output:
                                    async for chunk in response.aiter_bytes(1024*1024):
                                        total += len(chunk)
                                        if total > limit:
                                            raise CacheError('模型下载超过声明大小上限')
                                        output.write(chunk)
                                break
                        else:
                            raise CacheError('模型下载重定向过多')
                actual_digest = await asyncio.to_thread(digest, partial)
                if expected_digest and actual_digest != expected_digest:
                    raise CacheError('模型 SHA256 校验失败')
                if not expected_digest:
                    self._pin_digest(entry, actual_digest)
                partial.replace(destination)
                self.link_model(entry, destination)
                return {'ok': True, 'cached': False, 'path': str(destination), 'name': destination.relative_to(self.root).as_posix(), 'sha256': actual_digest}
            finally:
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


async def resolve_hf_repo(repo):
    if not isinstance(repo, str) or not re.fullmatch('[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo.strip()):
        raise CacheError('HF repo 必须为 owner/repository')
    repo = repo.strip()
    url = f'https://huggingface.co/api/models/{repo}?blobs=true'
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
        return await resolve_hf_repo(body.get('repo', ''))
