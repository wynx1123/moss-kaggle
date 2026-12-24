"""Install a pinned CUDA llama-server and start an independent Colab LLM workspace."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tarfile
import urllib.request
import shutil

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
LLAMA_REVISION = '0a59041a37667478c8dd35f5b37ed264455372ef'
LLAMA_PYPI_PACKAGE = 'llama-cpp-python==0.3.38'
LLAMA_PYPI_TAG = 'pypi-0.3.38-qwen4'


def _patch_qwen4_vocab(source: Path) -> bool:
    vocab = source / 'src/llama-vocab.cpp'
    if not vocab.is_file():
        return False
    text = vocab.read_text(encoding='utf-8', errors='replace')
    if 'tokenizer_pre == "qwen4"' in text:
        return False
    pattern = r'(tokenizer_pre == "qwen35"\)\s*\{\s*pre_type = LLAMA_VOCAB_PRE_TYPE_QWEN35;\s*clean_spaces = false;)'
    replacement = (
        r'\1\n'
        '        } else if (tokenizer_pre == "qwen4") {\n'
        '            pre_type = LLAMA_VOCAB_PRE_TYPE_QWEN35;\n'
        '            ignore_merges = true;\n'
        '            clean_spaces = false;'
    )
    updated, count = re.subn(pattern, replacement, text, count=1)
    if count:
        vocab.write_text(updated, encoding='utf-8')
        return True
    return False


def _extract_pypi_llama_source(work: Path, source: Path, run_kwargs: dict) -> None:
    staging = work / '_llama_pypi_sdist'
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [sys.executable, '-m', 'pip', 'download', '--no-deps', '--no-binary', 'llama-cpp-python',
         '-d', str(staging), LLAMA_PYPI_PACKAGE],
        **run_kwargs,
    )
    archives = sorted(staging.glob('llama_cpp_python-*.tar.gz'))
    if not archives:
        raise RuntimeError(f'未能在 PyPI 源下载到 {LLAMA_PYPI_PACKAGE} 源码包')
    with tarfile.open(archives[0], 'r:gz') as archive:
        archive.extractall(staging)
    vendored = next(staging.glob('llama_cpp_python-*/vendor/llama.cpp'), None)
    if vendored is None or not (vendored / 'CMakeLists.txt').is_file():
        raise RuntimeError(f'{LLAMA_PYPI_PACKAGE} 源码包中缺少 vendor/llama.cpp')
    if source.exists():
        shutil.rmtree(source, ignore_errors=True)
    shutil.move(str(vendored), str(source))
    shutil.rmtree(staging, ignore_errors=True)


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
    use_pypi = (run_env.get('KOMA_LLAMA_SOURCE') or '').strip().lower() == 'pypi'
    source = work / 'llama.cpp'
    executable = source / 'build/bin/llama-server'
    stamp = source / '.koma-revision'
    target_tag = (LLAMA_PYPI_TAG if use_pypi else LLAMA_REVISION) + '-' + backend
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
    if not (shutil.which('cmake') and shutil.which('ninja')):
        subprocess.run([sys.executable, '-m', 'pip', 'install', 'cmake', 'ninja'], **run_kwargs)
    direct_url = (run_env.get('KOMA_LLAMA_REPO') or '').strip() or 'https://github.com/ggml-org/llama.cpp.git'
    if use_pypi:
        if not (source / 'CMakeLists.txt').is_file():
            _extract_pypi_llama_source(work, source, run_kwargs)
    else:
        if not (source / '.git').is_dir():
            raw_proxies = run_env.get('KOMA_GITHUB_PROXY', '')
            prefixes = list(dict.fromkeys(p.strip().rstrip('/') for p in raw_proxies.split(',') if p.strip()))
            candidates = [f'{prefix}/{direct_url}' for prefix in prefixes] + [direct_url] if direct_url.startswith('https://github.com/') else [direct_url]
            last_error = None
            for index, repo_url in enumerate(candidates):
                try:
                    subprocess.run(['git', 'clone', '--filter=blob:none', '--no-checkout', repo_url, str(source)], timeout=60, **run_kwargs)
                    last_error = None
                    break
                except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
                    last_error = error
                    if source.exists():
                        shutil.rmtree(source, ignore_errors=True)
                    if index + 1 < len(candidates):
                        print(f'llama.cpp mirror clone failed, falling back to {candidates[index + 1]}', flush=True)
            if last_error is not None:
                print('llama.cpp git clone failed, falling back to PyPI sdist source...', flush=True)
                _extract_pypi_llama_source(work, source, run_kwargs)
                use_pypi = True
                target_tag = LLAMA_PYPI_TAG + '-' + backend
        if not use_pypi:
            try:
                subprocess.run(['git', '-C', str(source), 'fetch', '--depth', '1', 'origin', LLAMA_REVISION], **run_kwargs)
            except subprocess.CalledProcessError:
                subprocess.run(['git', '-C', str(source), 'fetch', '--depth', '1', direct_url, LLAMA_REVISION], **run_kwargs)
            subprocess.run(['git', '-C', str(source), 'checkout', '--detach', LLAMA_REVISION], **run_kwargs)
    _patch_qwen4_vocab(source)
    native_flag = 'ON' if (backend == 'cpu' and run_env.get('KOMA_LLAMA_NATIVE', '1') != '0' and use_pypi) else 'OFF'
    jobs = str(min(max(os.cpu_count() or 2, 2), 8))
    cmake_cmd = ['cmake', '-S', str(source), '-B', str(source / 'build'), '-G', 'Ninja',
                 '-DCMAKE_BUILD_TYPE=Release', f'-DGGML_NATIVE={native_flag}',
                 '-DGGML_CUDA=' + ('ON' if backend == 'cuda' else 'OFF'),
                 '-DGGML_HIP=' + ('ON' if backend == 'rocm' else 'OFF')]
    if use_pypi:
        cmake_cmd.extend(['-DLLAMA_CURL=OFF', '-DLLAMA_BUILD_TESTS=OFF', '-DLLAMA_BUILD_EXAMPLES=OFF'])
    subprocess.run(cmake_cmd, **run_kwargs)
    subprocess.run(['cmake', '--build', str(source / 'build'), '--config', 'Release', '--target', 'llama-server', '-j', jobs], **run_kwargs)
    stamp.parent.mkdir(parents=True, exist_ok=True)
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
    from colab.start_services import KERNEL, start, stop_process
    keys = json.loads(access.read_text(encoding='utf-8'))
    env = dict(os.environ, PYTHONPATH=str(ROOT), KOMA_LLAMA_SERVER=str(executable), KOMA_LLM_ONLY='1', KOMA_KERNEL=KERNEL,
               KOMA_ENABLE_JOBS='1', KOMA_MODEL_CACHE=str(args.work / 'model-cache'), KOMA_OUT_DIR=str(args.work / 'api_out'),
               KOMA_WF_DIR=str(args.work / 'workflows'), KOMA_API_KEY=keys['api_key'])
    # PIDs are owned here and retained in private state; never adopt a process at an occupied port.
    import socket
    for port in (8000, 8090, 8081):
        with socket.socket() as check:
            if check.connect_ex(('127.0.0.1', port)) == 0:
                raise RuntimeError('Port already occupied; stop the previous workspace before launching')
    gateway = start('gateway', [sys.executable, '-m', 'uvicorn', 'koma_api:app', '--host', '127.0.0.1', '--port', '8000'],
                    ROOT, env, 'http://127.0.0.1:8000/health', work=args.work)
    if gateway is None:
        raise RuntimeError('Gateway port occupied during startup')
    panel = None
    try:
        def post(path, data):
            request = urllib.request.Request('http://127.0.0.1:8000' + path, data=json.dumps(data).encode(), headers={'Authorization': 'Bearer ' + keys['api_key'], 'Content-Type': 'application/json'})
            with urllib.request.urlopen(request, timeout=1800) as response:
                return json.load(response)
        post('/llm/config', config)
        post('/llm/start', {})
        env.update(KOMA_GATEWAY_KEY=keys['api_key'], KOMA_PANEL_PASSWORD=keys['password'], KOMA_SECRET=keys['session_secret'],
                   KOMA_FORCE_URL='http://127.0.0.1:8000', KOMA_DATA_DIR=str(args.work / 'panel'), KOMA_RUNTIME_PROVIDER='colab')
        panel = start('panel', [sys.executable, '-m', 'uvicorn', 'panel.panel:app', '--host', '0.0.0.0', '--port', '8081'],
                      ROOT, env, 'http://127.0.0.1:8081/healthz', work=args.work)
        if panel is None:
            raise RuntimeError('Panel port occupied during startup')
        (args.work / 'pids.json').write_text(json.dumps({'gateway': gateway.pid, 'panel': panel.pid}))
    except BaseException:
        if panel is not None:
            stop_process(panel)
        stop_process(gateway)
        raise
    print('LLM workspace ready on 8081; credentials are in ' + str(access))


if __name__ == '__main__':
    main()
