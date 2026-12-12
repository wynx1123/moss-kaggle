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
        self.phase = 'stopped'
        self.config = {'source': 'hf', 'repo': '', 'filename': '', 'url': '', 'sha256': '', 'trust_on_first_use': False, 'size': 8 * 1024**3,
                       'context_length': 8192, 'gpu_layers': 0 if os.environ.get('KOMA_KERNEL', '').endswith(':cpu') else 99,
                       'mode': 'exclusive', 'model': 'koma-llm'}
        self.path = gateway.MODEL_CACHE.root / '_llm.json'
        if self.path.is_file():
            try:
                self.configure(json.loads(self.path.read_text(encoding='utf-8')), persist=False)
            except ValueError:
                pass

    def configure(self, value, *, persist=True):
        if self.phase in ('starting', 'ready', 'stopping'):
            raise LLMError('请先停止大模型再修改配置')
        if not isinstance(value, dict) or set(value)-set(self.config):
            raise LLMError('大模型配置包含未知字段')
        result = {**self.config, **value}
        if result.get('source', 'hf') not in ('hf', 'r2', 'drive', 'local'):
            raise LLMError('大模型来源仅支持 hf / r2 / drive / local')
        for key in ('context_length', 'gpu_layers', 'size'):
            if type(result[key]) is not int:
                raise LLMError('大模型数值配置必须为整数')
        if not 512 <= result['context_length'] <= 262144 or not 0 <= result['gpu_layers'] <= 999 or not 1 <= result['size'] <= 500 * 1024**3:
            raise LLMError('大模型上下文、GPU层数或文件大小超出范围')
        if result['mode'] not in ('exclusive', 'coexist'):
            raise LLMError('运行模式须为 exclusive / coexist')
        if not isinstance(result['model'], str) or not re.fullmatch('[A-Za-z0-9_.:/-]{1,120}', result['model']):
            raise LLMError('模型别名无效')
        if result['filename']:
            entry = {key: result[key] for key in ('source', 'repo', 'filename', 'sha256', 'trust_on_first_use', 'size') if result.get(key) not in ('', None)}
            if result.get('url'):
                entry['url'] = result['url']
            self.gateway.MODEL_CACHE.validate(entry)
            if not result['filename'].lower().endswith('.gguf'):
                raise LLMError('llama-server 需要 GGUF 文件')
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
                entry = {key: self.config[key] for key in ('source', 'repo', 'filename', 'sha256', 'trust_on_first_use', 'size') if self.config.get(key) not in ('', None)}
                if self.config.get('url'):
                    entry['url'] = self.config['url']
                fetched = await self.gateway.MODEL_CACHE.fetch(entry)
                model = fetched['path']
                if fetched.get('sha256') and fetched['sha256'] != self.config.get('sha256'):
                    self.config = {**self.config, 'sha256': fetched['sha256'], 'trust_on_first_use': False}
                    temporary = self.path.with_suffix('.tmp')
                    temporary.write_text(json.dumps(self.config), encoding='utf-8')
                    temporary.chmod(0o600)
                    temporary.replace(self.path)
                self.model_path = str(Path(model).resolve())
                self.gateway.MODEL_CACHE.protected.add(str(Path(model).resolve()))
                command = [executable, '--model', model, '--host', '127.0.0.1', '--port', str(port),
                           '--ctx-size', str(self.config['context_length']), '--n-gpu-layers', str(self.config['gpu_layers']),
                           '--alias', self.config['model']]
                if os.environ.get('KOMA_LLAMA_THREADS', '').isdigit():
                    command.extend(['--threads', os.environ['KOMA_LLAMA_THREADS']])
                if os.environ.get('KOMA_LLAMA_KV_Q8') == '1':
                    command.extend(['--flash-attn', 'on', '--cache-type-k', 'q8_0', '--cache-type-v', 'q8_0'])
                proc_env = dict(os.environ)
                lib_dir = str(Path(executable).resolve().parent)
                existing_ld = proc_env.get('LD_LIBRARY_PATH', '')
                proc_env['LD_LIBRARY_PATH'] = f'{lib_dir}:{existing_ld}' if existing_ld else lib_dir
                with (self.gateway.MODEL_CACHE.root / '_llama.log').open('ab') as log:
                    options = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {'start_new_session': True}
                    self.process = subprocess.Popen(command, env=proc_env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, **options)
                deadline = time.monotonic()+180
                async with httpx.AsyncClient(timeout=2) as client:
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
                self.phase = 'error'
                if model:
                    self.gateway.MODEL_CACHE.protected.discard(str(Path(model).resolve()))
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
            self.phase = 'stopped'
            if self.model_path:
                self.gateway.MODEL_CACHE.protected.discard(self.model_path)
                self.model_path = None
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


def validate_chat(body):
    if not isinstance(body, dict) or not isinstance(body.get('messages'), list) or not 1 <= len(body['messages']) <= 500:
        raise LLMError('messages 必须包含 1–500 条消息')
    for message in body['messages']:
        if not isinstance(message, dict) or message.get('role') not in ('system','developer','user','assistant','tool'):
            raise LLMError('消息角色无效')
        if not isinstance(message.get('content', ''), (str,list)):
            raise LLMError('消息内容无效')
    if 'stream' in body and type(body['stream']) is not bool:
        raise LLMError('stream 必须为布尔值')
    if 'n' in body and body['n'] != 1:
        raise LLMError('当前网关每次请求只允许一条候选回复')
    return body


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
        body = validate_chat(await gateway.workflow_body(request))
        # Keep the response open until the caller consumes it. Errors are checked
        # before sending headers, and upstream exception bodies never escape.
        upstream_url = f'http://127.0.0.1:{_llama_port()}/v1/chat/completions'
        if not body.get('stream'):
            async with manager.chat():
                async with httpx.AsyncClient(timeout=gateway.TIMEOUT) as client:
                    response = await client.post(upstream_url, json=body)
                    if response.status_code >= 400:
                        return gateway.api_error(request, '大模型拒绝请求，请检查模型或上下文长度', 502)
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
            client = httpx.AsyncClient(timeout=gateway.TIMEOUT)
            response = await client.send(client.build_request('POST', upstream_url, json=body), stream=True)
            if response.status_code >= 400:
                await cleanup()
                return gateway.api_error(request, '大模型拒绝流式请求', 502)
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
