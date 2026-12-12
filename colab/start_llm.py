"""Install a pinned CUDA llama-server and start an independent Colab LLM workspace."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
import urllib.request
import shutil

ROOT = Path(__file__).resolve().parents[1]
LLAMA_REVISION = '0a59041a37667478c8dd35f5b37ed264455372ef'


def _runtime_files(directory):
    """Return llama-server and adjacent shared libraries from a build bin."""
    return sorted(path for path in directory.iterdir() if path.is_file()
                  and (path.name == 'llama-server' or path.name.startswith('lib')))


def _runtime_manifest(directory):
    try:
        value = json.loads((directory / '.runtime-files.json').read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError):
        return []
    return value if isinstance(value, list) and all(isinstance(item, str) for item in value) else []


def _cache_is_complete(directory):
    names = _runtime_manifest(directory)
    return bool(names) and 'llama-server' in names and all(
        (directory / name).is_file() and (directory / name).stat().st_size > 0 for name in names)


def _copy_runtime(source, destination, *, require_manifest=True):
    """Copy the executable and its adjacent shared libraries as one runtime."""
    source_manifest = _runtime_manifest(source)
    if require_manifest and not source_manifest:
        return False
    # A fresh build must be scanned again.  The build directory can be reused
    # after switching CPU/CUDA variants or after llama.cpp adds a shared lib.
    names = source_manifest if require_manifest else [path.name for path in _runtime_files(source)]
    if 'llama-server' not in names or not all(
            (source / name).is_file() and (source / name).stat().st_size > 0 for name in names):
        return False
    destination.mkdir(parents=True, exist_ok=True)
    for name in names:
        shutil.copy2(source / name, destination / name)
    (destination / '.runtime-files.json').write_text(
        json.dumps(sorted(names)), encoding='utf-8')
    return _cache_is_complete(destination)


def install(work, *, cpu=False, backend=None, env=None):
    backend = backend or ('cpu' if cpu else 'cuda')
    if backend not in ('cpu', 'cuda', 'rocm'):
        raise ValueError('Unsupported llama.cpp backend')
    run_env = dict(os.environ) if env is None else dict(env)
    source = work / 'llama.cpp'
    executable = source / 'build/bin/llama-server'
    stamp = source / '.koma-revision'
    target_tag = LLAMA_REVISION + '-' + backend
    if executable.is_file() and stamp.is_file() and stamp.read_text() == target_tag:
        return executable
    drive_root = run_env.get('KOMA_DRIVE_ROOT', '').strip()
    if drive_root:
        cached_dir = Path(drive_root) / 'bin' / target_tag
        if _copy_runtime(cached_dir, executable.parent, require_manifest=True):
            executable.chmod(0o755)
            stamp.parent.mkdir(parents=True, exist_ok=True)
            stamp.write_text(target_tag)
            return executable
    run_kwargs = {'check': True} if env is None else {'check': True, 'env': run_env}
    subprocess.run([sys.executable, '-m', 'pip', 'install', 'cmake', 'ninja'], **run_kwargs)
    direct_url = (run_env.get('KOMA_LLAMA_REPO') or '').strip() or 'https://github.com/ggml-org/llama.cpp.git'
    if not (source / '.git').is_dir():
        raw_proxies = run_env.get('KOMA_GITHUB_PROXY', '')
        prefixes = list(dict.fromkeys(p.strip().rstrip('/') for p in raw_proxies.split(',') if p.strip()))
        candidates = [f'{prefix}/{direct_url}' for prefix in prefixes] + [direct_url] if direct_url.startswith('https://github.com/') else [direct_url]
        last_error = None
        for index, repo_url in enumerate(candidates):
            try:
                subprocess.run(['git', 'clone', '--filter=blob:none', '--no-checkout', repo_url, str(source)], **run_kwargs)
                last_error = None
                break
            except subprocess.CalledProcessError as error:
                last_error = error
                if source.exists():
                    shutil.rmtree(source, ignore_errors=True)
                if index + 1 < len(candidates):
                    print(f'llama.cpp mirror clone failed, falling back to {candidates[index + 1]}', flush=True)
        if last_error is not None:
            raise last_error
    try:
        subprocess.run(['git', '-C', str(source), 'fetch', '--depth', '1', 'origin', LLAMA_REVISION], **run_kwargs)
    except subprocess.CalledProcessError:
        subprocess.run(['git', '-C', str(source), 'fetch', '--depth', '1', direct_url, LLAMA_REVISION], **run_kwargs)
    subprocess.run(['git', '-C', str(source), 'checkout', '--detach', LLAMA_REVISION], **run_kwargs)
    subprocess.run(['cmake', '-S', str(source), '-B', str(source / 'build'), '-G', 'Ninja',
                    '-DCMAKE_BUILD_TYPE=Release', '-DGGML_NATIVE=OFF',
                    '-DGGML_CUDA=' + ('ON' if backend == 'cuda' else 'OFF'),
                    '-DGGML_HIP=' + ('ON' if backend == 'rocm' else 'OFF')], **run_kwargs)
    subprocess.run(['cmake', '--build', str(source / 'build'), '--config', 'Release', '--target', 'llama-server', '-j', '2'], **run_kwargs)
    stamp.write_text(target_tag)
    if drive_root:
        try:
            _copy_runtime(executable.parent, Path(drive_root) / 'bin' / target_tag, require_manifest=False)
        except OSError:
            pass
    return executable


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True, help='Private JSON: repo, filename, sha256, size, context_length, gpu_layers')
    parser.add_argument('--work', type=Path, default=Path('/content/koma-llm'))
    parser.add_argument('--cpu', action='store_true')
    args = parser.parse_args(argv)
    config = json.loads(args.config.read_text(encoding='utf-8'))
    args.work.mkdir(parents=True, exist_ok=True)
    executable = install(args.work, cpu=args.cpu)
    subprocess.run([sys.executable, '-m', 'pip', 'install', '-r', str(ROOT / 'requirements.txt')], check=True)
    access = args.work / 'access.json'
    if not access.exists():
        access.write_text(json.dumps({'password': secrets.token_urlsafe(20), 'api_key': secrets.token_urlsafe(32), 'session_secret': secrets.token_urlsafe(32)}))
        access.chmod(0o600)
    keys = json.loads(access.read_text())
    env = dict(os.environ, PYTHONPATH=str(ROOT), KOMA_LLAMA_SERVER=str(executable), KOMA_LLM_ONLY='1',
               KOMA_ENABLE_JOBS='1', KOMA_MODEL_CACHE=str(args.work / 'model-cache'), KOMA_OUT_DIR=str(args.work / 'api_out'),
               KOMA_WF_DIR=str(args.work / 'workflows'), KOMA_API_KEY=keys['api_key'])
    # PIDs are owned here and retained in private state; never adopt a process at an occupied port.
    import socket
    for port in (8000, 8090, 8081):
        with socket.socket() as check:
            if check.connect_ex(('127.0.0.1', port)) == 0:
                raise RuntimeError('Port already occupied; stop the previous workspace before launching')
    log = (args.work / 'gateway.log').open('ab')
    gateway = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'koma_api:app', '--host', '127.0.0.1', '--port', '8000'], cwd=ROOT, env=env, stdout=log, stderr=log, start_new_session=True)
    try:
        for _ in range(120):
            try:
                urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).close()
                break
            except OSError:
                if gateway.poll() is not None:
                    raise RuntimeError('Gateway startup failed; inspect private gateway.log')
                time.sleep(.5)
        else:
            raise RuntimeError('Gateway startup timed out')
        def post(path, data):
            request = urllib.request.Request('http://127.0.0.1:8000' + path, data=json.dumps(data).encode(), headers={'Authorization': 'Bearer ' + keys['api_key'], 'Content-Type': 'application/json'})
            with urllib.request.urlopen(request, timeout=1800) as response:
                return json.load(response)
        post('/llm/config', config)
        post('/llm/start', {})
        env.update(KOMA_GATEWAY_KEY=keys['api_key'], KOMA_PANEL_PASSWORD=keys['password'], KOMA_SECRET=keys['session_secret'],
                   KOMA_FORCE_URL='http://127.0.0.1:8000', KOMA_DATA_DIR=str(args.work / 'panel'), KOMA_RUNTIME_PROVIDER='colab')
        panel = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'panel.panel:app', '--host', '0.0.0.0', '--port', '8081'], cwd=ROOT, env=env, stdout=log, stderr=log, start_new_session=True)
        (args.work / 'pids.json').write_text(json.dumps({'gateway': gateway.pid, 'panel': panel.pid}))
    except BaseException:
        gateway.terminate()
        try: gateway.wait(timeout=20)
        except subprocess.TimeoutExpired: gateway.kill(); gateway.wait()
        raise
    finally:
        log.close()
    print('LLM workspace ready on 8081; credentials are in ' + str(access))


if __name__ == '__main__':
    main()
