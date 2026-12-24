"""Reusable LLM template catalog, cross-platform downloader, and local runner."""
from __future__ import annotations

import argparse
import asyncio
import base64
from contextlib import contextmanager
import copy
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
from urllib.parse import urlsplit
import zlib

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TEMPLATES_PATH = Path(__file__).with_name('llm_templates.json')
SUPPORTED_SOURCES = ('modelscope', 'hf-mirror', 'huggingface', 'url')
_TEMPLATE_ID_RE = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$')
_REPO_RE = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')
_REV_RE = re.compile(r'^[A-Za-z0-9_./-]{1,120}$')
_SHA256_RE = re.compile(r'^[a-f0-9]{64}$')
_SAFE_FILENAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$')
_MAX_TEMPLATE_FILE_BYTES = 2 * 1024 * 1024
_PORTABLE_TEMPLATE_FIELDS = (
    'id', 'title', 'description', 'source', 'sources', 'repo', 'revision', 'revisions',
    'model', 'recommended_ram_gb', 'recommended_vram_gb', 'context_length',
    'engine', 'speculative_type', 'draft_tokens', 'gpu_layers', 'capabilities', 'platforms',
    'notes', 'files', 'mmproj', 'smoke_tests',
)


def _smoke_image_data_url(width: int = 16, height: int = 16) -> str:
    """Build a tiny valid RGB PNG (crimson square) with Python stdlib only."""
    row = b'\x00' + (b'\xd9\x38\x1e' * width)
    raw = row * height

    def chunk(kind: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(kind + payload) & 0xffffffff
        return struct.pack('>I', len(payload)) + kind + payload + struct.pack('>I', crc)

    ihdr = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    png = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b'')
    return 'data:image/png;base64,' + base64.b64encode(png).decode('ascii')


def _safe_file_entry(raw: dict, *, require_sha: bool = False) -> dict:
    if not isinstance(raw, dict):
        raise ValueError('模板文件项必须为对象')
    raw_name = str(raw.get('filename') or '').strip()
    if (not raw_name or len(raw_name) > 1024 or '\\' in raw_name
            or raw_name.startswith('/') or any(ord(char) < 32 for char in raw_name)):
        raise ValueError('模板文件名无效：' + raw_name)
    path_parts = raw_name.split('/')
    if any(not _SAFE_FILENAME_RE.fullmatch(part) for part in path_parts):
        raise ValueError('模板文件名只允许安全的相对路径和文件名：' + raw_name)
    posix = PurePosixPath(raw_name)
    basename = posix.name
    if not _SAFE_FILENAME_RE.fullmatch(basename) or not basename.lower().endswith('.gguf'):
        raise ValueError('模板文件必须为有效的 .gguf 文件名：' + raw_name)
    size = raw.get('size')
    if type(size) is not int or size < 1:
        raise ValueError(f'{basename} 缺少有效的正整数字节数 size')
    sha256 = str(raw.get('sha256') or '').strip().lower()
    if require_sha and not sha256:
        raise ValueError(f'{basename} 缺少 sha256 摘要')
    if sha256 and not _SHA256_RE.fullmatch(sha256):
        raise ValueError(f'{basename} 的 sha256 必须为 64 位十六进制')
    entry = {'filename': posix.as_posix(), 'size': size, 'sha256': sha256}
    if raw.get('url'):
        url = str(raw['url']).strip()
        try:
            parsed_url = urlsplit(url)
            valid_url = (
                parsed_url.scheme == 'https'
                and bool(parsed_url.hostname)
                and parsed_url.username is None
                and parsed_url.password is None
                and not parsed_url.query
                and not parsed_url.fragment
                and parsed_url.port != 0
                and not any(ord(char) < 32 or char.isspace() for char in url)
            )
        except ValueError:
            valid_url = False
        if not valid_url:
            raise ValueError(f'{basename} 的直链 url 必须为不含凭据、查询参数或片段的有效 HTTPS 地址')
        entry['url'] = url
    return entry


def validate_template(raw: dict, *, template_id: str | None = None, require_sha: bool = False) -> dict:
    """Normalize and validate a model template definition."""
    if not isinstance(raw, dict):
        raise ValueError('模板定义必须为 JSON 对象')
    tid = str(template_id or raw.get('id') or '').strip()
    if not _TEMPLATE_ID_RE.fullmatch(tid):
        raise ValueError('模板 id 格式无效：' + tid)
    model = str(raw.get('model') or tid).strip()
    if not re.fullmatch(r'[A-Za-z0-9_.:/-]{1,120}', model):
        raise ValueError(f'模板 {tid} 的 model 名称无效')

    raw_sources = raw.get('sources')
    if raw_sources is None:
        raw_sources = [raw.get('source') or 'hf-mirror']
    if not isinstance(raw_sources, list) or not raw_sources:
        raise ValueError(f'模板 {tid} 的 sources 必须为非空数组')
    sources: list[str] = []
    for item in raw_sources:
        src = str(item or '').strip().lower()
        if src == 'hf':
            src = 'huggingface'
        if src not in SUPPORTED_SOURCES:
            raise ValueError(f'模板 {tid} 包含不支持的下载来源：{src}')
        if src not in sources:
            sources.append(src)

    repo = str(raw.get('repo') or '').strip()
    needs_repo = any(src in ('modelscope', 'hf-mirror', 'huggingface') for src in sources)
    if needs_repo and not _REPO_RE.fullmatch(repo):
        raise ValueError(f'模板 {tid} 的 repo 必须为 owner/repository 格式')

    revision = str(raw.get('revision') or '').strip()
    if revision and (not _REV_RE.fullmatch(revision) or '..' in revision):
        raise ValueError(f'模板 {tid} 的 revision 格式无效')

    revisions: dict[str, str] = {}
    if isinstance(raw.get('revisions'), dict):
        for k, v in raw['revisions'].items():
            src = 'huggingface' if str(k).strip().lower() == 'hf' else str(k).strip().lower()
            rev = str(v or '').strip()
            if rev:
                if not _REV_RE.fullmatch(rev) or '..' in rev:
                    raise ValueError(f'模板 {tid} 的 revisions[{src}] 格式无效')
                revisions[src] = rev

    raw_files = raw.get('files')
    if not isinstance(raw_files, list) or not raw_files:
        raise ValueError(f'模板 {tid} 的 files 必须为非空数组')
    files = [_safe_file_entry(item, require_sha=require_sha) for item in raw_files]
    if 'url' in sources and any('url' not in item for item in files) and not needs_repo:
        raise ValueError(f'模板 {tid} 使用 url 来源时每个文件都需提供 url')

    raw_mmproj = raw.get('mmproj')
    mmproj = _safe_file_entry(raw_mmproj, require_sha=require_sha) if raw_mmproj else None

    ctx = raw.get('context_length', 8192)
    if type(ctx) is not int or not 512 <= ctx <= 1048576:
        raise ValueError(f'模板 {tid} 的 context_length 无效')
    layers = raw.get('gpu_layers', 999)
    if type(layers) is not int or not 0 <= layers <= 999:
        raise ValueError(f'模板 {tid} 的 gpu_layers 无效')

    ram_gb = raw.get('recommended_ram_gb', 8)
    vram_gb = raw.get('recommended_vram_gb', 0)
    capabilities = [str(c) for c in (raw.get('capabilities') or (['chat', 'vision'] if mmproj else ['chat']))]
    platforms = [str(p) for p in (raw.get('platforms') or [])]
    smoke = raw.get('smoke_tests')
    if smoke is None:
        smoke_tests = ['chinese', 'math', 'coding'] + (['vision'] if mmproj else [])
    else:
        if not isinstance(smoke, list) or not smoke or any(
            label not in ('chinese', 'math', 'coding', 'vision') for label in smoke
        ) or ('vision' in smoke and not mmproj):
            raise ValueError(f'模板 {tid} 的 smoke_tests 无效，视觉自检需要 mmproj')
        smoke_tests = list(smoke)

    total_bytes = sum(item['size'] for item in files) + (mmproj['size'] if mmproj else 0)
    engine = raw.get('engine', 'llama.cpp')
    if engine not in ('llama.cpp', 'strata'):
        raise ValueError('模板引擎仅支持 llama.cpp / strata')
    speculative_type = raw.get('speculative_type', 'none')
    draft_tokens = raw.get('draft_tokens', 3)
    if speculative_type not in ('none', 'draft-mtp'):
        raise ValueError('模板投机解码仅支持 none / draft-mtp')
    if engine == 'strata' and speculative_type != 'none':
        raise ValueError('Strata 引擎由内置预测头管理投机解码，speculative_type 必须为 none')
    if type(draft_tokens) is not int or not 1 <= draft_tokens <= 8:
        raise ValueError('模板 draft_tokens 必须为 1–8 的整数')
    return {
        'id': tid,
        'title': str(raw.get('title') or tid),
        'description': str(raw.get('description') or ''),
        'source': sources[0],
        'sources': sources,
        'repo': repo,
        'revision': revision,
        'revisions': revisions,
        'model': model,
        'recommended_ram_gb': ram_gb,
        'recommended_vram_gb': vram_gb,
        'context_length': ctx,
        'engine': engine,
        'speculative_type': speculative_type,
        'draft_tokens': draft_tokens,
        'gpu_layers': layers,
        'capabilities': capabilities,
        'platforms': platforms,
        'notes': str(raw.get('notes') or ''),
        'files': files,
        'mmproj': mmproj,
        'smoke_tests': smoke_tests,
        'total_bytes': total_bytes,
    }


def load_templates(path: Path | str | None = None, *, require_sha: bool = False) -> dict[str, dict]:
    """Load and validate model templates from the built-in library or a custom JSON file."""
    target = Path(path).expanduser() if path else TEMPLATES_PATH
    if not target.is_file():
        raise FileNotFoundError(f'找不到模板清单文件：{target}')
    if target.stat().st_size > _MAX_TEMPLATE_FILE_BYTES:
        raise ValueError('模板清单文件过大（上限 2 MiB）')
    data = json.loads(target.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError('模板文件顶层必须为 JSON 对象')
    if 'templates' in data and isinstance(data['templates'], dict):
        entries = data['templates']
    elif 'files' in data:
        tid = str(data.get('id') or target.stem)
        entries = {tid: data}
    else:
        entries = data
    if not entries:
        raise ValueError('模板清单不能为空')
    return {
        str(tid): validate_template(entry, template_id=str(tid), require_sha=require_sha)
        for tid, entry in entries.items()
    }


PRESETS = load_templates(require_sha=True)


def get_template(
    name_or_path: str | Path,
    *,
    source: str | None = None,
    gpu_layers: int | None = None,
    context_length: int | None = None,
    templates: dict[str, dict] | None = None,
) -> dict:
    """Resolve a template by catalog ID or custom JSON path, returning a deep copy."""
    catalog = templates if templates is not None else PRESETS
    key = str(name_or_path).strip()
    if key in catalog:
        tpl = validate_template(copy.deepcopy(catalog[key]), template_id=key)
    else:
        candidate = Path(name_or_path).expanduser()
        if candidate.is_file():
            loaded = load_templates(candidate)
            tpl = copy.deepcopy(next(iter(loaded.values())))
        elif key.endswith('.json') or '/' in key or '\\' in key:
            raise FileNotFoundError(f'找不到自定义模板文件：{key}')
        else:
            raise KeyError(f'未知模型模板：{key}')

    if source:
        src = 'huggingface' if source.strip().lower() == 'hf' else source.strip().lower()
        if src not in SUPPORTED_SOURCES:
            raise ValueError(f'不支持的下载来源：{src}')
        tpl['source'] = src
        tpl['sources'] = [src] + [s for s in tpl['sources'] if s != src]
    if gpu_layers is not None:
        if type(gpu_layers) is not int or not 0 <= gpu_layers <= 999:
            raise ValueError('gpu_layers 必须为 0–999 的整数')
        tpl['gpu_layers'] = gpu_layers
    if context_length is not None:
        if type(context_length) is not int or not 512 <= context_length <= 1048576:
            raise ValueError('context_length 必须为 512–1048576 的整数')
        tpl['context_length'] = context_length
    return tpl


def export_template(name_or_path: str | Path, destination: Path | str, *, force: bool = False) -> Path:
    """Export one normalized template into a standalone reusable JSON file."""
    tpl = get_template(name_or_path)
    out = Path(destination).expanduser()
    if out.exists() and not force:
        raise FileExistsError(f'目标文件已存在（使用 --force 覆盖）：{out}')
    out.parent.mkdir(parents=True, exist_ok=True)
    # Keep exports portable. Runtime-derived fields such as total_bytes and any
    # private application metadata must not leak into a shared template file.
    portable = {key: copy.deepcopy(tpl[key]) for key in _PORTABLE_TEMPLATE_FIELDS if key in tpl}
    save_state(out.parent, out.name, portable)
    return out


def save_state(work: Path, name: str, value):
    """Atomically write JSON state inside work directory."""
    work.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=work, prefix='.' + name)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as output:
            json.dump(value, output, ensure_ascii=False, indent=2)
        Path(temporary).replace(work / name)
    finally:
        Path(temporary).unlink(missing_ok=True)


def private_json(path: Path, value):
    """Atomically write sensitive JSON and restrict permissions to 0600 on POSIX."""
    save_state(path.parent, path.name, value)
    try:
        path.chmod(0o600)
    except OSError:
        pass


@contextmanager
def startup_lock(work: Path):
    """One provisioner per workspace on Linux, macOS, and Windows."""
    work.mkdir(parents=True, exist_ok=True)
    lock_path = work / 'llm-bootstrap.lock'
    if os.name == 'posix':
        import fcntl
        with lock_path.open('a') as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError('该工作区已有自动启动任务运行，请勿重复启动') from None
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
        return

    import msvcrt
    with lock_path.open('a+b') as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b'0')
            handle.flush()
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise RuntimeError('该工作区已有自动启动任务运行，请勿重复启动') from None
        try:
            yield
        finally:
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass


def _max_cache_connections() -> int:
    try:
        from model_cache import resolve_download_spec
        resolve_download_spec({'source': 'huggingface', 'repo': 'a/b', 'filename': 'm.gguf', 'connections': 128})
        return 128
    except Exception:
        return 8


def _resolve_connections(requested: int | None) -> tuple[int, int]:
    max_supported = _max_cache_connections()
    if requested is None:
        return max_supported, max_supported
    if type(requested) is not int or not 1 <= requested <= 128:
        raise ValueError('下载连接数必须为 1–128 的整数')
    return requested, min(requested, max_supported)


def _revision_for_source(template: dict, source: str) -> str:
    revs = template.get('revisions') or {}
    if source in revs:
        return revs[source]
    rev = template.get('revision') or ''
    if source == 'modelscope' and rev == 'main':
        return 'master'
    if source in ('hf-mirror', 'huggingface') and rev == 'master':
        return 'main'
    return rev


def _build_download_body(template: dict, item: dict, *, source: str, connections: int) -> dict:
    body = {
        'filename': item['filename'],
        'size': item['size'],
        'sha256': item['sha256'],
        'source': source,
        'connections': connections,
        'target_dir': 'llm',
    }
    if source in ('modelscope', 'hf-mirror', 'huggingface'):
        body['repo'] = template['repo']
        revision = _revision_for_source(template, source)
        if revision:
            body['revision'] = revision
    elif 'url' in item:
        body['url'] = item['url']
    return body


async def _download_artifact(cache, work: Path, template_id: str, template: dict, item: dict, *,
                             connections: int, completed: list[dict], role: str) -> dict:
    from model_cache import digest

    local_name = PurePosixPath(item['filename']).name
    destination = cache.root / local_name
    started = time.monotonic()
    # Check bytes as well as SHA; never trust existence or a prior receipt.
    if destination.is_file() and destination.stat().st_size == item['size']:
        actual = await asyncio.to_thread(digest, destination)
        if not item['sha256'] or actual == item['sha256']:
            return {
                'filename': local_name,
                'role': role,
                'size': item['size'],
                'sha256': actual,
                'status': 'verified-existing',
                'elapsed': round(time.monotonic() - started, 2),
            }

    last_error = '未知错误'
    max_attempts = 5 if len(template['sources']) == 1 else 3
    for source in template['sources']:
        body = _build_download_body(template, item, source=source, connections=connections)
        for attempt in range(1, max_attempts + 1):
            task_id = cache.start_download(body)['task']['id']
            task = cache._download_tasks[task_id]
            try:
                while not task.done():
                    save_state(work, 'llm-download.json', {
                        'preset': template_id, 'phase': 'downloading', 'source': source,
                        'role': role, 'attempt': attempt,
                        'current': dict(cache.downloads[task_id]), 'completed': completed,
                    })
                    await asyncio.wait([task], timeout=5)
                await task
            finally:
                if not task.done():
                    cache.cancel_download(task_id)
                    await task

            record = dict(cache.downloads[task_id])
            if record['status'] == 'done':
                if record['total_bytes'] != item['size']:
                    raise RuntimeError('模型分片大小与模板清单不符：' + local_name)
                return {
                    **record,
                    'filename': local_name,
                    'role': role,
                    'elapsed': round(time.monotonic() - started, 2),
                }
            last_error = record.get('error') or '下载失败'
            save_state(work, 'llm-download.json', {
                'preset': template_id, 'phase': 'retrying', 'source': source,
                'role': role, 'attempt': attempt,
                'current': record, 'completed': completed,
            })
            if attempt < max_attempts:
                await asyncio.sleep(min(attempt * 3, 10))
    raise RuntimeError('模型下载重试耗尽：' + last_error)


async def prepare(
    name_or_path: str | Path,
    cache_root: Path,
    work: Path,
    *,
    connections: int | None = None,
    source: str | None = None,
    template: dict | None = None,
    gpu_layers: int | None = None,
    context_length: int | None = None,
) -> dict:
    """Download, verify SHA256, and stage all model shards + optional mmproj."""
    from model_cache import ModelCache

    _, effective_connections = _resolve_connections(connections)
    tpl = copy.deepcopy(validate_template(template)) if template is not None else get_template(
        name_or_path, source=source, gpu_layers=gpu_layers, context_length=context_length,
    )
    if template is not None:
        if source:
            src = 'huggingface' if source.strip().lower() == 'hf' else source.strip().lower()
            tpl['source'] = src
            tpl['sources'] = [src] + [s for s in tpl['sources'] if s != src]
        if gpu_layers is not None:
            tpl['gpu_layers'] = gpu_layers
        if context_length is not None:
            tpl['context_length'] = context_length
        tpl = validate_template(tpl)

    cache = ModelCache(cache_root)
    completed: list[dict] = []
    artifacts = [('model', item) for item in tpl['files']]
    if tpl.get('mmproj'):
        artifacts.append(('mmproj', tpl['mmproj']))

    for role, item in artifacts:
        entry = await _download_artifact(
            cache, work, tpl['id'], tpl, item,
            connections=effective_connections, completed=completed, role=role,
        )
        completed.append(entry)

    primary = tpl['files'][0]
    primary_local = PurePosixPath(primary['filename']).name
    primary_done = next((item for item in completed if item['filename'] == primary_local), {})
    config: dict = {
        'source': 'local',
        'filename': primary_local,
        'sha256': primary['sha256'] or primary_done.get('sha256', ''),
        'size': primary['size'],
        'context_length': tpl['context_length'],
        'engine': tpl.get('engine', 'llama.cpp'),
        'speculative_type': tpl.get('speculative_type', 'none'),
        'draft_tokens': tpl.get('draft_tokens', 3),
        'gpu_layers': tpl['gpu_layers'],
        'mode': 'exclusive',
        'model': tpl['model'],
    }
    if tpl.get('mmproj'):
        mmproj = tpl['mmproj']
        mmproj_local = PurePosixPath(mmproj['filename']).name
        mmproj_done = next((item for item in completed if item['filename'] == mmproj_local), {})
        config['mmproj_filename'] = mmproj_local
        config['mmproj_sha256'] = mmproj['sha256'] or mmproj_done.get('mmproj_sha256', '') or mmproj_done.get('sha256', '')
        config['mmproj_size'] = mmproj['size']

    save_state(work, 'llm-config.json', config)
    save_state(work, 'llm-download.json', {
        'preset': tpl['id'], 'phase': 'verified', 'completed': completed,
    })
    return config


def activate(
    name: str,
    config: dict,
    work: Path,
    url: str,
    key: str,
    *,
    smoke_tests: list[str] | tuple[str, ...] | None = None,
    skip_smoke: bool = False,
) -> list[dict]:
    """Start/reuse the configured engine, then exercise the authenticated gateway."""
    results: list[dict] = []
    save_state(work, 'llm-smoke.json', {'preset': name, 'phase': 'starting', 'results': []})
    try:
        return _activate(name, config, work, url, key, smoke_tests, skip_smoke, results)
    except BaseException as error:
        save_state(work, 'llm-smoke.json', {'preset': name, 'phase': 'failed',
            'results': results, 'error': type(error).__name__})
        raise


def _activate(name, config, work, url, key, smoke_tests, skip_smoke, results):
    import httpx

    # Platform HTTP proxies are required for downloads, but must not intercept loopback.
    with httpx.Client(trust_env=False, timeout=900,
                      headers={'Authorization': 'Bearer ' + key}) as client:
        def request(method, path, body=None):
            response = client.request(method, url + path, json=body)
            response.raise_for_status()
            return response.json()

        status = request('GET', '/llm/status')
        if status.get('running'):
            active_cfg = status.get('config', {})
            if any(active_cfg.get(k) != value for k, value in config.items()):
                raise RuntimeError('网关已运行其他模型，不能覆盖活动配置')
        else:
            request('POST', '/llm/config', config)
            request('POST', '/llm/start', {})

        if skip_smoke:
            save_state(work, 'llm-smoke.json', {'preset': name, 'phase': 'skipped', 'results': []})
            return []

        selected = list(smoke_tests) if smoke_tests is not None else (
            ['chinese', 'math', 'coding'] + (['vision'] if config.get('mmproj_filename') else [])
        )
        prompts = {
            'chinese': '请用中文简洁介绍你的用途，最多两句话。',
            'math': '计算 17×23，只输出数字。',
            'coding': '写一个 Python 函数 sum_odd_squares(n)，返回 1 到 n 中奇数的平方和。只给代码。',
            'vision': [
                {'type': 'text', 'text': 'Describe the main color of this image in one short phrase.'},
                {'type': 'image_url', 'image_url': {'url': _smoke_image_data_url()}},
            ],
        }
        for label in selected:
            if label not in prompts:
                raise ValueError('不支持的自检类型')
            started = time.monotonic()
            reply = request('POST', '/v1/chat/completions', {
                'model': config['model'],
                'messages': [{'role': 'user', 'content': prompts[label]}],
                'max_tokens': 160,
                'temperature': 0,
                'stream': False,
                'chat_template_kwargs': {'enable_thinking': False},
            })
            content = reply['choices'][0]['message'].get('content') or ''
            valid = bool(content.strip())
            if label == 'chinese':
                valid = bool(re.search(r'[\u3400-\u9fff]', content))
            elif label == 'vision':
                valid = bool(re.search(r'\b(red|reddish|crimson|scarlet|vermilion)\b|红|紅', content, re.I))
            elif label == 'math':
                valid = content.strip() == '391'
            elif label == 'coding':
                valid = 'def sum_odd_squares(' in content
            results.append({
                'test': label,
                'passed': valid,
                'response': content,
                'seconds': round(time.monotonic() - started, 3),
                'usage': reply.get('usage'),
                'timings': reply.get('timings'),
            })
            save_state(work, 'llm-smoke.json', {
                'preset': name, 'results': results, 'phase': 'testing' if valid else 'failed',
            })
            if not valid:
                raise RuntimeError('模型自检未通过：' + label)
        if (config.get('speculative_type') == 'draft-mtp'
                and config.get('engine', 'llama.cpp') != 'strata'
                and not any(
                    (item.get('timings') or {}).get('draft_n_accepted', 0) > 0 for item in results
                )):
            raise RuntimeError('MTP 自检未检测到已接受的草拟 token，请检查引擎和模型预测头')
    save_state(work, 'llm-smoke.json', {'preset': name, 'phase': 'ready', 'results': results})
    return results


def pick_free_port(preferred_start: int, count: int = 30, *, exclude: set[int] | None = None) -> int:
    """Return the first unused local TCP port starting from preferred_start."""
    blocked = exclude or set()
    for port in range(preferred_start, preferred_start + count):
        if port in blocked:
            continue
        with socket.socket() as probe:
            if probe.connect_ex(('127.0.0.1', port)) != 0:
                return port
    raise RuntimeError(f'无法在 {preferred_start}..{preferred_start + count - 1} 找到可用端口')


def pid_alive(pid: int) -> bool:
    """Cross-platform check for whether process pid is currently alive."""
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
    if os.name == 'nt':
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == STILL_ACTIVE
            return False
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    return pid == os.getpid()


def access_for(work: Path) -> dict:
    """Load or create persistent gateway bearer key in work/access.json."""
    path = work / 'access.json'
    if path.exists():
        value = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(value, dict) or not isinstance(value.get('api_key'), str) or len(value['api_key']) < 16:
            raise RuntimeError('access.json 损坏，请恢复原网关密钥后重试')
        try:
            path.chmod(0o600)
        except OSError:
            pass
        return value
    value = {'api_key': secrets.token_urlsafe(32)}
    private_json(path, value)
    return value


def panel_env_for(work: Path, gateway_url: str, api_key: str, *, provider: str = 'local',
                  base_env: dict[str, str] | None = None, disable_queue_worker: bool = True) -> tuple[dict[str, str], str]:
    """Build isolated environment variables and persisted login password for local panel.panel."""
    env = dict(os.environ if base_env is None else base_env)
    panel_dir = work / 'panel-data'
    panel_dir.mkdir(parents=True, exist_ok=True)

    panel_access_path = work / 'panel-access.json'
    password = (env.get('KOMA_PANEL_PASSWORD') or '').strip()
    if not password and panel_access_path.is_file():
        try:
            saved = json.loads(panel_access_path.read_text(encoding='utf-8'))
            if isinstance(saved, dict) and isinstance(saved.get('password'), str) and saved['password']:
                password = saved['password']
        except (OSError, ValueError):
            pass
    if not password:
        password = secrets.token_urlsafe(18)
    private_json(panel_access_path, {'password': password})

    env.update({
        'PYTHONPATH': str(ROOT),
        'PYTHONUNBUFFERED': '1',
        'KOMA_PANEL_PASSWORD': password,
        'KOMA_SECRET_FILE': str(work / '.panel-secret'),
        'KOMA_FORCE_URL': gateway_url,
        'KOMA_RUNTIME_PROVIDER': provider,
        'KOMA_API_KEY': api_key,
        'KOMA_GATEWAY_KEY': api_key,
        'KOMA_DATA_DIR': str(panel_dir),
        'KOMA_POWER_STATE_FILE': str(panel_dir / 'power.json'),
        'KOMA_WORKFLOW_LIBRARY': str(panel_dir / 'library.json'),
        'ARTIST_LIBRARY_DB': str(panel_dir / 'artists.sqlite3'),
        'KOMA_IMAGE_CACHE': str(panel_dir / 'images'),
        'KOMA_GALLERY_DB': str(panel_dir / 'gallery.sqlite3'),
        'KOMA_QUEUE_DB': str(panel_dir / 'queue.sqlite3'),
    })
    if disable_queue_worker:
        env.setdefault('KOMA_DISABLE_QUEUE_WORKER', '1')
    return env, password


def _detect_local_backend(requested: str = 'auto') -> dict:
    choice = (requested or 'auto').strip().lower()
    try:
        import torch
    except ImportError:
        if choice == 'cuda' or choice == 'rocm':
            return {'backend': choice, 'gpu_name': choice.upper(), 'vram_gb': 0}
        return {'backend': 'cpu' if choice == 'cpu' else 'auto', 'gpu_name': 'Local', 'vram_gb': 0}

    if choice == 'cpu':
        return {'backend': 'cpu', 'gpu_name': 'CPU', 'vram_gb': 0}
    has_hip = bool(getattr(torch.version, 'hip', None))
    actual = 'rocm' if has_hip else ('cuda' if torch.cuda.is_available() else 'cpu')
    if choice in ('cuda', 'rocm') and actual != choice:
        raise RuntimeError(f'请求的后端为 {choice.upper()}，但当前 PyTorch 未检测到对应设备')
    if actual == 'cpu':
        return {'backend': 'cpu', 'gpu_name': 'CPU', 'vram_gb': 0}
    dev = torch.cuda.get_device_properties(0)
    return {'backend': actual, 'gpu_name': dev.name, 'vram_gb': round(dev.total_memory / 1024 ** 3, 2)}


def find_llama_server(explicit: str | None = None, work: Path | None = None, *,
                      backend: str = 'cpu', allow_build: bool = False, env: dict[str, str] | None = None) -> Path:
    """Resolve an existing llama-server binary or optionally build on Linux."""
    candidates = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    env_bin = ((env or os.environ).get('KOMA_LLAMA_SERVER') or '').strip()
    if env_bin:
        candidates.append(Path(env_bin).expanduser())
    if work:
        exe = 'llama-server.exe' if os.name == 'nt' else 'llama-server'
        candidates.append(work / 'llama.cpp/build/bin' / exe)
        candidates.append(work / 'llama.cpp/build/bin/Release' / exe)
    for item in candidates:
        if item.is_file():
            return item.resolve()
    which = shutil.which('llama-server')
    if which:
        return Path(which).resolve()
    if allow_build and sys.platform == 'linux' and work is not None:
        from colab.start_llm import install
        return install(work, backend='cpu' if backend == 'auto' else backend, env=env)
    raise RuntimeError(
        '未找到 llama-server 可执行文件；请将其加入 PATH，或通过 --llama-server / KOMA_LLAMA_SERVER 指定路径'
        + ('（Linux 可加 --build-llama 自动编译）' if sys.platform == 'linux' else '')
    )


def _encode_connection_token(receipt: dict) -> str:
    raw = json.dumps(receipt, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return 'koma-node://' + base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')


def run_local(
    name_or_path: str | Path,
    *,
    work: Path,
    cache_root: Path | None = None,
    source: str | None = None,
    connections: int | None = None,
    port: int = 8000,
    llama_port: int | None = None,
    with_panel: bool = False,
    panel_port: int = 8081,
    llama_server: str | None = None,
    build_llama: bool = False,
    backend: str = 'auto',
    gpu_layers: int | None = None,
    context_length: int | None = None,
    skip_smoke: bool = False,
    detach: bool = False,
    print_token: bool = False,
) -> dict:
    """Download/verify model template, launch koma_api (+ optional panel), and verify locally."""
    from colab.start_services import start, stop_process

    work = work.expanduser().resolve()
    cache_dir = (cache_root.expanduser().resolve() if cache_root else (work / 'model-cache'))

    with startup_lock(work):
        tpl = get_template(name_or_path, source=source, gpu_layers=gpu_layers, context_length=context_length)
        save_state(work, 'llm-bootstrap.json', {'preset': tpl['id'], 'phase': 'starting'})
        children: list[subprocess.Popen] = []
        try:
            hardware = _detect_local_backend(backend)
            effective_layers = tpl['gpu_layers']
            if gpu_layers is None and hardware['backend'] == 'cpu':
                effective_layers = 0

            llama_bin = find_llama_server(llama_server, work, backend=hardware['backend'], allow_build=build_llama)
            work.mkdir(parents=True, exist_ok=True)
            access = access_for(work)

            gw_port = pick_free_port(port, count=20)
            chosen_llama_port = llama_port or pick_free_port(8090, count=20, exclude={gw_port})
            chosen_panel_port = pick_free_port(panel_port, count=20, exclude={gw_port, chosen_llama_port}) if with_panel else None

            env = dict(
                os.environ,
                PYTHONPATH=str(ROOT),
                PYTHONUNBUFFERED='1',
                KOMA_NOTEBOOK_WORK=str(work),
                KOMA_SKIP_COMFY_TEMPLATES='1',
                KOMA_LLM_ONLY='1',
                KOMA_DEPLOY_PROFILE='llm-only',
                KOMA_API_KEY=access['api_key'],
                KOMA_ENABLE_JOBS='1',
                KOMA_KERNEL='local:' + sys.platform,
                KOMA_OUT_DIR=str(work / 'api_out'),
                KOMA_WF_DIR=str(work / 'workflows'),
                KOMA_MODEL_CACHE=str(cache_dir),
                KOMA_EDGE_JOBS_DIR=str(work / 'jobs'),
                KOMA_LLAMA_SERVER=str(llama_bin),
                KOMA_LLAMA_PORT=str(chosen_llama_port),
            )
            env.setdefault('HF_ENDPOINT', 'https://hf-mirror.com')
            env.setdefault('KOMA_LLAMA_KV_Q8', '1')
            env.setdefault('KOMA_LLAMA_PARALLEL', '1')
            env.setdefault('KOMA_LLAMA_BATCH_SIZE', '256')
            env.setdefault('KOMA_LLAMA_UBATCH_SIZE', '128')

            config = asyncio.run(prepare(
                name_or_path, cache_dir, work,
                connections=connections, source=source, template=tpl,
                gpu_layers=effective_layers, context_length=context_length,
            ))

            gateway_url = f'http://127.0.0.1:{gw_port}'
            proc = start(
                'gateway',
                [sys.executable, '-m', 'uvicorn', 'koma_api:app', '--host', '127.0.0.1', '--port', str(gw_port)],
                ROOT, env, gateway_url + '/health', work=work,
            )
            if proc is not None:
                children.append(proc)

            smoke_tests = tpl['smoke_tests']
            results = activate(
                tpl['id'], config, work, gateway_url, access['api_key'],
                smoke_tests=smoke_tests, skip_smoke=skip_smoke,
            )

            panel_url = None
            if with_panel and chosen_panel_port is not None:
                p_env, _ = panel_env_for(work, gateway_url, access['api_key'], provider='local', base_env=env)
                panel_url = f'http://127.0.0.1:{chosen_panel_port}'
                panel_proc = start(
                    'panel',
                    [sys.executable, '-m', 'uvicorn', 'panel.panel:app', '--host', '127.0.0.1', '--port', str(chosen_panel_port)],
                    ROOT, p_env, panel_url + '/healthz', work=work,
                )
                if panel_proc is not None:
                    children.append(panel_proc)

            receipt = {
                'name': f'本地 · {tpl["model"]}',
                'provider': 'local',
                'instance_type': hardware['backend'],
                'managed': False,
                'url': gateway_url,
                'api_key': access['api_key'],
                'vram_gb': hardware['vram_gb'],
                'capabilities': ['llm'],
                'max_concurrency': 1,
                'enabled': True,
            }
            private_json(work / 'node.json', receipt)
            token = _encode_connection_token(receipt)
            token_file = work / 'node.token'
            token_file.write_text(token + '\n', encoding='utf-8')
            try:
                token_file.chmod(0o600)
            except OSError:
                pass

            save_state(work, 'llm-bootstrap.json', {
                'preset': tpl['id'],
                'phase': 'ready',
                'backend': hardware['backend'],
                'model': config['model'],
                'mmproj': config.get('mmproj_filename') or '',
                'gateway_url': gateway_url,
                'panel_url': panel_url or '',
                'smoke_file': str(work / 'llm-smoke.json'),
            })
            summary = {
                'status': 'ready',
                'template': tpl['id'],
                'model': config['model'],
                'mmproj': config.get('mmproj_filename') or None,
                **hardware,
                'url': gateway_url,
                'panel_url': panel_url,
                'panel_access_file': str(work / 'panel-access.json') if with_panel else None,
                'smoke_results': [{'test': r['test'], 'passed': r['passed'], 'seconds': r['seconds']} for r in results],
                'node_file': str(work / 'node.json'),
                'token_file': str(token_file),
            }
            print(json.dumps(summary, ensure_ascii=False), flush=True)
            if print_token:
                print('\n=== KOMA 一键连接码（含网关密钥，请勿公开分享）===', flush=True)
                print(token, flush=True)
                print('==================================================', flush=True)
            if not detach and children:
                print('服务运行中，按 Ctrl+C 退出并停止本地网关/面板。', flush=True)
                try:
                    while all(proc.poll() is None for proc in children):
                        time.sleep(1)
                except KeyboardInterrupt:
                    pass
                finally:
                    for proc in reversed(children):
                        stop_process(proc)
            return summary
        except BaseException as error:
            (work / 'node.json').unlink(missing_ok=True)
            (work / 'node.token').unlink(missing_ok=True)
            for proc in reversed(children):
                stop_process(proc)
            save_state(work, 'llm-bootstrap.json', {
                'preset': name_or_path if isinstance(name_or_path, str) else str(name_or_path),
                'phase': 'failed',
                'error': type(error).__name__,
            })
            raise


def _build_cli() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description='Koma 声明式模型模板库与本地自动化拉取/启动工具')
    sub = parser.add_subparsers(dest='command', required=True)

    p_list = sub.add_parser('list', help='列出所有已校验模型模板')
    p_list.add_argument('--json', action='store_true')

    p_show = sub.add_parser('show', help='查看单个预设或自定义模板 JSON 详情')
    p_show.add_argument('template')

    p_export = sub.add_parser('export', help='导出模板为可复用 JSON 文件')
    p_export.add_argument('template')
    p_export.add_argument('destination', type=Path)
    p_export.add_argument('--force', action='store_true')

    p_dl = sub.add_parser('download', help='仅执行自动拉取、多源容灾、SHA256 校验并写 llm-config.json')
    p_dl.add_argument('template')
    p_dl.add_argument('--work', type=Path, default=Path.cwd() / 'koma-local-llm')
    p_dl.add_argument('--cache', type=Path, default=None)
    p_dl.add_argument('--source', choices=list(SUPPORTED_SOURCES), default=None)
    p_dl.add_argument('--connections', type=int, default=None)

    p_run = sub.add_parser('run', help='本地一键拉取、校验、启动网关(+可选面板) 并完成多模态自检')
    p_run.add_argument('template')
    p_run.add_argument('--work', type=Path, default=Path.cwd() / 'koma-local-llm')
    p_run.add_argument('--cache', type=Path, default=None)
    p_run.add_argument('--source', choices=list(SUPPORTED_SOURCES), default=None)
    p_run.add_argument('--connections', type=int, default=None)
    p_run.add_argument('--port', type=int, default=8000)
    p_run.add_argument('--llama-port', type=int, default=None)
    p_run.add_argument('--with-panel', action='store_true')
    p_run.add_argument('--panel-port', type=int, default=8081)
    p_run.add_argument('--llama-server', default=None)
    p_run.add_argument('--build-llama', action='store_true')
    p_run.add_argument('--backend', choices=['auto', 'cpu', 'cuda', 'rocm'], default='auto')
    p_run.add_argument('--gpu-layers', type=int, default=None)
    p_run.add_argument('--context-length', type=int, default=None)
    p_run.add_argument('--no-smoke', action='store_true')
    p_run.add_argument('--detach', action='store_true')
    p_run.add_argument('--print-token', action='store_true')
    return parser


def main(argv=None):
    args = _build_cli().parse_args(argv)
    if args.command == 'list':
        items = load_templates()
        if args.json:
            print(json.dumps(items, ensure_ascii=False, indent=2))
            return 0
        for tid, tpl in items.items():
            mm = ' +mmproj' if tpl.get('mmproj') else ''
            gb = round(tpl['total_bytes'] / 1024 ** 3, 2)
            print(f'{tid:18s} {gb:5.2f} GiB{mm:8s}  [{tpl["source"]}]  {tpl["title"]}')
        return 0
    if args.command == 'show':
        print(json.dumps(get_template(args.template), ensure_ascii=False, indent=2))
        return 0
    if args.command == 'export':
        out = export_template(args.template, args.destination, force=args.force)
        print(str(out))
        return 0
    if args.command == 'download':
        work = args.work.expanduser().resolve()
        cache = args.cache.expanduser().resolve() if args.cache else (work / 'model-cache')
        with startup_lock(work):
            cfg = asyncio.run(prepare(args.template, cache, work, connections=args.connections, source=args.source))
        print(json.dumps({'status': 'verified', 'config': cfg}, ensure_ascii=False, indent=2))
        return 0
    if args.command == 'run':
        run_local(
            args.template,
            work=args.work,
            cache_root=args.cache,
            source=args.source,
            connections=args.connections,
            port=args.port,
            llama_port=args.llama_port,
            with_panel=args.with_panel,
            panel_port=args.panel_port,
            llama_server=args.llama_server,
            build_llama=args.build_llama,
            backend=args.backend,
            gpu_layers=args.gpu_layers,
            context_length=args.context_length,
            skip_smoke=args.no_smoke,
            detach=args.detach,
            print_token=args.print_token,
        )
        return 0
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
