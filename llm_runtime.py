"""Owned llama-server lifecycle and bounded OpenAI chat proxy."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import time

from anyio import move_on_after
import httpx
from fastapi import Request
from fastapi.responses import JSONResponse, StreamingResponse
from model_cache import CacheError


_VALID_IMAGE_DATA_URL_RE = re.compile(r'^data:image/(?:png|jpe?g|webp|gif);base64,[A-Za-z0-9+/=\r\n]+$', re.IGNORECASE)
_MAX_CHAT_BODY_BYTES = 24 * 1024 * 1024
_MAX_IMAGE_DATA_URL_CHARS = 8 * 1024 * 1024


def _llama_port() -> int:
    raw = (os.environ.get('KOMA_LLAMA_PORT') or '').strip()
    if raw:
        try:
            port = int(raw)
            if 1024 <= port <= 65535:
                return port
        except ValueError:
            pass
    return 8090


def _server_tuning_args(config, env):
    """Apply measured AMD defaults only to the verified 35B Q5 text model."""
    target = env.get('KOMA_LLAMA_AMD_Q5_SHA256')
    fast_q5 = bool(target and target == config.get('sha256') and not config.get('mmproj_filename')
                   and config['context_length'] <= 65536 and config['gpu_layers'] >= 99
                   and env.get('KOMA_LLAMA_PARALLEL', '1') == '1')
    defaults = {}
    if target:
        defaults = {'KOMA_LLAMA_BATCH_SIZE': '1024' if fast_q5 else '256',
                    'KOMA_LLAMA_UBATCH_SIZE': '512' if fast_q5 else '128',
                    'KOMA_LLAMA_THREADS': '8' if fast_q5 else ''}
    args = []
    for variable, flag in (('KOMA_LLAMA_THREADS', '--threads'), ('KOMA_LLAMA_PARALLEL', '--parallel'),
                           ('KOMA_LLAMA_BATCH_SIZE', '--batch-size'), ('KOMA_LLAMA_UBATCH_SIZE', '--ubatch-size')):
        value = env.get(variable, defaults.get(variable, ''))
        if value.isdigit() and (int(value) > 0 or flag == '--threads'):
            args.extend([flag, value])
    kv = env.get('KOMA_LLAMA_KV_Q8', '1' if target and not fast_q5 else '')
    if kv == '1' or (fast_q5 and 'KOMA_LLAMA_KV_Q8' not in env):
        dtype = 'q8_0' if kv == '1' else 'f16'
        args.extend(['--flash-attn', 'on', '--cache-type-k', dtype, '--cache-type-v', dtype])
    return args


class LLMError(ValueError):
    pass


class ChatStreamResponse(StreamingResponse):
    """Also finalize when disconnect happens before the iterator is entered."""
    def __init__(self, *args, cleanup, **kwargs):
        super().__init__(*args, **kwargs)
        self.cleanup = cleanup

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.cleanup()


class LLMManager:
    def __init__(self, gateway):
        self.gateway = gateway
        self.process = None
        self.lock = asyncio.Lock()
        self.active_chats = 0
        self.model_path = None
        self.shard_paths = set()
        self.mmproj_path = None
        self.phase = 'stopped'
        self.config = {'source': 'hf', 'repo': '', 'filename': '', 'url': '', 'sha256': '', 'trust_on_first_use': False, 'size': 8 * 1024**3,
                       'mmproj_filename': '', 'mmproj_url': '', 'mmproj_sha256': '', 'mmproj_trust_on_first_use': False, 'mmproj_size': 2 * 1024**3,
                       'context_length': 8192, 'gpu_layers': 0 if os.environ.get('KOMA_KERNEL', '').endswith(':cpu') else 99,
                       'mode': 'exclusive', 'model': 'koma-llm', 'speculative_type': 'none', 'draft_tokens': 3}
        self.path = gateway.MODEL_CACHE.root / '_llm.json'
        if self.path.is_file():
            try:
                self.configure(json.loads(self.path.read_text(encoding='utf-8')), persist=False)
            except ValueError:
                pass

    def _model_entry(self, config, prefix=''):
        filename = config.get(prefix + 'filename', '')
        entry = {'source': config.get('source', 'hf'), 'filename': filename}
        if config.get('repo'):
            entry['repo'] = config['repo']
        for field in ('sha256', 'trust_on_first_use', 'size', 'url'):
            value = config.get(prefix + field)
            if value not in ('', None):
                entry[field] = value
        if prefix and 'trust_on_first_use' not in entry and config.get('trust_on_first_use'):
            entry['trust_on_first_use'] = True
        return entry

    def configure(self, value, *, persist=True):
        if self.phase in ('starting', 'ready', 'stopping'):
            raise LLMError('请先停止大模型再修改配置')
        if not isinstance(value, dict) or set(value) - set(self.config):
            raise LLMError('大模型配置包含未知字段')
        result = {**self.config, **value}
        if 'filename' in value and value['filename'] != self.config.get('filename') and 'speculative_type' not in value:
            result['speculative_type'] = 'none'
        if result['speculative_type'] not in ('none', 'draft-mtp'):
            raise LLMError('投机解码仅支持 none / draft-mtp；MTP 需要模型自带兼容预测头')
        if type(result['draft_tokens']) is not int or not 1 <= result['draft_tokens'] <= 8:
            raise LLMError('投机草拟 token 数须为 1–8 的整数')
        if 'filename' in value and value['filename'] != self.config.get('filename') and 'mmproj_filename' not in value:
            result.update(mmproj_filename='', mmproj_sha256='', mmproj_url='', mmproj_trust_on_first_use=False)
        if result.get('source', 'hf') not in ('hf', 'r2', 'drive', 'local'):
            raise LLMError('大模型来源仅支持 hf / r2 / drive / local')
        for key, max_bytes, label in (('size', 500 * 1024**3, '主模型'), ('mmproj_size', 20 * 1024**3, 'mmproj')):
            if type(result[key]) is not int or not 1 <= result[key] <= max_bytes:
                raise LLMError(f'{label}文件大小超出范围')
        for key in ('context_length', 'gpu_layers'):
            if type(result[key]) is not int:
                raise LLMError('大模型数值配置必须为整数')
        if not 512 <= result['context_length'] <= 1048576 or not 0 <= result['gpu_layers'] <= 999:
            raise LLMError('大模型上下文或GPU层数超出范围')
        if result['mode'] not in ('exclusive', 'coexist'):
            raise LLMError('运行模式须为 exclusive / coexist')
        if not isinstance(result['model'], str) or not re.fullmatch('[A-Za-z0-9_.:/-]{1,120}', result['model']):
            raise LLMError('模型别名无效')
        for prefix, err_msg in (('', 'llama-server 需要 GGUF 文件'), ('mmproj_', '视觉投影 mmproj 需要 GGUF 文件')):
            filename = result.get(prefix + 'filename', '')
            if not isinstance(filename, str):
                raise LLMError(err_msg)
            if filename:
                self.gateway.MODEL_CACHE.validate(self._model_entry(result, prefix))
                if not filename.lower().endswith('.gguf'):
                    raise LLMError(err_msg)
        self.config = result
        if persist:
            temporary = self.path.with_suffix('.tmp')
            temporary.write_text(json.dumps(result), encoding='utf-8')
            temporary.chmod(0o600)
            temporary.replace(self.path)
        return self.status()

    def status(self):
        if self.process is not None and self.process.poll() is not None and self.phase not in ('stopped', 'error'):
            self.phase = 'error'
        return {'phase': self.phase, 'running': self.phase == 'ready', 'config': self.config,
                'multimodal': bool(self.mmproj_path or self.config.get('mmproj_filename')),
                'active_chats': self.active_chats, 'port': _llama_port(),
                'installed': bool(os.environ.get('KOMA_LLAMA_SERVER') or shutil.which('llama-server')),
                'install_hint': '安装支持 CUDA / ROCm / CPU 的 llama.cpp llama-server，或设置 KOMA_LLAMA_SERVER 为已验证的可执行文件路径'}

    def image_allowed(self):
        return self.config['mode'] != 'exclusive' or self.phase not in ('starting', 'ready', 'stopping')

    async def start(self):
        async with self.lock:
            if self.status()['running']:
                return self.status()
            if self.phase in ('starting', 'stopping'):
                raise LLMError('大模型生命周期操作正在进行')
            executable = os.environ.get('KOMA_LLAMA_SERVER') or shutil.which('llama-server')
            if not executable or not Path(executable).is_file():
                raise LLMError('尚未安装 llama-server，请按状态页提示配置')
            if not self.config['filename']:
                raise LLMError('请配置 GGUF 模型来源')
            if not self.config['sha256'] and not self.config.get('trust_on_first_use'):
                raise LLMError('请填写 SHA256，或明确启用首次下载指纹锁定')
            permits = 0
            model = None
            mmproj = None
            port = _llama_port()
            self.phase = 'starting'
            try:
                with socket.socket() as occupied:
                    if occupied.connect_ex(('127.0.0.1', port)) == 0:
                        raise LLMError(f'{port} 端口已有进程，未接管；请先停止原服务')
                if self.config['mode'] == 'exclusive' and os.environ.get('KOMA_LLM_ONLY') != '1':
                    for _ in self.gateway.COMFY_URLS:
                        await self.gateway.GPU_LOCK.acquire(); permits += 1
                    for comfy in self.gateway.COMFY_URLS:
                        async with httpx.AsyncClient(timeout=20) as client:
                            queue = (await client.get(comfy + '/queue')).json()
                            if queue.get('queue_running') or queue.get('queue_pending'):
                                raise LLMError('ComfyUI 仍有任务，请完成或取消后切换')
                            response = await client.post(comfy + '/free', json={'unload_models': True, 'free_memory': True})
                            response.raise_for_status()
                fetched = await self.gateway.MODEL_CACHE.fetch(self._model_entry(self.config))
                model = fetched['path']
                config_updates = {}
                if fetched.get('sha256') and fetched['sha256'] != self.config.get('sha256'):
                    config_updates['sha256'] = fetched['sha256']
                    config_updates['trust_on_first_use'] = False
                if self.config.get('mmproj_filename'):
                    fetched_mmproj = await self.gateway.MODEL_CACHE.fetch(self._model_entry(self.config, 'mmproj_'))
                    mmproj = fetched_mmproj['path']
                    if fetched_mmproj.get('sha256') and fetched_mmproj['sha256'] != self.config.get('mmproj_sha256'):
                        config_updates['mmproj_sha256'] = fetched_mmproj['sha256']
                        config_updates['mmproj_trust_on_first_use'] = False
                if config_updates:
                    self.config = {**self.config, **config_updates}
                    temporary = self.path.with_suffix('.tmp')
                    temporary.write_text(json.dumps(self.config), encoding='utf-8')
                    temporary.chmod(0o600)
                    temporary.replace(self.path)
                self.model_path = str(Path(model).resolve())
                self.gateway.MODEL_CACHE.protected.add(self.model_path)
                split = re.fullmatch(r'(.*)-(\d{5})-of-(\d{5})\.gguf', Path(model).name)
                if split:
                    stem, _, count = split.groups()
                    count = int(count)
                    if not 1 <= count <= 99999:
                        raise LLMError('GGUF 分片数量无效')
                    for index in range(1, count + 1):
                        shard = Path(model).with_name(f'{stem}-{index:05d}-of-{count:05d}.gguf').resolve()
                        if not shard.is_file():
                            raise LLMError('GGUF 分片缺失：' + shard.name)
                        self.shard_paths.add(str(shard))
                        self.gateway.MODEL_CACHE.protected.add(str(shard))
                if mmproj:
                    self.mmproj_path = str(Path(mmproj).resolve())
                    self.gateway.MODEL_CACHE.protected.add(self.mmproj_path)
                command = [executable, '--model', model, '--host', '127.0.0.1', '--port', str(port),
                           '--ctx-size', str(self.config['context_length']), '--n-gpu-layers', str(self.config['gpu_layers']),
                           '--alias', self.config['model']]
                if mmproj:
                    command.extend(['--mmproj', mmproj])
                if self.config['speculative_type'] == 'draft-mtp':
                    command.extend(['--spec-type', 'draft-mtp', '--spec-draft-n-max', str(self.config['draft_tokens']),
                                    '--spec-draft-type-k', 'q8_0', '--spec-draft-type-v', 'q8_0'])
                command.extend(_server_tuning_args(self.config, os.environ))
                proc_env = dict(os.environ)
                lib_dir = str(Path(executable).resolve().parent)
                existing_ld = proc_env.get('LD_LIBRARY_PATH', '')
                proc_env['LD_LIBRARY_PATH'] = f'{lib_dir}:{existing_ld}' if existing_ld else lib_dir
                with (self.gateway.MODEL_CACHE.root / '_llama.log').open('ab') as log:
                    options = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {'start_new_session': True}
                    self.process = subprocess.Popen(command, env=proc_env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, **options)
                deadline = time.monotonic()+180
                async with httpx.AsyncClient(timeout=2, trust_env=False) as client:
                    while time.monotonic() < deadline:
                        if self.process.poll() is not None:
                            raise LLMError('llama-server 启动失败，请检查 GPU 端私有日志')
                        try:
                            response = await client.get(f'http://127.0.0.1:{port}/health')
                            if response.status_code == 200:
                                self.phase = 'ready'
                                return self.status()
                        except httpx.HTTPError:
                            pass
                        await asyncio.sleep(.5)
                raise LLMError('llama-server 启动超时')
            except BaseException:
                if self.process and self.process.poll() is None:
                    self.process.terminate()
                    try:
                        await asyncio.to_thread(self.process.wait, timeout=10)
                    except subprocess.TimeoutExpired:
                        self.process.kill(); await asyncio.to_thread(self.process.wait, timeout=10)
                self.process = None
                self.phase = 'error'
                if model:
                    self.gateway.MODEL_CACHE.protected.discard(str(Path(model).resolve()))
                self.gateway.MODEL_CACHE.protected.difference_update(self.shard_paths)
                self.shard_paths.clear()
                if mmproj:
                    self.gateway.MODEL_CACHE.protected.discard(str(Path(mmproj).resolve()))
                self.model_path = None
                self.mmproj_path = None
                raise
            finally:
                for _ in range(permits):
                    self.gateway.GPU_LOCK.release()

    async def stop(self):
        async with self.lock:
            if self.active_chats:
                raise LLMError('仍有对话请求正在执行，请先停止生成')
            if self.process and self.process.poll() is None:
                self.phase = 'stopping'
                self.process.terminate()
                try:
                    await asyncio.to_thread(self.process.wait, timeout=15)
                except subprocess.TimeoutExpired:
                    self.process.kill(); await asyncio.to_thread(self.process.wait, timeout=10)
            self.process = None
            self.phase = 'stopped'
            if self.model_path:
                self.gateway.MODEL_CACHE.protected.discard(self.model_path)
                self.model_path = None
            self.gateway.MODEL_CACHE.protected.difference_update(self.shard_paths)
            self.shard_paths.clear()
            if self.mmproj_path:
                self.gateway.MODEL_CACHE.protected.discard(self.mmproj_path)
                self.mmproj_path = None
            return self.status()

    async def switch(self, payload):
        if self.active_chats:
            raise LLMError('仍有对话请求正在执行，请先停止生成')
        if self.phase in ('starting', 'ready', 'stopping', 'error'):
            await self.stop()
        async with self.lock:
            self.configure(payload)
        return await self.start()

    @asynccontextmanager
    async def chat(self):
        async with self.lock:
            if not self.status()['running']:
                raise LLMError('大模型尚未就绪')
            self.active_chats += 1
        try:
            with self.gateway.ACTIVITY.job():
                yield
        finally:
            self.active_chats -= 1


def _validate_content_parts(parts):
    if not 1 <= len(parts) <= 16:
        raise LLMError('单条多模态消息分片数应为 1–16')
    for part in parts:
        if not isinstance(part, dict):
            raise LLMError('消息分片格式无效')
        kind = part.get('type')
        if kind == 'text':
            if not isinstance(part.get('text'), str):
                raise LLMError('文本分片内容无效')
        elif kind == 'image_url':
            img = part.get('image_url')
            url = img.get('url') if isinstance(img, dict) else None
            if not isinstance(url, str) or len(url) > _MAX_IMAGE_DATA_URL_CHARS:
                raise LLMError('图片输入过大或格式无效')
            if not _VALID_IMAGE_DATA_URL_RE.fullmatch(url):
                raise LLMError('图片仅支持 PNG、JPEG、WEBP 或 GIF 的 base64 Data URL')
        else:
            raise LLMError('不支持的消息分片类型')


def validate_chat(body):
    if not isinstance(body, dict) or not isinstance(body.get('messages'), list) or not 1 <= len(body['messages']) <= 500:
        raise LLMError('messages 必须包含 1–500 条消息')
    for message in body['messages']:
        if not isinstance(message, dict) or message.get('role') not in ('system','developer','user','assistant','tool'):
            raise LLMError('消息角色无效')
        content = message.get('content', '')
        if isinstance(content, list):
            _validate_content_parts(content)
        elif not isinstance(content, str):
            raise LLMError('消息内容无效')
    if 'stream' in body and type(body['stream']) is not bool:
        raise LLMError('stream 必须为布尔值')
    if 'n' in body and body['n'] != 1:
        raise LLMError('当前网关每次请求只允许一条候选回复')
    return body


async def _read_chat_body(request: Request, gateway):
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > _MAX_CHAT_BODY_BYTES:
            raise gateway.WorkflowError('对话请求体积不能超过 24 MB')
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise gateway.WorkflowError('请求不是合法 JSON') from None
    if not isinstance(body, dict):
        raise gateway.WorkflowError('请求必须是 JSON 对象')
    return body


def _upstream_chat_error_message(raw_bytes: bytes, fallback: str) -> tuple[str, int]:
    """Translate actionable llama-server multimodal/context rejections cleanly."""
    try:
        payload = json.loads(raw_bytes)
        err = payload.get('error')
        detail = err.get('message') if isinstance(err, dict) else err if isinstance(err, str) else ''
    except (ValueError, AttributeError):
        detail = ''
    if isinstance(detail, str) and ('mmproj' in detail.lower() or 'image input is not supported' in detail.lower()):
        return '当前加载的模型未挂载视觉权重（--mmproj），请在工作台 LLM 设置中配置 mmproj GGUF 文件后重启大模型', 400
    return fallback, 502


async def _read_error_prefix(response, limit: int = 8192) -> bytes:
    buf = bytearray()
    async for chunk in response.aiter_bytes():
        buf.extend(chunk[:max(0, limit - len(buf))])
        if len(buf) >= limit:
            break
    return bytes(buf)


def attach_llm(gateway):
    manager = LLMManager(gateway)
    gateway.LLM_MANAGER = manager

    @gateway.app.on_event('shutdown')
    async def shutdown():
        # Only this manager's process is terminated; unrelated llama servers remain untouched.
        manager.active_chats = 0
        await manager.stop()

    @gateway.app.exception_handler(LLMError)
    async def error(request: Request, exc: LLMError):
        return gateway.api_error(request, str(exc), 409, 'invalid_request_error')

    @gateway.app.get('/llm/status')
    async def status(request: Request):
        gateway.check_auth(request)
        return manager.status()

    @gateway.app.post('/llm/config')
    async def config(request: Request):
        gateway.check_auth(request)
        async with manager.lock:
            return manager.configure(await gateway.workflow_body(request))

    @gateway.app.post('/llm/start')
    async def start(request: Request):
        gateway.check_auth(request)
        with gateway.ACTIVITY.job():
            return await manager.start()

    @gateway.app.post('/llm/stop')
    async def stop(request: Request):
        gateway.check_auth(request)
        return await manager.stop()

    @gateway.app.post('/llm/switch')
    async def switch(request: Request):
        gateway.check_auth(request)
        body = await gateway.workflow_body(request)
        with gateway.ACTIVITY.job():
            return await manager.switch(body)

    @gateway.app.post('/v1/chat/completions')
    async def completion(request: Request):
        gateway.check_auth(request)
        body = validate_chat(await _read_chat_body(request, gateway))
        # Keep the response open until the caller consumes it. Errors are checked
        # before sending headers, and upstream exception bodies never escape.
        upstream_url = f'http://127.0.0.1:{_llama_port()}/v1/chat/completions'
        if not body.get('stream'):
            async with manager.chat():
                async with httpx.AsyncClient(timeout=gateway.TIMEOUT, trust_env=False) as client:
                    response = await client.post(upstream_url, json=body)
                    if response.status_code >= 400:
                        msg, code = _upstream_chat_error_message(response.content[:8192], '大模型拒绝请求，请检查模型或上下文长度')
                        return gateway.api_error(request, msg, code)
                    return JSONResponse(response.json())
        lease = manager.chat()
        await lease.__aenter__()
        client = None
        response = None
        closed = False

        async def cleanup():
            nonlocal closed
            if closed:
                return
            closed = True
            # A disconnected ASGI request has an already-cancelled scope. Each
            # close has its own bounded shield; no failed close may skip the
            # remaining resources or leave the activity lease held.
            try:
                if response is not None:
                    try:
                        with move_on_after(10, shield=True):
                            await response.aclose()
                    except Exception:
                        pass
            finally:
                try:
                    if client is not None:
                        try:
                            with move_on_after(10, shield=True):
                                await client.aclose()
                        except Exception:
                            pass
                finally:
                    await lease.__aexit__(None, None, None)

        try:
            client = httpx.AsyncClient(timeout=gateway.TIMEOUT, trust_env=False)
            response = await client.send(client.build_request('POST', upstream_url, json=body), stream=True)
            if response.status_code >= 400:
                err_bytes = await _read_error_prefix(response)
                await cleanup()
                msg, code = _upstream_chat_error_message(err_bytes, '大模型拒绝流式请求')
                return gateway.api_error(request, msg, code)
        except BaseException:
            await cleanup()
            raise
        async def events():
            try:
                async for chunk in response.aiter_bytes():
                    yield chunk
            except httpx.HTTPError:
                yield b'data: {"error":{"message":"LLM stream interrupted"}}\n\n'
            finally:
                await cleanup()
        return ChatStreamResponse(events(), cleanup=cleanup, media_type='text/event-stream', headers={'Cache-Control':'no-store','X-Accel-Buffering':'no'})
