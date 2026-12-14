"""Provision and verify a self-hosted MiniMax H3 FL2VA video node on AMD ROCm."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import importlib.metadata
import json
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import subprocess
import sys
import sysconfig
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from colab.start_services import start, stop_process
from colab.start_tunnel import start_tunnel
from download_utils import _complete, download, download_ranges
from koma_security import verify_identity
from notebooks.bootstrap import _managed_service_running, _publish_connection, access_for, detect_backend, private_json
from notebooks.llm_presets import panel_env_for, pick_free_port, startup_lock
from panel.video_constraints import validate_video_request
from video_support import controlled_path
from workflow_support import normalize_workflow

NAME = 'minimax-h3-t2v'
DEFAULT_WORK = Path('/workspace/koma-h3')
MANIFEST = ROOT / 'workflows' / (NAME + '.manifest.json')
WORKFLOW = ROOT / 'workflows' / (NAME + '.json')
COMMIT = '2f35f4a08176d993cded35dac3332be4f7287f41'
COMFY_SHA = '778ac40b10a194dcfc0da3b7e7616aaa5b9149b82eb41703c4456471d2ab7367'
COMFY_BYTES = 12382656
GATEWAY = 'http://127.0.0.1:8000'
SMOKE = dict(job_type='video', profile='minimax-h3', mode='t2v', wf=NAME, width=256, height=256,
             frames=22, fps=24, steps=2, seed=1, prompt='A red sailboat glides across a quiet lake. Gentle waves lap.')


def load_template(template_file=None):
    """Only generation settings are portable. Code, model URLs and hashes remain pinned."""
    manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
    bundle = normalize_workflow(json.loads(WORKFLOW.read_text(encoding='utf-8')))
    if (manifest['id'] != NAME or manifest['derived_from']['comfyui_commit'] != COMMIT
            or manifest['schema'] != 'koma-video-template/v1'):
        raise ValueError('H3 模板或 ComfyUI 版本不匹配')
    models = manifest['model_profiles']['int8_convrot_candidate']['files']
    if bundle['sources']['models'] != {f"{m['folder']}/{m['filename']}": m['url'] for m in models}:
        raise ValueError('H3 权重清单与工作流不一致')
    defaults = dict(manifest['default_parameters'])
    if template_file:
        path = Path(template_file)
        if path.stat().st_size > 128 * 1024:
            raise ValueError('H3 参数文件过大')
        config = json.loads(path.read_text(encoding='utf-8-sig'))
        settings = config.get('settings') if isinstance(config, dict) else None
        if (not isinstance(settings, dict) or set(config) != {'format', 'version', 'settings'}
                or config['format'] != 'koma-video-config' or type(config['version']) is not int
                or config['version'] != 1 or settings.get('mode') != 't2v'
                or set(settings) != {'mode', 'profile', 'width', 'height', 'frames', 'fps', 'steps'}):
            raise ValueError('请使用网页导出的 H3 文生视频参数 JSON')
        defaults.update(settings)
    request = {key: defaults[key] for key in ('profile', 'width', 'height', 'frames', 'fps')}
    if (defaults['profile'] != 'minimax-h3' or not validate_video_request({'job_type': 'video', **request})['ok']
            or defaults['frames'] > 3600 or type(defaults['steps']) is not int or not 1 <= defaults['steps'] <= 150):
        raise ValueError('H3 参数不符合文生视频约束')
    graph = bundle['workflow']
    graph['5']['inputs'].update(width=int(defaults['width']), height=int(defaults['height']), length=int(defaults['frames']))
    graph['7']['inputs']['steps'] = defaults['steps']
    graph['13']['inputs']['fps'] = defaults['fps']
    graph['8']['inputs']['noise_seed'] = defaults['seed']
    return bundle, models


def _weight_stamp(path, sha):
    info = path.stat()
    return [sha, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def prepare_weights(work, models, connections):
    # Reuse prior SHA256 checks only for unchanged files in this private workspace.
    record = work / 'h3-weights.json'
    try:
        checks = json.loads(record.read_text(encoding='utf-8'))
        if not isinstance(checks, dict):
            checks = {}
    except (OSError, ValueError):
        checks = {}
    with ThreadPoolExecutor(max_workers=connections) as pool:
        for model in models:
            dest = work / 'models' / model['folder'] / model['filename']
            if dest.resolve() != dest or not dest.is_relative_to(work / 'models'):
                raise ValueError('模型缓存目录不安全')
            size, sha = model['bytes'], model['sha256']
            key = dest.relative_to(work).as_posix()
            if dest.exists():
                stamp = _weight_stamp(dest, sha)
                if dest.is_file() and stamp[3] == size and checks.get(key) == stamp:
                    print('复用已校验权重', dest.name, flush=True)
                    continue
                if not _complete(dest, size, sha) or stamp != _weight_stamp(dest, sha):
                    raise ValueError(f'已有同名权重校验失败，保留原文件 {dest.name}')
                checks[key] = stamp
                private_json(record, checks)
                print('已校验缓存', dest.name, flush=True)
                continue
            print('下载', dest.name, flush=True)
            url = model['url']
            mirror = url.replace('https://huggingface.co/', 'https://hf-mirror.com/')
            for attempt in range(6):
                try:
                    download_ranges((mirror, url)[attempt % 2], dest, size, sha, pool,
                                    lambda **stats: print(json.dumps(stats), flush=True))
                    break
                except Exception as error:
                    if attempt == 5:
                        raise
                    print(f'{dest.name} 下载重试 {attempt+1} ({type(error).__name__})', flush=True)
                    time.sleep(3)
            # download_ranges verifies the digest before publishing its .part file.
            checks[key] = _weight_stamp(dest, sha)
            private_json(record, checks)


def prepare_comfy(work):
    archive = work / 'comfy.zip'
    if not _complete(archive, COMFY_BYTES, COMFY_SHA):
        if archive.exists() or archive.is_symlink():
            raise ValueError('现有 comfy.zip 与固定版本不符，已保留')
        download(f'https://codeload.github.com/Comfy-Org/ComfyUI/zip/{COMMIT}', archive, COMFY_BYTES, COMFY_SHA)
    source = work / 'ComfyUI'
    prefix = f'ComfyUI-{COMMIT}/'
    with zipfile.ZipFile(archive) as package:
        if not source.exists():
            # The digest above pins this entire archive. Publish only a complete checkout.
            with tempfile.TemporaryDirectory(dir=work) as temp:
                package.extractall(temp)
                (Path(temp) / prefix).rename(source)
        else:
            if not source.resolve().is_relative_to(work):
                raise ValueError('ComfyUI 目录指向工作区外')
            for name in package.namelist():
                if name.endswith(('.py', '/requirements.txt')):
                    path = source / name.removeprefix(prefix)
                    if not path.is_file() or path.read_bytes() != package.read(name):
                        raise ValueError(f'已保留原 ComfyUI，源码与固定版本不符 {path.name}')
    return source


def prepare_environment(work):
    source = prepare_comfy(work)
    venv = work / 'venv'
    python = venv / 'bin/python'
    if not python.is_file():
        subprocess.run([sys.executable, '-m', 'venv', '--system-site-packages', str(venv)], check=True)
    packages = venv / 'lib' / f'python{sys.version_info.major}.{sys.version_info.minor}' / 'site-packages'
    # A child venv sees system packages but not the ROCm wheels in /opt/venv.
    (packages / 'koma-host.pth').write_text(sysconfig.get_path('purelib') + '\n', encoding='utf-8')
    pins = [name + '==' + importlib.metadata.version(name) for name in ('torch', 'torchvision', 'torchaudio')]
    constraints = work / 'torch-constraints.txt'
    constraints.write_text('\n'.join(pins) + '\n', encoding='utf-8')
    filtered = work / 'comfy-requirements.txt'
    lines = (source / 'requirements.txt').read_text(encoding='utf-8').splitlines()
    filtered.write_text('\n'.join(line for line in lines if not line.startswith('comfyui-workflow-templates')) + '\n',
                        encoding='utf-8')
    command = [str(python), '-m', 'pip', 'install', '-c', str(constraints), '-r', str(filtered),
               '-r', str(ROOT / 'requirements.txt')]
    subprocess.run(command, check=True, stdout=sys.stderr)
    subprocess.run([str(python), '-c', 'import av, torch, torchvision, torchaudio, fastapi; '
                    'from pydantic import model_validator; '
                    'assert torch.version.hip and torch.cuda.is_available(), "ROCm unavailable"'], check=True)
    return python


def install_workflow(work, bundle, panel):
    path = work / 'workflows' / WORKFLOW.name
    path.parent.mkdir(exist_ok=True)
    if path.exists() and normalize_workflow(json.loads(path.read_text(encoding='utf-8'))) != bundle:
        raise ValueError('工作区内已有不同的同名 H3 工作流，请为新参数选择独立工作目录')
    if panel:
        library = work / 'panel-data/library.json'
        library.parent.mkdir(exist_ok=True)
        data = (json.loads(library.read_text(encoding='utf-8')) if library.exists() else
                {'version': 1, 'revision': 0, 'active': None, 'workflows': {}})
        if NAME in data['workflows']:
            if normalize_workflow(data['workflows'][NAME]) != bundle:
                raise ValueError('面板库已有不同的同名 H3 工作流，已保留')
        else:
            data['workflows'][NAME] = bundle
            data['revision'] += 1
            private_json(library, data)
    if not path.exists():
        private_json(path, bundle)


def inspect_clip(path):
    """Decode the short sample with the same PyAV install as ComfyUI."""
    import av
    with av.open(str(path)) as container:
        if not container.streams.video or not container.streams.audio:
            raise ValueError('H3 自检成片缺少画面或音轨')
        video, audio = container.streams.video[0], container.streams.audio[0]
        frames = samples = 0
        for frame in container.decode(video=0, audio=0):
            if isinstance(frame, av.VideoFrame):
                frames += 1
            elif isinstance(frame, av.AudioFrame):
                samples += frame.samples
        width, height = video.codec_context.width, video.codec_context.height
        if ((width, height, frames, video.average_rate) !=
                (SMOKE['width'], SMOKE['height'], SMOKE['frames'], SMOKE['fps']) or not samples):
            raise ValueError('H3 自检成片尺寸、帧数、帧率或音频采样不符合预期')
        return dict(width=width, height=height, frames=frames, fps=float(video.average_rate),
                    video_codec=video.codec_context.name, audio_codec=audio.codec_context.name, audio_samples=samples)


def smoke_test(work, python, key):
    started = time.monotonic()
    request = urllib.request.Request(GATEWAY + '/media/generate', data=json.dumps(SMOKE).encode(),
                                     headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + key})
    with urllib.request.urlopen(request, timeout=3700) as response:
        item, = json.load(response)['images']
    path = controlled_path(work / 'api_out', item['name'])
    probe = subprocess.check_output([str(python), '-c', 'import sys, json; from notebooks.amd_h3 import inspect_clip; '
                                     'print(json.dumps(inspect_clip(sys.argv[1])))', str(path)], cwd=ROOT)
    return {**json.loads(probe), 'name': path.name, 'steps': SMOKE['steps'],
            'seconds': round(time.monotonic() - started, 3)}


class TunnelUnavailable(RuntimeError):
    """The cloud host could not reach its own public identity endpoint."""


def check_gateway(url, key, instance=None):
    """Require a matching identity before forwarding any bearer token across the tunnel."""
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    challenge = secrets.token_hex(16)
    try:
        with opener.open(url + '/identity?challenge=' + challenge, timeout=5 if instance else 15) as response:
            proof = json.loads(response.read(8192))
    except urllib.error.HTTPError as error:
        if instance and error.code in (500, 502, 503, 504):
            raise TunnelUnavailable() from error
        raise
    except OSError as error:
        if instance and not isinstance(getattr(error, 'reason', error), ssl.SSLError):
            raise TunnelUnavailable() from error
        raise
    if not verify_identity(proof, challenge, 'amd:gpu', key, instance):
        raise RuntimeError('AMD 网关身份校验失败')
    endpoint = url + '/media/capabilities'
    try:
        with opener.open(endpoint, timeout=20):
            raise RuntimeError('网关未拒绝匿名媒体请求')
    except urllib.error.HTTPError as error:
        if error.code not in (401, 403):
            raise
    request = urllib.request.Request(endpoint, headers={'Authorization': 'Bearer ' + key})
    with opener.open(request, timeout=40) as response:
        items = json.load(response)['media_workflows']
    if not any(item['name'] == NAME and item['ready'] is True and 't2v' in item['modes']
               and 'minimax-h3' in item['profiles'] for item in items):
        raise RuntimeError('H3 工作流未就绪，请检查权重、ComfyUI 节点及 FFmpeg')
    return proof['instance']


def verify_tunnel(work, key, instance):
    url = json.loads((work / 'tunnel.json').read_text(encoding='utf-8'))['url']
    if not re.fullmatch(r'https://[a-z0-9][a-z0-9.-]*\.(radeon\.firstdg\.ai|trycloudflare\.com)', url):
        raise ValueError('平台返回的公网隧道地址无效')
    for attempt in range(2):
        try:
            check_gateway(url, key, instance)
            return url, True
        except TunnelUnavailable:
            if attempt == 0:
                time.sleep(1)
    print('云端无法回连公网网关，待本机连接器验证实例身份和访问权限。', flush=True)
    return url, False


def service_ports(work, panel):
    ports = [(8000, 'gateway', GATEWAY + '/health')]
    if panel:
        ports.append((8081, 'panel', 'http://127.0.0.1:8081/healthz'))
    reused = set()
    for port, name, url in ports:
        with socket.socket() as probe:
            if probe.connect_ex(('127.0.0.1', port)) == 0:
                if not _managed_service_running(work, name, url):
                    raise RuntimeError(f'端口 {port} 已有其他服务，请先核对原工作区')
                reused.add(name)
    saved = work / 'comfy.port'
    port = int(saved.read_text()) if saved.exists() else 8188
    if not 8188 <= port < 8218:
        raise ValueError('ComfyUI 端口记录无效')
    if _managed_service_running(work, 'comfy', f'http://127.0.0.1:{port}/system_stats'):
        reused.add('comfy')
    elif 'gateway' in reused:
        raise RuntimeError('原网关仍在运行，无法确认对应的 ComfyUI')
    else:
        port = pick_free_port(8188)
        saved.write_text(str(port), encoding='ascii')
    return port, reused


def launch(args, hardware):
    work = args.work
    bundle, models = load_template(args.template_file)
    port, reused = service_ports(work, args.panel)
    install_workflow(work, bundle, args.panel)
    python = work / 'venv/bin/python'
    with ThreadPoolExecutor(max_workers=1) as pool:
        setup = pool.submit(prepare_environment, work) if not reused else None
        prepare_weights(work, models, args.download_connections)
        if setup:
            python = setup.result()
    if not python.is_file():
        raise RuntimeError('工作区缺少已启动服务的虚拟环境')
    key = access_for(work)['api_key']
    comfy_url = f'http://127.0.0.1:{port}'
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONUNBUFFERED='1', KOMA_NOTEBOOK_WORK=str(work),
               KOMA_DEPLOY_PROFILE='video', KOMA_LLM_ONLY='0', KOMA_DOWNLOAD_CONNECTIONS=str(args.download_connections),
               COMFY_URL=comfy_url, COMFY_URLS=comfy_url, KOMA_COMFY_ROOT=str(work / 'ComfyUI'),
               KOMA_COMFY_PID_FILE=str(work / 'comfy.pid'), KOMA_COMFY_LOG=str(work / 'comfy.log'),
               KOMA_OUT_DIR=str(work / 'api_out'), KOMA_WF_DIR=str(work / 'workflows'),
               KOMA_MODEL_CACHE=str(work / 'model-cache'), KOMA_EDGE_JOBS_DIR=str(work / 'jobs'),
               KOMA_KERNEL='amd:gpu', KOMA_ENABLE_JOBS='1', KOMA_TIMEOUT='3600')
    children = []
    try:
        if 'comfy' not in reused:
            command = [str(python), 'main.py', '--listen', '127.0.0.1', '--port', str(port), '--base-directory', str(work),
                       '--database-url', 'sqlite:///' + str(work / 'comfy.db'), '--disable-all-custom-nodes',
                       '--disable-api-nodes', '--use-pytorch-cross-attention', '--preview-method', 'none', '--reserve-vram', '4']
            if args.lowvram:
                command.append('--lowvram')
            children.append(start('comfy', command, work / 'ComfyUI', env, comfy_url + '/system_stats', work=work))
        env['KOMA_API_KEY'] = key
        if 'gateway' not in reused:
            children.append(start('gateway', [str(python), '-m', 'uvicorn', 'koma_api:app', '--host', '127.0.0.1',
                                              '--port', '8000'], ROOT, env, GATEWAY + '/health', work=work))
        instance = check_gateway(GATEWAY, key)
        smoke = None
        if not args.no_smoke:
            print('正在生成并解码 H3 音视频自检短片…', flush=True)
            smoke = smoke_test(work, python, key)
            print(json.dumps(smoke), flush=True)
        if args.panel and 'panel' not in reused:
            panel_env, _ = panel_env_for(work, GATEWAY, key, provider='amd', base_env=env, disable_queue_worker=False)
            panel_env.pop('KOMA_DISABLE_QUEUE_WORKER', None)
            panel_env['KOMA_VIDEO_MODEL'] = 'MiniMax H3 FL2VA'
            panel_env['KOMA_STUDIO_DB'] = str(work / 'panel-data/studio.sqlite3')
            children.append(start('panel', [str(python), '-m', 'uvicorn', 'panel.panel:app', '--host', '127.0.0.1',
                                            '--port', '8081'], ROOT, panel_env, 'http://127.0.0.1:8081/healthz', work=work))
        url, public_verified = GATEWAY, False
        if args.tunnel:
            children.append(start_tunnel(work))
            url, public_verified = verify_tunnel(work, key, instance)
        receipt = dict(name='AMD Radeon Cloud · MiniMax H3 FL2VA', provider='amd', instance_type='gpu', managed=False,
                       url=url, api_key=key, vram_gb=hardware['vram_gb'], capabilities=['video'], max_concurrency=1,
                       enabled=True, instance_id=instance, public_verified=public_verified)
        with _publish_connection(work, receipt) as token:
            private_json(work / 'h3-bootstrap.json', dict(phase='ready', workflow=NAME, hardware=hardware,
                         smoke=smoke, public_verified=public_verified, download_connections=args.download_connections))
            print('部署完成，私有节点文件', work / 'node.json', flush=True)
            return token
    except BaseException:
        for process in reversed(children):
            if process is not None:
                stop_process(process)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--work', type=Path, default=DEFAULT_WORK, help=f'持久工作区，默认 {DEFAULT_WORK}')
    parser.add_argument('--template-file', type=Path, help='网页导出的 H3 文生视频参数 JSON')
    parser.add_argument('--download-connections', type=int, default=128, choices=range(1, 129), metavar='1..128')
    parser.add_argument('--tunnel', action='store_true', help='开启认证网关公网隧道并校验身份')
    parser.add_argument('--print-token', action='store_true', help='输出含密钥的一键连接码，请勿公开分享')
    parser.add_argument('--no-panel', dest='panel', action='store_false', help='跳过云端本地面板')
    parser.add_argument('--no-smoke', action='store_true', help='跳过实际生成自检短片')
    parser.add_argument('--lowvram', action='store_true', help='启用保守显存模式，可能减慢文本编码')
    args = parser.parse_args(argv)
    if sys.platform != 'linux' or sys.version_info < (3, 11):
        parser.error('请使用 AMD Linux 实例的 Python 3.11+ ROCm 内核')
    os.umask(0o077)
    args.work = args.work.expanduser().resolve()
    if not args.tunnel and (args.work / 'tunnel.json').exists():
        parser.error('此目录已有公网隧道记录，复用请加 --tunnel')
    with redirect_stdout(sys.stderr), startup_lock(args.work):
        import torch
        hardware = detect_backend('rocm', torch)
        try:
            token = launch(args, hardware)
        except BaseException as error:
            private_json(args.work / 'h3-bootstrap.json', {'phase': 'failed', 'error': type(error).__name__})
            raise
    if args.print_token:
        print(token, flush=True)


if __name__ == '__main__':
    main()
