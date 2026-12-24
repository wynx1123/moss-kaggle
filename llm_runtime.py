"""Owned llama.cpp and Strata lifecycle and bounded OpenAI chat proxy."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time

from anyio import move_on_after
import httpx
from fastapi import Request
from fastapi.responses import JSONResponse, StreamingResponse
from model_cache import CacheError, resolve_download_spec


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
    """Apply measured AMD defaults on >=47 GiB ROCm nodes."""
    target = env.get('KOMA_LLAMA_AMD_Q5_SHA256')
    gpu_single_slot = bool(target and config.get('gpu_layers', 0) >= 99
                           and env.get('KOMA_LLAMA_PARALLEL', '1') == '1')
    matched_q5 = bool(gpu_single_slot and target == config.get('sha256')
                      and not config.get('mmproj_filename'))
    fast_q5 = bool(matched_q5 and config.get('context_length', 0) <= 65536)
    defaults = {}
    if target:
        has_vision = bool(config.get('mmproj_filename'))
        batch_size = '2048' if (gpu_single_slot and has_vision) else ('4096' if gpu_single_slot else '256')
        ubatch_size = '512' if (gpu_single_slot and has_vision) else ('1024' if gpu_single_slot else '128')
        defaults = {'KOMA_LLAMA_BATCH_SIZE': batch_size,
                    'KOMA_LLAMA_UBATCH_SIZE': ubatch_size,
                    'KOMA_LLAMA_THREADS': '8' if gpu_single_slot else '',
                    'KOMA_LLAMA_CACHE_REUSE': '256',
                    'KOMA_LLAMA_CACHE_RAM': '32768'}
    args = []
    for variable, flag in (('KOMA_LLAMA_THREADS', '--threads'), ('KOMA_LLAMA_PARALLEL', '--parallel'),
                           ('KOMA_LLAMA_BATCH_SIZE', '--batch-size'), ('KOMA_LLAMA_UBATCH_SIZE', '--ubatch-size'),
                           ('KOMA_LLAMA_CACHE_REUSE', '--cache-reuse'), ('KOMA_LLAMA_CACHE_RAM', '--cache-ram')):
        value = env.get(variable, defaults.get(variable, ''))
        if flag == '--cache-ram' and value == '-1':
            args.extend([flag, value])
        elif value.isdigit() and (int(value) > 0 or flag == '--threads'):
            args.extend([flag, value])
    kv = env.get('KOMA_LLAMA_KV_Q8', '1' if target and not fast_q5 else '')
    if kv == '1' or (fast_q5 and 'KOMA_LLAMA_KV_Q8' not in env):
        dtype = 'q8_0' if kv == '1' else 'f16'
        args.extend(['--flash-attn', 'on', '--cache-type-k', dtype, '--cache-type-v', dtype])
    return args


class LLMError(ValueError):
    pass


def _strata_profile():
    """Only local, operator-prepared weights can be served by this Strata installation."""
    directory = os.environ.get('KOMA_STRATA_RP_DIR')
    if not directory:
        return None
    root = Path(directory).resolve()
    try:
        spec = json.loads((root / 'profile.json').read_text(encoding='utf-8'))
        if (not isinstance(spec, dict) or not isinstance(spec.get('sha256'), str)
                or not re.fullmatch('[a-f0-9]{64}', spec['sha256'])
                or not all((root / f).is_file() for f in ('terminal/serve/server.py', 'bin/strata',
                       'rp40.gguf', 'profile.bin', 'rp-pack/native_experts.txt', 'rp-pack/tokenizer/vocab.json'))):
            return None
        return root, spec['sha256']
    except (OSError, ValueError):
        return None


def _strata_command(config, model, port, env):
    profile = _strata_profile()
    if not profile or profile[1] != config['sha256']:
        raise LLMError('此节点未为所选权重准备 Strata 引擎')
    root = profile[0]
    engine = root / 'bin'
    trunk = str(root / 'rp40.gguf')
    pack = root / 'rp-pack'
    mtp = root / 'mtp-rt'
    draft = all((mtp / name).is_file() for name in
                ('dense.bin', 'dense.txt', 'experts.bin', 'experts.txt', 'draft_vocab.bin'))
    args = ['--pack', str(pack), '--native', trunk, '--native-dense-gguf', trunk,
            '--ple-gguf', str(Path(model).resolve()), '--expert-profile', str(root / 'profile.bin'),
            '--ple-io', 'mmap', '--expert-cache', 'auto', '--prefill', '4096',
            '--kv', 'int8', '--spec', '3' if draft else '2', '--max-context', str(config['context_length']),
            '--vram-reserve-mib', '1024']
    if draft:
        args.extend(['--mtp', str(mtp), '--spec-min-p', '0.5'])
    settings = {'exe': str(engine / 'strata'), 'args': args, 'backend': 'hip', 'arch': 'qwen4exp_q4_lite',
                'cwd': str(root / 'terminal'), 'tokenizer': str(pack / 'tokenizer'), 'drafting': 'mtp' if draft else 'off',
                'model_name': config['model'], 'log': str(root / 'engine.log'), 'lib_dirs': [str(engine)],
                'env': {'STRATA_PREFILL_CPU_SHARE': 'auto', 'ROCBLAS_TENSILE_LIBPATH': str(engine / 'rocblas/library'),
                        'HIPBLASLT_TENSILE_LIBPATH': str(engine / 'hipblaslt/library')}}
    target = root / 'serve.json'
    target.write_text(json.dumps(settings), encoding='utf-8')
    env['PYTHONPATH'] = str(root / 'terminal')
    for name in list(env):
        if name.startswith('KOMA_') or name in ('STRATA_API_KEY', 'HF_TOKEN', 'HUGGING_FACE_HUB_TOKEN'):
            del env[name]
    return [sys.executable, '-u', '-m', 'serve.server', '--engine', 'strata', '--config', str(target),
            '--host', '127.0.0.1', '--port', str(port), '--offline', '--no-api-key']


async def _terminate_engine(process):
    # Strata's Linux controller handles SIGTERM and binds the HIP child to its
    # own lifetime via PR_SET_PDEATHSIG, including on forced termination.
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        await asyncio.to_thread(process.wait, timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
        await asyncio.to_thread(process.wait, timeout=10)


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
        self.deployment = ModelDeployment(self)
        self.config = {'source': 'hf', 'repo': '', 'filename': '', 'url': '', 'sha256': '', 'trust_on_first_use': False, 'size': 8 * 1024**3,
                       'mmproj_filename': '', 'mmproj_url': '', 'mmproj_sha256': '', 'mmproj_trust_on_first_use': False, 'mmproj_size': 2 * 1024**3,
                       'engine': 'llama.cpp', 'context_length': 8192, 'gpu_layers': 0 if os.environ.get('KOMA_KERNEL', '').endswith(':cpu') else 99,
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
        self.deployment.check_lifecycle()
        if self.phase in ('starting', 'ready', 'stopping'):
            raise LLMError('请先停止大模型再修改配置')
        self.config = self._validated_config(value)
        if persist:
            self._save_config()
        return self.status()

    def _validated_config(self, value):
        if not isinstance(value, dict) or set(value) - set(self.config):
            raise LLMError('大模型配置包含未知字段')
        result = {**self.config, **value}
        if 'filename' in value and 'engine' not in value and value['filename'] != self.config.get('filename'):
            result['engine'] = 'llama.cpp'
        if result['engine'] not in ('llama.cpp', 'strata'):
            raise LLMError('请选择 llama.cpp 或 Strata')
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
        if result['engine'] == 'strata':
            profile = _strata_profile()
            if (not profile or profile[1] != result['sha256'] or result.get('mmproj_filename')
                    or result['speculative_type'] != 'none'):
                raise LLMError('Strata 需要匹配已准备的文本权重，且不能启用 llama.cpp 投机解码')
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
        return result

    def _save_config(self):
        temporary = self.path.with_suffix('.tmp')
        temporary.write_text(json.dumps(self.config), encoding='utf-8')
        temporary.chmod(0o600)
        temporary.replace(self.path)

    def status(self):
        if self.process is not None and self.process.poll() is not None and self.phase not in ('stopped', 'error'):
            self.phase = 'error'
        executable = os.environ.get('KOMA_LLAMA_SERVER') or shutil.which('llama-server')
        return {'phase': self.phase, 'running': self.phase == 'ready', 'config': self.config,
                'multimodal': bool(self.mmproj_path or self.config.get('mmproj_filename')),
                'active_chats': self.active_chats, 'port': _llama_port(),
                'installed': bool(executable and Path(executable).is_file()),
                'install_hint': '安装支持 CUDA / ROCm / CPU 的 llama.cpp llama-server，或设置 KOMA_LLAMA_SERVER 为已验证的可执行文件路径'}

    def image_allowed(self):
        return self.config['mode'] != 'exclusive' or self.phase not in ('starting', 'testing', 'ready', 'stopping')

    async def start(self, *, verified_path=None):
        self.deployment.check_lifecycle()
        async with self.lock:
            self.deployment.check_lifecycle()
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
                # A deployment lease already verified and reserved the exact bytes.
                fetched = ({'path': str(verified_path)} if verified_path is not None else
                           await self.gateway.MODEL_CACHE.fetch(self._model_entry(self.config)))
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
                    self._save_config()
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
                if os.environ.get('KOMA_LLAMA_NO_JINJA') != '1':
                    command.append('--jinja')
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
                strata = self.config['engine'] == 'strata'
                if strata:
                    proc_env = dict(os.environ)
                    command = _strata_command(self.config, model, port, proc_env)
                with (self.gateway.MODEL_CACHE.root / '_llama.log').open('ab') as log:
                    options = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {'start_new_session': True}
                    self.process = subprocess.Popen(command, env=proc_env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, **options)
                deadline = time.monotonic()+180
                async with httpx.AsyncClient(timeout=2, trust_env=False) as client:
                    while time.monotonic() < deadline:
                        if self.process.poll() is not None:
                            raise LLMError(self.config['engine'] + ' 启动失败，请检查 GPU 端私有日志')
                        try:
                            response = await client.get(f'http://127.0.0.1:{port}/health')
                            if response.status_code == 200:
                                if strata:
                                    health = response.json()
                                    if not health.get('loaded'):
                                        await asyncio.sleep(.5)
                                        continue
                                    if (health.get('service') != 'strata' or health.get('model') != self.config['model']
                                            or health.get('max_context') != self.config['context_length']):
                                        raise LLMError('Strata 模型或上下文与请求不符')
                                self.phase = 'testing' if verified_path is not None else 'ready'
                                return self.status()
                        except httpx.HTTPError:
                            pass
                        await asyncio.sleep(.5)
                raise LLMError(self.config['engine'] + ' 启动超时')
            except BaseException:
                await _terminate_engine(self.process)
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
        self.deployment.check_lifecycle()
        async with self.lock:
            self.deployment.check_lifecycle()
            if self.active_chats:
                raise LLMError('仍有对话请求正在执行，请先停止生成')
            if self.process:
                self.phase = 'stopping'
                await _terminate_engine(self.process)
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
        self.deployment.check_lifecycle()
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


def _gpu_total_bytes():
    """Use the accelerator size measured by bootstrap, including on LLM-only nodes."""
    work = os.environ.get('KOMA_NOTEBOOK_WORK')
    try:
        if os.environ.get('KOMA_GPU_TOTAL_BYTES'):
            return max(0, int(os.environ['KOMA_GPU_TOTAL_BYTES']))
        if work:
            receipt = json.loads((Path(work) / 'node.json').read_text(encoding='utf-8'))
            return max(0, round(float(receipt['vram_gb']) * 1024**3))
    except (OSError, KeyError, TypeError, ValueError, OverflowError):
        pass
    return 0


class ModelDeployment:
    """One cancellable download per node, followed by a short exclusive cutover."""
    def __init__(self, manager):
        self.manager = manager
        self.task = None
        self.job = {'state': 'idle'}
        self.progress = {}

    @property
    def busy(self):
        return self.task is not None and not self.task.done()

    def check_lifecycle(self):
        if self.busy and asyncio.current_task() is not self.task:
            raise LLMError('节点正在部署模型，请等待完成或先取消下载')

    def status(self):
        current = self.manager.status()
        cache = self.manager.gateway.MODEL_CACHE
        result = dict(self.job)
        profile = _strata_profile()
        if result['state'] == 'ready' and (not current['running'] or
                current['config']['sha256'] != result['sha256'] or current['config']['model'] != result['model']):
            result = {'state': 'idle'}
        return {'id': '', 'repo': '', 'filename': '', 'model': '', 'error': '', 'answer': '', 'total': 0,
                **result, 'supported': True, 'installed': current['installed'],
                'running': current['running'], 'current_model': current['config']['model'] if current['running'] else '',
                'context_length': current['config']['context_length'] if current['running'] else None,
                'current_engine': current['config']['engine'] if current['running'] else '',
                'strata_sha256': profile[1] if profile else '',
                'gpu_total_bytes': _gpu_total_bytes(), 'disk_free_bytes': shutil.disk_usage(cache.root).free,
                'min_free_bytes': cache.config['min_free_bytes'], 'active_chats': current['active_chats'],
                'downloaded': self.progress.get('downloaded_bytes', 0) if result['state'] != 'idle' else 0,
                'bytes_per_second': self.progress.get('speed_bps', 0) if result['state'] == 'downloading' else 0,
                'phase': self.progress.get('phase') if result['state'] == 'downloading' else result['state']}

    def submit(self, body):
        manager = self.manager
        if self.busy or manager.lock.locked() or manager.phase in ('starting', 'stopping', 'testing'):
            raise LLMError('节点正在切换模型，请等待当前任务完成')
        if set(body) - {'repo', 'source', 'filename', 'sha256', 'size', 'model', 'revision',
                        'context_length', 'gpu_layers', 'mode', 'engine'}:
            raise LLMError('自动部署参数无效，仅支持公开的 Hugging Face 单文件 GGUF')
        source = body.get('source', 'hf')
        if source not in ('hf', 'huggingface', 'hf-mirror'):
            raise LLMError('请选择 Hugging Face 或 HF-Mirror')
        revision = body.get('revision', '')
        if not isinstance(revision, str) or (revision and not re.fullmatch('[a-f0-9]{40}', revision)):
            raise LLMError('模型版本无效，请重新选择版本')
        spec = resolve_download_spec({**body, 'source': 'huggingface' if source == 'hf' else source})
        name = spec['filename']
        if (not name.lower().endswith('.gguf') or not name.isprintable() or any(c in name for c in '?#%')
                or re.search(r'mmproj|projector|\d+-of-\d+\.gguf$|[-_.]part\d+\.gguf$', name, re.I)):
            raise LLMError('请选择单文件 GGUF 主模型，暂不支持分片或视觉投影文件')
        if (not isinstance(body.get('sha256'), str) or not spec['sha256'] or '..' in spec['repo']
                or any(part.startswith('.') for part in spec['repo'].split('/'))):
            raise LLMError('请重新选择有 SHA256 校验值的公开模型')
        config = manager._validated_config({
            'source': 'local', 'repo': spec['repo'], 'filename': name, 'sha256': spec['sha256'],
            'size': body.get('size'), 'model': body.get('model'), 'mode': body.get('mode', 'exclusive'),
            'context_length': body.get('context_length', 8192),
            'engine': body.get('engine', 'llama.cpp'),
            'gpu_layers': body.get('gpu_layers', 0 if os.environ.get('KOMA_KERNEL', '').endswith(':cpu') else 99),
            'url': '', 'trust_on_first_use': False, 'speculative_type': 'none', 'mmproj_filename': '',
            'mmproj_url': '', 'mmproj_sha256': '', 'mmproj_trust_on_first_use': False,
        })
        if not manager.status()['installed']:
            raise LLMError('此节点缺少 llama-server，请先使用支持对话的启动包接入节点')
        self.job = {'id': secrets.token_hex(12), 'state': 'downloading', 'model': config['model'],
                    'repo': spec['repo'], 'filename': name, 'total': config['size'], 'sha256': spec['sha256'],
                    'source': source, 'revision': revision, 'answer': '', 'error': '', 'rollback': 'unchanged'}
        self.progress = {'phase': 'connecting', 'retries': 0}
        self.task = asyncio.create_task(self._run(spec, config))
        return self.status()

    async def cancel(self, job_id):
        if not self.busy or self.job['state'] != 'downloading' or job_id != self.job['id']:
            raise LLMError('仅能取消当前模型的下载，请刷新任务状态')
        self.job['state'] = 'cancelled'
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        return self.status()

    async def _run(self, spec, config):
        try:
            with self.manager.gateway.ACTIVITY.job():
                cache = self.manager.gateway.MODEL_CACHE
                async with cache.stage_gguf(spec, config['size'], self.progress) as path:
                    config['filename'] = path.relative_to(cache.root.resolve()).as_posix()
                    await self._activate(config, path)
        except asyncio.CancelledError:
            self.job['state'] = 'cancelled'
            raise
        except Exception as exc:
            # Never copy HTTP exceptions or signed download URLs into the job record.
            if isinstance(exc, (CacheError, LLMError)):
                error = str(exc)
            elif self.job['state'] == 'downloading':
                error = '下载失败，请检查网络、磁盘空间或切换下载源后重试'
            else:
                error = '切换失败，请检查节点显存和私有引擎日志，或试用更小的模型'
            self.job.update(state='failed', error=error[:300])

    async def _activate(self, config, path):
        manager = self.manager
        if manager.active_chats:
            raise LLMError('模型已下载，当前对话仍在生成，请在完成后重新部署，已缓存文件可直接复用')
        previous = manager.config.copy()
        was_running = manager.status()['running']
        self.job['state'] = 'starting'
        await manager.stop()
        try:
            manager.configure(config, persist=False)
            await manager.start(verified_path=path)
            self.job['state'] = 'testing'
            answer = await self._smoke(config['model'])
            if manager.status()['phase'] != 'testing':
                raise LLMError('模型自检时意外退出，请尝试更小的模型')
            manager._save_config()
            manager.phase = 'ready'
            self.job.update(state='ready', answer=answer, rollback='none')
        except Exception:
            self.job.update(rollback='failed', state='starting')
            try:
                await manager.stop()
                manager.configure(previous, persist=False)
                if was_running:
                    await manager.start()
                self.job['rollback'] = 'restored' if was_running else 'none'
            except Exception:
                self.job['rollback'] = 'failed'
            raise

    @staticmethod
    async def _smoke(model):
        try:
            async with httpx.AsyncClient(timeout=90, trust_env=False) as client:
                response = await client.post(f'http://127.0.0.1:{_llama_port()}/v1/chat/completions', json={
                    'model': model, 'messages': [{'role': 'user', 'content': '你好，请简短地打个招呼。'}],
                    'max_tokens': 128, 'temperature': 0, 'stream': False,
                    'chat_template_kwargs': {'enable_thinking': False},
                })
                response.raise_for_status()
                answer = response.json()['choices'][0]['message']['content']
                if isinstance(answer, str) and answer.strip():
                    return answer.strip()[:240]
        except (httpx.HTTPError, KeyError, TypeError, ValueError, IndexError):
            pass
        raise LLMError('模型未能通过对话自检，请尝试其他版本')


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
        if content is None and message.get('role') == 'assistant':
            pass
        elif isinstance(content, list):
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


_CONTEXT_OVERFLOW = re.compile(
    r'\brequest\s*\(([0-9]{1,10}) tokens?\)\s+exceeds the available context size\s*\(([0-9]{1,10}) tokens?\)',
    re.IGNORECASE,
)


def _upstream_chat_error(raw_bytes: bytes, status: int) -> JSONResponse:
    """Expose only known error categories and numeric limits, never upstream text."""
    try:
        payload = json.loads(raw_bytes)
    except (ValueError, RecursionError):
        payload = raw_bytes.decode('utf-8', errors='replace')
    err = payload.get('error', payload) if isinstance(payload, dict) else payload
    if not isinstance(err, dict):
        err = {'message': err}
    detail = err.get('message') if isinstance(err.get('message'), str) else ''
    match = _CONTEXT_OVERFLOW.search(detail)
    if match or any(err.get(key) in ('exceed_context_size_error', 'context_length_exceeded')
                    for key in ('type', 'code')):
        used, limit = map(int, match.groups()) if match else (err.get('n_prompt_tokens'), err.get('n_ctx'))
        message = '本次请求超过模型的上下文上限。'
        if all(type(n) is int and 0 < n < 10**10 for n in (used, limit)):
            message = f'本次输入共 {used} 个 token，超出当前上下文上限 {limit} 个 token。'
        message += '请压缩历史消息、缩短输入或新建会话后重试。'
        return JSONResponse({'error': {'message': message, 'type': 'invalid_request_error',
                                       'code': 'context_length_exceeded'}}, status_code=400)

    if 'mmproj' in detail.lower() or 'image input is not supported' in detail.lower():
        message = '当前加载的模型未挂载视觉权重（--mmproj），请在工作台 LLM 设置中配置 mmproj GGUF 文件后重启大模型'
        status = 400
    elif status == 429:
        return JSONResponse({'error': {'message': '当前请求过多，请稍后重试', 'type': 'rate_limit_error'}}, status_code=429)
    elif 400 <= status < 500:
        message = '模型无法处理本次请求，请检查消息格式和请求参数。'
    else:
        return JSONResponse({'error': {'message': '模型服务暂时不可用，请稍后重试', 'type': 'server_error'}}, status_code=502)
    return JSONResponse({'error': {'message': message, 'type': 'invalid_request_error'}}, status_code=status)


async def _read_error_prefix(response, limit: int = 8192) -> bytes:
    buf = bytearray()
    async for chunk in response.aiter_bytes():
        buf.extend(chunk[:max(0, limit - len(buf))])
        if len(buf) >= limit:
            break
    return bytes(buf)


async def _prefill_stream(response, interval=10):
    """Keep the connection alive during prefill, never inside a partial SSE event."""
    stream = response.aiter_bytes()
    first = asyncio.ensure_future(anext(stream, None))
    try:
        while not first.done():
            done, _ = await asyncio.wait([first], timeout=interval)
            if not done:
                yield b': keep-alive\n\n'
        chunk = first.result()
        if chunk is not None:
            yield chunk
            async for chunk in stream:
                yield chunk
    finally:
        if not first.done():
            first.cancel()
        with move_on_after(5, shield=True):
            await asyncio.gather(first, return_exceptions=True)


def attach_llm(gateway):
    manager = LLMManager(gateway)
    gateway.LLM_MANAGER = manager

    @gateway.app.on_event('shutdown')
    async def shutdown():
        # Only this manager's process is terminated; unrelated llama servers remain untouched.
        if manager.deployment.busy:
            manager.deployment.task.cancel()
            await asyncio.gather(manager.deployment.task, return_exceptions=True)
        manager.active_chats = 0
        await manager.stop()

    @gateway.app.exception_handler(LLMError)
    async def error(request: Request, exc: LLMError):
        return gateway.api_error(request, str(exc), 409, 'invalid_request_error')

    @gateway.app.get('/llm/status')
    async def status(request: Request):
        gateway.check_auth(request)
        return manager.status()

    @gateway.app.get('/llm/deploy')
    async def deployment_status(request: Request):
        gateway.check_auth(request)
        return manager.deployment.status()

    @gateway.app.post('/llm/deploy')
    async def deploy(request: Request):
        gateway.check_auth(request)
        return manager.deployment.submit(await gateway.workflow_body(request))

    @gateway.app.post('/llm/deploy/cancel')
    async def cancel_deployment(request: Request):
        gateway.check_auth(request)
        body = await gateway.workflow_body(request)
        return await manager.deployment.cancel(body.get('id'))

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
    @gateway.app.post('/chat/completions')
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
                        return _upstream_chat_error(response.content[:8192], response.status_code)
                    return JSONResponse(response.json())
        lease = manager.chat()
        await lease.__aenter__()
        stream = None
        client = None
        response = None
        closed = False

        async def cleanup():
            nonlocal closed
            if closed:
                return
            closed = True
            if stream is not None:
                try:
                    with move_on_after(5, shield=True):
                        await stream.aclose()
                except Exception:
                    pass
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
                return _upstream_chat_error(err_bytes, response.status_code)
        except BaseException:
            await cleanup()
            raise
        stream = _prefill_stream(response)
        async def events():
            try:
                async for chunk in stream:
                    yield chunk
            except (httpx.HTTPError, OSError):
                yield b'data: {"error":{"message":"LLM stream interrupted"}}\n\n'
            finally:
                await cleanup()
        return ChatStreamResponse(events(), cleanup=cleanup, media_type='text/event-stream', headers={'Cache-Control':'no-store','X-Accel-Buffering':'no'})
