"""Prepare a Notebook with public Hugging Face or private Kaggle weights."""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
try:
    from .deployment_profile import deployment_profile, selected_manifest_entries
except ImportError:
    from colab.deployment_profile import deployment_profile, selected_manifest_entries

WORK = Path(os.environ.get('KOMA_NOTEBOOK_WORK', '/content/koma-runtime'))
WORK.mkdir(parents=True, exist_ok=True)
REPORT_LOCK = threading.Lock()


def report(**values):
    with REPORT_LOCK:
        path = WORK / 'setup-state.json'
        previous = {} if values.get('status') == 'preparing' or not path.exists() else json.loads(path.read_text(encoding='utf-8'))
        previous.update(values, updated_at=time.time())
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(previous, ensure_ascii=False), encoding='utf-8')
        temporary.replace(path)
    print(json.dumps(values, ensure_ascii=False), flush=True)


PROFILE = deployment_profile()


def _huggingface_urls(url: str) -> list[str]:
    """Return the configured mirror first, then canonical Hugging Face URL."""
    parsed = urlsplit(url)
    endpoints = []
    configured = str(os.environ.get('HF_ENDPOINT', '') or '').strip().rstrip('/')
    if configured.startswith(('https://', 'http://')):
        mirror_parts = urlsplit(configured)
        mirror = urlunsplit((mirror_parts.scheme, mirror_parts.netloc,
                             parsed.path, parsed.query, ''))
        if mirror != url:
            endpoints.append(mirror)
    endpoints.append(url)
    return endpoints


def ensure_comfy_source():
    """Finish git clone before the weight installer can create ComfyUI/models."""
    comfy = WORK / 'ComfyUI'
    if not (comfy / 'main.py').exists():
        raw_proxies = os.environ.get('KOMA_GITHUB_PROXY', '')
        prefixes = list(dict.fromkeys(p.strip().rstrip('/') for p in raw_proxies.split(',') if p.strip()))
        direct_url = 'https://github.com/comfyanonymous/ComfyUI.git'
        custom_repo = (os.environ.get('KOMA_COMFY_REPO') or '').strip()
        candidates = []
        if custom_repo:
            candidates.append(custom_repo)
        candidates.extend(f'{prefix}/{direct_url}' for prefix in prefixes)
        if prefixes:
            candidates.append('https://gitcode.com/gh_mirrors/co/ComfyUI.git')
        candidates.append(direct_url)
        candidates = list(dict.fromkeys(candidates))
        last_error = None
        if comfy.exists() and any(comfy.iterdir()):
            raise RuntimeError('ComfyUI directory is incomplete. Preserve your files and choose a new work directory.')
        for index, repo_url in enumerate(candidates):
            try:
                subprocess.run(['git', '-c', 'http.version=HTTP/1.1', 'clone', '--depth', '1', repo_url, str(comfy)], timeout=120, check=True)
                last_error = None
                break
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
                last_error = error
                if comfy.exists() and not (comfy / 'main.py').exists() and not (comfy / 'models').exists():
                    shutil.rmtree(comfy, ignore_errors=True)
                if index + 1 < len(candidates):
                    print(f'ComfyUI mirror clone failed, falling back to {candidates[index + 1]}', flush=True)
        if last_error is not None:
            raise last_error


def environment():
    if os.environ.get('KOMA_SETUP_SKIP_INSTALL') == '1':
        report(environment='reused')
        return
    comfy = WORK / 'ComfyUI'
    comfy_req = comfy / 'requirements.txt'
    req_file = comfy_req
    if os.environ.get('KOMA_SKIP_COMFY_TEMPLATES') == '1' and comfy_req.exists():
        filtered = WORK / 'comfy-requirements-filtered.txt'
        lines = [line for line in comfy_req.read_text(encoding='utf-8').splitlines()
                 if not line.strip().lower().startswith('comfyui-workflow-templates')]
        filtered.write_text(chr(10).join(lines) + chr(10), encoding='utf-8')
        req_file = filtered
    command = [sys.executable, '-m', 'pip', 'install', '-r', str(req_file),
               '-r', str(ROOT / 'requirements.txt')]
    constraints = os.environ.get('KOMA_TORCH_CONSTRAINTS')
    if constraints:
        command.extend(['-c', constraints])
    subprocess.run(command, check=True)
    import torch
    report(environment='ready', torch=torch.__version__, cuda=torch.cuda.is_available())


def _matches_model(path, model):
    if not path.is_file() or path.stat().st_size != int(model['bytes']):
        return False
    digest = hashlib.sha256()
    with path.open('rb') as source:
        for block in iter(lambda: source.read(16 * 1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest().lower() == str(model['sha256']).lower()


def _install_model(source, model):
    destination = WORK / 'ComfyUI' / 'models' / str(model['path'])
    targets = [destination]
    if str(model['path']).startswith('loras/'):
        targets.append(destination.parent / 'moss' / destination.name)
    for target in targets:
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists() and not target.is_symlink():
            target.symlink_to(source)
        elif target.resolve() != source.resolve() and not _matches_model(target, model):
            raise RuntimeError(f'ComfyUI model path already exists with different contents: {target.name}')


def weights():
    model_source = str(os.environ.get('KOMA_MODEL_SOURCE', 'kaggle') or 'kaggle').strip().lower()
    if model_source not in ('kaggle', 'huggingface'):
        raise ValueError('KOMA_MODEL_SOURCE must be kaggle or huggingface')
    manifest_name = 'model-manifest-huggingface.json' if model_source == 'huggingface' else 'model-manifest.json'
    manifest = json.loads((ROOT / 'colab' / manifest_name).read_text(encoding='utf-8'))
    selected = selected_manifest_entries(manifest, PROFILE)
    if not selected:
        report(models='skipped', deploy_profile=PROFILE, model_count=0)
        return
    archive = WORK / 'moss-models.zip'
    models = WORK / 'models'
    marker = models / '.verified.json'
    verified = set()
    if marker.exists():
        try:
            value = json.loads(marker.read_text(encoding='utf-8'))
            verified = set(value.get('models', [])) if isinstance(value, dict) else set(value)
        except (OSError, ValueError, TypeError):
            verified = set()
    selected_paths = {str(model['path']) for model in selected}
    cached_models = WORK / 'ComfyUI' / 'models'
    if model_source == 'kaggle' and selected_paths.issubset(verified) and all(
        _matches_model(cached_models / model['path'], model) for model in selected
    ):
        for model in selected:
            _install_model((cached_models / model['path']).resolve(), model)
        report(models='ready', source=model_source, cached=True, deploy_profile=PROFILE, model_count=len(selected_paths))
        return
    if model_source == 'huggingface':
        from download_utils import download as download_verified
        from download_utils import download_ranges, PARALLEL_MIN_BYTES

        connections = int(os.environ.get('KOMA_DOWNLOAD_CONNECTIONS', '128'))
        if not 1 <= connections <= 128:
            raise ValueError('下载连接数必须在 1–128 之间')

        models.mkdir(parents=True, exist_ok=True)

        def fetch(model):
            relative = Path(str(model['path']))
            if relative.is_absolute() or '..' in relative.parts:
                raise RuntimeError('Invalid Hugging Face model path')
            url = str(model.get('url') or '')
            if not url.startswith('https://huggingface.co/'):
                raise RuntimeError('Hugging Face manifest contains a non-Hugging Face URL')
            destination = models / relative
            if _matches_model(destination, model):
                return model['path']
            last_error = None
            for endpoint in _huggingface_urls(url):
                try:
                    size, sha = int(model['bytes']), str(model['sha256'])
                    if connections > 1 and size >= PARALLEL_MIN_BYTES:
                        download_ranges(endpoint, destination, size, sha, transfers,
                                        lambda **info: report(downloading_model=model['path'], **info))
                    else:
                        transfers.submit(download_verified, endpoint, destination, size, sha).result()
                    return model['path']
                except Exception as error:
                    last_error = error
                    report(model_retry=model['path'], retry_host=urlsplit(endpoint).hostname, retry_error=type(error).__name__)
            raise RuntimeError(f'下载源均失败: {type(last_error).__name__}') from None

        report(models='downloading', source='huggingface', model_count=len(selected),
               expected_bytes=sum(int(model['bytes']) for model in selected), download_connections=connections)
        errors = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=connections) as transfers, \
                concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(selected))) as pool:
            futures = {pool.submit(fetch, model): model for model in selected}
            installed = []
            for future in concurrent.futures.as_completed(futures):
                model = futures[future]
                try:
                    installed.append(future.result())
                    report(downloaded_model=model['path'], downloaded_models=len(installed),
                           model_count=len(selected))
                except Exception as error:
                    errors.append(f"{model['path']}: {type(error).__name__}: {str(error)[:180]}")
        if errors:
            raise RuntimeError('Hugging Face model download failed: ' + '; '.join(errors))
        for model in selected:
            _install_model(models / str(model['path']), model)
        marker.write_text(json.dumps({'profile': PROFILE, 'source': model_source,
                                      'models': sorted(set(installed) | verified)}), encoding='utf-8')
        report(models='ready', source='huggingface', deploy_profile=PROFILE, model_count=len(installed))
        return
    import requests
    dataset = os.environ.get('KOMA_COLAB_MODEL_DATASET', '').strip()
    if not re.fullmatch(r'[A-Za-z0-9_-]+/[A-Za-z0-9_-]+', dataset):
        raise RuntimeError('Set KOMA_COLAB_MODEL_DATASET to your Kaggle owner/dataset before using private models')
    config = json.loads((Path.home() / '.kaggle' / 'kaggle.json').read_text(encoding='utf-8'))
    url = 'https://www.kaggle.com/api/v1/datasets/download/' + dataset
    partial = archive.with_suffix('.zip.part')
    if not archive.exists():
        headers = {}
        offset = partial.stat().st_size if partial.exists() else 0
        if offset:
            headers['Range'] = f'bytes={offset}-'
        with requests.get(url, auth=(config['username'], config['key']), headers=headers,
                          stream=True, timeout=(45, 120)) as response:
            if response.status_code not in (200, 206):
                raise RuntimeError(f'Private Kaggle dataset download returned HTTP {response.status_code}')
            if response.status_code != 206:
                offset = 0
            expected = int(response.headers.get('content-length', '0')) + offset
            report(models='downloading', downloaded_bytes=offset, expected_bytes=expected)
            last_report = time.monotonic()
            with partial.open('ab' if offset else 'wb') as output:
                for block in response.iter_content(8 * 1024 * 1024):
                    output.write(block)
                    offset += len(block)
                    if time.monotonic() - last_report >= 10:
                        report(downloaded_bytes=offset, expected_bytes=expected)
                        last_report = time.monotonic()
            if expected and offset != expected:
                raise RuntimeError('Dataset archive download is incomplete')
        partial.replace(archive)
    report(models='extracting', archive_bytes=archive.stat().st_size)
    models.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as bundle:
        for member in bundle.infolist():
            target = (models / member.filename).resolve()
            if not target.is_relative_to(models.resolve()):
                raise RuntimeError('Invalid dataset archive path')
        for index, member in enumerate(bundle.infolist(), 1):
            destination = models / member.filename
            if not member.is_dir() and destination.is_file() and destination.stat().st_size == member.file_size:
                continue
            bundle.extract(member, models)
            report(extracted_entries=index)
    candidates = [p for p in models.rglob('*.safetensors') if p.is_file()]
    installed = []
    report(models='verifying')
    for model in selected:
        matches = [p for p in candidates if p.stat().st_size == model['bytes']]
        if len(matches) != 1:
            raise RuntimeError(f'Model missing or ambiguous: {model["path"]}')
        source = matches[0]
        hasher = hashlib.sha256()
        checked = 0
        last_report = time.monotonic()
        with source.open('rb') as model_file:
            for block in iter(lambda: model_file.read(16 * 1024 * 1024), b''):
                hasher.update(block)
                checked += len(block)
                if time.monotonic() - last_report >= 15:
                    report(checking_model=model['path'], checked_bytes=checked, model_bytes=model['bytes'])
                    last_report = time.monotonic()
        digest = hasher.hexdigest()
        if digest != model['sha256']:
            raise RuntimeError(f'Model checksum mismatch: {model["path"]}')
        _install_model(source, model)
        installed.append(model['path'])
        report(verified_models=len(installed), model=model['path'])
    marker.write_text(json.dumps({'profile': PROFILE, 'models': sorted(set(installed) | verified)}))
    archive.unlink()
    report(models='ready', deploy_profile=PROFILE, model_count=len(installed))


def main():
    report(status='preparing', deploy_profile=PROFILE)
    try:
        if PROFILE == 'llm-only':
            report(status='ready', deploy_profile=PROFILE, environment='skipped', models='skipped', model_count=0)
            return
        ensure_comfy_source()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            # Only pip installation and model download can safely run in parallel.
            environment_future = pool.submit(environment)
            model_future = pool.submit(weights)
            environment_future.result()
            model_future.result()
        report(status='ready')
    except Exception as error:
        report(status='error', error=f'{type(error).__name__}: {str(error)[:300]}')
        raise


if __name__ == '__main__':
    main()
