"""Prepare one GPU runtime and report directly to its Cloudflare controller.

Invoked in a background process by the Colab Jupyter bootstrap, or as the sole
code cell of a private Kaggle notebook. No external Python panel is required.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.request

CONFIG = json.loads(Path(sys.argv[1]).read_text()) if __name__ == '__main__' else {}
PROCESSES = []


class ModelDatasetAccessError(RuntimeError):
    pass


def stop_processes(timeout=10):
    """结束本次部署启动的服务（ComfyUI、网关、隧道）。

    它们都用 start_new_session=True 启动，各自是独立进程组的组长；只结束组长会留下
    它派生的子进程，所以按进程组发信号：先 SIGTERM 让服务自行收尾，超时后 SIGKILL。
    只处理本进程登记在 PROCESSES 里、发信号时仍在运行的进程，不碰其他进程。
    """
    live = []
    for process in list(PROCESSES):
        if process.poll() is not None:
            continue
        try:
            os.killpg(process.pid, signal.SIGTERM)
            live.append(process)
        except OSError:
            pass
    deadline = time.monotonic() + timeout
    for process in live:
        try:
            process.wait(max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            pass
    for process in live:
        try:
            os.killpg(process.pid, signal.SIGKILL)   # 清掉组内残留的子进程
        except OSError:
            pass


def exit_runtime(code=0, _exit=os._exit):
    """守护线程决定退出时调用：先结束子服务再退出，避免网关 / ComfyUI / 隧道在
    os._exit 之后继续占用 GPU 或对外暴露。"""
    try:
        stop_processes()
    finally:
        _exit(code)


def request_json(url, body=None, headers=None, timeout=20):
    request = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None,
                                    headers={'Content-Type': 'application/json', 'User-Agent': 'Mozilla/5.0', **(headers or {})})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


def report(phase, detail, **values):
    body = {'request_id': CONFIG['request_id'], 'phase': phase, 'detail': detail, **values}
    for _ in range(3):
        try:
            return request_json(CONFIG['control_url'] + '/api/runtime-report', body,
                                {'Authorization': 'Bearer ' + CONFIG['gateway_key']})
        except Exception:
            time.sleep(2)
    raise RuntimeError('Cloudflare runtime report unavailable')


def start(name, command, directory, work, env, health):
    with (work / (name + '.log')).open('ab') as log:
        process = subprocess.Popen(command, cwd=directory, env=env, stdout=log,
                                   stderr=subprocess.STDOUT, start_new_session=True)
    PROCESSES.append(process)
    process._koma_service = name
    (work / (name + '.pid')).write_text(str(process.pid))
    for _ in range(120):
        if process.poll() is not None:
            raise RuntimeError(name + ' exited')
        try:
            info = request_json(health, timeout=3)
            # ComfyUI's /system_stats has devices and system, but no status.
            if name == 'comfy' and isinstance(info.get('devices'), list) and info['devices']:
                return process
            if name != 'comfy' and info.get('status') in {'ok', 'ready'}:
                return process
        except Exception:
            pass
        time.sleep(2)
    raise RuntimeError(name + ' health timeout')


def download(url, destination):
    if destination.is_file() and destination.stat().st_size > 1024:
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + '.part')
    urllib.request.urlretrieve(url, temporary)
    if temporary.stat().st_size <= 1024:
        raise RuntimeError('Downloaded model is empty')
    temporary.replace(destination)


def kaggle_models(root, comfy):
    sys.path.insert(0, str(root))
    from koma_power import locate_model_dataset
    dataset = CONFIG['model_dataset'].split('/')[-1]
    models = locate_model_dataset('/kaggle/input', dataset)
    manifest = json.loads((root / 'colab/model-manifest.json').read_text())
    candidates = [path for path in models.rglob('*.safetensors') if path.is_file()]
    for index, entry in enumerate(manifest):
        matches = [path for path in candidates if path.stat().st_size == entry['bytes']]
        if len(matches) != 1:
            raise RuntimeError('Required dataset model missing or ambiguous')
        source = matches[0]
        digest = hashlib.sha256()
        with source.open('rb') as stream:
            for block in iter(lambda: stream.read(16 * 1024 * 1024), b''):
                digest.update(block)
        if digest.hexdigest() != entry['sha256']:
            raise RuntimeError('Dataset model checksum mismatch')
        destination = comfy / 'models' / entry['path']
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not destination.exists():
            destination.symlink_to(source)
        if entry['path'].startswith('loras/'):
            alias = comfy / 'models/loras/moss' / destination.name
            alias.parent.mkdir(parents=True, exist_ok=True)
            if not alias.exists():
                alias.symlink_to(source)
        report('deploying', 'verifying_models', verified_models=index + 1, model_count=len(manifest))


def setup_runtime(root, work):
    public_models = CONFIG.get('setup_mode') == 'huggingface'
    if not public_models:
        credentials = Path.home() / '.kaggle/kaggle.json'
        credentials.parent.mkdir(parents=True, exist_ok=True)
        credentials.write_text(json.dumps(CONFIG['kaggle_credentials']))
        credentials.chmod(0o600)
    env = dict(os.environ, KOMA_NOTEBOOK_WORK=str(work), KOMA_COLAB_MODEL_DATASET=CONFIG['model_dataset'],
               KOMA_MODEL_SOURCE='huggingface' if public_models else 'kaggle',
               KOMA_DEPLOY_PROFILE='image-lite' if public_models else 'hybrid')
    result = subprocess.run([sys.executable, '-u', str(root / 'colab/runtime_setup.py')], env=env)
    if result.returncode:
        state_path = work / 'setup-state.json'
        state = json.loads(state_path.read_text()) if state_path.exists() else {}
        if not public_models and re.search(r'HTTP (401|403|404)', state.get('error', '')):
            raise ModelDatasetAccessError('Model dataset inaccessible')
        raise RuntimeError('Environment or models setup failed')


def run():
    # Use the verified request profile for this controller's bot-filter rules.
    # The original VPS/notebook guard keeps its default profile outside this run.
    os.environ['KOMA_HTTP_USER_AGENT'] = 'Mozilla/5.0'
    root = Path(__file__).resolve().parents[2]
    work = Path('/content/koma-runtime' if CONFIG['provider'] == 'colab' else '/kaggle/working/koma-runtime')
    work.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(root))
    from koma_power import start_lifecycle_guard, fetch_policy, gateway_activity
    # Install a control-only startup watchdog before pip/download operations.
    # It gives the DO a second shutdown path if setup blocks or an HTTP request dies.
    cancelled = threading.Event()
    started = time.monotonic()

    def startup_guard():
        last_control = time.monotonic()
        while not cancelled.wait(5):
            try:
                policy = fetch_policy(CONFIG['control_url'], CONFIG['kernel'], CONFIG['gateway_key'])
                last_control = time.monotonic()
                if policy['desired'] == 'off':
                    exit_runtime(0)
            except Exception:
                pass
            if time.monotonic() - last_control > 120 or time.monotonic() - started > CONFIG['policy']['startup_minutes'] * 60:
                exit_runtime(0)
    threading.Thread(target=startup_guard, daemon=True).start()
    report('deploying', 'installing_environment')
    public_models = CONFIG.get('setup_mode') == 'huggingface'
    comfy = work / 'ComfyUI'
    if public_models or (CONFIG['provider'] == 'colab' and CONFIG.get('setup_mode') != 'workflow'):
        setup_runtime(root, work)
    else:
        if not (comfy / 'main.py').is_file():
            subprocess.run(['git', 'clone', '--depth', '1', 'https://github.com/comfyanonymous/ComfyUI.git', str(comfy)], check=True)
        subprocess.run([sys.executable, '-m', 'pip', 'install', '-r', str(comfy / 'requirements.txt'), '-r', str(root / 'requirements.txt')], check=True)
        if CONFIG.get('setup_mode') != 'workflow':
            report('deploying', 'verifying_models')
            kaggle_models(root, comfy)
    import torch
    if not torch.cuda.is_available():
        raise RuntimeError('Allocated runtime has no CUDA GPU')
    if CONFIG.get('setup_mode') not in {'workflow', 'huggingface'}:
        download('https://huggingface.co/axiomofmind/Moss-image-anime-lora/resolve/main/MOSS-Image-Anime-LoRA-ComfyUI.safetensors',
                 comfy / 'models/loras/MOSS-Image-Anime-LoRA-ComfyUI.safetensors')
        download('https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.1/RealESRGAN_x2plus.pth',
                 comfy / 'models/upscale_models/RealESRGAN_x2plus.pth')
    from koma_cleanup_guard import apply_easy_cleanup_guard
    apply_easy_cleanup_guard(comfy)
    env = dict(os.environ, PYTHONUNBUFFERED='1', PYTHONPATH=str(root),
               COMFY_URL='http://127.0.0.1:8188', KOMA_COMFY_ROOT=str(comfy),
               KOMA_COMFY_PID_FILE=str(work / 'comfy.pid'), KOMA_COMFY_LOG=str(work / 'comfy.log'),
               KOMA_CLEANUP_RAM_GUARD='1', KOMA_UNET='Moss-大师pornmasterMoss_v1_int8_convrot.safetensors',
               KOMA_CLIP='qwen3.5_9b_int8_convrot.safetensors', KOMA_VAE='flux2-vae_small.safetensors',
               KOMA_LORA='MOSS-Image-Anime-LoRA-ComfyUI.safetensors', KOMA_TURBO_LORA='MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors',
               KOMA_UPSCALE_MODEL='RealESRGAN_x2plus.pth', KOMA_UPSCALE='1', KOMA_DEFAULT_STEPS='8',
               KOMA_DEFAULT_CFG='1', KOMA_SAMPLER='euler', KOMA_SCHEDULER='simple', KOMA_TIMEOUT='1800',
               KOMA_API_KEY=CONFIG['gateway_key'], KOMA_KERNEL=CONFIG['kernel'], KOMA_INSTANCE_ID=CONFIG['instance'],
               KOMA_OUT_DIR=str(work / 'api_out'), KOMA_WF_DIR=str(work / 'workflows'),
               KOMA_STOP_FILE=str(work / 'STOP'), KOMA_EDGE_JOBS_DIR=str(work / 'jobs'))
    if public_models:
        env.update(KOMA_UNET='moss_image_sft_int8_convrot.safetensors', KOMA_LORA='', KOMA_UPSCALE='0')
    report('deploying', 'starting_engine')
    start('comfy', [sys.executable, 'main.py', '--listen', '127.0.0.1', '--port', '8188',
                   '--disable-dynamic-vram', '--disable-async-offload', '--dont-print-server'], comfy, work, env,
          'http://127.0.0.1:8188/system_stats')
    # Load the optional jobs module without changing the VPS gateway's behavior.
    gateway_code = "import importlib.util, koma_api; s=importlib.util.spec_from_file_location('koma_edge_jobs'," + repr(str(root / 'cloudflare/runtime-bootstrap/jobs.py')) + "); m=importlib.util.module_from_spec(s); s.loader.exec_module(m); m.attach_jobs(koma_api); import uvicorn; uvicorn.run(koma_api.app,host='127.0.0.1',port=8000,log_level='warning')"
    start('gateway', [sys.executable, '-c', gateway_code], root, work, env, 'http://127.0.0.1:8000/health')
    if CONFIG.get('workflow_bundle'):
        report('deploying', 'installing_workflow')
        body = {'workflow': CONFIG['workflow_bundle'], 'credentials': CONFIG.get('download_credentials') or {}}
        headers = {'Authorization': 'Bearer ' + CONFIG['gateway_key']}
        request_json('http://127.0.0.1:8000/workflow/install', body, headers)
        for _ in range(CONFIG['policy']['startup_minutes'] * 12):
            status = request_json('http://127.0.0.1:8000/workflow/install', headers=headers)
            if status.get('state') == 'ready':
                break
            if status.get('state') in {'needs_input', 'error', 'interrupted'}:
                report('deploying', 'workflow_needs_input')
                # Leave the initialized engine online for the user to provide
                # missing model sources from the UI. Generation still verifies
                # D1's selected workflow and refuses missing dependencies.
                break
            time.sleep(5)
    # Lifecycle guard runs for the full session and never relies on an open browser.
    cancelled.set()
    start_lifecycle_guard(CONFIG['control_url'], CONFIG['kernel'], CONFIG['gateway_key'], 'http://127.0.0.1:8000',
                          exit_process=exit_runtime)
    binary = work / 'cloudflared'
    if not binary.exists():
        urllib.request.urlretrieve('https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64', binary)
        binary.chmod(0o700)
    with (work / 'tunnel.log').open('wb') as log:
        process = subprocess.Popen([str(binary), 'tunnel', '--url', 'http://127.0.0.1:8000', '--no-autoupdate', '--protocol', 'http2'],
                                   stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    PROCESSES.append(process)
    for _ in range(120):
        match = re.search(r'https://[a-z0-9-]+\.trycloudflare\.com', (work / 'tunnel.log').read_text(errors='replace'))
        if match:
            report('ready', 'gateway_ready', url=match.group(), instance=CONFIG['instance'])
            break
        if process.poll() is not None:
            raise RuntimeError('Tunnel exited before readiness')
        time.sleep(1)
    else:
        raise RuntimeError('Tunnel startup timed out')
    while True:
        if (work / 'STOP').exists():
            activity = gateway_activity('http://127.0.0.1:8000', CONFIG['gateway_key'])
            if activity.get('pending', 1) == 0:
                return
        if any(getattr(process, '_koma_service', '') != 'comfy' and process.poll() is not None for process in PROCESSES):
            raise RuntimeError('GPU service exited unexpectedly')
        time.sleep(5)


if __name__ == '__main__':
    try:
        run()
    except BaseException as error:
        try:
            report('error', 'runtime_setup_failed', error_type=type(error).__name__)
        except Exception:
            pass
        raise
    finally:
        stop_processes()
