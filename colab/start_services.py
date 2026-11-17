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
from moss_cleanup_guard import apply_easy_cleanup_guard
WORK = Path('/content/moss-runtime')
COMFY = WORK / 'ComfyUI'
KERNEL = 'colab:moss-colab'
NOTEBOOK = os.environ.get('MOSS_COLAB_NOTEBOOK_URL', '')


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


def start(name, command, cwd, env, health_url):
    if healthy(health_url):
        print(name, 'already running', flush=True)
        return
    log_path = WORK / (name + '.log')
    with log_path.open('ab') as log:
        process = subprocess.Popen(command, cwd=cwd, env=env, stdout=log,
                                   stderr=subprocess.STDOUT, start_new_session=True)
    (WORK / (name + '.pid')).write_text(str(process.pid))
    for attempt in range(90):
        if healthy(health_url):
            print(name, 'ready', flush=True)
            return
        if process.poll() is not None:
            print(log_path.read_text(errors='replace')[-5000:], flush=True)
            raise RuntimeError(name + ' exited before becoming ready')
        if attempt % 5 == 0:
            print('Waiting for', name, flush=True)
        time.sleep(2)
    raise RuntimeError(name + ' startup timed out; see ' + str(log_path))


def main():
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
    download('https://huggingface.co/axiomofmind/Moss-image-anime-lora/resolve/main/'
             'MOSS-Image-Anime-LoRA-ComfyUI.safetensors',
             COMFY / 'models/loras/MOSS-Image-Anime-LoRA-ComfyUI.safetensors')
    download('https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.1/RealESRGAN_x2plus.pth',
             COMFY / 'models/upscale_models/RealESRGAN_x2plus.pth')
    env = dict(os.environ, PYTHONUNBUFFERED='1', PYTHONPATH=str(ROOT))
    apply_easy_cleanup_guard(COMFY)
    start('comfy', [sys.executable, 'main.py', '--listen', '127.0.0.1', '--port', '8188',
                   '--disable-dynamic-vram', '--disable-async-offload', '--dont-print-server'],
          COMFY, env, 'http://127.0.0.1:8188/system_stats')
    env.update(COMFY_URL='http://127.0.0.1:8188',
               MOSS_COMFY_ROOT=str(COMFY), MOSS_COMFY_PID_FILE=str(WORK / 'comfy.pid'),
               MOSS_COMFY_LOG=str(WORK / 'comfy.log'),
               MOSS_CLEANUP_RAM_GUARD='1',
               MOSS_UNET='Moss-大师pornmasterMoss_v1_int8_convrot.safetensors',
               MOSS_CLIP=os.environ.get('MOSS_COLAB_CLIP', 'qwen3.5_9b_int8_convrot.safetensors'),
               MOSS_VAE='flux2-vae_small.safetensors',
               MOSS_LORA='MOSS-Image-Anime-LoRA-ComfyUI.safetensors',
               MOSS_TURBO_LORA='MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors',
               MOSS_UPSCALE_MODEL='RealESRGAN_x2plus.pth', MOSS_UPSCALE='1',
               MOSS_DEFAULT_STEPS='8', MOSS_DEFAULT_CFG='1.0', MOSS_SAMPLER='euler',
               MOSS_SCHEDULER='simple', MOSS_API_KEY=access['api_key'], MOSS_KERNEL=KERNEL,
               MOSS_OUT_DIR=str(WORK / 'api_out'), MOSS_WF_DIR=str(WORK / 'workflows'),
               MOSS_TIMEOUT='1800')
    start('gateway', [sys.executable, '-m', 'uvicorn', 'moss_api:app', '--host', '127.0.0.1',
                     '--port', '8000', '--log-level', 'warning'], ROOT, env,
          'http://127.0.0.1:8000/health')
    env.update(MOSS_GATEWAY_KEY=access['api_key'], MOSS_PANEL_PASSWORD=access['password'],
               MOSS_SECRET=access['session_secret'], MOSS_FORCE_URL='http://127.0.0.1:8000',
               MOSS_RUNTIME_PROVIDER='colab', MOSS_RUNTIME_URL=NOTEBOOK,
               MOSS_WORKFLOW_LIBRARY=str(WORK / 'panel/library.json'),
               MOSS_POWER_STATE_FILE=str(WORK / 'panel/power.json'))
    start('panel', [sys.executable, '-m', 'uvicorn', 'panel.panel:app', '--host', '0.0.0.0',
                   '--port', '8081', '--log-level', 'warning'], ROOT, env,
          'http://127.0.0.1:8081/healthz')
    print(json.dumps({'status': 'ready', 'panel_port': 8081, 'api_port': 8000,
                      'access_file': str(access_path), 'runtime_provider': 'colab'}), flush=True)


if __name__ == '__main__':
    main()
