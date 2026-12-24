"""Persistent creative studio, metering and private compute federation.

Public records contain no credentials. Runtime URLs and notification secrets are
read only by the server, from an atomically written private companion file.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import copy
import hashlib
import io
import ipaddress
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import socket
import sqlite3
import ssl
import tempfile
import threading
import time
import urllib.parse
import zipfile

import httpx
from fastapi.responses import JSONResponse, StreamingResponse
from notebook_channels import NOTEBOOK_PROVIDERS, channel_for

_REAL_ASYNC_CLIENT = httpx.AsyncClient


class StudioError(ValueError):
    def __init__(self, status, message):
        self.status, self.message = status, message
        super().__init__(message)


DEFAULT_SETTINGS = {
    'llm': {'repo': '', 'filename': '', 'sha256': '', 'trust_on_first_use': False, 'context_length': 4096,
            'gpu_layers': 99, 'mode': 'exclusive'},
    'cache': {'max_gb': 30, 'low_watermark_gb': 5, 'sources': [], 'drive_root': '', 'prefetch': True},
    'budgets': {'enabled': False, 'daily_cu': 0, 'session_cu': 0, 'low_remaining_cu': 0,
                'low_remaining_kaggle_hours': 0},
}
KINDS = ('conversations', 'cards', 'nodes', 'notifications', 'workflow-form', 'events')
EVENTS = ('queue_complete', 'queue_failed', 'gpu_ready', 'idle_shutdown', 'budget_exceeded',
          'quota_low', 'consecutive_failures', 'test', '*')
PRIVATE_FIELDS = {'api_key', 'token', 'webhook_url', 'url', 'chat_id'}
DOMESTIC_NODE_PROVIDERS = frozenset({'amd', 'modelscope'})
OVERSEAS_NODE_PROVIDERS = frozenset({'colab', 'kaggle'})


def apply_node_region_source(payload: dict, provider: str | None) -> dict:
    """Adapt model download source/URL to the target GPU node's region.

    - Domestic cloud nodes (AMD Radeon Cloud, ModelScope) prefer hf-mirror over huggingface.co.
    - Overseas cloud nodes (Colab, Kaggle) prefer direct huggingface.co over domestic mirrors.
    - Requests carrying an explicit private token are never routed through a third-party mirror.
    """
    if not isinstance(payload, dict):
        return payload
    prov = str(provider or '').strip().lower()
    if prov not in DOMESTIC_NODE_PROVIDERS and prov not in OVERSEAS_NODE_PROVIDERS:
        return payload
    out = dict(payload)
    domestic = prov in DOMESTIC_NODE_PROVIDERS
    raw_source = str(out.get('source') or '').strip().lower()
    has_token = bool(str(out.get('token') or '').strip())
    if not raw_source or raw_source == 'auto':
        out['source'] = 'hf-mirror' if (domestic and not has_token) else 'huggingface'
        return out
    if raw_source == 'url' and isinstance(out.get('url'), str):
        parsed = urllib.parse.urlsplit(out['url'].strip())
        host = (parsed.hostname or '').lower()
        if domestic and not has_token and parsed.scheme == 'https' and host == 'huggingface.co':
            out['url'] = urllib.parse.urlunsplit(('https', 'hf-mirror.com', parsed.path, parsed.query, ''))
        elif not domestic and parsed.scheme == 'https' and host == 'hf-mirror.com':
            out['url'] = urllib.parse.urlunsplit(('https', 'huggingface.co', parsed.path, parsed.query, ''))
    return out
MAX_BACKUP_BYTES = 500 * 1024 * 1024
MAX_ARCHIVE_BYTES = MAX_BACKUP_BYTES + 12 * 1024 * 1024
MAX_BACKUP_ENTRIES = 5000
MAX_CHAT_IMAGE_DATA_URL_CHARS = 8 * 1024 * 1024
MAX_CHAT_IMAGES_PER_CONVERSATION = 24
MAX_CHAT_CONVERSATION_BYTES = 20 * 1024 * 1024
VALID_IMAGE_DATA_URL_RE = re.compile(r'^data:image/(?:png|jpe?g|webp|gif);base64,[A-Za-z0-9+/=\r\n]+$', re.IGNORECASE)


def public_snapshot(value):
    """Remove nested credentials and signed URL query parameters on export."""
    if isinstance(value, list):
        return [public_snapshot(item) for item in value]
    if isinstance(value, dict):
        return {key: public_snapshot(item) for key, item in value.items()
                if not re.search(r'(?:secret|password|token|api[_-]?key|credential|authorization|cookie|webhook_url|chat_id)$', key, re.I)}
    if isinstance(value, str) and value.startswith(('https://', 'http://')):
        try:
            parsed = urllib.parse.urlsplit(value)
            hostname = parsed.hostname
            if not hostname:
                return ''
            netloc = '[' + hostname + ']' if ':' in hostname else hostname
            if parsed.port:
                netloc += ':' + str(parsed.port)
            return urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, '', ''))
        except ValueError:
            return ''
    return value


def _text(value, key, maximum=20000, empty=True):
    if not isinstance(value, str) or len(value) > maximum or '\x00' in value or (not empty and not value.strip()):
        raise StudioError(400, f'{key} 格式无效')
    return value.strip()


def _number(value, key, minimum=0, maximum=1e9, integer=False):
    if (type(value) not in (int, float) or not math.isfinite(value) or not minimum <= value <= maximum
            or (integer and value != int(value))):
        raise StudioError(400, f'{key} 数值无效')
    return int(value) if integer else value


def _boolean(value, key):
    if type(value) is not bool:
        raise StudioError(400, f'{key} 应为布尔值')
    return value


def _endpoint(value):
    value = _text(value, 'url', 2048, False)
    parsed = urllib.parse.urlsplit(value)
    try:
        valid = parsed.scheme in ('http', 'https') and parsed.hostname and not parsed.username and not parsed.password and not parsed.fragment
        parsed.port
    except ValueError:
        valid = False
    if not valid:
        raise StudioError(400, '地址应为不含用户名、密码或片段的 HTTP(S) URL')
    return value.rstrip('/')


EXTERNAL_PROTOCOLS = {'chat': ('openai', 'claude', 'gemini'), 'image': ('openai', 'nai')}


def external_config(kind, body, previous):
    protocol = _text(body.get('protocol'), 'protocol', 20)
    if protocol not in EXTERNAL_PROTOCOLS[kind]:
        raise StudioError(400, '该用途不支持此协议')
    base = _text(body.get('base_url'), 'Base URL', 1024, False).rstrip('/')
    if not re.fullmatch(r'https://(?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,63}(?::\d{1,5})?(?:/[\w.~-]+)*', base, re.ASCII) or re.search(r'/\.{1,2}(?:/|$)', base):
        raise StudioError(400, '请填写无凭据、无查询参数的公网 HTTPS Base URL')
    _endpoint(base)
    model = _text(body.get('model'), 'model', 160, False)
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.:/-]*', model) or (protocol == 'gemini' and re.search('[:/]', model)):
        raise StudioError(400, '模型 ID 格式无效，Gemini 请只填模型名')
    key = _text(body.get('api_key', ''), 'API Key', 4096)
    if not key and previous.get('base_url') == base and previous.get('protocol') == protocol:
        key = previous.get('api_key', '')
    if not re.fullmatch(r'[!-~]+', key):
        raise StudioError(400, '首次配置或更换协议、地址后请填写 API Key')
    return {'protocol': protocol, 'base_url': base, 'model': model, 'api_key': key, 'revision': secrets.token_hex(12)}


def external_request(kind, config, body):
    if not config or body.get('revision') != config['revision']:
        raise StudioError(409, '外部 API 设置已变更，请刷新后重新选择')
    payload = body.get('payload')
    if not isinstance(payload, dict):
        raise StudioError(400, '缺少请求内容')
    protocol, base, model, key = (config[field] for field in ('protocol', 'base_url', 'model', 'api_key'))
    headers = {}
    if protocol == 'gemini':
        headers['x-goog-api-key'] = key
        path = f'/models/{model}:streamGenerateContent?alt=sse'
        payload = {field: payload[field] for field in ('contents', 'systemInstruction') if field in payload}
    else:
        if protocol == 'claude':
            headers = {'x-api-key': key, 'anthropic-version': '2023-06-01'}
            path = '/messages'
            payload = {'messages': payload.get('messages'), 'system': payload.get('system', ''), 'stream': True, 'max_tokens': 4096}
        else:
            headers['Authorization'] = 'Bearer ' + key
            if kind == 'chat':
                path = '/chat/completions'
                payload = {'messages': payload.get('messages'), 'stream': True}
            elif protocol == 'nai':
                path = '/ai/generate-image'
                headers['Accept'] = 'application/zip'
                params = payload.get('parameters')
                if not isinstance(params, dict):
                    raise StudioError(400, '缺少 NovelAI 参数')
                payload = {'input': payload.get('input'), 'action': 'generate', 'parameters': {**params, 'n_samples': 1}}
            else:
                path = '/images/generations'
                payload = {'prompt': payload.get('prompt'), 'size': payload.get('size'), 'n': 1}
        payload['model'] = model
    if not urllib.parse.urlsplit(base).path and protocol != 'nai':
        base += '/v1beta' if protocol == 'gemini' else '/v1'
    return base + path, headers, payload


async def external_response(kind, config, body):
    url, headers, payload = external_request(kind, config, body)
    target = httpx.URL(url)
    try:
        addresses = await asyncio.get_running_loop().getaddrinfo(target.host, target.port or 443, type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(entry[4][0]).is_global for entry in addresses):
            raise StudioError(400, '外部服务需要公网地址')
        address = next((entry for entry in addresses if entry[0] == socket.AF_INET), addresses[0])[4][0]
        headers['Host'] = target.netloc.decode('ascii')
        client = httpx.AsyncClient(timeout=httpx.Timeout(300, connect=15), follow_redirects=False, trust_env=False)
        upstream = client.build_request('POST', target.copy_with(host=address), headers=headers, json=payload,
                                        extensions={'sni_hostname': target.host})
        try:
            response = await client.send(upstream, stream=True)
        except BaseException:
            await client.aclose()
            raise
    except (OSError, httpx.HTTPError):
        raise StudioError(502, '无法连接外部 API，请检查服务地址和面板出站网络') from None
    mime = response.headers.get('content-type', '').split(';')[0].strip().lower()
    allowed = ('application/json', 'text/event-stream') if kind == 'chat' else (
        'application/json', 'application/zip', 'application/octet-stream', 'image/png', 'image/jpeg', 'image/webp')
    if not response.is_success or mime not in allowed:
        await response.aclose()
        await client.aclose()
        status = response.status_code
        reason = '请检查密钥与权限' if status in (401, 403) else '请检查额度与频率' if status == 429 else '请检查协议、地址、模型和参数'
        raise StudioError(502, f'外部 API 返回异常（HTTP {status}），{reason}')

    async def chunks():
        try:
            async for chunk in response.aiter_bytes():
                yield chunk
        finally:
            await response.aclose()
            await client.aclose()

    return StreamingResponse(chunks(), media_type=mime, headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})


def validate_requirements(value):
    if not isinstance(value, dict) or any(k not in ('min_vram', 'needs_video', 'needs_llm', 'mode', 'node_id', 'preferred_models') for k in value):
        raise StudioError(400, '节点路由条件无效')
    out = {'min_vram': _number(value.get('min_vram', 0), 'min_vram', 0, 2048),
           'needs_video': _boolean(value.get('needs_video', False), 'needs_video'),
           'needs_llm': _boolean(value.get('needs_llm', False), 'needs_llm')}
    mode = value.get('mode', 'image')
    if mode not in ('image', 'video', 'llm', 'cheapest', 'balanced'):
        raise StudioError(400, '路由 mode 无效')
    out['mode'] = mode
    if value.get('node_id') is not None:
        out['node_id'] = _text(value['node_id'], 'node_id', 100, False)
    if 'preferred_models' in value:
        models = value['preferred_models']
        if not isinstance(models, list) or len(models) > 20 or any(not isinstance(m, str) or len(m) > 240 for m in models):
            raise StudioError(400, 'preferred_models 格式无效')
        out['preferred_models'] = [m.strip() for m in models if m.strip()]
    return out


def _validate_gguf_relpath(fn: str) -> None:
    parts = fn.split('/')
    if (len(fn) > 240 or '\\' in fn or ':' in fn or fn.startswith('/')
            or any(not part or part.startswith('.') for part in parts)
            or not fn.lower().endswith('.gguf')):
        raise StudioError(400, '请选择安全的 GGUF 文件路径')


def _validate_sha256_hex(raw: object, key: str) -> str:
    digest = _text(raw, key, 64).lower()
    if digest and not re.fullmatch('[0-9a-f]{64}', digest):
        raise StudioError(400, f'{key} 应为 64 位十六进制摘要')
    return digest


def _validate_content_parts(parts):
    if not 1 <= len(parts) <= 16:
        raise StudioError(400, '单条多模态消息分片数应为 1–16')
    cleaned, text_chars, image_count, part_bytes = [], 0, 0, 0
    for part in parts:
        if not isinstance(part, dict):
            raise StudioError(400, '对话消息分片格式无效')
        kind = part.get('type')
        if kind == 'text':
            value = _text(part.get('text'), 'content', 100000)
            text_chars += len(value)
            part_bytes += len(value)
            cleaned.append({'type': 'text', 'text': value})
        elif kind == 'image_url':
            img = part.get('image_url')
            if not isinstance(img, dict):
                raise StudioError(400, '图片消息缺少 image_url 对象')
            url = img.get('url')
            if not isinstance(url, str) or len(url) > MAX_CHAT_IMAGE_DATA_URL_CHARS or not VALID_IMAGE_DATA_URL_RE.fullmatch(url):
                raise StudioError(400, '图片仅支持不超过 8 MB Base64 的 PNG/JPEG/WEBP/GIF Data URL')
            item = {'url': url}
            if 'detail' in img and img['detail'] is not None:
                detail = _text(img['detail'], 'detail', 16, False)
                if detail not in ('auto', 'low', 'high'):
                    raise StudioError(400, '图片 detail 参数无效')
                item['detail'] = detail
            image_count += 1
            part_bytes += len(url)
            cleaned.append({'type': 'image_url', 'image_url': item})
        else:
            raise StudioError(400, '不支持的消息分片类型')
    return cleaned, text_chars, image_count, part_bytes


def validate_messages(value):
    if not isinstance(value, list) or not 1 <= len(value) <= 500:
        raise StudioError(400, 'messages 应为 1–500 条对话消息')
    out, total_text, total_images, total_bytes = [], 0, 0, 0
    for row in value:
        if not isinstance(row, dict) or row.get('role') not in ('system', 'developer', 'user', 'assistant', 'tool'):
            raise StudioError(400, '对话消息角色无效')
        role = row['role']
        raw_content = row.get('content')
        if raw_content is None and role == 'assistant':
            item = {'role': role, 'content': None}
        elif isinstance(raw_content, list):
            parts, text_chars, image_count, part_bytes = _validate_content_parts(raw_content)
            total_text += text_chars
            total_images += image_count
            total_bytes += part_bytes
            item = {'role': role, 'content': parts}
        else:
            text_val = _text(raw_content, 'content', 100000)
            total_text += len(text_val)
            total_bytes += len(text_val)
            item = {'role': role, 'content': text_val}
        if role == 'assistant' and isinstance(row.get('tool_calls'), list):
            item['tool_calls'] = row['tool_calls']
        if role == 'assistant' and isinstance(row.get('reasoning_content'), str):
            item['reasoning_content'] = row['reasoning_content'][:100000]
        if role == 'tool' and isinstance(row.get('tool_call_id'), str):
            item['tool_call_id'] = row['tool_call_id'][:200]
        if isinstance(row.get('name'), str) and row['name']:
            item['name'] = row['name'][:200]
        out.append(item)
    if total_text > 500000 or total_images > MAX_CHAT_IMAGES_PER_CONVERSATION or total_bytes > MAX_CHAT_CONVERSATION_BYTES:
        raise StudioError(400, '对话内容或图片总体积过大')
    return out


def _llm_gateway_payload(config: dict, force_clear_mmproj: bool = False) -> dict:
    """Strip empty optional mmproj fields unless explicitly clearing an active mmproj."""
    out = dict(config)
    if not out.get('mmproj_filename'):
        for key in ('mmproj_filename', 'mmproj_sha256', 'mmproj_trust_on_first_use', 'mmproj_size', 'mmproj_url'):
            out.pop(key, None)
        if force_clear_mmproj:
            out['mmproj_filename'] = ''
            out['mmproj_sha256'] = ''
            out['mmproj_url'] = ''
    return out


def validate_settings(value, previous=None):
    if not isinstance(value, dict) or any(k not in DEFAULT_SETTINGS for k in value):
        raise StudioError(400, '工作室设置格式无效')
    out = copy.deepcopy(previous or DEFAULT_SETTINGS)
    allowed = {'llm': {'source', 'repo', 'filename', 'url', 'sha256', 'trust_on_first_use', 'size', 'context_length', 'gpu_layers', 'mode', 'model',
                       'mmproj_filename', 'mmproj_url', 'mmproj_sha256', 'mmproj_trust_on_first_use', 'mmproj_size', 'speculative_type', 'draft_tokens'},
               'cache': {'max_gb', 'low_watermark_gb', 'sources', 'drive_root', 'prefetch'},
               'budgets': {'enabled', 'daily_cu', 'session_cu', 'low_remaining_cu', 'low_remaining_kaggle_hours'}}
    for group, patch in value.items():
        if not isinstance(patch, dict) or any(k not in allowed[group] for k in patch):
            raise StudioError(400, f'{group} 设置字段无效')
        out[group].update(copy.deepcopy(patch))
    llm, cache, budget = out['llm'], out['cache'], out['budgets']
    for key in ('source', 'repo', 'filename', 'mmproj_filename', 'model'):
        if key in llm:
            llm[key] = _text(llm[key], key, 300)
    if llm.get('source', 'hf') not in ('hf', 'r2', 'drive', 'local'):
        raise StudioError(400, 'LLM source 应为 hf、r2、drive 或 local')
    for url_key in ('url', 'mmproj_url'):
        if url_key in llm and llm[url_key]:
            llm[url_key] = _endpoint(llm[url_key])
            if urllib.parse.urlsplit(llm[url_key]).query:
                raise StudioError(400, 'LLM 下载地址不能包含查询凭据')
    llm['sha256'] = _validate_sha256_hex(llm.get('sha256', ''), 'sha256')
    llm['trust_on_first_use'] = _boolean(llm.get('trust_on_first_use', False), 'trust_on_first_use')
    if 'mmproj_sha256' in llm:
        llm['mmproj_sha256'] = _validate_sha256_hex(llm.get('mmproj_sha256', ''), 'mmproj_sha256')
    if 'mmproj_trust_on_first_use' in llm:
        llm['mmproj_trust_on_first_use'] = _boolean(llm['mmproj_trust_on_first_use'], 'mmproj_trust_on_first_use')
    llm['context_length'] = _number(llm['context_length'], 'context_length', 512, 1048576, True)
    llm['gpu_layers'] = _number(llm['gpu_layers'], 'gpu_layers', 0, 999, True)
    if llm.get('speculative_type', 'none') not in ('none', 'draft-mtp'):
        raise StudioError(400, '投机解码类型应为 none 或 draft-mtp')
    if 'draft_tokens' in llm:
        llm['draft_tokens'] = _number(llm['draft_tokens'], 'draft_tokens', 1, 8, True)
    for fn_key in ('filename', 'mmproj_filename'):
        if llm.get(fn_key):
            _validate_gguf_relpath(llm[fn_key])
    if 'size' in llm:
        llm['size'] = _number(llm['size'], 'size', 1, 500 * 1024**3, True)
    if 'mmproj_size' in llm:
        llm['mmproj_size'] = _number(llm['mmproj_size'], 'mmproj_size', 1, 20 * 1024**3, True)
    if llm['mode'] not in ('exclusive', 'coexist'):
        raise StudioError(400, 'LLM mode 应为 exclusive 或 coexist')
    for key in ('max_gb', 'low_watermark_gb'):
        cache[key] = _number(cache[key], key, 0, 10000)
    if cache['low_watermark_gb'] > cache['max_gb']:
        raise StudioError(400, '缓存低水位不能高于高水位')
    if not isinstance(cache['sources'], list) or len(cache['sources']) > 100:
        raise StudioError(400, 'sources 应为最多 100 个缓存资产')
    clean_sources = []
    for source in cache['sources']:
        if not isinstance(source, dict) or any(k not in ('name', 'source', 'repo', 'filename', 'url', 'sha256', 'size', 'target', 'trust_on_first_use') for k in source):
            raise StudioError(400, '缓存资产格式无效')
        entry = copy.deepcopy(source)
        for key in ('name', 'source', 'repo', 'filename', 'sha256'):
            if key in entry:
                entry[key] = _text(entry[key], key, 300)
        if entry.get('source') not in ('hf', 'drive', 'r2', 'local'):
            raise StudioError(400, '缓存 source 应为 hf、drive、r2 或 local')
        for key in ('name', 'filename'):
            if key in entry:
                value = entry[key]
                parts = value.split('/')
                if (not value or len(value) > 240 or '\\' in value or ':' in value
                        or any(not part or part.startswith('.') for part in parts)
                        or PurePosixPath(value).suffix.lower() not in ('.gguf', '.safetensors', '.pt', '.pth', '.bin', '.onnx')):
                    raise StudioError(400, '缓存模型文件路径无效')
        if not entry.get('name', entry.get('filename')):
            raise StudioError(400, '缓存资产需要模型文件名')
        if entry['source'] == 'hf' and not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', entry.get('repo', '')):
            raise StudioError(400, '缓存 HF repo 必须为 owner/repository')
        if 'url' in entry:
            entry['url'] = _endpoint(entry['url'])
            if urllib.parse.urlsplit(entry['url']).query:
                raise StudioError(400, '缓存源不能持久保存带查询凭据的 URL')
        if entry['source'] == 'r2' and not entry.get('url', '').startswith('https://'):
            raise StudioError(400, 'R2 缓存源必须使用 HTTPS')
        entry['trust_on_first_use'] = _boolean(entry.get('trust_on_first_use', False), 'trust_on_first_use')
        if entry.get('sha256') and not re.fullmatch('[0-9A-Fa-f]{64}', entry['sha256']):
            raise StudioError(400, '缓存 sha256 无效')
        if not entry.get('sha256') and not entry['trust_on_first_use']:
            raise StudioError(400, '缓存模型需提供 sha256，或明确启用首次下载指纹锁定')
        if 'size' in entry:
            entry['size'] = _number(entry['size'], 'size', 1, 500 * 1024**3, True)
        if entry.get('target'):
            target = _text(entry['target'], 'target', 240, False)
            parts = PurePosixPath(target).parts
            if ('\\' in target or ':' in target or target.startswith('/') or len(parts) < 2
                    or any(part.startswith('.') for part in parts)
                    or parts[0] not in ('loras', 'checkpoints', 'diffusion_models', 'unet', 'clip',
                                        'text_encoders', 'vae', 'controlnet', 'upscale_models', 'embeddings')
                    or PurePosixPath(target).suffix.lower() not in ('.gguf', '.safetensors', '.pt', '.pth', '.bin', '.onnx')):
                raise StudioError(400, '缓存 target 必须位于受控 ComfyUI 模型分类目录')
            entry['target'] = PurePosixPath(target).as_posix()
        clean_sources.append(entry)
    cache['sources'] = clean_sources
    cache['drive_root'] = _text(cache.get('drive_root', ''), 'drive_root', 1024)
    cache['prefetch'] = _boolean(cache.get('prefetch', True), 'prefetch')
    budget['enabled'] = _boolean(budget['enabled'], 'enabled')
    for key in ('daily_cu', 'session_cu', 'low_remaining_cu', 'low_remaining_kaggle_hours'):
        budget[key] = _number(budget.get(key, 0), key, 0, 1e9)
    return out


class StudioStore:
    def __init__(self, path, secret_path=None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.secret_path = Path(secret_path or self.path.with_suffix('.secrets.json'))
        self.lock = threading.RLock()
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS studio_records(kind TEXT NOT NULL,id TEXT NOT NULL,value TEXT NOT NULL,updated_at INTEGER NOT NULL,PRIMARY KEY(kind,id))')
            db.execute('CREATE TABLE IF NOT EXISTS usage_ledger(id TEXT PRIMARY KEY,account_id TEXT NOT NULL,mode TEXT NOT NULL,timestamp INTEGER NOT NULL,remaining REAL,burn_rate REAL NOT NULL DEFAULT 0,consumed REAL NOT NULL DEFAULT 0)')
            db.execute('CREATE INDEX IF NOT EXISTS usage_time ON usage_ledger(timestamp)')
            # A task is counted once, even when the modal and the global task list
            # poll the same gateway. Keep media metadata and request bodies out.
            db.execute('''CREATE TABLE IF NOT EXISTS usage_activity(
                id TEXT PRIMARY KEY, timestamp INTEGER NOT NULL, project TEXT NOT NULL,
                provider TEXT, name TEXT, inference_ms INTEGER, hourly_rate REAL, download_bytes INTEGER)''')
            db.execute('CREATE INDEX IF NOT EXISTS activity_time ON usage_activity(timestamp)')
        self.path.chmod(0o600)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        try:
            with db:
                yield db
        finally:
            db.close()

    def _secrets(self):
        if not self.secret_path.exists():
            return {}
        try:
            data = json.loads(self.secret_path.read_text(encoding='utf-8'))
            if not isinstance(data, dict):
                raise ValueError()
            return data
        except (ValueError, OSError):
            raise StudioError(503, '私密配置读取失败，请检查数据目录') from None

    def _save_secrets(self, value):
        self.secret_path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix='.studio-', dir=self.secret_path.parent)
        try:
            os.chmod(temp_name, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump(value, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_name, self.secret_path)
            self.secret_path.chmod(0o600)
        finally:
            Path(temp_name).unlink(missing_ok=True)

    def get(self, kind, ident, default=None):
        with self.connect() as db:
            row = db.execute('SELECT value FROM studio_records WHERE kind=? AND id=?', (kind, ident)).fetchone()
        return json.loads(row[0]) if row else copy.deepcopy(default)

    def listing(self, kind):
        with self.connect() as db:
            rows = db.execute('SELECT value FROM studio_records WHERE kind=? ORDER BY updated_at DESC,id', (kind,)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def put(self, kind, ident, value):
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO studio_records VALUES (?,?,?,?)',
                       (kind, ident, json.dumps(value, ensure_ascii=False, allow_nan=False), int(time.time() * 1000)))
        return copy.deepcopy(value)

    def remove(self, kind, ident):
        with self.lock:
            with self.connect() as db:
                result = db.execute('DELETE FROM studio_records WHERE kind=? AND id=?', (kind, ident))
                if not result.rowcount:
                    raise StudioError(404, '记录不存在')
            private = self._secrets()
            private.pop(kind + ':' + ident, None)
            self._save_secrets(private)

    def settings(self):
        return validate_settings(self.get('settings', 'main', {}))

    def save_settings(self, value):
        return self.put('settings', 'main', validate_settings(value, self.settings()))

    def upsert(self, kind, value, ident=None):
        if kind not in KINDS or kind in ('events', 'workflow-form') or not isinstance(value, dict):
            raise StudioError(400, '工作室记录格式无效')
        ident = ident or value.get('id') or secrets.token_hex(10)
        if not isinstance(ident, str) or not re.fullmatch('[A-Za-z0-9_.-]{1,100}', ident):
            raise StudioError(400, '记录 id 无效')
        with self.lock:
            old = self.get(kind, ident, {})
            incoming = {**old, **value, 'id': ident}
            out = {'id': ident, 'name': _text(incoming.get('name', '新会话' if kind == 'conversations' else ''), 'name', 120, False),
                   'created_at': old.get('created_at', int(time.time() * 1000)), 'updated_at': int(time.time() * 1000)}
            private = self._secrets()
            secret_key = kind + ':' + ident
            secret = dict(private.get(secret_key, {}))
            if kind == 'conversations':
                out.pop('name', None)
                out['title'] = _text(incoming.get('title', '新对话'), 'title', 160, False)
                messages = incoming.get('messages', [])
                out['messages'] = validate_messages(messages) if messages else []
                out['model'] = _text(incoming.get('model', ''), 'model', 300)
                out['system_prompt'] = _text(incoming.get('system_prompt', ''), 'system_prompt')
            elif kind == 'cards':
                for key in ('prompt', 'negative_prompt'):
                    out[key] = _text(incoming.get(key, ''), key)
                references = incoming.get('reference_images', [])
                if not isinstance(references, list) or len(references) > 6:
                    raise StudioError(400, '角色卡参考图最多 6 张')
                if __package__:
                    from .queue_store import validate_media_asset
                else:
                    from queue_store import validate_media_asset
                out['reference_images'] = [validate_media_asset(asset) for asset in references]
                if any(not asset['name'].endswith('.png') for asset in out['reference_images']):
                    raise StudioError(400, '角色卡参考图仅支持 PNG')
                loras = incoming.get('loras', [])
                if not isinstance(loras, list) or len(loras) > 20:
                    raise StudioError(400, 'LoRA 最多 20 项')
                out['loras'] = []
                for lora in loras:
                    if not isinstance(lora, dict):
                        raise StudioError(400, 'LoRA 格式无效')
                    out['loras'].append({'name': _text(lora.get('name'), 'LoRA name', 300, False),
                                         'strength': _number(lora.get('strength', 1), 'strength', -4, 4)})
            elif kind == 'nodes':
                provider = incoming.get('provider', 'external')
                if provider not in ('kaggle', 'colab', 'external', *NOTEBOOK_PROVIDERS):
                    raise StudioError(400, '节点 provider 无效')
                out['provider'] = provider
                out['managed'] = _boolean(incoming.get('managed', False), 'managed')
                if out['managed'] and provider != 'colab':
                    raise StudioError(400, 'managed 生命周期目前支持 Colab 节点')
                if provider in NOTEBOOK_PROVIDERS:
                    try:
                        channel = channel_for(provider, incoming.get('instance_type'))
                    except ValueError as exc:
                        raise StudioError(400, str(exc)) from None
                    out['instance_type'] = channel['instance_type']
                elif value.get('instance_type'):
                    raise StudioError(400, 'instance_type 仅支持 Notebook 渠道')
                if out['managed']:
                    out['account_id'] = _text(incoming.get('account_id', ''), 'account_id', 100, False)
                    out['accelerator'] = incoming.get('accelerator', 'T4')
                    if out['accelerator'] not in ('T4', 'L4', 'G4', 'V100', 'A100', 'H100'):
                        raise StudioError(400, '节点 accelerator 无效')
                    for key in ('high_ram', 'auto_queue', 'dual_port'):
                        out[key] = _boolean(incoming.get(key, False), key)
                    out['min_vram_gb'] = _number(incoming.get('min_vram_gb', 0), 'min_vram_gb', 0, 160)
                    if incoming.get('model_dataset'):
                        out['model_dataset'] = _text(incoming['model_dataset'], 'model_dataset', 160)
                        if out['model_dataset'] != 'huggingface' and not re.fullmatch(r'[A-Za-z0-9_-]+/[A-Za-z0-9_-]+', out['model_dataset']):
                            raise StudioError(400, '模型数据集应为 owner/name')
                if incoming.get('url'):
                    out['url'] = _endpoint(incoming.get('url'))
                    if urllib.parse.urlsplit(out['url']).query:
                        raise StudioError(400, '节点 URL 不能含查询参数，请使用 api_key 字段')
                out['enabled'] = _boolean(incoming.get('enabled', True), 'enabled')
                out['max_concurrency'] = _number(incoming.get('max_concurrency', 8 if out.get('deploy_profile') == 'llm-only' else 1), 'max_concurrency', 1, 32, True)
                if incoming.get('account_id'):
                    out['account_id'] = _text(incoming['account_id'], 'account_id', 100, False)
                for key, maximum in (('vram_gb', 2048), ('load', 1), ('cost_per_hour', 1e6)):
                    out[key] = _number(incoming.get(key, 0), key, 0, maximum)
                if 'deploy_profile' in incoming:
                    dp = incoming.get('deploy_profile') or 'hybrid'
                    if dp not in ('hybrid', 'llm-only', 'image-lite', 'video'):
                        raise StudioError(400, '节点 deploy_profile 无效')
                    out['deploy_profile'] = dp
                caps = incoming.get('capabilities', ['image'])
                if not isinstance(caps, list) or any(v not in ('image', 'video', 'llm') for v in caps):
                    raise StudioError(400, '节点 capabilities 无效')
                out['capabilities'] = list(dict.fromkeys(caps))
                if 'api_key' in value:
                    secret['api_key'] = _text(value['api_key'], 'api_key', 4096)
                direct = provider in ('external', *NOTEBOOK_PROVIDERS)
                out['configured'] = out['key_configured'] = bool(secret.get('api_key')) if direct else bool(secret.get('api_key')) or not out.get('url')
                if direct and not out.get('url'):
                    out.update(enabled=False, configured=False, key_configured=False)
            elif kind == 'notifications':
                channel_type = incoming.get('type', 'ntfy')
                if channel_type not in ('telegram', 'discord', 'bark', 'ntfy', 'feishu', 'dingtalk', 'webhook'):
                    raise StudioError(400, '通知渠道 type 无效')
                out['type'] = channel_type
                out['enabled'] = _boolean(incoming.get('enabled', True), 'enabled')
                events = incoming.get('events', list(EVENTS[:-1]))
                if not isinstance(events, list) or any(v not in EVENTS for v in events):
                    raise StudioError(400, '通知 events 无效')
                out['events'] = list(dict.fromkeys(events))
                for key in ('url', 'token', 'chat_id'):
                    if key in value:
                        secret[key] = _endpoint(value[key]) if key == 'url' and value[key] else _text(value[key], key, 4096)
                out['configured'] = bool(secret.get('token') and secret.get('chat_id')) if channel_type == 'telegram' else bool(secret.get('url'))
            if kind in ('nodes', 'notifications'):
                private[secret_key] = secret
                self._save_secrets(private)
            return self.put(kind, ident, out)

    def private(self, kind, ident):
        return self._secrets().get(kind + ':' + ident, {})

    def route(self, requirements):
        requirements = validate_requirements(requirements)
        capability = 'llm' if requirements['needs_llm'] or requirements['mode'] == 'llm' else 'video' if requirements['needs_video'] or requirements['mode'] == 'video' else 'image'
        candidates = [node for node in self.listing('nodes') if node.get('enabled') and node.get('vram_gb', 0) >= requirements['min_vram']
                      and capability in node.get('capabilities', [])]
        if not candidates:
            raise StudioError(503, '没有符合任务要求的已启用计算节点')
        if requirements['mode'] == 'cheapest':
            candidates.sort(key=lambda node: (node.get('cost_per_hour', 0), node.get('load', 0), node['id']))
        else:
            candidates.sort(key=lambda node: (node.get('load', 0), node.get('cost_per_hour', 0), node['id']))
        return candidates[0]

    def sample(self, account_id, mode, remaining, burn_rate=0, timestamp=None):
        account_id = _text(account_id, 'account_id', 100, False)
        if mode not in ('image', 'video', 'llm', 'idle'):
            raise StudioError(400, '用量模式无效')
        remaining = _number(remaining, 'remaining', 0, 1e12)
        burn_rate = _number(burn_rate, 'burn_rate', 0, 1e9)
        timestamp = int(time.time() * 1000) if timestamp is None else _number(timestamp, 'timestamp', 0, 2**53, True)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            previous = db.execute('SELECT id,account_id,mode,timestamp,remaining,burn_rate,consumed FROM usage_ledger WHERE account_id=? ORDER BY timestamp DESC LIMIT 1', (account_id,)).fetchone()
            if previous and timestamp <= previous[3]:
                # Late/concurrent responses cannot rewind the balance baseline
                # or change the mode for the next accounting interval.
                return {**dict(zip(('id', 'account_id', 'mode', 'timestamp', 'remaining', 'burn_rate', 'consumed'), previous)), 'ignored': True}
            previous_mode = db.execute("SELECT value FROM studio_records WHERE kind='usage-mode' AND id=?", (account_id,)).fetchone()
            consumed = max(0, previous[4] - remaining) if previous else 0
            attribution = json.loads(previous_mode[0])['mode'] if previous_mode else previous[2] if previous else mode
            item = {'id': secrets.token_hex(12), 'account_id': account_id, 'mode': attribution if consumed else mode, 'timestamp': timestamp,
                    'remaining': remaining, 'burn_rate': burn_rate, 'consumed': consumed}
            db.execute('INSERT INTO usage_ledger VALUES (:id,:account_id,:mode,:timestamp,:remaining,:burn_rate,:consumed)', item)
            # The next interval starts in the mode observed now, independently
            # from the mode to which this completed interval was attributed.
            db.execute('INSERT OR REPLACE INTO studio_records VALUES (?,?,?,?)', ('usage-mode', account_id, json.dumps({'mode': mode}), timestamp))
        return item

    def record_generation(self, job, hourly_rate):
        result = job.get('result') or {}
        elapsed = result.get('inference_ms')
        if type(elapsed) is not int or elapsed < 0:
            return
        project = (job.get('snapshot') or {}).get('project')
        if not isinstance(project, str) or len(project) > 80:
            project = ''
        if not hourly_rate or hourly_rate <= 0:
            hourly_rate = None
        with self.connect() as db:
            db.execute('''INSERT OR IGNORE INTO usage_activity
                (id,timestamp,project,provider,name,inference_ms,hourly_rate) VALUES (?,?,?,?,?,?,?)''',
                ('job:' + job['id'], job['completed_at'], project.strip(),
                 result.get('provider'), result.get('name'), elapsed, hourly_rate))
            db.execute('DELETE FROM usage_activity WHERE timestamp<?', (int(time.time() * 1000) - 31 * 86400000,))

    def record_downloads(self, tasks, project=None):
        """Merge observed model transfers, excluding the previous attempt's checkpoint."""
        now = int(time.time() * 1000)
        cutoff = now - 31 * 86400000
        updates = []
        for task in tasks if isinstance(tasks, list) else []:
            if not isinstance(task, dict):
                continue
            ident = task.get('id')
            size, resumed = task.get('downloaded_bytes'), task.get('resumed_bytes', 0)
            updated = task.get('updated_at', now)
            if (not isinstance(ident, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', ident)
                    or type(size) is not int or type(resumed) is not int or not 0 <= resumed <= size <= 500 * 1024**3
                    or type(updated) is not int or updated < cutoff):
                continue
            # Gateway task IDs are random and can be seen through both a pool
            # alias and the primary node. A stale poll cannot rewind a transfer.
            updates.append(('download:' + ident, min(now, updated), project or '', size - resumed))
        if not updates:
            return
        with self.connect() as db:
            db.executemany('''INSERT INTO usage_activity (id,timestamp,project,download_bytes)
                VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                    project=CASE WHEN usage_activity.project='' THEN excluded.project ELSE usage_activity.project END,
                    timestamp=max(usage_activity.timestamp,excluded.timestamp),
                    download_bytes=max(usage_activity.download_bytes,excluded.download_bytes)
                WHERE excluded.download_bytes>usage_activity.download_bytes
                   OR (excluded.project<>'' AND usage_activity.project='')''', updates)
            if db.total_changes:
                db.execute('DELETE FROM usage_activity WHERE timestamp<?', (cutoff,))

    def project_usage(self, since, samples, gallery):
        with self.connect() as db:
            activity = db.execute('''SELECT project,provider,name,inference_ms,hourly_rate,download_bytes
                FROM usage_activity WHERE timestamp>=?''', (since,)).fetchall()
        # Most users assign a project by moving the finished work in the
        # gallery. Follow the first output only, even for multi-output jobs.
        identities = [(provider, name) for _, provider, name, *_ in activity if provider and name]
        assigned = {}
        with gallery._connect() as db:
            for offset in range(0, len(identities), 300):
                chunk = identities[offset:offset + 300]
                marks = ','.join(['(?,?)'] * len(chunk))
                for provider, name, metadata in db.execute(
                        f'SELECT provider,name,metadata FROM gallery_images WHERE (provider,name) IN (VALUES {marks})',
                        [value for identity in chunk for value in identity]):
                    assigned[provider, name] = json.loads(metadata).get('project') or ''
        groups = {}
        for project, provider, name, elapsed, rate, size in activity:
            project = assigned.get((provider, name), project)
            row = groups.setdefault(project, {'project': project, 'jobs': 0, 'inference_ms': None,
                                               'inference_cost': None, 'download_bytes': None})
            if size is not None:
                row['download_bytes'] = (row['download_bytes'] or 0) + size
            if elapsed is not None:
                if rate and (not row['jobs'] or row['inference_cost'] is not None):
                    row['inference_cost'] = (row['inference_cost'] or 0) + elapsed * rate / 3600000
                else:
                    row['inference_cost'] = None
                row['inference_ms'] = (row['inference_ms'] or 0) + elapsed
                row['jobs'] += 1

        # Consumption is attributed to the previous mode only when the balance
        # decreased. Long gaps between samples do not establish uptime.
        previous, idle_ms = {}, None
        for sample in samples:
            account, timestamp = sample['account_id'], sample['timestamp']
            gap = timestamp - previous.get(account, timestamp)
            previous[account] = timestamp
            if sample['consumed'] > 0 and 0 < gap <= 150000:
                idle_ms = (idle_ms or 0) + (gap if sample['mode'] == 'idle' else 0)
        budget = self.settings()['budgets']
        daily_limit = budget['daily_cu'] if budget['enabled'] else 0
        day_start = int(time.time() // 86400 * 86400000)
        return {'rows': sorted(groups.values(), key=lambda row: (not row['project'], row['project'])),
                'idle_ms': idle_ms,
                'idle_cu': sum(item['consumed'] for item in samples if item['mode'] == 'idle') if samples else None,
                'budget_enabled': bool(daily_limit or budget['enabled'] and budget['session_cu']),
                'daily_limit': daily_limit,
                'daily_consumed': sum(item['consumed'] for item in samples if item['timestamp'] >= day_start)}

    def usage(self, period='day', since=None, *, gallery=None):
        days = {'day': 1, 'week': 7, 'month': 30}
        if period not in days:
            raise StudioError(400, 'period 应为 day、week 或 month')
        since = int(time.time() * 1000) - days[period] * 86400000 if since is None else since
        with self.connect() as db:
            rows = db.execute('SELECT id,account_id,mode,timestamp,remaining,burn_rate,consumed FROM usage_ledger WHERE timestamp>=? ORDER BY timestamp', (since,)).fetchall()
        keys = ('id', 'account_id', 'mode', 'timestamp', 'remaining', 'burn_rate', 'consumed')
        items = [dict(zip(keys, row)) for row in rows]
        accounts, modes = {}, {}
        for item in items:
            account = accounts.setdefault(item['account_id'], {'account_id': item['account_id'], 'consumed': 0, 'remaining': item['remaining'], 'burn_rate': 0})
            account.update(remaining=item['remaining'], burn_rate=item['burn_rate'])
            account['consumed'] += item['consumed']
            modes[item['mode']] = modes.get(item['mode'], 0) + item['consumed']
        total = sum(item['consumed'] for item in items)
        report = {'period': period, 'items': items, 'accounts': list(accounts.values()), 'by_mode': modes,
                'total_consumed': total, 'summary': {'consumed': total,
                    'remaining': sum(row['remaining'] for row in accounts.values() if row['remaining'] is not None) if any(row['remaining'] is not None for row in accounts.values()) else None,
                    'burn_rate': sum(row['burn_rate'] for row in accounts.values()), 'by_mode': modes,
                    'by_account': {key: row['consumed'] for key, row in accounts.items()}}}
        if gallery is not None:
            report['project_usage'] = self.project_usage(since, items, gallery)
        return report

    def event(self, event, message):
        item = {'id': secrets.token_hex(10), 'event': event, 'message': _text(message, 'message', 2000), 'timestamp': int(time.time() * 1000)}
        self.put('events', item['id'], item)
        with self.connect() as db:
            db.execute("DELETE FROM studio_records WHERE kind='events' AND id NOT IN (SELECT id FROM studio_records WHERE kind='events' ORDER BY updated_at DESC LIMIT 200)")
        return item

    def export(self):
        records = [{'kind': 'settings', 'id': 'main', 'value': self.settings(), 'updated_at': int(time.time() * 1000)}]
        for kind in ('conversations', 'cards', 'nodes', 'notifications', 'workflow-form'):
            for row in self.listing(kind):
                if kind == 'notifications':
                    row['enabled'] = False
                    row.pop('url', None)
                    row['configured'] = False
                if kind == 'nodes':
                    row.pop('url', None)
                    row.update(enabled=False, configured=False, key_configured=False)
                records.append({'kind': kind, 'id': row['id'], 'value': row, 'updated_at': row.get('updated_at', 0)})
        return {'version': 1, 'records': records, 'media_included': False}

    def restore(self, value):
        if not isinstance(value, dict) or value.get('version') != 1 or not isinstance(value.get('records'), list):
            raise StudioError(400, '备份格式无效')
        records = value['records']
        if len(records) > 5000:
            raise StudioError(400, '备份记录格式无效或数量过多')
        usage = value.get('usage', [])
        if not isinstance(usage, list) or len(usage) > 10000:
            raise StudioError(400, '用量备份格式无效或数量过多')
        clean_usage, usage_ids = [], set()
        for item in usage:
            if not isinstance(item, dict):
                raise StudioError(400, '用量备份格式无效')
            ident = _text(item.get('id'), 'usage.id', 100, False)
            if not re.fullmatch('[A-Za-z0-9_.-]+', ident) or ident in usage_ids:
                raise StudioError(400, '用量备份 id 无效或重复')
            usage_ids.add(ident)
            if item.get('mode') not in ('image', 'video', 'llm', 'idle'):
                raise StudioError(400, '用量备份模式无效')
            clean_usage.append({'id': ident, 'account_id': _text(item.get('account_id'), 'account_id', 100, False),
                'mode': item['mode'], 'timestamp': _number(item.get('timestamp'), 'timestamp', 0, 2**53, True),
                'remaining': None if item.get('remaining') is None else _number(item['remaining'], 'remaining', 0, 1e12),
                'burn_rate': _number(item.get('burn_rate', 0), 'burn_rate', 0, 1e9),
                'consumed': _number(item.get('consumed', 0), 'consumed', 0, 1e12)})
        # Validate the complete import in an isolated store before mutating live state.
        with tempfile.TemporaryDirectory(prefix='koma-restore-') as directory:
            check = StudioStore(Path(directory) / 'studio.sqlite3')
            for record in records:
                if not isinstance(record, dict) or record.get('kind') not in (*KINDS[:-1], 'settings') or not isinstance(record.get('value'), dict):
                    raise StudioError(400, '备份记录格式无效')
                kind, ident = record['kind'], record.get('id')
                row = copy.deepcopy(record['value'])
                if not isinstance(ident, str) or not re.fullmatch(r'[A-Za-z0-9_.\-\u4e00-\u9fff]{1,100}', ident):
                    raise StudioError(400, '备份记录 id 无效')
                if any(key in row for key in ('api_key', 'token', 'password', 'credentials', 'refresh_token', 'client_secret', 'webhook_url')):
                    raise StudioError(400, '备份不得包含私密凭据')
                if kind == 'notifications' and 'url' in row:
                    raise StudioError(400, '备份不得包含通知地址')
                if kind == 'settings':
                    if ident != 'main':
                        raise StudioError(400, '备份设置 id 无效')
                    check.save_settings(row)
                elif kind == 'workflow-form':
                    if not isinstance(row.get('values', {}), dict):
                        raise StudioError(400, '工作流表单备份格式无效')
                    check.put(kind, ident, {key: row.get(key, {} if key == 'values' else []) for key in ('values', 'locked', 'hidden')})
                else:
                    check.upsert(kind, row, ident)
            staged = check.export()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            for record in staged['records']:
                db.execute('INSERT OR REPLACE INTO studio_records VALUES (?,?,?,?)', (record['kind'], record['id'], json.dumps(record['value'], ensure_ascii=False), int(time.time() * 1000)))
            for item in clean_usage:
                db.execute('INSERT OR IGNORE INTO usage_ledger VALUES (:id,:account_id,:mode,:timestamp,:remaining,:burn_rate,:consumed)', item)
        return {'ok': True, 'imported': len(staged['records']), 'usage_imported': len(clean_usage), 'media_included': False, 'credentials_required': True}


async def read_json(request, maximum=1024 * 1024):
    if request.headers.get('content-type', '').split(';')[0].strip().lower() != 'application/json':
        raise StudioError(415, '请使用 application/json')
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > maximum:
            raise StudioError(413, '请求体过大')
    try:
        value = json.loads(data.decode('utf-8'), parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if not isinstance(value, dict):
            raise ValueError()
        return value
    except (ValueError, UnicodeError):
        raise StudioError(400, '请求体应为有效 UTF-8 JSON 对象') from None


def notify(store, channel, event, message, attachment=None):
    secret = store.private('notifications', channel['id'])
    kind = channel['type']
    if not channel.get('configured'):
        raise StudioError(400, '请先配置通知渠道')
    headers, payload = {}, {'event': event, 'message': message}
    if attachment is not None and (not isinstance(attachment, dict)
            or attachment.get('name') != 'thumbnail.jpg' or attachment.get('content_type') != 'image/jpeg'
            or not isinstance(attachment.get('data'), bytes) or not 0 < len(attachment['data']) <= 1024 * 1024):
        raise StudioError(400, '通知附件格式无效')
    url = secret.get('url', '')
    if kind == 'telegram':
        token = secret.get('token', '')
        if not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]+', token):
            raise StudioError(400, 'Telegram token 格式无效')
        url = 'https://api.telegram.org/bot' + token + ('/sendPhoto' if attachment else '/sendMessage')
        payload = {'chat_id': secret['chat_id'], 'caption': message[:1024]} if attachment else {'chat_id': secret['chat_id'], 'text': message}
    elif kind == 'discord':
        payload = {'content': message}
    elif kind == 'bark':
        payload = {'title': 'Koma Studio', 'body': message}
    elif kind == 'feishu':
        payload = {'msg_type': 'text', 'content': {'text': message}}
    elif kind == 'dingtalk':
        payload = {'msgtype': 'text', 'text': {'content': message}}
    elif kind == 'ntfy':
        headers = {'Title': 'Koma Studio', 'Tags': event}
        if secret.get('token'):
            headers['Authorization'] = 'Bearer ' + secret['token']
    try:
        with httpx.Client(timeout=15, follow_redirects=False) as client:
            if attachment and kind in ('telegram', 'discord'):
                field = 'photo' if kind == 'telegram' else 'files[0]'
                data = payload if kind == 'telegram' else {'payload_json': json.dumps(payload, ensure_ascii=False)}
                response = client.post(url, headers=headers, data=data,
                    files={field: (attachment['name'], attachment['data'], attachment['content_type'])})
            elif attachment and kind == 'ntfy':
                response = client.post(url, headers={**headers, 'Filename': attachment['name'],
                    'Content-Type': attachment['content_type']}, params={'message': message}, content=attachment['data'])
            else:
                response = client.post(url, headers=headers, content=message.encode('utf-8')) if kind == 'ntfy' else client.post(url, headers=headers, json=payload)
        if response.status_code >= 300:
            raise StudioError(502, '通知投递失败，请检查地址与凭据')
        # HTTP 200 can still represent a provider-specific rejected message.
        if 'json' in response.headers.get('content-type', ''):
            body = response.json()
            if isinstance(body, dict) and (body.get('ok') is False or body.get('errcode', body.get('code', 0)) not in (0, None)):
                raise StudioError(502, '通知平台拒绝了消息，请检查配置')
        return {'ok': True}
    except (httpx.HTTPError, ValueError):
        raise StudioError(502, '通知投递失败，请检查地址与凭据') from None


def _extract_probe_hardware(info, provider=''):
    """Extract normalized extended hardware & region metadata from gateway /health payload."""
    out = {}
    for key in ('vram_used_gb', 'vram_total_gb', 'vram_free_gb', 'cpu_percent', 'cpu_cores',
                'ram_used_gb', 'ram_free_gb', 'ram_total_gb', 'disk_free_gb', 'disk_total_gb',
                'queue_running', 'queue_pending'):
        val = info.get(key)
        if val is not None and not isinstance(val, bool):
            out[key] = _number(val, key, 0, 1_000_000)
    for key, limit in (('gpu_arch', 64), ('compute_capability', 24), ('gpu_backend', 24),
                       ('driver_version', 40), ('pytorch_version', 60), ('cpu_model', 120)):
        val = info.get(key)
        if isinstance(val, str) and val.strip():
            out[key] = val.strip()[:limit]
    for key in ('bf16_supported', 'fp8_supported', 'fp16_supported', 'int8_supported'):
        val = info.get(key)
        if isinstance(val, bool):
            out[key] = val
    if provider in ('colab', 'kaggle'):
        out['region'] = 'overseas'
        out['recommended_source'] = 'huggingface'
    elif provider in ('amd', 'modelscope'):
        out['region'] = 'domestic'
        out['recommended_source'] = 'hf-mirror'
    elif provider == 'local':
        out['region'] = 'local'
        out['recommended_source'] = 'hf-mirror'
    return out


class StudioService:
    def __init__(self, panel, store):
        self.panel, self.store = panel, store
        self.llm_active = 0
        self.llm_lock = threading.Lock()
        self.budget_tripped = bool(store.get('guards', 'budget', {}).get('tripped'))
        self.last_sample = 0
        self.last_kaggle_sample = 0
        self.last_phase = None
        self.failure_count = 0
        self.session_started = int(time.time() * 1000)
        self.node_lock = threading.RLock()
        self.node_jobs = {}
        self.active_modes = {}
        self._chat_http_pool = None
        if __package__:
            from .studio_nodes import StudioNodes
            from .prompt_cache import PrefixCacheStabilizer
        else:
            from studio_nodes import StudioNodes
            from prompt_cache import PrefixCacheStabilizer
        self.nodes = StudioNodes(self)
        self._prefix_cache = PrefixCacheStabilizer()

    def emit(self, event, message, attachment=None):
        self.store.event(event, message)
        def send():
            for channel in self.store.listing('notifications'):
                if channel.get('enabled') and (event in channel.get('events', []) or '*' in channel.get('events', [])):
                    try:
                        notify(self.store, channel, event, message, attachment)
                    except StudioError:
                        self.panel.log.warning('通知投递失败（已省略渠道地址和凭据）')
        threading.Thread(target=send, daemon=True).start()

    def gateway(self, requirements=None, node_id=None):
        if node_id == 'primary':
            node_id = None
        if node_id:
            node = self.store.get('nodes', _text(node_id, 'node_id', 100, False))
            if not node:
                raise StudioError(404, '计算节点不存在')
            return self.node_gateway(node)
        if requirements:
            return self.reserve_gateway(requirements, None)
        url = self.panel.STATE.get('url')
        if not url:
            raise StudioError(503, '请先启动 GPU 引擎')
        return url, self.panel.gateway_headers(), None

    def health_node(self, node):
        secret = self.store.private('nodes', node['id'])
        checked_at = int(time.time() * 1000)
        notebook = node['provider'] in NOTEBOOK_PROVIDERS
        health = {'online': False, 'checked_at': checked_at, 'vram_gb': node.get('vram_gb', 0),
                  'load': node.get('load', 0), 'capabilities': []}
        if notebook:
            health['auth_status'] = 'unverified'
        url, headers = node.get('url'), {'Authorization': 'Bearer ' + secret.get('api_key', '')}
        if node.get('managed'):
            status = self.nodes.snapshot(node)
            url = status.get('url') if status.get('phase') == 'ready' else None
            health['vram_gb'] = status.get('vram_gb') or node.get('vram_gb', 0)
        elif node['provider'] in ('kaggle', 'colab') and not node.get('url'):
            ready = node['provider'] == self.panel.CFG.get('runtime_provider') and self.panel.STATE.get('phase') == 'ready'
            url = self.panel.STATE.get('url') if ready else None
            headers = self.panel.gateway_headers()
        if url and (not notebook or secret.get('api_key')):
            probe_started = time.monotonic()
            try:
                with httpx.Client(timeout=10, follow_redirects=False) as client:
                    response = client.get(url.rstrip('/') + '/health', headers=headers)
                    if notebook and response.status_code in (401, 403):
                        health['auth_status'] = 'rejected'
                    response.raise_for_status()
                    info = response.json()
                    if not isinstance(info, dict):
                        raise ValueError()
                    if notebook:
                        # Koma exposes /health publicly, even for a stale connection code.
                        models = client.get(url.rstrip('/') + '/v1/models', headers=headers)
                        if models.status_code in (401, 403):
                            health['auth_status'] = 'rejected'
                        models.raise_for_status()
                        payload = models.json()
                        if not isinstance(payload, dict) or not isinstance(payload.get('data'), list):
                            raise ValueError()
                        health['auth_status'] = 'verified'
                online = info.get('status') == 'ok' if 'status' in info else info.get('ok') is True
                capabilities = info.get('capabilities', node.get('capabilities', []))
                if not isinstance(capabilities, list) or any(not isinstance(value, str) for value in capabilities):
                    raise ValueError()
                capabilities = [value for value in node.get('capabilities', []) if value in capabilities
                                and (value != 'llm' or info.get('llm_ready') is not False)
                                and (value not in ('image', 'video') or info.get('comfy_ready') is not False)]
                health = {**health, 'online': online and (not notebook or bool(capabilities)), 'capabilities': capabilities,
                          'latency_ms': round((time.monotonic() - probe_started) * 1000, 1),
                          'vram_gb': _number(info.get('vram_total_gb', info.get('vram_gb', info.get('gpu_vram_gb', node.get('vram_gb', 0)))), 'vram_gb', 0, 2048),
                          'load': _number(info.get('load', node.get('load', 0)), 'load', 0, 10000),
                          **_extract_probe_hardware(info, node.get('provider') or ''),
                          'gpu_name': str(info.get('gpu_name') or '')[:120],
                          'cached_models': [str(m) for m in (info.get('cached_models') or [])[:100] if isinstance(m, str)],
                          'loaded_llm': info.get('loaded_llm') if isinstance(info.get('loaded_llm'), str) else None}
            except (httpx.HTTPError, ValueError, TypeError):
                health['latency_ms'] = round((time.monotonic() - probe_started) * 1000, 1)
        with self.store.lock:
            current = self.store.get('nodes', node['id'])
            if not current:
                raise StudioError(404, '计算节点已删除')
            if current.get('updated_at') != node.get('updated_at'):
                return {'ok': bool(current.get('health', {}).get('online')), 'item': current,
                        'health': current.get('health', {})}
            updated = self.store.put('nodes', node['id'], {**current, 'health': health})
        return {'ok': health['online'], 'item': updated, 'health': health}

    def probe_primary(self, refresh=True):
        provider = self.panel.CFG.get('runtime_provider') or 'kaggle'
        provider_name = {'amd': 'AMD Radeon Cloud', 'modelscope': '魔搭', 'local': '本地',
                         'colab': 'Colab', 'kaggle': 'Kaggle'}.get(provider, provider)
        state = dict(self.panel.STATE or {})
        phase = state.get('phase') or 'off'
        checked_at = int(time.time() * 1000)
        url = state.get('url') if phase == 'ready' else None
        health = {
            'online': phase == 'ready' and bool(url),
            'checked_at': checked_at,
            'vram_gb': state.get('gpu_vram_gb') or 0,
            'load': 0,
            'capabilities': state.get('capabilities', ['image', 'video']) if phase == 'ready' else [],
            'loaded_llm': state.get('loaded_llm') if phase == 'ready' else None,
            'gpu_name': str(state.get('gpu_accelerator') or '')[:120],
        }
        if refresh and url:
            probe_started = time.monotonic()
            try:
                response = None
                for attempt in range(2):
                    try:
                        with httpx.Client(timeout=8, follow_redirects=False) as client:
                            response = client.get(url.rstrip('/') + '/health', headers=self.panel.gateway_headers())
                        break
                    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadError, httpx.RemoteProtocolError):
                        if attempt == 0:
                            time.sleep(0.35)
                            continue
                        raise
                if response.status_code >= 300:
                    raise ValueError()
                info = response.json()
                online = info.get('status') == 'ok' if 'status' in info else info.get('ok') is True
                raw_caps = info.get('capabilities')
                capabilities = [c for c in raw_caps if isinstance(c, str)] if isinstance(raw_caps, list) else []
                health = {
                    'online': online,
                    'checked_at': int(time.time() * 1000),
                    'latency_ms': round((time.monotonic() - probe_started) * 1000, 1),
                    'capabilities': capabilities,
                    'vram_gb': _number(info.get('vram_total_gb', info.get('vram_gb', info.get('gpu_vram_gb', state.get('gpu_vram_gb') or 0))), 'vram_gb', 0, 2048),
                    'load': _number(info.get('load', 0), 'load', 0, 10000),
                    **_extract_probe_hardware(info, provider),
                    'gpu_name': str(info.get('gpu_name') or state.get('gpu_accelerator') or '')[:120],
                    'cached_models': [str(m) for m in (info.get('cached_models') or [])[:100] if isinstance(m, str)],
                    'loaded_llm': info.get('loaded_llm') if isinstance(info.get('loaded_llm'), str) else None,
                }
            except (httpx.HTTPError, ValueError, TypeError):
                health['online'] = False
                health['latency_ms'] = round((time.monotonic() - probe_started) * 1000, 1)
        return {
            'id': 'primary',
            'is_primary': True,
            'name': '主引擎 · ' + provider_name,
            'provider': provider,
            'phase': phase,
            'detail': str(state.get('detail') or ''),
            'enabled': True,
            'managed': self.panel._runtime_managed(),
            'capabilities': health.get('capabilities', []),
            'vram_gb': health.get('vram_gb', 0),
            'health': health,
        }

    def probe_all(self, refresh=True):
        nodes = self.store.listing('nodes')
        if not refresh:
            return {'ok': True, 'probed_at': int(time.time() * 1000), 'primary': self.probe_primary(refresh=False), 'nodes': nodes}
        def _probe_one(node):
            if not node.get('enabled', True):
                return node
            try:
                return self.health_node(node).get('item', node)
            except Exception:
                return node
        workers = min(8, max(2, len(nodes) + 1))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            primary_future = pool.submit(self.probe_primary, True)
            node_futures = [pool.submit(_probe_one, node) for node in nodes]
            primary = primary_future.result()
            probed_nodes = [future.result() for future in node_futures]
        return {'ok': True, 'probed_at': int(time.time() * 1000), 'primary': primary, 'nodes': probed_nodes}

    def _colab_credentials(self, account_id=''):
        setup = self.panel.ENGINE_SETUP
        accounts_info = setup.list_colab_accounts()
        target_id = str(account_id or '').strip() or accounts_info.get('active_id') or ''
        if not target_id:
            return None, '', accounts_info.get('accounts', [])
        with setup._lock:
            vault = setup._load_colab_vault_unlocked()
            account = next((entry for entry in vault['accounts'] if entry['id'] == target_id), None)
            if not account:
                raise StudioError(404, '未找到指定的 Google / Colab 账号')
            return copy.deepcopy(account['credentials']), target_id, accounts_info.get('accounts', [])

    def list_drive_models(self, account_id='', query='', category=''):
        if __package__:
            from .colab_oauth import ColabOAuthError, list_drive_models as fetch_drive_models
        else:
            from colab_oauth import ColabOAuthError, list_drive_models as fetch_drive_models
        creds, resolved_id, accounts = self._colab_credentials(account_id)
        if not creds:
            return {
                'ok': True,
                'authorized': False,
                'account_id': '',
                'accounts': accounts,
                'items': [],
                'summary': {'total': 0, 'lora': 0, 'gguf': 0},
            }
        try:
            result = fetch_drive_models(creds, query=query, category=category)
        except ColabOAuthError as exc:
            raise StudioError(exc.status, exc.message) from None
        return {**result, 'account_id': resolved_id, 'accounts': accounts}

    def dispatch_drive_model(self, body):
        if __package__:
            from .colab_oauth import ColabOAuthError, refresh_access_token, classify_drive_model
        else:
            from colab_oauth import ColabOAuthError, refresh_access_token, classify_drive_model
        raw_id = _text(body.get('file_id'), 'file_id', 500, False)
        match = re.search(r'(?:/file/d/|/d/|[?&]id=)([A-Za-z0-9_-]{10,160})', raw_id)
        file_id = match.group(1) if match else raw_id
        if not re.fullmatch(r'[A-Za-z0-9_-]{4,160}', file_id):
            raise StudioError(400, 'Google Drive 文件 ID 或链接无效')
        filename = _text(body.get('filename'), 'filename', 240, False)
        info = classify_drive_model(filename)
        if not info:
            raise StudioError(400, '仅支持下发 .safetensors（LoRA）或 .gguf（模型）文件')
        target_dir = _text(body.get('target_dir') or info['default_target_dir'], 'target_dir', 40, False)
        node_id = body.get('node_id') or ''
        mode = str(body.get('mode') or 'oauth').strip().lower()
        if mode == 'public_link':
            return self.call('POST', '/cache/download', {
                'source': 'url',
                'url': f'https://drive.usercontent.google.com/download?id={file_id}&export=download&confirm=t',
                'filename': filename,
                'target_dir': target_dir,
            }, node_id=node_id)
        creds, _, _ = self._colab_credentials(body.get('account_id') or '')
        if not creds:
            raise StudioError(409, '请先完成 Google / Colab 网页授权')
        try:
            access_token = refresh_access_token(creds)
        except ColabOAuthError as exc:
            raise StudioError(exc.status, exc.message) from None
        download_url = f'https://www.googleapis.com/drive/v3/files/{file_id}?alt=media'
        return self.call('POST', '/cache/download', {
            'source': 'gdrive',
            'url': download_url,
            'filename': filename,
            'target_dir': target_dir,
            'token': access_token,
        }, node_id=node_id)

    def select_node(self, requirements, job_id=None, node_id=None):
        if self.budget_tripped:
            raise StudioError(409, 'CU 预算已达到上限，请调整预算后再继续')
        requirements = validate_requirements(requirements)
        capability = 'llm' if requirements['needs_llm'] or requirements['mode'] == 'llm' else 'video' if requirements['needs_video'] or requirements['mode'] == 'video' else 'image'
        stale = []
        now_ms = time.time() * 1000
        for node in self.store.listing('nodes'):
            if node_id and node['id'] != node_id:
                continue
            if not node.get('enabled') or capability not in node.get('capabilities', []):
                continue
            health = node.get('health', {})
            # A probe during model cutover can leave the chosen node marked
            # offline. Recheck before routing, never replay an inference POST.
            if (now_ms - health.get('checked_at', 0) > 30000 or
                    (node_id and capability == 'llm' and
                     (not health.get('online') or 'llm' not in health.get('capabilities', [])))):
                stale.append(node)
        for node in stale:
            self.health_node(node)
        preferred = set(requirements.get('preferred_models') or [])
        with self.node_lock:
            candidates = []
            for node in self.store.listing('nodes'):
                if node_id and node['id'] != node_id:
                    continue
                if not node.get('enabled') or capability not in node.get('capabilities', []):
                    continue
                health = node.get('health', {})
                active = sum(1 for value in self.node_jobs.values() if value == node['id'])
                load = health.get('load', node.get('load', 0)) + active
                max_conc = node.get('max_concurrency', 1)
                if capability == 'llm':
                    # llama-server queues concurrent chat requests internally; prevent
                    # 503 rejections when agent clients issue parallel title/tool calls.
                    max_conc = max(max_conc, 8)
                if (not health.get('online') or health.get('vram_gb', node.get('vram_gb', 0)) < requirements['min_vram']
                        or capability not in health.get('capabilities', node.get('capabilities', []))
                        or load >= max_conc):
                    continue
                cached = set(health.get('cached_models') or [])
                if health.get('loaded_llm'):
                    cached.add(health['loaded_llm'])
                affinity = 0 if not preferred or preferred.intersection(cached) else 1
                score = (affinity, node.get('cost_per_hour', 0), load) if requirements['mode'] == 'cheapest' else (affinity, load, node.get('cost_per_hour', 0))
                candidates.append((score, node['id'], node))
            if not candidates:
                raise StudioError(503, '没有符合显存、能力和负载条件的在线节点')
            candidates.sort(key=lambda row: (row[0], row[1]))
            node = candidates[0][2]
            if job_id:
                self.node_jobs[job_id] = node['id']
            return node

    def reserve_gateway(self, requirements, job_id, node_id=None):
        node = self.select_node(requirements, job_id, node_id)
        try:
            return self.node_gateway(node)
        except Exception:
            if job_id:
                self.release_node(job_id)
            raise

    def node_gateway(self, node):
        if node.get('managed'):
            status = self.nodes.snapshot(node)
            secret = self.store.private('nodes', node['id'])
            if status.get('phase') != 'ready' or not status.get('url'):
                raise StudioError(503, '托管节点尚未就绪')
            return status['url'], {'Authorization': 'Bearer ' + secret['api_key']}, node
        if node['provider'] in ('kaggle', 'colab') and not node.get('url'):
            if not self.panel.STATE.get('url'):
                raise StudioError(503, '计算节点引擎尚未就绪')
            return self.panel.STATE['url'], self.panel.gateway_headers(), node
        secret = self.store.private('nodes', node['id'])
        if not node.get('url'):
            raise StudioError(409, '所选计算节点尚未配置网关地址')
        if not secret.get('api_key'):
            raise StudioError(409, '所选计算节点尚未配置网关密钥')
        return node['url'], {'Authorization': 'Bearer ' + secret['api_key']}, node

    def release_node(self, job_id):
        with self.node_lock:
            self.node_jobs.pop(job_id, None)
            self.active_modes.pop(job_id, None)

    def begin_job(self, job_id, mode, node=None):
        if mode not in ('image', 'video', 'llm'):
            raise StudioError(400, '活动任务模式无效')
        account_id = node.get('account_id') if node else None
        if not account_id and (node is None or node.get('provider') == 'colab' and not node.get('url')):
            if self.panel.CFG.get('runtime_provider') == 'colab':
                account_id = self.panel.ENGINE_SETUP.list_colab_accounts().get('active_id')
        with self.node_lock:
            self.active_modes[job_id] = {'node_id': node.get('id') if node else None,
                                         'account_id': account_id, 'mode': mode,
                                         'hourly_rate': node.get('cost_per_hour') if node else None}

    def track_downloads(self, response, project=None):
        tasks = response.get('items') if 'items' in response else [response.get('task')]
        try:
            self.store.record_downloads(tasks, project)
        except sqlite3.Error:
            # Retrying a successful POST because of a metering error could
            # start another transfer. Keep the gateway response authoritative.
            self.panel.log.warning('模型下载用量写入失败')
        return response

    def call(self, method, path, body=None, requirements=None, node_id=None):
        url, headers, _ = self.gateway(requirements, node_id)
        return self._call_gateway(url, headers, method, path, body)

    @staticmethod
    def _call_gateway(url, headers, method, path, body=None):
        retryable = (httpx.ConnectError, httpx.ConnectTimeout) if str(method).upper() != 'GET' else (
            httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadError, httpx.RemoteProtocolError,
        )
        try:
            response = None
            for attempt in range(2):
                try:
                    with httpx.Client(timeout=httpx.Timeout(180, connect=10), follow_redirects=False) as client:
                        response = client.request(method, url.rstrip('/') + path, json=body, headers=headers)
                    break
                except retryable:
                    if attempt == 0:
                        time.sleep(0.35)
                        continue
                    raise
            if path.startswith('/llm/deploy'):
                if response.status_code in (404, 405):
                    raise StudioError(409, '此节点版本不支持网页换模型，请用新版对话启动包重新接入')
                if response.status_code == 409:
                    raise StudioError(409, '节点正在切换模型或任务已变化，请刷新进度后再试')
                if response.status_code in (401, 403):
                    raise StudioError(403, '节点鉴权失败，请重新导入该实例的节点文件')
            if response.status_code >= 300:
                raise StudioError(503 if response.status_code == 503 else 502, 'GPU 工作室请求失败，请检查引擎、模型和配置')
            value = response.json()
            if not isinstance(value, dict):
                raise ValueError()
            return value
        except StudioError:
            raise
        except (httpx.HTTPError, ValueError):
            raise StudioError(502, 'GPU 工作室连接失败，请检查引擎状态') from None

    async def model_deployment(self, method, path, body, query):
        if __package__:
            from .model_catalog import model_options, search_models
        else:
            from model_catalog import model_options, search_models

        if path == 'llm/search' and method == 'POST':
            return await search_models(body.get('q'))
        if method != 'POST' and (method != 'GET' or path != 'llm/deploy'):
            raise StudioError(405, '请求方法不支持')
        # Never fall through to primary if an explicit target disappears.
        node_id = _text((query if method == 'GET' else body).get('node_id', ''), 'node_id', 100)
        if not node_id:
            if path == 'llm/options':
                return await model_options(body.get('repo'), body.get('source', 'hf'))
            raise StudioError(400, '请先选择要部署的算力节点')
        if path == 'llm/deploy' and method == 'POST' and self.budget_tripped:
            raise StudioError(409, 'CU 预算已达到上限，请调整预算后再继续')
        url, headers, node = self.gateway(node_id=node_id)
        if node is not None:
            if not node.get('enabled') or 'llm' not in node.get('capabilities', []):
                raise StudioError(409, '请选择已启用且支持对话的节点')
            if not node.get('managed') and not node.get('url'):
                raise StudioError(409, '该节点没有独立网关，请明确选择主引擎或接入节点地址')

        async def call(verb, endpoint, payload=None):
            # Capacity checks, dispatch and the returned API address must refer to the same gateway.
            return await asyncio.to_thread(self._call_gateway, url, headers, verb, endpoint, payload)

        def display(status):
            # A remote gateway may have additional private fields. Only return the UI contract.
            allowed = ('supported', 'state', 'installed', 'running', 'current_model', 'active_chats',
                       'gpu_total_bytes', 'disk_free_bytes', 'id', 'filename', 'repo', 'model', 'total', 'context_length',
                       'source', 'answer', 'rollback', 'downloaded', 'bytes_per_second', 'phase', 'current_engine', 'strata_sha256')
            result = {k: status[k] for k in allowed if k in status}
            message = status.get('error') or ''
            key = headers.get('Authorization', '').removeprefix('Bearer ')
            if message and (not isinstance(message, str) or len(message) > 300 or not message.isprintable()
                            or (key and key in message)
                            or re.search(r'://|bearer\b|token|api[_-]?key|password|signature=|authorization', message, re.I)):
                message = '部署失败，请检查节点上的私有日志或换一个版本重试'
            result['failure_message'] = message
            base = public_snapshot(url)
            if base.startswith(('https://', 'http://')):
                result['base_url'] = base.rstrip('/') + '/v1'
            return result

        if path == 'llm/deploy/cancel':
            ident = _text(body.get('id'), '任务编号', 100, False)
            return display(await call('POST', '/llm/deploy/cancel', {'id': ident}))
        if method == 'GET':
            status = await call('GET', '/llm/deploy')
            # Older deployment gateways only expose the active context via /llm/status.
            if status.get('running') and 'context_length' not in status:
                try:
                    live = await call('GET', '/llm/status')
                except StudioError:
                    live = {}
                cfg = live.get('config') or {}
                if live.get('running') and cfg.get('model') == status.get('current_model'):
                    status['context_length'] = cfg.get('context_length')
            return display(status)

        status, cache = await asyncio.gather(call('GET', '/llm/deploy'), call('GET', '/cache/status'))
        if not status.get('supported') or not status.get('installed'):
            raise StudioError(409, '请先用支持对话的启动包接入算力节点')
        provider = (node or {}).get('provider') or self.panel.CFG.get('runtime_provider')
        default_source = 'hf-mirror' if provider in ('amd', 'modelscope') else 'hf'
        limit = cache.get('config', {}).get('max_bytes')
        used = cache.get('bytes')
        remaining = max(0, limit - used) if type(limit) is int and type(used) is int else None
        reserve = status.get('min_free_bytes', 5 * 1024**3)
        options = await model_options(body.get('repo'), body.get('source', default_source),
            gpu_total_bytes=status.get('gpu_total_bytes'), disk_free_bytes=cache.get('free_bytes'),
            cached_files=cache.get('items'), min_free_bytes=reserve,
            cache_remaining_bytes=remaining)
        # Offer only the smallest whole-GiB increase that fits on this node.
        gib = 1024**3
        free = cache.get('free_bytes')
        if all(type(n) is int and n >= 0 for n in (used, limit, free, reserve)):
            for file in options['files']:
                required = (used + file['size'] + gib - 1) // gib
                if file['blocked'] and required <= 10240 and file['size'] <= free - reserve:
                    file['raise_cache_to_gib'] = required
        # Bind long context to the exact weight and tested AMD memory class.
        preset = None
        if options['repo'].lower() == 'master-is-six/qwen4-35b-a3b-rp-uncensored-gguf':
            from notebooks.llm_presets import get_template
            preset = get_template('qwen4-35b-a3b-rp-uncensored-q5')
        for file in options['files']:
            file['context_length'] = 8192
            file['engines'] = ['llama.cpp']
            if file['sha256'] and file['sha256'] == status.get('strata_sha256'):
                file['engines'].append('strata')
            if preset and file['sha256'] == preset['files'][0]['sha256']:
                long_context = provider == 'amd' and options['gpu_total_bytes'] >= 47 * gib
                file['context_length'] = preset['context_length'] if long_context else 32768
        if path == 'llm/options':
            return options
        # The chooser is advisory. Recheck the exact artifact against server-side metadata.
        chosen = next((f for f in options['files'] if all(f[k] == body.get(k)
                       for k in ('filename', 'size', 'sha256'))), None)
        if not chosen:
            raise StudioError(409, '模型文件或版本已变化，请重新搜索并确认')
        if path == 'llm/cache-limit':
            requested = body.get('raise_cache_to_gib')
            if type(requested) is not int or requested != chosen.get('raise_cache_to_gib'):
                raise StudioError(409, '缓存额度或可用空间已变化，请重新选择版本')
            if status.get('state') in ('downloading', 'starting', 'testing'):
                raise StudioError(409, '请等待当前部署任务完成再调整缓存')
            await call('POST', '/cache/config', {'max_bytes': requested * gib})
            updated = await call('GET', '/cache/status')
            if updated.get('config', {}).get('max_bytes') != requested * gib:
                raise StudioError(409, '未能确认新的缓存上限，请刷新后重试')
            return {'ok': True, 'max_gib': requested}
        if chosen['blocked']:
            raise StudioError(409, chosen['warning'])
        filename = chosen['filename']
        alias = re.sub(r'[^a-zA-Z0-9_.-]+', '-', PurePosixPath(filename).stem).strip('-.')[:96].lower()
        config = {k: options[k] for k in ('repo', 'source', 'revision')}
        config.update({k: chosen[k] for k in ('filename', 'size', 'sha256')})
        config.update(model=alias or 'gguf-' + chosen['sha256'][:12], context_length=chosen['context_length'])
        engine = body.get('engine', 'llama.cpp')
        if engine not in chosen['engines']:
            raise StudioError(409, '所选引擎与当前节点或权重不匹配，请刷新后重试')
        if engine == 'strata':
            config['engine'] = engine
        if preset and chosen['sha256'] == preset['files'][0]['sha256']:
            config['model'] = preset['model']
            if provider == 'amd':
                config['gpu_layers'] = preset['gpu_layers']
        return display(await call('POST', '/llm/deploy', config))

    def mode(self):
        return self.mode_for()

    def mode_for(self, account_id=None, node_id=None):
        """Account-isolated activity attribution; mixed jobs use fixed priority.

        A provider balance cannot split concurrent jobs on the same account.
        Its interval uses video > image > llm, while separate accounts never
        inherit one another's workload mode.
        """
        with self.node_lock:
            activities = [value['mode'] for value in self.active_modes.values()
                          if (account_id is None or value.get('account_id') == account_id)
                          and (node_id is None or value.get('node_id') == node_id)]
        for mode in ('video', 'image', 'llm'):
            if mode in activities:
                return mode
        if account_id is not None or node_id is not None:
            return 'idle'
        jobs = self.panel.QUEUE_STORE.list_jobs().get('items', [])
        running = [job for job in jobs if job.get('status') == 'running']
        if any(job.get('snapshot', {}).get('job_type') in ('video', 'seedvr2') for job in running):
            return 'video'
        if running:
            return 'image'
        with self.llm_lock:
            if self.llm_active:
                return 'llm'
        return 'idle'

    def sample_official(self, account_id=None):
        if self.panel.CFG.get('runtime_provider') != 'colab' and not account_id:
            raise StudioError(409, 'CU 采样仅适用于 Colab 账号')
        setup = self.panel.ENGINE_SETUP
        accounts = setup.list_colab_accounts()
        account_id = account_id or accounts.get('active_id')
        if not account_id:
            raise StudioError(409, '请先配置 Colab 账号')
        # Capture credentials and account identity together before leaving the lock.
        with setup._lock:
            vault = setup._load_colab_vault_unlocked()
            account = next((entry for entry in vault['accounts'] if entry['id'] == account_id), None)
            if not account:
                raise StudioError(409, 'Colab 活动账号已变更，请重试')
            credentials = copy.deepcopy(account['credentials'])
        try:
            with httpx.Client(timeout=20, follow_redirects=False) as client:
                response = client.post('https://oauth2.googleapis.com/token', data={
                    'grant_type': 'refresh_token', 'client_id': credentials['client_id'],
                    'client_secret': credentials.get('client_secret', ''), 'refresh_token': credentials['refresh_token']})
                response.raise_for_status()
                token = response.json()['access_token']
                response = client.get('https://colab.research.google.com/tun/m/ccu-info', headers={'Authorization': 'Bearer ' + token})
                response.raise_for_status()
                raw = response.text
                if raw.startswith(")]}'"):
                    raw = raw.split('\n', 1)[-1]
                data = json.loads(raw)
            remaining, burn_rate = self._consumption(data)
            item = self.store.sample(account_id, self.mode_for(account_id=account_id), remaining, burn_rate)
            self.enforce_budget(item)
            return item
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            raise StudioError(502, 'Colab 官方用量查询失败，请检查账号授权') from None

    @staticmethod
    def _consumption(data):
        if not isinstance(data, dict):
            raise ValueError()
        remaining = next((data[key] for key in ('currentBalance', 'remainingComputeUnits', 'remaining', 'balance', 'computeUnits') if key in data), None)
        burn = next((data[key] for key in ('consumptionRateHourly', 'consumptionRate', 'burnRate', 'burn_rate') if key in data), 0)
        if isinstance(remaining, dict):
            remaining = remaining.get('balance', remaining.get('remaining'))
        return _number(remaining, 'remaining', 0, 1e12), _number(burn, 'burn_rate', 0, 1e9)

    def enforce_budget(self, sample):
        budget = self.store.settings()['budgets']
        if not budget['enabled']:
            self.budget_tripped = False
            if self.store.get('guards', 'budget'):
                self.store.remove('guards', 'budget')
            return False
        now = time.time()
        day_start = int(now // 86400 * 86400000)
        daily = self.store.usage(since=day_start)['total_consumed']
        starts = []
        active_id = self.panel.ENGINE_SETUP.list_colab_accounts().get('active_id')
        primary_intent = self.panel.POWER.snapshot()
        if (self.panel.CFG.get('runtime_provider') == 'colab' and sample['account_id'] == active_id
                and primary_intent.get('desired') == 'on' and self.panel.STATE.get('phase') != 'off'):
            starts.append(self.panel.POWER.snapshot().get('boot_at', 0) * 1000)
        for node in self.store.listing('nodes'):
            if node.get('managed') and node.get('account_id') == sample['account_id']:
                node_state = self.nodes.snapshot(node)
                if node_state.get('desired') == 'on' and node_state.get('phase') != 'off':
                    starts.append(node_state.get('boot_at', 0) * 1000)
        session_started = min((value for value in starts if value > 0), default=self.session_started)
        session = self.store.usage(since=session_started)['summary']['by_account'].get(sample['account_id'], 0)
        hit = ((budget['daily_cu'] and daily >= budget['daily_cu']) or
               (budget['session_cu'] and session >= budget['session_cu']) or
               (budget['low_remaining_cu'] and sample['remaining'] <= budget['low_remaining_cu']))
        if not hit and not self.budget_tripped:
            warnings = []
            for key, label, start, spent, limit in (
                    ('daily', '每日', day_start, daily, budget['daily_cu']),
                    ('session:' + sample['account_id'], '本次运行', session_started, session, budget['session_cu'])):
                if not limit or spent < limit * 0.8:
                    continue
                marker = {'start': int(start), 'limit': limit}
                with self.store.lock:
                    if self.store.get('budget-warning', key) == marker:
                        continue
                    self.store.put('budget-warning', key, marker)
                warnings.append(f'{label}已用 {spent:.2f} / {limit:.2f} CU')
            if warnings:
                self.emit('quota_low', 'CU 预算已用至少 80%，' + '，'.join(warnings))
        if hit and not self.budget_tripped:
            self.budget_tripped = True
            self.store.put('guards', 'budget', {'tripped': True, 'account_id': sample['account_id'],
                'at': int(now * 1000), 'daily_consumed': daily, 'session_consumed': session,
                'session_started': int(session_started), 'remaining': sample.get('remaining')})
            # Persist the stop intent; existing lifecycle control verifies the
            # owned runtime's release before ever reporting phase=off.
            self.panel.request_stop('工作室 CU 预算达到上限')
            for node in self.store.listing('nodes'):
                if node.get('managed'):
                    try:
                        self.nodes.power(node, 'off')
                    except StudioError:
                        pass
            self.emit('budget_exceeded', 'CU 预算达到上限，已请求释放当前拥有的 GPU 运行时')
        if budget['low_remaining_cu'] and sample['remaining'] <= budget['low_remaining_cu']:
            previous = self.store.get('guards', 'low_quota', {})
            if previous.get('account_id') != sample['account_id'] or now - previous.get('at', 0) >= 3600:
                self.store.put('guards', 'low_quota', {'account_id': sample['account_id'], 'at': now})
                self.emit('quota_low', 'Colab 账户剩余 CU 低于设置阈值')
        return bool(hit)

    def budget_guard_still_exceeded(self, budget, guard):
        """Re-evaluate a persisted trip against the current thresholds and ledger."""
        if not budget['enabled']:
            return False
        account_id = guard.get('account_id')
        if not isinstance(account_id, str) or not account_id:
            # An older or malformed guard has no safe account scope to recalculate.
            return True
        now = time.time()
        day_start = int(now // 86400 * 86400000)
        daily_usage = self.store.usage(since=day_start)
        daily = daily_usage['total_consumed']
        session_started = guard.get('session_started')
        if isinstance(session_started, (int, float)) and session_started > 0:
            session = self.store.usage(since=int(session_started))['summary']['by_account'].get(account_id, 0)
        else:
            session = guard.get('session_consumed', 0)
        history = self.store.usage(since=0)['items']
        latest = next((item for item in reversed(history) if item['account_id'] == account_id), None)
        remaining = latest['remaining'] if latest else guard.get('remaining')
        return bool((budget['daily_cu'] and daily >= budget['daily_cu']) or
                    (budget['session_cu'] and session >= budget['session_cu']) or
                    (budget['low_remaining_cu'] and remaining is not None and remaining <= budget['low_remaining_cu']))

    def tick(self):
        self.nodes.tick()
        phase = self.panel.STATE.get('phase')
        if phase == 'ready' and self.last_phase not in (None, 'ready'):
            self.emit('gpu_ready', 'GPU 引擎已就绪，可以开始创作')
        if phase == 'stopping' and self.last_phase != 'stopping' and '空闲' in str(self.panel.STATE.get('detail', '')):
            self.emit('idle_shutdown', 'GPU 达到空闲期限，正在等待平台确认释放')
        self.last_phase = phase
        budget = self.store.settings()['budgets']
        threshold = budget.get('low_remaining_kaggle_hours', 0)
        if (budget['enabled'] and threshold and self.panel.CFG.get('runtime_provider') == 'kaggle'
                and time.time() - self.last_kaggle_sample >= 60):
            self.last_kaggle_sample = time.time()
            try:
                quota = self.panel.kaggle_quota()
                if quota and all(type(quota.get(key)) in (int, float) and math.isfinite(quota[key]) and quota[key] >= 0
                                 for key in ('total_time_allowed', 'time_used', 'time_reserved')):
                    remaining = max(0, quota['total_time_allowed'] - quota['time_used'] - quota['time_reserved']) / 3600
                    previous = self.store.get('guards', 'kaggle_low_quota', {})
                    if remaining <= threshold and time.time() - previous.get('at', 0) >= 3600:
                        self.store.put('guards', 'kaggle_low_quota', {'at': time.time(), 'remaining_hours': remaining})
                        self.emit('quota_low', f'Kaggle 剩余可用 GPU 额度 {remaining:.2f} 小时，已低于提醒阈值')
            except Exception:
                self.panel.log.warning('Kaggle 额度提醒采样失败（已省略平台详情）')
        managed_accounts = {node.get('account_id') for node in self.store.listing('nodes') if node.get('managed') and node.get('runtime_phase') == 'ready'}
        if (managed_accounts or self.panel.CFG.get('runtime_provider') == 'colab' and phase == 'ready') and time.time() - self.last_sample >= 60:
            self.last_sample = time.time()
            if self.panel.CFG.get('runtime_provider') == 'colab' and phase == 'ready':
                managed_accounts.add(self.panel.ENGINE_SETUP.list_colab_accounts().get('active_id'))
            for account_id in managed_accounts - {None, ''}:
                try:
                    self.sample_official(account_id)
                except StudioError:
                    pass

    def job_finished(self, job_id):
        job = self.panel.QUEUE_STORE.get_job(job_id)
        if not job:
            return
        if job.get('status') == 'failed':
            self.failure_count += 1
            self.emit('queue_failed', '队列任务失败，请检查 GPU、工作流与模型')
            if self.failure_count == 3:
                self.emit('consecutive_failures', '队列连续 3 个任务失败，请检查 GPU、工作流和模型')
        elif job.get('status') == 'done':
            self.failure_count = 0
            with self.node_lock:
                rate = self.active_modes.get(job_id, {}).get('hourly_rate')
            try:
                self.store.record_generation(job, rate)
            except sqlite3.Error:
                self.panel.log.warning('推理用量写入失败')
            jobs = self.panel.QUEUE_STORE.list_jobs().get('items', [])
            if not any(row.get('status') in ('queued', 'running') for row in jobs):
                result = job.get('result') or {}
                count = len(result.get('images', [])) or 1
                self.emit('queue_complete', f'当前批次队列已完成，本次任务 {count} 件作品已保存至图库', self.queue_attachment(result))

    def queue_attachment(self, result):
        """Build a small JPEG from owned cached media; never expose private URLs."""
        if not isinstance(result, dict):
            return None
        provider = result.get('provider') or self.panel.CFG.get('runtime_provider')
        name = result.get('name')
        if __package__:
            from .media_cache import MEDIA_NAME
        else:
            from media_cache import MEDIA_NAME
        if provider not in ('kaggle', 'colab') or not isinstance(name, str) or not MEDIA_NAME.fullmatch(name):
            return None
        item = self.panel.GALLERY_LIBRARY.get_item(provider, name)
        if not item or self.panel.GALLERY_LIBRARY.is_deleted(provider, name):
            return None
        name = item.get('poster_name') if name.endswith(('.mp4', '.webm')) else name
        if not name or not MEDIA_NAME.fullmatch(name) or self.panel.GALLERY_LIBRARY.is_deleted(provider, name):
            return None
        path = self.panel.IMAGE_CACHE.path / name
        if not path.is_file() or path.is_symlink():
            return None
        try:
            from PIL import Image
            with Image.open(path) as source:
                source.thumbnail((512, 512))
                output = io.BytesIO()
                source.convert('RGB').save(output, format='JPEG', quality=75)
            data = output.getvalue()
            return {'name': 'thumbnail.jpg', 'content_type': 'image/jpeg', 'data': data} if len(data) <= 1024 * 1024 else None
        except (ImportError, OSError, ValueError):
            return None

    async def chat(self, request, body):
        if self.budget_tripped:
            raise StudioError(409, 'CU 预算已达到上限，请调整预算后再继续')
        messages = validate_messages(body.get('messages'))
        conversation_id = body.get('conversation_id')
        conversation = self.store.get('conversations', conversation_id) if conversation_id else None
        if conversation_id and not conversation:
            raise StudioError(404, '会话不存在')
        model = _text(body.get('model') or 'local-llm', 'model', 300, False)
        stream = _boolean(body.get('stream', False), 'stream')
        forwarded = {'messages': messages, 'model': model, 'stream': stream}
        for key, maximum in (('temperature', 2), ('top_p', 1), ('max_tokens', 1048576)):
            if body.get(key) is not None:
                forwarded[key] = _number(body[key], key, 0, maximum, key == 'max_tokens')
        if 'max_tokens' not in forwarded and body.get('max_completion_tokens') is not None:
            forwarded['max_tokens'] = _number(body['max_completion_tokens'], 'max_completion_tokens', 0, 1048576, True)
        for key in ('stop', 'seed', 'frequency_penalty', 'presence_penalty', 'stream_options',
                    'tools', 'tool_choice', 'parallel_tool_calls', 'response_format', 'reasoning_effort',
                    'cache_prompt', 'prompt_cache_key'):
            if body.get(key) is not None:
                forwarded[key] = body[key]
        template_kwargs = body.get('chat_template_kwargs', {})
        if not isinstance(template_kwargs, dict):
            raise StudioError(400, 'chat_template_kwargs 应为对象')
        clean_tpl_kwargs = {}
        for flag in ('enable_thinking', 'preserve_thinking'):
            if flag in template_kwargs:
                clean_tpl_kwargs[flag] = _boolean(template_kwargs[flag], f'chat_template_kwargs.{flag}')
        if clean_tpl_kwargs:
            forwarded['chat_template_kwargs'] = clean_tpl_kwargs
        stabilizer_on = os.environ.get('KOMA_DISABLE_PREFIX_STABILIZER') != '1'
        forwarded, cache_diag = self._prefix_cache.prepare(forwarded, enabled=stabilizer_on)
        cache_diag_summary = []
        if cache_diag.get('stabilized'):
            cache_diag_summary.append('stab=' + ','.join(cache_diag['stabilized']))
        if cache_diag.get('tools_changed'):
            cache_diag_summary.append(
                f"tools_diff(-{len(cache_diag.get('tools_removed') or [])}/+{len(cache_diag.get('tools_added') or [])})"
            )
        if cache_diag.get('sys_diff'):
            cache_diag_summary.append('sys=' + cache_diag['sys_diff'])
        if cache_diag.get('first_diff'):
            cache_diag_summary.append('diff=' + cache_diag['first_diff'])
        cache_diag_str = ' '.join(cache_diag_summary) if cache_diag_summary else 'clean'
        requirements = body.get('route_requirements')
        selected_node_id = body.get('node_id')
        if selected_node_id == 'primary':
            selected_node_id = None
            requirements = None
        else:
            if selected_node_id:
                selected_node_id = _text(selected_node_id, 'node_id', 100, False)
                requirements = {**(requirements or {}), 'needs_llm': True, 'mode': 'llm'}
            if requirements is None and any(node.get('enabled') and 'llm' in node.get('capabilities', []) for node in self.store.listing('nodes')):
                requirements = {'needs_llm': True, 'mode': 'llm'}
        chat_job = 'chat-' + secrets.token_hex(12)
        url, headers, selected_node = self.reserve_gateway(requirements, chat_job, selected_node_id) if requirements else self.gateway()
        client = response = None
        close_client = True
        counted = closed = False
        started_at = time.monotonic()

        def acquire_client():
            if httpx.AsyncClient is not _REAL_ASYNC_CLIENT:
                return httpx.AsyncClient(timeout=httpx.Timeout(3600, connect=15), follow_redirects=False), True
            loop = asyncio.get_running_loop()
            pool = self._chat_http_pool
            if pool is not None and pool[0] is loop and not pool[1].is_closed:
                return pool[1], False
            pooled = httpx.AsyncClient(
                timeout=httpx.Timeout(3600, connect=15),
                limits=httpx.Limits(max_keepalive_connections=16, max_connections=64, keepalive_expiry=45),
                follow_redirects=False,
            )
            self._chat_http_pool = (loop, pooled)
            return pooled, False

        async def reset_pooled_client(bad_client):
            if bad_client is None or close_client:
                return
            pool = self._chat_http_pool
            if pool is not None and pool[1] is bad_client:
                self._chat_http_pool = None
            with self.llm_lock:
                sole_user = self.llm_active <= (1 if counted else 0)
            if sole_user:
                from anyio import move_on_after
                try:
                    with move_on_after(5, shield=True):
                        await bad_client.aclose()
                except BaseException:
                    pass

        async def cleanup():
            nonlocal closed
            if closed:
                return
            closed = True
            from anyio import move_on_after
            try:
                resources = (response, client) if close_client else (response,)
                for resource in resources:
                    if resource is not None:
                        try:
                            with move_on_after(10, shield=True):
                                await resource.aclose()
                        except BaseException:
                            pass
            finally:
                self.release_node(chat_job)
                if counted:
                    with self.llm_lock:
                        self.llm_active -= 1
        try:
            self.begin_job(chat_job, 'llm', selected_node)
            client, close_client = acquire_client()
            for attempt in range(2):
                try:
                    upstream = client.build_request('POST', url.rstrip('/') + '/v1/chat/completions', json=forwarded, headers=headers)
                    response = await client.send(upstream, stream=True)
                except (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError, ssl.SSLError, OSError) as exc:
                    if attempt == 0 and not close_client:
                        self.panel.log.warning('上游大模型持久连接异常 (%s)，正在重建连接并重试一次', type(exc).__name__)
                        await reset_pooled_client(client)
                        client, close_client = acquire_client()
                        continue
                    await reset_pooled_client(client)
                    raise
                ct = (response.headers.get('content-type') or '').lower()
                if response.status_code in (404, 502, 503, 504) and 'json' not in ct and attempt == 0:
                    transient_code = response.status_code
                    await response.aclose()
                    response = None
                    self.panel.log.warning('上游大模型隧道瞬时返回 HTTP %s (%s)，0.8s 后自动重试一次', transient_code, ct)
                    await reset_pooled_client(client)
                    client, close_client = acquire_client()
                    await asyncio.sleep(0.8)
                    continue
                break
            if response.status_code >= 300:
                err_buf = bytearray()
                async for chunk in response.aiter_bytes():
                    err_buf.extend(chunk[:max(0, 8192 - len(err_buf))])
                    if len(err_buf) >= 8192:
                        break
                detail = ''
                err_code = ''
                try:
                    err_payload = json.loads(bytes(err_buf))
                    err_obj = err_payload.get('error')
                    if isinstance(err_obj, dict):
                        detail = err_obj.get('message') if isinstance(err_obj.get('message'), str) else ''
                        err_code = err_obj.get('code') if isinstance(err_obj.get('code'), str) else ''
                    elif isinstance(err_obj, str):
                        detail = err_obj
                except (ValueError, AttributeError):
                    detail = ''
                raw_snippet = bytes(err_buf).decode('utf-8', errors='replace').replace('\n', ' ')[:240]
                self.panel.log.warning(
                    '上游大模型请求失败 HTTP %s (%s) keys=%s msgs=%d detail=%s',
                    response.status_code,
                    response.headers.get('content-type', ''),
                    sorted(forwarded.keys()),
                    len(messages),
                    (detail or raw_snippet)[:240],
                )
                if isinstance(detail, str) and ('mmproj' in detail.lower() or '视觉权重' in detail or 'image input is not supported' in detail.lower()):
                    raise StudioError(400, '当前加载的模型未挂载视觉权重（--mmproj），请在工作台 LLM 设置中配置 mmproj GGUF 文件后重启大模型')
                if 400 <= response.status_code < 500 and detail:
                    raise StudioError(response.status_code, detail[:300])
                raise StudioError(502, f'大模型请求失败（上游 HTTP {response.status_code}）：{detail[:160]}' if detail else '大模型请求失败，请检查服务与模型配置')
            if conversation:
                conversation = self.store.upsert('conversations', {'messages': messages, 'model': model}, conversation_id)
            with self.llm_lock:
                self.llm_active += 1
                counted = True
        except BaseException as error:
            await cleanup()
            if isinstance(error, (httpx.HTTPError, ssl.SSLError, OSError)):
                raise StudioError(502, '大模型连接失败，请检查引擎状态') from None
            raise
        def persist(content):
            if conversation and content:
                # Concurrent requests on the same conversation cannot erase an
                # assistant reply committed by an earlier completed stream.
                with self.store.lock:
                    latest = self.store.get('conversations', conversation_id)
                    if latest and latest.get('messages') == messages:
                        self.store.upsert('conversations', {'messages': messages + [{'role': 'assistant', 'content': content[:100000]}]}, conversation_id)
        if stream:
            async def chunks():
                text_parts, size = [], 0
                first_token_dt = None
                usage_info = None
                try:
                    async for line in response.aiter_lines():
                        if line.startswith('data:') and line[5:].strip() != '[DONE]':
                            try:
                                value = json.loads(line[5:])
                                if isinstance(value.get('usage'), dict):
                                    usage_info = value['usage']
                                delta = value.get('choices', [{}])[0].get('delta', {})
                                if first_token_dt is None and (delta.get('content') or delta.get('reasoning_content') or delta.get('tool_calls')):
                                    first_token_dt = time.monotonic() - started_at
                                content = delta.get('content', '')
                                if isinstance(content, str) and size < 100000:
                                    text_parts.append(content[:100000 - size])
                                    size += len(content)
                            except (ValueError, AttributeError, IndexError, TypeError):
                                pass
                        yield (line + '\n').encode('utf-8')
                    persist(''.join(text_parts))
                except (httpx.HTTPError, ssl.SSLError, OSError) as exc:
                    self.panel.log.warning(
                        '上游大模型流式连接中断 (%s) model=%s msgs=%d elapsed=%.2fs',
                        type(exc).__name__, model, len(messages), time.monotonic() - started_at,
                    )
                    await reset_pooled_client(client)
                    yield b'event: error\ndata: {"error":"LLM stream interrupted"}\n\n'
                finally:
                    total_dt = time.monotonic() - started_at
                    prompt_tok = usage_info.get('prompt_tokens') if isinstance(usage_info, dict) else None
                    cached_tok = (usage_info.get('prompt_tokens_details') or {}).get('cached_tokens') if isinstance(usage_info, dict) else None
                    self.panel.log.info(
                        'LLM 流式完成 model=%s msgs=%d ttft=%s total=%.2fs prompt=%s cached=%s cache_diag=%s',
                        model, len(messages),
                        f'{first_token_dt:.2f}s' if first_token_dt is not None else '-',
                        total_dt, prompt_tok, cached_tok, cache_diag_str,
                    )
                    await cleanup()
            from llm_runtime import ChatStreamResponse
            return ChatStreamResponse(chunks(), cleanup=cleanup, media_type='text/event-stream', headers={'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no'})
        try:
            raw = await response.aread()
            value = json.loads(raw)
            message = value['choices'][0]['message']
            content = message.get('content')
            has_tools = isinstance(message.get('tool_calls'), list) and bool(message.get('tool_calls'))
            if not isinstance(content, str) and not (content is None and has_tools):
                raise ValueError()
            if isinstance(content, str):
                persist(content)
            usage_info = value.get('usage') if isinstance(value.get('usage'), dict) else {}
            self.panel.log.info(
                'LLM 请求完成 model=%s msgs=%d total=%.2fs prompt=%s cached=%s cache_diag=%s',
                model, len(messages), time.monotonic() - started_at,
                usage_info.get('prompt_tokens'),
                (usage_info.get('prompt_tokens_details') or {}).get('cached_tokens'),
                cache_diag_str,
            )
            return JSONResponse(value, headers={'Cache-Control': 'no-store'})
        except (httpx.HTTPError, ssl.SSLError, OSError) as exc:
            self.panel.log.warning('上游大模型非流式连接中断 (%s)', type(exc).__name__)
            await reset_pooled_client(client)
            raise StudioError(502, '大模型连接失败，请检查引擎状态') from None
        except (ValueError, KeyError, TypeError, IndexError):
            raise StudioError(502, '大模型返回格式无效') from None
        finally:
            await cleanup()

    def backup(self):
        panel = self.panel
        studio = self.store.export()
        with panel.GALLERY_LIBRARY._connect() as db:
            rows = db.execute('SELECT provider,name,t,metadata FROM gallery_images ORDER BY t').fetchall()
        studio.update(gallery=[{'provider': provider, 'name': name, 'metadata': json.loads(meta), 't': timestamp} for provider, name, timestamp, meta in rows],
                      projects=panel.GALLERY_LIBRARY.list_projects(), artists=panel.ARTIST_LIBRARY.snapshot(),
                      workflows=[{'name': name, 'bundle': panel.WORKFLOW_LIBRARY.export(name)} for name in panel.WORKFLOW_LIBRARY.listing()['names']],
                      usage=self.store.usage('month', since=0)['items'], exported_at=int(time.time() * 1000))
        return public_snapshot(studio)

    def archive(self):
        """Build a disk-backed portable archive and stream it in bounded blocks."""
        from pathlib import PurePosixPath
        panel = self.panel
        manifest = self.backup()
        manifest.update(media_included=True, archive_version=1, media_files=[])
        assets = {}
        for row in manifest['gallery']:
            assets[(row['provider'], row['name'])] = None
            poster = row['metadata'].get('poster_name')
            if poster:
                assets[(row['provider'], poster)] = None
        if len(assets) > MAX_BACKUP_ENTRIES:
            raise StudioError(413, '备份媒体数量超过 5000 项，请分批导出')
        total = 0
        for provider, name in assets:
            if panel.GALLERY_LIBRARY.is_deleted(provider, name):
                raise StudioError(409, '备份期间作品发生删除，请重新导出')
            path = panel.IMAGE_CACHE.path / name
            if not path.is_file() or path.is_symlink():
                if provider != panel.CFG['runtime_provider']:
                    raise StudioError(409, '部分媒体尚未缓存，请先连接对应引擎并下载作品')
                path = panel._fetch_gallery_image(name)
            size = path.stat().st_size
            limit = panel.MAX_IMAGE_BYTES if name.endswith('.png') else panel.MAX_VIDEO_BYTES
            if size > limit:
                raise StudioError(413, '备份包含超出容量限制的媒体')
            total += size
            if total > MAX_BACKUP_BYTES:
                raise StudioError(413, '备份媒体总容量超过 500 MiB，请分批导出')
            assets[(provider, name)] = path
        fd, filename = tempfile.mkstemp(prefix='.koma-backup-', suffix='.zip', dir=panel.IMAGE_CACHE.path)
        os.close(fd)
        try:
            os.chmod(filename, 0o600)
            with zipfile.ZipFile(filename, 'w', compression=zipfile.ZIP_STORED, allowZip64=False) as archive:
                for (provider, name), path in assets.items():
                    digest = hashlib.sha256()
                    with path.open('rb') as source:
                        while chunk := source.read(65536):
                            digest.update(chunk)
                    entry = str(PurePosixPath('media', provider, name))
                    archive.write(path, entry)
                    manifest['media_files'].append({'path': entry, 'provider': provider, 'name': name,
                                                    'size': path.stat().st_size, 'sha256': digest.hexdigest()})
                encoded_manifest = json.dumps(manifest, ensure_ascii=False, allow_nan=False).encode('utf-8')
                if len(encoded_manifest) > 10 * 1024 * 1024:
                    raise StudioError(413, '备份清单超过 10 MiB')
                archive.writestr('manifest.json', encoded_manifest)
            if Path(filename).stat().st_size > MAX_ARCHIVE_BYTES:
                raise StudioError(413, '备份文件超过 512 MiB，请分批导出')
            return filename
        except Exception:
            Path(filename).unlink(missing_ok=True)
            raise

    def restore_archive(self, filename):
        panel = self.panel
        if __package__:
            from .media_cache import MEDIA_NAME, valid_video_file
            from .image_cache import _valid_png
        else:
            from media_cache import MEDIA_NAME, valid_video_file
            from image_cache import _valid_png
        with tempfile.TemporaryDirectory(prefix='.restore-', dir=panel.IMAGE_CACHE.path) as staging:
            staged, total = {}, 0
            try:
                with zipfile.ZipFile(filename, 'r') as archive:
                    entries = archive.infolist()
                    names = [entry.filename for entry in entries]
                    if len(entries) > MAX_BACKUP_ENTRIES + 1 or len(set(names)) != len(names) or 'manifest.json' not in names:
                        raise StudioError(400, '备份归档条目数量、重复名称或清单无效')
                    for entry in entries:
                        if (entry.compress_type != zipfile.ZIP_STORED or entry.flag_bits & 1
                                or (entry.external_attr >> 16) & 0o170000 == 0o120000
                                or entry.file_size < 0 or entry.file_size > MAX_BACKUP_BYTES):
                            raise StudioError(400, '备份归档包含不支持的加密或链接条目')
                        if entry.filename != 'manifest.json':
                            total += entry.file_size
                    if total > MAX_BACKUP_BYTES:
                        raise StudioError(413, '备份媒体总容量超过 500 MiB')
                    info = archive.getinfo('manifest.json')
                    if info.file_size > 10 * 1024 * 1024:
                        raise StudioError(413, '备份清单过大')
                    manifest = json.loads(archive.read(info).decode('utf-8'), parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
                    if not isinstance(manifest, dict) or manifest.get('archive_version') != 1 or manifest.get('media_included') is not True:
                        raise StudioError(400, '备份清单版本无效')
                    files = manifest.get('media_files')
                    if not isinstance(files, list) or len(files) != len(entries) - 1:
                        raise StudioError(400, '备份媒体清单与归档不一致')
                    expected = set()
                    target_digests = {}
                    for item in files:
                        if (not isinstance(item, dict) or item.get('provider') not in ('colab', 'kaggle')
                                or not isinstance(item.get('name'), str) or not MEDIA_NAME.fullmatch(item['name'])
                                or item.get('path') != 'media/' + item['provider'] + '/' + item['name']
                                or item['path'] in expected or type(item.get('size')) is not int
                                or not isinstance(item.get('sha256'), str) or not re.fullmatch('[0-9a-f]{64}', item['sha256'])):
                            raise StudioError(400, '备份媒体路径或摘要无效')
                        expected.add(item['path'])
                        identity = item['name']
                        previous_digest = target_digests.get(identity)
                        if previous_digest is not None and previous_digest != item['sha256']:
                            raise StudioError(409, '跨平台同名媒体内容冲突')
                        target_digests[identity] = item['sha256']
                        entry = archive.getinfo(item['path'])
                        limit = panel.MAX_IMAGE_BYTES if item['name'].endswith('.png') else panel.MAX_VIDEO_BYTES
                        if entry.file_size != item['size'] or not 0 < entry.file_size <= limit:
                            raise StudioError(400, '备份媒体大小无效')
                        destination = Path(staging) / item['name']
                        if destination.exists():
                            # The shared cache uses globally unique safe names.
                            # Conflicting cross-provider content must not replace it.
                            destination = Path(staging) / (item['provider'] + '-' + item['name'])
                        digest, written = hashlib.sha256(), 0
                        with archive.open(entry) as source, destination.open('xb') as output:
                            os.chmod(destination, 0o600)
                            while chunk := source.read(65536):
                                written += len(chunk)
                                if written > entry.file_size:
                                    raise StudioError(413, '备份媒体流超出声明大小')
                                digest.update(chunk)
                                output.write(chunk)
                        if written != item['size'] or digest.hexdigest() != item['sha256']:
                            raise StudioError(400, '备份媒体摘要校验失败')
                        valid = _valid_png(destination.read_bytes()) if item['name'].endswith('.png') else valid_video_file(destination, Path(item['name']).suffix)
                        if not valid:
                            raise StudioError(400, '备份媒体容器格式无效')
                        target = panel.IMAGE_CACHE.path / item['name']
                        if target.is_symlink():
                            raise StudioError(400, '媒体缓存目标不允许符号链接')
                        if target.exists():
                            existing = hashlib.sha256()
                            with target.open('rb') as source:
                                while chunk := source.read(65536):
                                    existing.update(chunk)
                            if existing.hexdigest() != item['sha256']:
                                raise StudioError(409, '备份媒体文件名与已有作品冲突')
                        staged[(item['provider'], item['name'])] = (destination, target)
                        if panel.GALLERY_LIBRARY.is_deleted(item['provider'], item['name']):
                            raise StudioError(409, '备份媒体已在本图库删除，不允许恢复已删除作品')
                    if set(names) != expected | {'manifest.json'}:
                        raise StudioError(400, '备份归档包含清单之外的条目')
                    for row in manifest.get('gallery', []):
                        if (row.get('provider'), row.get('name')) not in staged:
                            raise StudioError(400, '备份缺少图库媒体文件')
                        poster = row.get('metadata', {}).get('poster_name')
                        if poster and (row['provider'], poster) not in staged:
                            raise StudioError(400, '备份缺少视频封面')
                created = []
                try:
                    for (provider, name), (source, target) in staged.items():
                        if panel.GALLERY_LIBRARY.is_deleted(provider, name):
                            raise StudioError(409, '备份媒体已在本图库删除，不允许恢复已删除作品')
                        if not target.exists():
                            os.replace(source, target)
                            target.chmod(0o600)
                            created.append(target)
                    result = self.restore(manifest)
                    return {**result, 'media_imported': len(staged), 'media_included': True}
                except Exception:
                    for target in created:
                        target.unlink(missing_ok=True)
                    raise
            except StudioError:
                raise
            except (zipfile.BadZipFile, UnicodeError, ValueError, KeyError, RuntimeError):
                raise StudioError(400, '备份 ZIP 或清单格式无效') from None

    async def import_archive(self, request):
        if request.headers.get('content-type', '').split(';')[0].strip().lower() != 'application/zip':
            raise StudioError(415, '请直接上传 application/zip 备份')
        fd, filename = tempfile.mkstemp(prefix='.koma-import-', suffix='.zip', dir=self.panel.IMAGE_CACHE.path)
        total = 0
        try:
            os.chmod(filename, 0o600)
            with os.fdopen(fd, 'wb') as output:
                async for chunk in request.stream():
                    total += len(chunk)
                    if total > MAX_ARCHIVE_BYTES:
                        raise StudioError(413, '备份 ZIP 超过 512 MiB')
                    output.write(chunk)
            return await asyncio.to_thread(self.restore_archive, filename)
        finally:
            Path(filename).unlink(missing_ok=True)

    def restore(self, body):
        panel = self.panel
        body = body.get('snapshot', body) if isinstance(body, dict) else body
        if not isinstance(body, dict):
            raise StudioError(400, '备份格式无效')
        # Use the established validators first. Files and credentials are never
        # accepted through this metadata-only portability format.
        if __package__:
            from .gallery_library import _metadata, _identity, validate_project_name
            from .workflow_library import WorkflowLibrary
        else:
            from gallery_library import _metadata, _identity, validate_project_name
            from workflow_library import WorkflowLibrary
        gallery = body.get('gallery', [])
        projects = body.get('projects', [])
        workflows = body.get('workflows', [])
        if not all(isinstance(value, list) and len(value) <= 10000 for value in (gallery, projects, workflows)):
            raise StudioError(400, '备份元数据数量无效')
        clean_gallery = []
        for item in gallery:
            if not isinstance(item, dict):
                raise StudioError(400, '图库备份格式无效')
            _identity(item.get('provider'), item.get('name'))
            if panel.GALLERY_LIBRARY.is_deleted(item['provider'], item['name']):
                raise StudioError(409, '备份作品已在本图库删除，不允许恢复已删除作品')
            meta = item.get('metadata', {})
            if isinstance(meta, str):
                meta = json.loads(meta)
            clean_gallery.append((item['provider'], item['name'], _metadata({**meta, 't': item.get('t', int(time.time() * 1000))})))
        clean_projects = [validate_project_name(row.get('name')) for row in projects if isinstance(row, dict)]
        if len(clean_projects) != len(projects):
            raise StudioError(400, '项目备份格式无效')
        artist_snapshot = body.get('artists') or {'entries': []}
        artists = panel.ARTIST_LIBRARY.validate(artist_snapshot.get('entries', []))
        clean_workflows = []
        with tempfile.TemporaryDirectory(prefix='koma-workflows-') as directory:
            check = WorkflowLibrary(Path(directory) / 'library.json', lambda *args: None)
            for workflow in workflows:
                if not isinstance(workflow, dict) or not isinstance(workflow.get('bundle'), dict):
                    raise StudioError(400, '工作流备份格式无效')
                upload = {'name': workflow.get('name'), 'workflow': workflow['bundle']}
                check.upload(upload)
                clean_workflows.append({'name': workflow['name'], 'bundle': check.export(workflow['name'])})
        with panel.WORKFLOW_LIBRARY.lock:
            existing = panel.WORKFLOW_LIBRARY._load()
            if len(set(existing['workflows']) | {row['name'] for row in clean_workflows}) > 100:
                raise StudioError(409, '导入后工作流超过 100 项')
        for current in self.store.listing('nodes'):
            self.nodes.check_change(current)
        result = self.store.restore(body)
        imported_node_ids = {record.get('id') for record in body.get('records', []) if record.get('kind') == 'nodes'}
        imported_notification_ids = {record.get('id') for record in body.get('records', []) if record.get('kind') == 'notifications'}
        private = self.store._secrets()
        for key in list(private):
            kind, _, ident = key.partition(':')
            if kind == 'nodes' and ident in imported_node_ids or kind == 'notifications' and ident in imported_notification_ids:
                private.pop(key, None)
        self.store._save_secrets(private)
        for name in clean_projects:
            if name not in {row['name'] for row in panel.GALLERY_LIBRARY.list_projects()}:
                panel.GALLERY_LIBRARY.create_project(name)
        for provider, name, metadata in clean_gallery:
            if not panel.GALLERY_LIBRARY.is_deleted(provider, name):
                panel.GALLERY_LIBRARY.record(provider, name, metadata)
        snapshot = panel.ARTIST_LIBRARY.snapshot()
        panel.ARTIST_LIBRARY.save(artists, snapshot['revision'])
        with panel.WORKFLOW_LIBRARY.lock:
            data = panel.WORKFLOW_LIBRARY._load()
            for workflow in clean_workflows:
                data['workflows'][workflow['name']] = workflow['bundle']
            if clean_workflows:
                panel.WORKFLOW_LIBRARY._save(data)
        return {**result, 'gallery_imported': len(clean_gallery), 'workflows_imported': len(workflows)}

    def lineage(self, ident):
        if not isinstance(ident, str) or ':' not in ident:
            raise StudioError(400, '作品 id 无效')
        provider, name = ident.split(':', 1)
        library = self.panel.GALLERY_LIBRARY
        current = library.get_item(provider, name)
        if not current:
            raise StudioError(404, '作品不存在或已删除')
        with library._connect() as db:
            rows = db.execute('SELECT provider,name,t,metadata FROM gallery_images').fetchall()
        items = {p + ':' + n: {'id': p + ':' + n, 'provider': p, 'name': n, 't': t, **json.loads(meta)} for p, n, t, meta in rows}
        selected = {ident}
        cursor = ident
        for _ in range(1000):
            parent = items.get(cursor, {}).get('parent_id')
            if not parent or parent in selected or parent not in items:
                break
            selected.add(parent)
            cursor = parent
        for _ in range(1000):
            children = {key for key, item in items.items() if item.get('parent_id') in selected}
            if children <= selected:
                break
            selected |= children
        output = [self.panel._gallery_item(items[key]) for key in selected]
        return {'id': ident, 'items': sorted(output, key=lambda item: (item.get('t', 0), item.get('id', ''))),
                'edges': [{'parent_id': item['parent_id'], 'id': item['id'], 'operation': item.get('operation', '')} for item in output if item.get('parent_id')]}

    def workflow_form(self, wf, update=None, persist=True, target_node=None):
        bundle = self.panel.WORKFLOW_LIBRARY.export(wf)
        saved = self.store.get('workflow-form', wf, {})
        values = copy.deepcopy(saved.get('values', {}))
        if update is not None:
            if any(key not in ('wf', 'values', 'locked', 'hidden') for key in update):
                raise StudioError(400, '工作流表单字段无效')
            values = update.get('values', values)
        locked = (update or {}).get('locked', saved.get('locked', []))
        hidden = (update or {}).get('hidden', saved.get('hidden', []))
        if (not isinstance(values, dict) or len(values) > 500 or not isinstance(locked, list)
                or not isinstance(hidden, list) or any(not isinstance(key, str) for key in [*locked, *hidden])):
            raise StudioError(400, '工作流表单参数无效')
        graph = bundle.get('workflow', {})
        groups, known = [], {}
        for node_id, node in graph.items():
            fields = []
            for input_name, primitive in node.get('inputs', {}).items():
                if type(primitive) not in (str, int, float, bool) or isinstance(primitive, str) and re.search(r'%[^%]+%', primitive):
                    continue
                ident = str(node_id) + '.' + input_name
                kind = 'boolean' if type(primitive) is bool else 'number' if type(primitive) in (int, float) else 'text'
                known[ident] = (primitive, node_id, input_name)
                fields.append({'id': ident, 'key': ident, 'node_id': node_id, 'input': input_name,
                    'label': input_name, 'type': kind, 'value': values.get(ident, primitive),
                    'advanced': False, 'locked': ident in locked, 'hidden': ident in hidden})
            if fields:
                groups.append({'node_id': node_id, 'title': node.get('_meta', {}).get('title', node['class_type']),
                               'class_type': node['class_type'], 'fields': fields})
        for ident, value in values.items():
            if ident not in known:
                raise StudioError(400, '工作流参数节点不存在或属于链接输入')
            primitive = known[ident][0]
            same_type = type(value) is type(primitive) or type(value) in (int, float) and type(primitive) in (int, float)
            if (not same_type or type(value) in (int, float) and not math.isfinite(value)
                    or isinstance(value, str) and (len(value) > 100000 or '\x00' in value)):
                raise StudioError(400, '工作流参数类型无效')
            if update is not None and ident in saved.get('locked', []) and value != saved.get('values', {}).get(ident, primitive):
                raise StudioError(409, '该工作流参数已锁定，请先解锁并保存')
        if any(ident not in known for ident in [*locked, *hidden]):
            raise StudioError(400, '锁定或隐藏参数不存在')
        parameters = {'wf': wf, 'values': values, 'locked': locked, 'hidden': hidden}
        if self.panel.STATE.get('url') or target_node:
            # The GPU owns INPUT_TYPES and validates actual min/max/options.
            # The panel's private library need not exist on this GPU. Freeze
            # its graph, including saved locked values, for the schema call.
            applied = copy.deepcopy(bundle)
            for ident, value in values.items():
                _, node_id, input_name = known[ident]
                applied['workflow'][node_id]['inputs'][input_name] = value
            request = {**parameters, 'workflow_bundle': applied,
                       'values': {key: value for key, value in values.items() if key not in locked}}
            result = self.call('POST', '/workflow/form', request, **({'node_id': target_node} if target_node else {}))
            form = result.get('form', result)
            form.update(wf=wf, locked=locked, hidden=hidden, verified=True, overrides=values)
            for group in form.get('groups', []):
                for field in group.get('fields', []):
                    field['locked'] = field['id'] in locked
                    field['hidden'] = field['id'] in hidden
            if update is not None and persist:
                self.store.put('workflow-form', wf, {'id': wf, **parameters})
            if update is not None:
                return {**result, 'form': form, 'verified': True}
            return form
        form = {'wf': wf, 'groups': groups, 'locked': locked, 'hidden': hidden,
                'values': values, 'overrides': values,
                'verified': False, 'offline': True, 'warning': '离线仅检查基础类型；连接 GPU 后校验节点选项与取值范围'}
        if update is not None:
            if persist:
                self.store.put('workflow-form', wf, {'id': wf, **parameters})
            return {'ok': True, 'form': form, 'verified': False}
        return form

    def uses_pool(self, snapshot):
        reqs = snapshot.get('route_requirements') or {}
        if reqs.get('node_id') == 'primary':
            return False
        capability = 'video' if snapshot.get('job_type') in ('video', 'seedvr2') else 'image'
        return bool(snapshot.get('route_requirements')) or any(
            node.get('enabled') and capability in node.get('capabilities', [])
            for node in self.store.listing('nodes'))

    def queue_parameters(self, entries):
        prepared = copy.deepcopy(entries)
        for entry in prepared:
            if not isinstance(entry, dict):
                continue
            snap = entry.get('snapshot', entry)
            if not isinstance(snap, dict):
                continue
            if snap.get('lora_context') is not None:
                if __package__:
                    from .civitai import prepare_lora_snapshot
                else:
                    from civitai import prepare_lora_snapshot
                prepare_lora_snapshot(self, snap)
                continue
            if not isinstance(snap.get('wf'), str):
                continue
            saved = self.store.get('workflow-form', snap['wf'], {})
            if not saved and not snap.get('workflow_values'):
                continue
            values = {**saved.get('values', {}), **snap.get('workflow_values', {})}
            self.workflow_form(snap['wf'], {'wf': snap['wf'], 'values': values,
                'locked': saved.get('locked', []), 'hidden': saved.get('hidden', [])}, persist=False)
            snap['workflow_values'] = values
            snap['_locked_values'] = {key: values[key] for key in saved.get('locked', []) if key in values}
        return prepared

    def list_pool_models(self):
        items = []
        seen = set()
        now = int(time.time())
        for node in self.store.listing('nodes'):
            if not node.get('enabled', True):
                continue
            health = node.get('health') or {}
            if not health.get('online') or health.get('auth_status') == 'rejected':
                continue
            caps = set(health.get('capabilities') or node.get('capabilities') or [])
            loaded_llm = health.get('loaded_llm')
            owner = f"koma-{node.get('provider') or 'node'}"
            candidates = []
            if loaded_llm and isinstance(loaded_llm, str):
                candidates.append(loaded_llm)
            if 'llm' in caps:
                candidates.append('local-llm')
            for model_id in candidates:
                if model_id in seen:
                    continue
                seen.add(model_id)
                items.append({
                    'id': model_id,
                    'object': 'model',
                    'created': now,
                    'owned_by': owner,
                    'node_id': node['id'],
                    'node_name': node.get('name') or node['id'],
                })
        return items

    def node_client_config(self, node_id):
        node = self.store.get('nodes', node_id)
        if not node:
            raise StudioError(404, '节点不存在')
        url = (node.get('url') or '').strip()
        if not url and node.get('managed'):
            snap = self.nodes.snapshot(node)
            url = (snap.get('url') or '').strip()
        secret = self.store.private('nodes', node['id'])
        api_key = (secret.get('api_key') or '').strip()
        if not api_key and node.get('managed'):
            api_key = (self.panel.GATEWAY_KEY or '').strip()
        health = node.get('health') or {}
        caps = list(health.get('capabilities') or node.get('capabilities') or [])
        loaded_llm = health.get('loaded_llm') if isinstance(health.get('loaded_llm'), str) else ''
        default_model = loaded_llm or ('local-llm' if 'llm' in caps else 'moss-image')
        direct_base_url = (url.rstrip('/') + '/v1') if url else ''
        panel_api_key = (self.panel.KOMA_API_KEY or '').strip()
        return {
            'ok': True,
            'node_id': node['id'],
            'name': node.get('name') or node['id'],
            'provider': node.get('provider') or '',
            'direct_base_url': direct_base_url,
            'direct_api_key': api_key,
            'direct_key_configured': bool(api_key),
            'model': default_model,
            'loaded_llm': loaded_llm,
            'capabilities': caps,
            'auth_status': health.get('auth_status') or '',
            'online': bool(health.get('online')),
            'panel_api_key_enabled': bool(panel_api_key),
            'panel_api_key': panel_api_key,
        }

    def panel_client_config(self):
        panel_api_key = (self.panel.KOMA_API_KEY or '').strip()
        return {
            'ok': True,
            'api_key_enabled': bool(panel_api_key),
            'api_key': panel_api_key,
            'models': [item['id'] for item in self.list_pool_models()],
        }

    def _verify_origin(self, request):
        try:
            self.panel._verify_same_origin(request)
        except Exception as exc:
            raise StudioError(getattr(exc, 'status', 403), getattr(exc, 'message', str(exc))) from None

    async def dispatch(self, request, path):
        parts = path.strip('/').split('/')
        domain = parts[0]
        method = request.method
        if domain == 'backup' and len(parts) == 2 and parts[1] == 'archive' and method == 'POST':
            return await self.import_archive(request)
        if domain == 'backup' and len(parts) == 1 and method == 'GET' and request.query_params.get('format') == 'zip':
            filename = await asyncio.to_thread(self.archive)
            target = Path(filename)
            return StreamingResponse(self.panel._iter_file_chunks(target, 0, target.stat().st_size, remove=True),
                media_type='application/zip', headers={'Content-Disposition': 'attachment; filename="koma-studio-backup.zip"',
                    'Content-Length': str(target.stat().st_size), 'Cache-Control': 'no-store'})
        max_body = 24 * 1024 * 1024 if domain in ('chat', 'conversations', 'backup') or (path == 'external/chat' and method == 'POST') else 1024 * 1024
        body = await read_json(request, max_body) if method in ('POST', 'PUT', 'PATCH') else {}
        if domain == 'external':
            def summary(config):
                return {field: config[field] for field in ('protocol', 'base_url', 'model', 'revision')} if config else None

            if len(parts) == 1 and method == 'GET':
                return {kind: summary(self.store.private('external', kind)) for kind in EXTERNAL_PROTOCOLS}
            if len(parts) != 2 or parts[1] not in EXTERNAL_PROTOCOLS:
                raise StudioError(404, '外部 API 用途无效')
            kind = parts[1]
            if method == 'POST':
                return await external_response(kind, self.store.private('external', kind), body)
            if method not in ('PUT', 'DELETE'):
                raise StudioError(405, '请求方法不支持')
            with self.store.lock:
                private = self.store._secrets()
                record = 'external:' + kind
                if method == 'PUT':
                    private[record] = external_config(kind, body, private.get(record, {}))
                else:
                    private.pop(record, None)
                self.store._save_secrets(private)
                return {'item': summary(private.get(record))}
        if domain == 'loras':
            if __package__:
                from .civitai import dispatch_loras
            else:
                from civitai import dispatch_loras
            return await asyncio.to_thread(dispatch_loras, self, method, parts[1:], dict(request.query_params), body)
        if domain == 'settings' and len(parts) == 1:
            if method == 'GET':
                return {'settings': self.store.settings()}
            if method != 'PUT':
                raise StudioError(405, '请求方法不支持')
            previous_budgets = self.store.settings()['budgets']
            result = self.store.save_settings(body.get('settings', body))
            if result['budgets'] != previous_budgets:
                guard = self.store.get('guards', 'budget')
                if guard and guard.get('tripped'):
                    self.budget_tripped = self.budget_guard_still_exceeded(result['budgets'], guard)
                    if not self.budget_tripped:
                        self.store.remove('guards', 'budget')
                else:
                    self.budget_tripped = False
            return {'ok': True, 'settings': result}
        if domain == 'chat' and method == 'POST' and len(parts) == 1:
            return await self.chat(request, body)
        if domain == 'usage':
            if method == 'GET':
                return await asyncio.to_thread(self.store.usage, request.query_params.get('period', 'day'),
                                               gallery=self.panel.GALLERY_LIBRARY)
            if method == 'POST' and len(parts) == 2 and parts[1] == 'sample':
                # Browser input never sets chargeable CU; values come only from
                # the official authenticated Colab consumption endpoint.
                if any(key not in ('mode', 'account_id') for key in body):
                    raise StudioError(400, 'CU 采样不能由客户端提供用量数据')
                return {'ok': True, 'item': await asyncio.to_thread(self.sample_official, body.get('account_id'))}
        if domain == 'events' and method == 'GET':
            return {'items': self.store.listing('events')}
        if domain == 'backup' and len(parts) == 1:
            return await asyncio.to_thread(self.backup if method == 'GET' else self.restore, *(() if method == 'GET' else (body,)))
        if domain == 'lineage' and method == 'GET':
            return await asyncio.to_thread(self.lineage, request.query_params.get('id'))
        if path in ('llm/search', 'llm/options', 'llm/deploy', 'llm/deploy/cancel', 'llm/cache-limit'):
            try:
                return await self.model_deployment(method, path, body, request.query_params)
            except StudioError:
                raise
            except ValueError as exc:
                raise StudioError(400, str(exc)) from None
        if domain == 'cache' and len(parts) == 4 and parts[1] == 'downloads' and parts[3] == 'cancel':
            if method != 'POST':
                raise StudioError(405, '请求方法不支持')
            task_id = _text(parts[2], 'task_id', 100, False)
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', task_id):
                raise StudioError(400, '下载任务标识无效')
            node_id = body.get('node_id') or request.query_params.get('node_id')
            response = await asyncio.to_thread(self.call, 'POST', f'/cache/downloads/{task_id}/cancel', {}, node_id=node_id)
            return await asyncio.to_thread(self.track_downloads, response)
        if domain in ('llm', 'cache') and len(parts) == 2:
            action = parts[1]
            node_id = body.get('node_id') or request.query_params.get('node_id')
            payload = {key: value for key, value in body.items() if key != 'node_id'}
            if (domain == 'llm' and action not in ('status', 'config', 'start', 'stop', 'switch')) or (domain == 'cache' and action not in ('status', 'config', 'fetch', 'cleanup', 'persist', 'resolve-hf', 'download', 'downloads')):
                raise StudioError(404, '工作室操作不存在')
            if action in ('status', 'downloads') and method == 'GET':
                response = await asyncio.to_thread(self.call, 'GET', '/' + path, node_id=node_id)
                return await asyncio.to_thread(self.track_downloads, response) if action == 'downloads' else response
            if method not in ('POST', 'PUT'):
                raise StudioError(405, '请求方法不支持')
            if domain == 'cache' and action == 'resolve-hf':
                from model_cache import resolve_hf_repo
                target_provider = self.panel.CFG.get('runtime_provider') or 'colab'
                if node_id and node_id != 'primary':
                    node_meta = self.store.get('nodes', node_id)
                    if node_meta:
                        target_provider = node_meta.get('provider') or target_provider
                default_src = 'hf-mirror' if str(target_provider).lower() in DOMESTIC_NODE_PROVIDERS else 'huggingface'
                req_src = str(payload.get('source') or '').strip().lower()
                if not req_src or req_src == 'auto':
                    req_src = default_src
                try:
                    return await resolve_hf_repo(payload.get('repo', ''), req_src)
                except ValueError as exc:
                    raise StudioError(400, str(exc)) from None
            if domain == 'cache' and action == 'download':
                project = _text(payload.pop('project', ''), 'project', 80)
                if project:
                    projects = await asyncio.to_thread(self.panel.GALLERY_LIBRARY.list_projects)
                    if not any(entry['name'] == project for entry in projects):
                        raise StudioError(400, '所选项目不存在，请刷新后重新选择')
                target_provider = self.panel.CFG.get('runtime_provider') or 'colab'
                if node_id and node_id != 'primary':
                    node_meta = self.store.get('nodes', node_id)
                    if node_meta:
                        target_provider = node_meta.get('provider') or target_provider
                routed_payload = apply_node_region_source(payload, target_provider)
                response = await asyncio.to_thread(self.call, 'POST', '/cache/download', routed_payload, node_id=node_id)
                return await asyncio.to_thread(self.track_downloads, response, project)
            if action == 'switch':
                if self.budget_tripped:
                    raise StudioError(409, 'CU 预算已达到上限，请调整预算后再继续')
                previous_llm = self.store.settings().get('llm', {})
                saved = self.store.save_settings({'llm': payload.get('llm', payload)})
                config = _llm_gateway_payload(saved['llm'], bool(previous_llm.get('mmproj_filename')))
                result = await asyncio.to_thread(self.call, 'POST', '/llm/switch', config, node_id=node_id)
                result_cfg = result.get('config') if isinstance(result, dict) and isinstance(result.get('config'), dict) else {}
                resolved_sha = result_cfg.get('sha256') or (result.get('sha256') if isinstance(result, dict) else None)
                resolved_mmproj_sha = result_cfg.get('mmproj_sha256')
                patch_llm = {}
                if not config.get('sha256') and isinstance(resolved_sha, str) and re.fullmatch(r'[0-9a-fA-F]{64}', resolved_sha):
                    patch_llm['sha256'] = resolved_sha.lower()
                    patch_llm['trust_on_first_use'] = False
                if config.get('mmproj_filename') and not config.get('mmproj_sha256') and isinstance(resolved_mmproj_sha, str) and re.fullmatch(r'[0-9a-fA-F]{64}', resolved_mmproj_sha):
                    patch_llm['mmproj_sha256'] = resolved_mmproj_sha.lower()
                    patch_llm['mmproj_trust_on_first_use'] = False
                if patch_llm:
                    with self.store.lock:
                        current = self.store.settings()
                        current_llm = current.get('llm', {})
                        identity = ('source', 'repo', 'filename', 'url')
                        if all(current_llm.get(key, 'hf' if key == 'source' else '') == config.get(key, 'hf' if key == 'source' else '') for key in identity):
                            self.store.save_settings({**current, 'llm': {**current_llm, **patch_llm}})
                return result
            if action in ('config', 'start', 'fetch'):
                if action == 'start' and self.budget_tripped:
                    raise StudioError(409, 'CU 预算已达到上限，请调整预算后再继续')
                previous_llm = self.store.settings().get('llm', {}) if domain == 'llm' else {}
                if action == 'config':
                    self.store.save_settings({domain: payload.get(domain, payload)})
                config = self.store.settings()[domain]
                if domain == 'llm':
                    if action == 'start' and 'mode' in body:
                        config = validate_settings({'llm': {**config, 'mode': body['mode']}})['llm']
                    config = _llm_gateway_payload(config, bool(previous_llm.get('mmproj_filename')))
                await asyncio.to_thread(self.call, 'POST', '/' + domain + '/config', config, node_id=node_id)
                if action == 'config':
                    return {'ok': True, 'config': config}
            return await asyncio.to_thread(self.call, 'POST', '/' + path, payload, node_id=node_id)
        if domain == 'workflow-form':
            wf = request.query_params.get('wf') if method == 'GET' else body.get('wf')
            wf = _text(wf, 'wf', 60, False)
            if method in ('GET', 'POST'):
                return await asyncio.to_thread(self.workflow_form, wf, body if method == 'POST' else None)
        if domain == 'drive' and len(parts) == 2:
            if parts[1] == 'models' and method == 'GET':
                return await asyncio.to_thread(
                    self.list_drive_models,
                    request.query_params.get('account_id', ''),
                    request.query_params.get('q', ''),
                    request.query_params.get('category', ''),
                )
            if parts[1] == 'dispatch' and method == 'POST':
                return await asyncio.to_thread(self.dispatch_drive_model, body)
            raise StudioError(405, '请求方法不支持')
        if domain == 'probe' and len(parts) == 1:
            if method == 'GET':
                refresh = request.query_params.get('refresh') in ('1', 'true', 'yes')
                return await asyncio.to_thread(self.probe_all, refresh)
            if method == 'POST':
                return await asyncio.to_thread(self.probe_all, True)
            raise StudioError(405, '请求方法不支持')
        if domain == 'client-api' and len(parts) == 1 and method == 'POST':
            self._verify_origin(request)
            return self.panel_client_config()
        if domain == 'nodes' and len(parts) == 2 and parts[1] == 'route' and method == 'POST':
            return {'item': await asyncio.to_thread(self.select_node, body)}
        if domain == 'nodes' and len(parts) == 3 and parts[2] == 'client-config' and method == 'POST':
            self._verify_origin(request)
            return await asyncio.to_thread(self.node_client_config, parts[1])
        if domain == 'nodes' and len(parts) == 3 and parts[2] in ('power', 'status'):
            node = self.store.get('nodes', parts[1])
            if not node:
                raise StudioError(404, '节点不存在')
            if parts[2] == 'power' and method == 'POST':
                return await asyncio.to_thread(self.nodes.power, node, body.get('action'))
            if parts[2] == 'status' and method == 'GET':
                return await asyncio.to_thread(self.nodes.snapshot, node)
        if domain == 'nodes' and len(parts) == 3 and parts[2] == 'health' and method in ('GET', 'POST'):
            node = self.store.get('nodes', parts[1])
            if not node:
                raise StudioError(404, '节点不存在')
            return await asyncio.to_thread(self.health_node, node)
        if domain == 'notifications' and method == 'POST' and ((len(parts) == 3 and parts[2] == 'test') or (len(parts) == 2 and parts[1] == 'test')):
            ident = parts[1] if len(parts) == 3 else body.get('id')
            channel = self.store.get(domain, ident)
            if not channel:
                raise StudioError(404, '通知渠道不存在')
            return await asyncio.to_thread(notify, self.store, channel, 'test', 'Koma Studio 通知测试')
        if domain in ('conversations', 'cards', 'nodes', 'notifications'):
            if len(parts) == 1 and method == 'GET':
                return {'items': self.store.listing(domain)}
            if len(parts) == 1 and method == 'POST':
                return {'ok': True, 'item': self.store.upsert(domain, body)}
            if len(parts) == 2:
                ident = parts[1]
                existing = self.store.get(domain, ident)
                if not existing:
                    raise StudioError(404, '记录不存在')
                if method == 'GET':
                    return {'item': existing}
                if method in ('PUT', 'PATCH'):
                    if domain == 'nodes':
                        self.nodes.check_change(existing, body)
                    return {'ok': True, 'item': self.store.upsert(domain, body, ident)}
                if method == 'DELETE':
                    if domain == 'nodes':
                        self.nodes.check_change(existing)
                    self.store.remove(domain, ident)
                    return {'ok': True}
        raise StudioError(404, '工作室接口不存在')


def install_routes(panel):
    store = StudioStore(os.environ.get('KOMA_STUDIO_DB', str(panel._GALLERY_DB_PATH.parent / 'studio.sqlite3')))
    service = StudioService(panel, store)
    from fastapi import Request
    # An explicit annotation in module scope is required by FastAPI's signature
    # evaluator when the panel runs as a standalone script.
    async def route(request: Request, path: str):
        try:
            result = await service.dispatch(request, path)
            if isinstance(result, (JSONResponse, StreamingResponse)):
                return result
            return JSONResponse(result, headers={'Cache-Control': 'no-store'})
        except StudioError as exc:
            return JSONResponse({'error': exc.message}, status_code=exc.status, headers={'Cache-Control': 'no-store'})
        except Exception:
            panel.log.warning('工作室请求失败（私密异常已省略）')
            return JSONResponse({'error': '工作室请求失败，请检查配置后重试'}, status_code=502, headers={'Cache-Control': 'no-store'})
    globals()['Request'] = Request
    panel.app.add_api_route('/api/studio/{path:path}', route, methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE'])
    return service
