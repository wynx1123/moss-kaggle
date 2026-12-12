"""Prepare a Colab VM using the project's existing private Kaggle model dataset."""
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
        previous = json.loads(path.read_text()) if path.exists() else {}
        previous.update(values, updated_at=time.time())
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(previous, ensure_ascii=False))
        temporary.replace(path)
    print(json.dumps(values, ensure_ascii=False), flush=True)


PROFILE = deployment_profile()


def environment():
    if PROFILE == 'llm-only':
        report(environment='skipped', deploy_profile=PROFILE)
        return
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
        for index, repo_url in enumerate(candidates):
            try:
                subprocess.run(['git', '-c', 'http.version=HTTP/1.1', 'clone', '--depth', '1', repo_url, str(comfy)], check=True)
                last_error = None
                break
            except subprocess.CalledProcessError as error:
                last_error = error
                if comfy.exists() and not (comfy / 'main.py').exists() and not (comfy / 'models').exists():
                    shutil.rmtree(comfy, ignore_errors=True)
                if index + 1 < len(candidates):
                    print(f'ComfyUI mirror clone failed, falling back to {candidates[index + 1]}', flush=True)
        if last_error is not None:
            raise last_error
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


def weights():
    manifest = json.loads((ROOT / 'colab' / 'model-manifest.json').read_text())
    selected = selected_manifest_entries(manifest, PROFILE)
    if not selected:
        report(models='skipped', deploy_profile=PROFILE, model_count=0)
        return
    import requests
    config = json.loads((Path.home() / '.kaggle' / 'kaggle.json').read_text())
    archive = WORK / 'moss-models.zip'
    models = WORK / 'models'
    marker = models / '.verified.json'
    verified = set()
    if marker.exists():
        try:
            value = json.loads(marker.read_text())
            verified = set(value.get('models', [])) if isinstance(value, dict) else set(value)
        except (OSError, ValueError, TypeError):
            verified = set()
    selected_paths = {str(model['path']) for model in selected}
    cached_models = WORK / 'ComfyUI' / 'models'
    cached_files_valid = all(
        (cached_models / str(model['path'])).is_file()
        and (cached_models / str(model['path'])).stat().st_size == int(model['bytes'])
        for model in selected
    )
    if selected_paths.issubset(verified) and cached_files_valid:
        report(models='ready', cached=True, deploy_profile=PROFILE, model_count=len(selected_paths))
        return
    dataset = os.environ.get('KOMA_COLAB_MODEL_DATASET', 'parklijie/moss-image-6lora-8step-dmd-models')
    if not re.fullmatch(r'[A-Za-z0-9_-]+/[A-Za-z0-9_-]+', dataset):
        raise RuntimeError('Invalid model dataset name')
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
        destination = WORK / 'ComfyUI' / 'models' / model['path']
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not destination.exists():
            destination.symlink_to(source)
        if model['path'].startswith('loras/'):
            alias = WORK / 'ComfyUI' / 'models' / 'loras' / 'moss' / destination.name
            alias.parent.mkdir(parents=True, exist_ok=True)
            if not alias.exists():
                alias.symlink_to(source)
        installed.append(model['path'])
        report(verified_models=len(installed), model=model['path'])
    marker.write_text(json.dumps({'profile': PROFILE, 'models': sorted(set(installed) | verified)}))
    archive.unlink()
    report(models='ready', deploy_profile=PROFILE, model_count=len(installed))


if __name__ == '__main__':
    report(status='preparing', deploy_profile=PROFILE)
    try:
        if PROFILE == 'llm-only':
            report(status='ready', deploy_profile=PROFILE, environment='skipped', models='skipped', model_count=0)
            raise SystemExit(0)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            # Environment installation creates the model tree; download can proceed concurrently.
            environment_future = pool.submit(environment)
            model_future = pool.submit(weights)
            environment_future.result()
            model_future.result()
        report(status='ready')
    except Exception as error:
        report(status='error', error=f'{type(error).__name__}: {str(error)[:300]}')
        raise
