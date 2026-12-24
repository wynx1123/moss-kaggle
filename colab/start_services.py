"""Start ComfyUI, the authenticated API, and the web panel in an existing Colab VM."""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
try:
    from .deployment_profile import IMAGE_LITE_HUGGINGFACE_PATHS, IMAGE_LITE_PATHS, deployment_profile, optional_service_assets
except ImportError:
    from colab.deployment_profile import IMAGE_LITE_HUGGINGFACE_PATHS, IMAGE_LITE_PATHS, deployment_profile, optional_service_assets
WORK = Path('/content/koma-runtime')
COMFY = WORK / 'ComfyUI'
KERNEL = 'colab:koma-colab'
NOTEBOOK = os.environ.get('KOMA_COLAB_NOTEBOOK_URL', '')


def download(url, destination):
    if destination.exists() and destination.stat().st_size > 1024:
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    print('Downloading', destination.name, flush=True)
    temporary = destination.with_suffix(destination.suffix + '.part')
    urllib.request.urlretrieve(url, temporary)
    temporary.replace(destination)


def healthy(url):
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            return response.status == 200
    except Exception:
        return False


def stop_process(process):
    """Stop only a process started by this caller, including its Linux children."""
    if process.poll() is not None:
        return
    import signal
    try:
        if os.name == 'posix':
            os.killpg(process.pid, signal.SIGTERM)
        else:
            process.terminate()
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        if os.name == 'posix':
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
        process.wait(timeout=10)
    except ProcessLookupError:
        pass


def start(name, command, cwd, env, health_url, *, work=None):
    if healthy(health_url):
        print(name, 'already running', flush=True)
        return
    work = work or WORK
    log_path = work / (name + '.log')
    with log_path.open('ab') as log:
        process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                   stderr=subprocess.STDOUT, start_new_session=True)
    pid_file = work / (name + '.pid')
    try:
        pid_file.write_text(str(process.pid))
        for attempt in range(90):
            if process.poll() is not None:
                print(log_path.read_text(errors='replace')[-5000:], flush=True)
                raise RuntimeError(name + ' exited before becoming ready')
            if healthy(health_url):
                print(name, 'ready', flush=True)
                return process
            if attempt % 5 == 0:
                print('Waiting for', name, flush=True)
            time.sleep(2)
        raise RuntimeError(name + ' startup timed out; see ' + str(log_path))
    except BaseException:
        stop_process(process)
        if pid_file.exists() and pid_file.read_text() == str(process.pid):
            pid_file.unlink()
        raise


def main():
    profile = deployment_profile()
    state = json.loads((WORK / 'setup-state.json').read_text())
    if state.get('status') != 'ready':
        raise RuntimeError('Environment and model verification must finish before starting services')
    access_path = WORK / 'access.json'
    if not access_path.exists():
        access_path.write_text(json.dumps({'password': secrets.token_urlsafe(18),
                                          'api_key': secrets.token_urlsafe(32),
                                          'session_secret': secrets.token_urlsafe(32)}, indent=2))
        access_path.chmod(0o600)
    access = json.loads(access_path.read_text())
    if profile == 'llm-only':
        try:
            from .start_llm import main as start_llm
        except ImportError:
            from colab.start_llm import main as start_llm
        candidates = [Path(os.environ['KOMA_LLM_CONFIG'])] if os.environ.get('KOMA_LLM_CONFIG') else []
        candidates.extend([WORK / 'llm-config.json', Path('/content/koma-llm-config.json')])
        config = next((path for path in candidates if path.is_file()), None)
        if config is None:
            raise RuntimeError('llm-only deployment requires KOMA_LLM_CONFIG or /content/koma-llm-config.json')
        start_llm(['--config', str(config), '--work', str(WORK)])
        return
    assets = optional_service_assets(profile)
    if 'anime-lora' in assets:
        download('https://huggingface.co/axiomofmind/Moss-image-anime-lora/resolve/main/'
                 'MOSS-Image-Anime-LoRA-ComfyUI.safetensors',
                 COMFY / 'models/loras/MOSS-Image-Anime-LoRA-ComfyUI.safetensors')
    if 'upscale' in assets:
        download('https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.1/RealESRGAN_x2plus.pth',
                 COMFY / 'models/upscale_models/RealESRGAN_x2plus.pth')
    env = dict(os.environ, PYTHONUNBUFFERED='1', PYTHONPATH=str(ROOT))
    env['KOMA_DEPLOY_PROFILE'] = profile
    env['KOMA_LLM_ONLY'] = '0'
    from koma_cleanup_guard import apply_easy_cleanup_guard
    apply_easy_cleanup_guard(COMFY)
    start('comfy', [sys.executable, 'main.py', '--listen', '127.0.0.1', '--port', '8188',
                   '--disable-dynamic-vram', '--disable-async-offload', '--dont-print-server'],
          COMFY, env, 'http://127.0.0.1:8188/system_stats')
    comfy_urls = ['http://127.0.0.1:8188']
    if os.environ.get('KOMA_DUAL_PORT') == '1':
        env2 = dict(env)
        try:
            gpu_out = subprocess.run(['nvidia-smi', '--list-gpus'], capture_output=True, text=True, timeout=4).stdout
            if len([line for line in gpu_out.splitlines() if line.strip()]) >= 2:
                env2['CUDA_VISIBLE_DEVICES'] = '1'
        except (OSError, subprocess.TimeoutExpired):
            pass
        start('comfy2', [sys.executable, 'main.py', '--listen', '127.0.0.1', '--port', '8189',
                         '--disable-dynamic-vram', '--disable-async-offload', '--dont-print-server'],
              COMFY, env2, 'http://127.0.0.1:8189/system_stats')
        comfy_urls.append('http://127.0.0.1:8189')
    model_source = (os.environ.get('KOMA_MODEL_SOURCE') or state.get('source') or 'kaggle').strip().lower()
    paths = IMAGE_LITE_HUGGINGFACE_PATHS if model_source == 'huggingface' else IMAGE_LITE_PATHS
    env.update(COMFY_URL=comfy_urls[0],
               COMFY_URLS=','.join(comfy_urls),
               KOMA_COMFY_ROOT=str(COMFY), KOMA_COMFY_PID_FILE=str(WORK / 'comfy.pid'),
               KOMA_COMFY_LOG=str(WORK / 'comfy.log'),
               KOMA_CLEANUP_RAM_GUARD='1',
               KOMA_UNET=os.environ.get('KOMA_UNET', Path(paths[0]).name),
               KOMA_CLIP=os.environ.get('KOMA_COLAB_CLIP', 'qwen3.5_9b_int8_convrot.safetensors'),
               KOMA_VAE='flux2-vae_small.safetensors',
               KOMA_LORA='MOSS-Image-Anime-LoRA-ComfyUI.safetensors' if 'anime-lora' in assets else '',
               KOMA_TURBO_LORA='MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors',
               KOMA_UPSCALE_MODEL='RealESRGAN_x2plus.pth', KOMA_UPSCALE='1' if 'upscale' in assets else '0',
               KOMA_DEFAULT_STEPS='8', KOMA_DEFAULT_CFG='1.0', KOMA_SAMPLER='euler',
               KOMA_SCHEDULER='simple', KOMA_API_KEY=access['api_key'], KOMA_KERNEL=KERNEL,
               KOMA_OUT_DIR=str(WORK / 'api_out'), KOMA_WF_DIR=str(WORK / 'workflows'),
               KOMA_ENABLE_JOBS='1', KOMA_TIMEOUT='1800')
    start('gateway', [sys.executable, '-m', 'uvicorn', 'koma_api:app', '--host', '127.0.0.1',
                     '--port', '8000', '--log-level', 'warning'], ROOT, env,
          'http://127.0.0.1:8000/health')
    env.update(KOMA_GATEWAY_KEY=access['api_key'], KOMA_PANEL_PASSWORD=access['password'],
               KOMA_SECRET=access['session_secret'], KOMA_FORCE_URL='http://127.0.0.1:8000',
               KOMA_RUNTIME_PROVIDER='colab', KOMA_RUNTIME_URL=NOTEBOOK,
               KOMA_WORKFLOW_LIBRARY=str(WORK / 'panel/library.json'),
               KOMA_POWER_STATE_FILE=str(WORK / 'panel/power.json'))
    start('panel', [sys.executable, '-m', 'uvicorn', 'panel.panel:app', '--host', '0.0.0.0',
                   '--port', '8081', '--log-level', 'warning'], ROOT, env,
          'http://127.0.0.1:8081/healthz')
    print(json.dumps({'status': 'ready', 'deploy_profile': profile, 'panel_port': 8081, 'api_port': 8000,
                      'access_file': str(access_path), 'runtime_provider': 'colab'}), flush=True)


if __name__ == '__main__':
    main()
