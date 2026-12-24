"""Start a bearer-authenticated Koma gateway on ModelScope or AMD Radeon Cloud.

Run from the uploaded project checkout inside the platform Notebook terminal.
No platform cookies or account tokens are needed by this gateway.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import configparser
import concurrent.futures
from contextlib import contextmanager, ExitStack
import importlib.metadata
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import time
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from notebook_channels import channel_for, NOTEBOOK_PROVIDERS
from notebooks.llm_presets import (
    SUPPORTED_SOURCES,
    activate,
    get_template,
    load_templates,
    panel_env_for,
    pick_free_port,
    pid_alive,
    prepare,
    save_state,
    startup_lock,
)


def configure_local_strata(env: dict) -> dict:
    """Expose Strata only when this model cache has its node-local install."""
    cache = Path(env['KOMA_MODEL_CACHE']).expanduser().resolve()
    strata_root = cache.parent / 'strata'
    if (strata_root / 'profile.json').is_file():
        env.setdefault('KOMA_STRATA_RP_DIR', str(strata_root))
    return env


def detect_backend(expected, torch):
    """PyTorch exposes AMD devices through torch.cuda as well."""
    if expected == 'cpu':
        return {'backend': 'cpu', 'gpu_name': 'CPU', 'vram_gb': 0}
    actual = 'rocm' if getattr(torch.version, 'hip', None) else 'cuda'
    if not torch.cuda.is_available() or actual != expected:
        raise RuntimeError(f'请选择平台的 {expected.upper()} PyTorch 镜像；当前环境未检测到对应 GPU')
    device = torch.cuda.get_device_properties(0)
    return {'backend': actual, 'gpu_name': device.name,
            'vram_gb': round(device.total_memory / 1024 ** 3, 2)}


def _private_text(path, text):
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as output:
            output.write(text)
        Path(temporary).replace(path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def private_json(path, value):
    _private_text(path, json.dumps(value, ensure_ascii=False, indent=2))


@contextmanager
def _publish_connection(work, receipt):
    """Keep the last working connection if publication or reporting fails."""
    token = encode_connection_token(receipt)
    node, token_file = work / 'node.json', work / 'node.token'
    with tempfile.TemporaryDirectory(dir=work, prefix='.node-') as backup, ExitStack() as rollback:
        for path in (node, token_file):
            if path.is_symlink() or path.is_file():
                saved = Path(backup) / path.name
                shutil.copy2(path, saved, follow_symlinks=False)
                rollback.callback(saved.replace, path)
            else:
                rollback.callback(path.unlink, missing_ok=True)
        private_json(node, receipt)
        _private_text(token_file, token + '\n')
        yield token
        rollback.pop_all()


def access_for(work):
    path = work / 'access.json'
    if path.exists():
        value = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(value, dict) or not isinstance(value.get('api_key'), str) or len(value['api_key']) < 16:
            raise RuntimeError('access.json 损坏，请恢复原网关密钥后重试')
        path.chmod(0o600)
        return value
    value = {'api_key': secrets.token_urlsafe(32)}
    private_json(path, value)
    return value


def request_json(url, key, body=None):
    request = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(),
        headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def install_workflow(url, key, path):
    from workflow_support import is_ui_workflow, normalize_workflow
    raw = json.loads(path.read_text(encoding='utf-8'))
    if is_ui_workflow(raw):
        converted = request_json(url + '/workflow/convert', key, {'workflow': raw})
        bundle = normalize_workflow(converted.get('bundle') or converted)
    else:
        bundle = normalize_workflow(raw)
    request_json(url + '/workflow/install', key, {'workflow': bundle})
    for _ in range(720):
        state = request_json(url + '/workflow/install', key)
        if state.get('state') == 'ready':
            return
        if state.get('state') in ('error', 'needs_input'):
            raise RuntimeError('工作流依赖未就绪，请补充模型来源与授权：' + json.dumps(state, ensure_ascii=False)[:700])
        time.sleep(5)
    raise RuntimeError('工作流安装超时，请检查网关日志与下载连接')


def encode_connection_token(receipt):
    raw = json.dumps(receipt, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return 'koma-node://' + base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')


def _pid_alive(pid: int) -> bool:
    return pid_alive(pid)


def _managed_service_running(work: Path, name: str, health_url: str) -> bool:
    pid_file = work / f'{name}.pid'
    if not pid_file.is_file():
        return False
    if name == 'gateway' and not (work / 'access.json').is_file():
        return False
    try:
        pid = int(pid_file.read_text(encoding='utf-8').strip())
    except (OSError, ValueError):
        return False
    if not _pid_alive(pid):
        return False
    from colab.start_services import healthy
    return healthy(health_url)


def _has_configured_pip_index(env: dict[str, str]) -> bool:
    if (env.get('PIP_INDEX_URL') or '').strip():
        return True
    candidates = [
        Path('/etc/pip.conf'),
        Path('/etc/xdg/pip/pip.conf'),
        Path.home() / '.config/pip/pip.conf',
        Path.home() / '.pip/pip.conf',
    ]
    explicit = (env.get('PIP_CONFIG_FILE') or '').strip()
    if explicit and explicit != os.devnull:
        candidates.insert(0, Path(explicit))
    for path in candidates:
        if not path.is_file():
            continue
        parser = configparser.ConfigParser(interpolation=None)
        try:
            parser.read(path, encoding='utf-8')
        except (OSError, configparser.Error):
            continue
        if parser.has_option('global', 'index-url') and parser.get('global', 'index-url').strip():
            return True
    return False


def _setup_already_ready(work: Path) -> bool:
    state_file = work / 'setup-state.json'
    if not state_file.is_file():
        return False
    try:
        return json.loads(state_file.read_text(encoding='utf-8')).get('status') == 'ready'
    except (OSError, ValueError, TypeError):
        return False


async def _prepare_amd_llm_parallel(work, env, backend, name_or_path, **kwargs):
    """On a cold AMD workspace overlap the build with the usual verified download."""
    from colab.start_llm import install

    # Wait for the build even when a download fails. The startup lock must not
    # be released while a worker can still modify the shared build directory.
    with concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix='koma-llama-build') as pool:
        build = asyncio.wrap_future(pool.submit(install, work, backend=backend, env=env.copy()))
        download = asyncio.create_task(prepare(name_or_path, Path(env['KOMA_MODEL_CACHE']), work, **kwargs))
        try:
            executable, config = await asyncio.gather(build, download)
        finally:
            if not download.done():
                download.cancel()
                await asyncio.gather(download, return_exceptions=True)
    env['KOMA_LLAMA_SERVER'] = str(executable)
    return config


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--provider', required=True, choices=sorted(NOTEBOOK_PROVIDERS))
    parser.add_argument('--instance-type', default='gpu', choices=['cpu', 'gpu', 'amd'])
    parser.add_argument('--work', type=Path, default=Path.cwd() / 'koma-notebook-runtime')
    parser.add_argument('--builtin-models', action='store_true', help='下载并校验内置 MOSS 模型，默认使用公开 Hugging Face 源')
    parser.add_argument('--smoke-image', action='store_true', help='使用内置模型实际生成一张测试图并校验结果，会消耗算力')
    parser.add_argument('--model-source', choices=['huggingface', 'kaggle'], default='huggingface',
                        help='内置 MOSS 权重来源；Hugging Face 直接下载官方 SFT 变体，Kaggle 使用项目数据集')
    parser.add_argument('--workflow', type=Path, help='安装带模型来源的工作流 JSON')
    parser.add_argument('--with-llm', action='store_true', help='编译适配 CPU / CUDA / ROCm 的 llama-server')
    parser.add_argument('--llm-only', action='store_true', help='仅启动大模型网关（跳过 ComfyUI，适合纯 CPU 或独立 LLM 节点）')
    catalog = load_templates()
    parser.add_argument('--llm-preset', choices=sorted(catalog), help='自动下载全部分片与视觉投影、校验、启动并自检；使用独立 LLM 模式')
    parser.add_argument('--template-file', type=Path, help='使用自定义模型模板 JSON 文件（自动开启独立 LLM 模式）')
    parser.add_argument('--llm-source', choices=list(SUPPORTED_SOURCES), help='覆盖模板默认模型下载源（modelscope / hf-mirror / huggingface / url）')
    parser.add_argument('--download-connections', type=int, choices=range(1, 129), default=128, metavar='1..128')
    parser.add_argument('--with-panel', action='store_true', help='在本机 127.0.0.1 同时启动 Koma Web 面板（用于 IDE 端口预览直接对话/看图）')
    parser.add_argument('--panel-port', type=int, default=8081, help='本地面板监听端口（默认 8081）')
    parser.add_argument('--no-smoke', action='store_true', help='跳过启动后自动推理自检')
    parser.add_argument('--tunnel', action='store_true', help='启动仅公开网关的 HTTPS 隧道')
    parser.add_argument('--print-token', action='store_true', help='在终端输出一键连接码（含网关密钥，请勿公开分享）')
    args = parser.parse_args(argv)
    if args.template_file and args.llm_preset:
        parser.error('--template-file 与 --llm-preset 只能选择一项')
    preset_ref = str(args.template_file) if args.template_file else args.llm_preset
    if (args.llm_only or preset_ref) and (args.builtin_models or args.workflow):
        parser.error('独立大模型模式无法同时加载内置生图模型或 ComfyUI 工作流')
    if args.smoke_image and (not args.builtin_models or args.no_smoke or args.workflow):
        parser.error('--smoke-image 需要 --builtin-models，且不能搭配 --no-smoke 或自定义工作流')
    if args.with_panel and (not 1 <= args.panel_port <= 65535 or args.panel_port in (8000, 8188)):
        parser.error('面板端口必须在 1–65535 之间，且不能与网关或 ComfyUI 端口相同')
    if sys.platform != 'linux':
        raise RuntimeError('请在平台的 Linux Notebook 终端运行启动器；本地测试请使用 python -m notebooks.llm_presets run')
    args._preset_ref = preset_ref
    args.work = args.work.expanduser().resolve()
    with startup_lock(args.work):
        if not preset_ref:
            return _run(args)
        args.llm_only = True
        save_state(args.work, 'llm-bootstrap.json', {'preset': preset_ref, 'phase': 'starting'})
        try:
            return _run(args)
        except BaseException as error:
            # Detailed service logs stay private; receipts never contain access keys.
            save_state(args.work, 'llm-bootstrap.json', {'preset': preset_ref,
                'phase': 'failed', 'error': type(error).__name__})
            raise


def _run(args):
    preset_ref = getattr(args, '_preset_ref', None) or (str(args.template_file) if getattr(args, 'template_file', None) else args.llm_preset)
    if args.llm_only:
        args.with_llm = True
    channel = channel_for(args.provider, args.instance_type)
    work = args.work.expanduser().resolve()
    reused = set()
    port_checks = [(8000, 'gateway', 'http://127.0.0.1:8000/health')]
    if args.with_panel:
        port_checks.append((args.panel_port, 'panel', f'http://127.0.0.1:{args.panel_port}/healthz'))
    for port, name, health_url in port_checks:
        with socket.socket() as probe:
            if probe.connect_ex(('127.0.0.1', port)) == 0:
                if _managed_service_running(work, name, health_url):
                    reused.add(name)
                else:
                    raise RuntimeError(f'端口 {port} 已占用；请先停止该工作区原有服务')
    comfy_port = 8188
    if not args.llm_only:
        # A Notebook image may already run an unrelated ComfyUI on 8188.
        saved_port = work / 'comfy.port'
        if saved_port.is_file():
            comfy_port = int(saved_port.read_text().strip())
            if not 8188 <= comfy_port < 8218:
                raise RuntimeError('工作区 ComfyUI 端口记录无效')
        if _managed_service_running(work, 'comfy', f'http://127.0.0.1:{comfy_port}/system_stats'):
            reused.add('comfy')
        elif 'gateway' in reused:
            raise RuntimeError('原网关仍在运行，无法确认对应的 ComfyUI，请检查工作区服务')
        else:
            comfy_port = pick_free_port(8188, exclude={port for port, *_ in port_checks})
        port_checks.append((comfy_port, 'comfy', f'http://127.0.0.1:{comfy_port}/system_stats'))
    comfy_url = f'http://127.0.0.1:{comfy_port}'
    import torch
    hardware = detect_backend(channel['backend'], torch)
    work.mkdir(parents=True, exist_ok=True, mode=0o700)
    work.chmod(0o700)
    if not args.llm_only:
        saved_port.write_text(str(comfy_port), encoding='ascii')
    access = access_for(work)
    if args.builtin_models:
        from colab.deployment_profile import IMAGE_LITE_HUGGINGFACE_PATHS, IMAGE_LITE_PATHS
        paths = IMAGE_LITE_HUGGINGFACE_PATHS if args.model_source == 'huggingface' else IMAGE_LITE_PATHS
        models = {name: Path(path).name for name, path in zip(('unet', 'clip', 'vae', 'turbo'), paths)}
        if 'gateway' in reused:
            health = request_json('http://127.0.0.1:8000/health', access['api_key'])
            if (not health.get('comfy_ready') or health.get('workflow') or
                    any(health.get(name) != value for name, value in models.items())):
                raise RuntimeError('运行中的网关未启用相同的内置模型，请先停止该工作区服务后再启动')
    if 'gateway' not in reused:
        (work / 'node.json').unlink(missing_ok=True)
        (work / 'node.token').unlink(missing_ok=True)
    # Keep platform-provided CUDA/ROCm wheels. Do not replace ROCm with PyPI CUDA wheels.
    pins = []
    for name in ('torch', 'torchvision', 'torchaudio'):
        try:
            pins.append(name + '==' + importlib.metadata.version(name))
        except importlib.metadata.PackageNotFoundError:
            pass
    constraints = work / 'torch-constraints.txt'
    constraints.write_text('\n'.join(pins) + '\n', encoding='utf-8')
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONUNBUFFERED='1',
        KOMA_NOTEBOOK_WORK=str(work), KOMA_TORCH_CONSTRAINTS=str(constraints), PIP_CONSTRAINT=str(constraints),
        KOMA_SKIP_COMFY_TEMPLATES='1',
        KOMA_DOWNLOAD_CONNECTIONS=str(args.download_connections),
        KOMA_LLM_ONLY='1' if args.llm_only else '0',
        KOMA_MODEL_SOURCE=args.model_source if args.builtin_models else 'kaggle',
        KOMA_DEPLOY_PROFILE='llm-only' if args.llm_only else ('image-lite' if args.builtin_models else 'video'))
    if args.provider in ('amd', 'modelscope'):
        env.setdefault('KOMA_GITHUB_PROXY', 'https://ghfast.top,https://gh-proxy.org')
        env.setdefault('HF_ENDPOINT', 'https://hf-mirror.com')
        if not _has_configured_pip_index(env):
            env.setdefault('PIP_INDEX_URL', 'https://pypi.tuna.tsinghua.edu.cn/simple')
        env.setdefault('GIT_HTTP_LOW_SPEED_LIMIT', '1024')
        env.setdefault('GIT_HTTP_LOW_SPEED_TIME', '15')
        env.setdefault('KOMA_COMFY_REPO', 'https://www.modelscope.cn/wynx1123/ComfyUI.git')
        if args.provider in ('amd', 'modelscope'):
            env.setdefault('KOMA_LLAMA_SOURCE', 'pypi')
        if args.provider == 'modelscope':
            env.setdefault('KOMA_LLAMA_KV_Q8', '1')
        os.environ.setdefault('KOMA_GITHUB_PROXY', env['KOMA_GITHUB_PROXY'])
        os.environ.setdefault('HF_ENDPOINT', env['HF_ENDPOINT'])
        if 'PIP_INDEX_URL' in env:
            os.environ.setdefault('PIP_INDEX_URL', env['PIP_INDEX_URL'])
        os.environ.setdefault('GIT_HTTP_LOW_SPEED_LIMIT', env['GIT_HTTP_LOW_SPEED_LIMIT'])
        os.environ.setdefault('GIT_HTTP_LOW_SPEED_TIME', env['GIT_HTTP_LOW_SPEED_TIME'])
    if args.with_llm and not env.get('KOMA_LLAMA_PORT'):
        env['KOMA_LLAMA_PORT'] = str(pick_free_port(8090, count=20, exclude={port for port, *_ in port_checks}))
    if args.llm_only:
        try:
            import fastapi, httpx, uvicorn  # noqa: F401
            from pydantic import (BeforeValidator, ConfigDict, StrictBool, StrictStr,
                                  ValidationError, model_validator)  # noqa: F401
            if preset_ref:
                import multipart, PIL, requests, imageio_ffmpeg, websockets  # noqa: F401
        except ImportError:
            subprocess.run([sys.executable, '-m', 'pip', 'install', '-r', str(ROOT / 'requirements.txt'), '-c', str(constraints)], env=env, check=True)
    elif not ({'comfy', 'gateway'} <= reused and _setup_already_ready(work) and not args.builtin_models):
        if {'comfy', 'gateway'} <= reused and _setup_already_ready(work):
            # Still verify the requested files, but don't reinstall live dependencies.
            env['KOMA_SETUP_SKIP_INSTALL'] = '1'
        subprocess.run([sys.executable, '-u', str(ROOT / 'colab/runtime_setup.py')], env=env, check=True)
    hardware = detect_backend(channel['backend'], torch)
    parallel_amd_setup = False
    env['KOMA_GPU_TOTAL_BYTES'] = str(round(hardware['vram_gb'] * 1024**3))
    if args.with_llm:
        if hardware['backend'] == 'rocm':
            arch = getattr(torch.cuda.get_device_properties(0), 'gcnArchName', '').split(':')[0]
            if arch:
                env.setdefault('HCC_AMDGPU_TARGET', arch)
                env.setdefault('AMDGPU_TARGETS', arch)
        if preset_ref:
            env['KOMA_LLAMA_SOURCE'] = 'pypi'
            env.setdefault('KOMA_LLAMA_PARALLEL', '1')
            # Keep overrides and select the measured profile per loaded weight,
            # including imported templates and subsequent model changes.
            if args.provider == 'amd' and hardware['backend'] == 'rocm' and hardware['vram_gb'] >= 47:
                env['KOMA_LLAMA_AMD_Q5_SHA256'] = 'f015f2041f3a832cf0dff966a4aaecb6c8f4957f313012e6daa6ad3dea84d752'
            else:
                env.setdefault('KOMA_LLAMA_KV_Q8', '1')
                env.setdefault('KOMA_LLAMA_BATCH_SIZE', '256')
                env.setdefault('KOMA_LLAMA_UBATCH_SIZE', '128')
        existing_llama = (env.get('KOMA_LLAMA_SERVER') or '').strip()
        if existing_llama and Path(existing_llama).is_file():
            env['KOMA_LLAMA_SERVER'] = existing_llama
        elif (args.provider == 'amd' and args.llm_only and preset_ref
              and not (work / 'llama.cpp/build/bin/llama-server').is_file()):
            parallel_amd_setup = True
        else:
            # The installer verifies the revision before reusing a local binary.
            from colab.start_llm import install
            env['KOMA_LLAMA_SERVER'] = str(install(work, backend=channel['backend'], env=env))
    env['KOMA_MODEL_CACHE'] = env.get('KOMA_MODEL_CACHE') or str(work / 'model-cache')
    # Reuse a locally prepared Qwen4 Strata install on this node. Ordinary
    # machines keep their existing llama.cpp path and never advertise Strata.
    configure_local_strata(env)
    llm_config = None
    active_tpl = None
    if preset_ref:
        active_tpl = get_template(
            preset_ref,
            source=args.llm_source,
            gpu_layers=0 if hardware['backend'] == 'cpu' else None,
        )
        options = dict(connections=args.download_connections, source=args.llm_source, template=active_tpl)
        if parallel_amd_setup:
            llm_config = asyncio.run(_prepare_amd_llm_parallel(
                work, env, channel['backend'], preset_ref, **options,
            ))
        else:
            llm_config = asyncio.run(prepare(preset_ref, Path(env['KOMA_MODEL_CACHE']), work, **options))
    env.update(COMFY_URL=comfy_url, COMFY_URLS=comfy_url, KOMA_COMFY_ROOT=str(work / 'ComfyUI'),
        KOMA_COMFY_PID_FILE=str(work / 'comfy.pid'), KOMA_COMFY_LOG=str(work / 'comfy.log'),
        KOMA_API_KEY=access['api_key'], KOMA_ENABLE_JOBS='1',
        KOMA_KERNEL=args.provider + ':' + args.instance_type,
        KOMA_OUT_DIR=str(work / 'api_out'), KOMA_WF_DIR=str(work / 'workflows'),
        KOMA_EDGE_JOBS_DIR=str(work / 'jobs'),
        KOMA_UPSCALE='0', KOMA_LORA='', KOMA_DEFAULT_STEPS='8', KOMA_DEFAULT_CFG='1',
        KOMA_SAMPLER='euler', KOMA_SCHEDULER='simple')
    env.setdefault('KOMA_TIMEOUT', '1800')
    if args.builtin_models:
        env.update(KOMA_UNET=models['unet'], KOMA_CLIP=models['clip'], KOMA_VAE=models['vae'],
                   KOMA_TURBO_LORA=models['turbo'])
    from colab.start_services import start, stop_process
    children = []
    try:
        if not args.llm_only:
            command = [sys.executable, 'main.py', '--listen', '127.0.0.1', '--port', str(comfy_port), '--dont-print-server']
            if channel['backend'] == 'cpu':
                command.append('--cpu')
            if hardware['backend'] == 'rocm':
                command.append('--disable-dynamic-vram')
            children.append(start('comfy', command, work / 'ComfyUI', env, comfy_url + '/system_stats', work=work))
        children.append(start('gateway', [sys.executable, '-m', 'uvicorn', 'koma_api:app', '--host', '127.0.0.1', '--port', '8000'],
            ROOT, env, 'http://127.0.0.1:8000/health', work=work))
        if args.smoke_image:
            from scripts.verify_deployment import verify_gateway
            print('正在验证内置模型生图，请等待首次加载完成…', flush=True)
            save_state(work, 'image-smoke.json', {'phase': 'testing'})
            try:
                result = verify_gateway('http://127.0.0.1:8000', access['api_key'], mode='image', timeout=1800)
            except BaseException as error:
                save_state(work, 'image-smoke.json', {'phase': 'failed', 'error': type(error).__name__})
                raise
            save_state(work, 'image-smoke.json', {'phase': 'ready', **result})
        if preset_ref and active_tpl is not None and llm_config is not None:
            activate(
                active_tpl['id'], llm_config, work, 'http://127.0.0.1:8000', access['api_key'],
                smoke_tests=active_tpl['smoke_tests'], skip_smoke=args.no_smoke,
            )
        if args.with_panel and 'panel' not in reused:
            p_env, _ = panel_env_for(
                work, 'http://127.0.0.1:8000', access['api_key'],
                provider=args.provider, base_env=env, disable_queue_worker=bool(args.llm_only),
            )
            children.append(start(
                'panel',
                [sys.executable, '-m', 'uvicorn', 'panel.panel:app', '--host', '127.0.0.1', '--port', str(args.panel_port)],
                ROOT, p_env, f'http://127.0.0.1:{args.panel_port}/healthz', work=work,
            ))
        if args.workflow:
            install_workflow('http://127.0.0.1:8000', access['api_key'], args.workflow)
        url = 'http://127.0.0.1:8000'
        if args.tunnel:
            from colab.start_tunnel import start_tunnel
            children.append(start_tunnel(work))
            url = json.loads((work / 'tunnel.json').read_text())['url']
        capabilities = ['llm'] if args.llm_only else (['image', 'video'] + (['llm'] if args.with_llm else []))
        receipt = {'name': channel['label'], 'provider': args.provider, 'instance_type': args.instance_type,
            'managed': False, 'url': url, 'api_key': access['api_key'], 'vram_gb': hardware['vram_gb'],
            'capabilities': capabilities, 'max_concurrency': 8 if args.llm_only else 1,
            'enabled': True}
        status_payload = {'status': 'ready', 'channel': channel['label'], **hardware, 'url': url,
            'node_file': str(work / 'node.json'), 'token_file': str(work / 'node.token'),
            'access_file': str(work / 'access.json')}
        if args.smoke_image:
            status_payload['image_smoke_file'] = str(work / 'image-smoke.json')
        if args.with_panel:
            status_payload['panel_url'] = f'http://127.0.0.1:{args.panel_port}'
            status_payload['panel_access_file'] = str(work / 'panel-access.json')
        with _publish_connection(work, receipt) as token:
            if preset_ref and active_tpl is not None and llm_config is not None:
                save_state(work, 'llm-bootstrap.json', {'preset': active_tpl['id'], 'phase': 'ready',
                    'backend': hardware['backend'], 'model': llm_config['model'],
                    'mmproj': llm_config.get('mmproj_filename') or '',
                    'panel_url': f'http://127.0.0.1:{args.panel_port}' if args.with_panel else '',
                    'smoke_file': str(work / 'llm-smoke.json')})
            print(json.dumps(status_payload, ensure_ascii=False), flush=True)
            if args.print_token:
                direct_base = receipt['url'].rstrip('/') + '/v1'
                direct_model = (llm_config['model'] if llm_config else 'moss-image')
                print(flush=True)
                print('=== KOMA 一键连接码（含网关密钥，请勿公开分享）===', flush=True)
                print(token, flush=True)
                print('==================================================', flush=True)
                print('=== 第三方 OpenAI 客户端直连信息（含密钥，请勿分享）===', flush=True)
                print(f'Base URL: {direct_base}', flush=True)
                print(f'API Key : {receipt["api_key"]}', flush=True)
                print(f'Model   : {direct_model}', flush=True)
                print('======================================================', flush=True)
    except BaseException:
        for process in reversed(children):
            if process is not None:
                stop_process(process)
        raise


if __name__ == '__main__':
    main()
