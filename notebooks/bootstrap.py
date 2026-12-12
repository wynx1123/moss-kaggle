"""Start a bearer-authenticated Koma gateway on ModelScope or AMD Radeon Cloud.

Run from the uploaded project checkout inside the platform Notebook terminal.
No platform cookies or account tokens are needed by this gateway.
"""
from __future__ import annotations

import argparse
import base64
import configparser
import importlib.metadata
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from notebook_channels import channel_for, NOTEBOOK_PROVIDERS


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


def private_json(path, value):
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as output:
            json.dump(value, output, ensure_ascii=False, indent=2)
        Path(temporary).replace(path)
    finally:
        Path(temporary).unlink(missing_ok=True)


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
    if pid <= 0:
        return False
    if os.name == 'posix':
        try:
            os.kill(pid, 0)
            return True
        except PermissionError:
            return True
        except OSError:
            return False
    return pid == os.getpid()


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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--provider', required=True, choices=sorted(NOTEBOOK_PROVIDERS))
    parser.add_argument('--instance-type', default='gpu', choices=['cpu', 'gpu', 'amd'])
    parser.add_argument('--work', type=Path, default=Path.cwd() / 'koma-notebook-runtime')
    parser.add_argument('--builtin-models', action='store_true', help='下载已校验的 MOSS 数据集，需 ~/.kaggle/kaggle.json')
    parser.add_argument('--workflow', type=Path, help='安装带模型来源的工作流 JSON')
    parser.add_argument('--with-llm', action='store_true', help='编译适配 CPU / CUDA / ROCm 的 llama-server')
    parser.add_argument('--llm-only', action='store_true', help='仅启动大模型网关（跳过 ComfyUI，适合纯 CPU 或独立 LLM 节点）')
    parser.add_argument('--tunnel', action='store_true', help='启动仅公开网关的 HTTPS 隧道')
    parser.add_argument('--print-token', action='store_true', help='在终端输出一键连接码（含网关密钥，请勿公开分享）')
    args = parser.parse_args(argv)
    if args.llm_only:
        args.with_llm = True
    channel = channel_for(args.provider, args.instance_type)
    if sys.platform != 'linux':
        raise RuntimeError('请在平台的 Linux Notebook 终端运行启动器')
    work = args.work.expanduser().resolve()
    reused = set()
    port_checks = [(8000, 'gateway', 'http://127.0.0.1:8000/health')]
    if not args.llm_only:
        port_checks.insert(0, (8188, 'comfy', 'http://127.0.0.1:8188/system_stats'))
    for port, name, health_url in port_checks:
        with socket.socket() as probe:
            if probe.connect_ex(('127.0.0.1', port)) == 0:
                if _managed_service_running(work, name, health_url):
                    reused.add(name)
                else:
                    raise RuntimeError(f'端口 {port} 已占用；请先停止该工作区原有服务')
    import torch
    hardware = detect_backend(channel['backend'], torch)
    work.mkdir(parents=True, exist_ok=True, mode=0o700)
    work.chmod(0o700)
    access = access_for(work)
    (work / 'node.json').unlink(missing_ok=True)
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
        KOMA_LLM_ONLY='1' if args.llm_only else '0',
        KOMA_DEPLOY_PROFILE='llm-only' if args.llm_only else ('image-lite' if args.builtin_models else 'video'))
    if args.provider in ('amd', 'modelscope'):
        env.setdefault('KOMA_GITHUB_PROXY', 'https://ghfast.top,https://gh-proxy.org')
        env.setdefault('HF_ENDPOINT', 'https://hf-mirror.com')
        if not _has_configured_pip_index(env):
            env.setdefault('PIP_INDEX_URL', 'https://pypi.tuna.tsinghua.edu.cn/simple')
        env.setdefault('GIT_HTTP_LOW_SPEED_LIMIT', '1024')
        env.setdefault('GIT_HTTP_LOW_SPEED_TIME', '15')
        if args.provider == 'modelscope':
            env.setdefault('KOMA_COMFY_REPO', 'https://www.modelscope.cn/wynx1123/ComfyUI.git')
            env.setdefault('KOMA_LLAMA_SOURCE', 'pypi')
            env.setdefault('KOMA_LLAMA_KV_Q8', '1')
        os.environ.setdefault('KOMA_GITHUB_PROXY', env['KOMA_GITHUB_PROXY'])
        os.environ.setdefault('HF_ENDPOINT', env['HF_ENDPOINT'])
        if 'PIP_INDEX_URL' in env:
            os.environ.setdefault('PIP_INDEX_URL', env['PIP_INDEX_URL'])
        os.environ.setdefault('GIT_HTTP_LOW_SPEED_LIMIT', env['GIT_HTTP_LOW_SPEED_LIMIT'])
        os.environ.setdefault('GIT_HTTP_LOW_SPEED_TIME', env['GIT_HTTP_LOW_SPEED_TIME'])
    if args.with_llm and not env.get('KOMA_LLAMA_PORT'):
        for candidate_port in range(8090, 8100):
            with socket.socket() as probe:
                if probe.connect_ex(('127.0.0.1', candidate_port)) != 0:
                    env['KOMA_LLAMA_PORT'] = str(candidate_port)
                    break
    if args.llm_only:
        try:
            import fastapi, httpx, uvicorn  # noqa: F401
        except ImportError:
            subprocess.run([sys.executable, '-m', 'pip', 'install', '-r', str(ROOT / 'requirements.txt'), '-c', str(constraints)], env=env, check=True)
    elif not (reused == {'comfy', 'gateway'} and _setup_already_ready(work) and not args.builtin_models):
        subprocess.run([sys.executable, '-u', str(ROOT / 'colab/runtime_setup.py')], env=env, check=True)
    hardware = detect_backend(channel['backend'], torch)
    if args.with_llm:
        existing_llama = (env.get('KOMA_LLAMA_SERVER') or '').strip()
        if existing_llama and Path(existing_llama).is_file():
            env['KOMA_LLAMA_SERVER'] = existing_llama
        else:
            from colab.start_llm import install
            env['KOMA_LLAMA_SERVER'] = str(install(work, backend=channel['backend'], env=env))
    env.update(COMFY_URL='http://127.0.0.1:8188', KOMA_COMFY_ROOT=str(work / 'ComfyUI'),
        KOMA_COMFY_PID_FILE=str(work / 'comfy.pid'), KOMA_COMFY_LOG=str(work / 'comfy.log'),
        KOMA_API_KEY=access['api_key'], KOMA_ENABLE_JOBS='1',
        KOMA_KERNEL=args.provider + ':' + args.instance_type,
        KOMA_OUT_DIR=str(work / 'api_out'), KOMA_WF_DIR=str(work / 'workflows'),
        KOMA_MODEL_CACHE=env.get('KOMA_MODEL_CACHE') or str(work / 'model-cache'), KOMA_EDGE_JOBS_DIR=str(work / 'jobs'),
        KOMA_UPSCALE='0', KOMA_LORA='', KOMA_DEFAULT_STEPS='8', KOMA_DEFAULT_CFG='1',
        KOMA_SAMPLER='euler', KOMA_SCHEDULER='simple')
    env.setdefault('KOMA_TIMEOUT', '1800')
    if args.builtin_models:
        env.update(KOMA_UNET='Moss-大师pornmasterMoss_v1_int8_convrot.safetensors',
            KOMA_CLIP='qwen3.5_9b_int8_convrot.safetensors', KOMA_VAE='flux2-vae_small.safetensors',
            KOMA_TURBO_LORA='MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors')
    from colab.start_services import start, stop_process
    children = []
    try:
        if not args.llm_only:
            command = [sys.executable, 'main.py', '--listen', '127.0.0.1', '--port', '8188', '--dont-print-server']
            if channel['backend'] == 'cpu':
                command.append('--cpu')
            children.append(start('comfy', command, work / 'ComfyUI', env, 'http://127.0.0.1:8188/system_stats', work=work))
        children.append(start('gateway', [sys.executable, '-m', 'uvicorn', 'koma_api:app', '--host', '127.0.0.1', '--port', '8000'],
            ROOT, env, 'http://127.0.0.1:8000/health', work=work))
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
            'capabilities': capabilities, 'max_concurrency': 1,
            'enabled': True}
        private_json(work / 'node.json', receipt)
        token = encode_connection_token(receipt)
        token_file = work / 'node.token'
        token_file.write_text(token + chr(10), encoding='utf-8')
        try:
            token_file.chmod(0o600)
        except OSError:
            pass
        print(json.dumps({'status': 'ready', 'channel': channel['label'], **hardware, 'url': url,
            'node_file': str(work / 'node.json'), 'token_file': str(token_file),
            'access_file': str(work / 'access.json')}, ensure_ascii=False), flush=True)
        if args.print_token:
            print(flush=True)
            print('=== KOMA 一键连接码（含网关密钥，请勿公开分享）===', flush=True)
            print(token, flush=True)
            print('==================================================', flush=True)
    except BaseException:
        (work / 'node.json').unlink(missing_ok=True)
        (work / 'node.token').unlink(missing_ok=True)
        for process in reversed(children):
            if process is not None:
                stop_process(process)
        raise


if __name__ == '__main__':
    main()
