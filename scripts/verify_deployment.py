"""Verify an existing Koma gateway without changing its configuration."""
from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import math
from pathlib import Path
import re
import time

import httpx


MODES = ('ready', 'llm', 'image')
IMAGE_SIZE = 256
PUBLIC_TUNNEL = re.compile(
    r'https://(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:radeon\.firstdg\.ai|trycloudflare\.com)/?',
    re.ASCII | re.IGNORECASE,
)


class VerificationError(RuntimeError):
    """Only fixed error codes may appear in a shared report or startup log."""


def _validate_node(url, api_key):
    try:
        address = httpx.URL(url) if isinstance(url, str) else None
    except (httpx.InvalidURL, ValueError):
        address = None
    if (not address or not address.host or address.userinfo or address.query or address.fragment
            or not (address.scheme == 'https' or (address.scheme == 'http' and
                    address.host in ('127.0.0.1', 'localhost', '::1')))
            or not isinstance(api_key, str) or not api_key or not api_key.isascii()
            or not api_key.isprintable() or api_key != api_key.strip()):
        raise VerificationError('invalid_node')


async def _request(client, path, body=None):
    method = 'GET' if body is None else 'POST'
    async with client.stream(method, path, json=body) as response:
        if response.status_code in (401, 403):
            raise VerificationError('auth_failed')
        if response.status_code != 200:
            raise VerificationError(f'http_{response.status_code}')
        data = bytearray()
        async for chunk in response.aiter_bytes():
            data.extend(chunk)
            if len(data) > 2 * 1024 * 1024:
                raise VerificationError('response_too_large')
    try:
        result = json.loads(data)
    except (ValueError, RecursionError):
        raise VerificationError('invalid_response') from None
    if not isinstance(result, dict):
        raise VerificationError('invalid_response')
    return result


async def _wait_ready(client, mode, allowed):
    while True:
        try:
            # /health is public. A successful protected read must also be required.
            models = await _request(client, 'v1/models')
            health = await _request(client, 'health')
            caps = health.get('capabilities')
            if not isinstance(caps, list) or not isinstance(models.get('data'), list):
                raise VerificationError('invalid_response')
            ready = [name for name, flag in [('image', 'comfy_ready'), ('llm', 'llm_ready')]
                     if name in allowed and name in caps and health.get(flag) is True]
            if health.get('status') == 'ok' and ready and (mode == 'ready' or mode in ready):
                return health, ready
        except VerificationError as exc:
            if str(exc) not in ('http_502', 'http_503', 'http_504'):
                raise
        except httpx.TransportError:
            pass
        await asyncio.sleep(1)


async def _chat(client, health):
    model = health.get('loaded_llm')
    if not isinstance(model, str) or not model.strip():
        raise VerificationError('missing_model')
    result = await _request(client, 'v1/chat/completions', {
        'model': model, 'stream': False, 'temperature': 0, 'max_tokens': 64,
        'chat_template_kwargs': {'enable_thinking': False},
        'messages': [{'role': 'user', 'content': '计算 17×23，只输出数字。'}],
    })
    try:
        content = result['choices'][0]['message']['content']
    except (KeyError, IndexError, TypeError):
        raise VerificationError('invalid_reply') from None
    if not isinstance(content, str) or content.strip() != '391':
        raise VerificationError('unexpected_reply')
    return {'math_passed': True}


async def _verify_public_llm(url, key, model, timeout):
    start = time.monotonic()
    async with httpx.AsyncClient(base_url=url, follow_redirects=False, trust_env=False, timeout=timeout) as client:
        anonymous_status = None
        while True:
            try:
                if anonymous_status is None:
                    async with client.stream('GET', 'v1/models') as response:
                        if response.status_code in (502, 503, 504):
                            raise VerificationError(f'http_{response.status_code}')
                        if response.status_code not in (401, 403):
                            raise VerificationError('anonymous_access_not_denied')
                        anonymous_status = response.status_code
                    client.headers['Authorization'] = 'Bearer ' + key
                models = await _request(client, 'v1/models')
                break
            except VerificationError as exc:
                if str(exc) not in ('http_502', 'http_503', 'http_504'):
                    raise
            except httpx.TransportError:
                pass
            await asyncio.sleep(1)

        entries = models.get('data')
        if not isinstance(entries, list) or not any(
            isinstance(item, dict) and item.get('id') == model for item in entries
        ):
            raise VerificationError('missing_model')
        # A timed-out inference can still be running. Only retry the reads above.
        result = await _chat(client, {'loaded_llm': model})
        return {'ok': True, 'anonymous_status': anonymous_status, 'model_listed': True,
                **result, 'seconds': round(time.monotonic() - start, 3)}


def verify_public_llm(url, key, model, *, timeout=60):
    """Require a protected, working LLM on the HTTPS origin issued by the tunnel launcher."""
    if not isinstance(url, str) or not PUBLIC_TUNNEL.fullmatch(url):
        raise VerificationError('invalid_public_tunnel')
    _validate_node(url, key)
    if (not isinstance(model, str) or not model.strip() or type(timeout) not in (int, float)
            or not 0 < timeout < math.inf):
        raise VerificationError('invalid_options')
    try:
        return asyncio.run(asyncio.wait_for(_verify_public_llm(url, key, model, timeout), timeout))
    except VerificationError:
        raise
    except (asyncio.TimeoutError, httpx.TimeoutException):
        raise VerificationError('public_timeout') from None
    except Exception:
        # Never include request data or raw transport errors in deployment logs.
        raise VerificationError('request_failed') from None


async def _image(client, health):
    from PIL import Image

    # The gateway can route a generation to its active custom workflow. Never
    # switch it off, install a replacement, or run an unknown graph as a test.
    if health.get('workflow') or (await _request(client, 'workflow')).get('active', True) is not None:
        raise VerificationError('custom_workflow_active')
    result = await _request(client, 'v1/images/generations', {
        'model': 'moss-image', 'prompt': 'A red apple on a wooden table in daylight',
        'size': f'{IMAGE_SIZE}x{IMAGE_SIZE}', 'steps': 8, 'cfg_scale': 1.0,
        'seed': 42, 'n': 1, 'upscale': False, 'response_format': 'b64_json',
    })
    try:
        raw = base64.b64decode(result['data'][0]['b64_json'], validate=True)
        with Image.open(io.BytesIO(raw), formats=['PNG']) as image:
            if image.size != (IMAGE_SIZE, IMAGE_SIZE):
                raise VerificationError('wrong_image_size')
            image.verify()
        with Image.open(io.BytesIO(raw), formats=['PNG']) as image:
            if all(low == high for low, high in image.convert('RGB').getextrema()):
                raise VerificationError('blank_image')
    except (KeyError, IndexError, TypeError, ValueError, OSError, SyntaxError, Image.DecompressionBombError):
        raise VerificationError('invalid_image') from None
    return {'width': IMAGE_SIZE, 'height': IMAGE_SIZE, 'bytes': len(raw)}


async def _verify(url, api_key, mode, timeout, allowed):
    async with httpx.AsyncClient(base_url=url, headers={'Authorization': 'Bearer ' + api_key},
                                 trust_env=False, follow_redirects=False, timeout=timeout) as client:
        start = time.monotonic()
        try:
            health, ready = await asyncio.wait_for(_wait_ready(client, mode, allowed), timeout)
        except asyncio.TimeoutError:
            raise VerificationError('ready_timeout') from None
        result = {'ok': True, 'mode': mode, 'ready': ready}
        if mode != 'ready':
            # Never retry a POST. The server may continue after the connection closes.
            operation = _chat if mode == 'llm' else _image
            try:
                result.update(await asyncio.wait_for(operation(client, health), timeout - (time.monotonic() - start)))
            except (asyncio.TimeoutError, httpx.TimeoutException):
                raise VerificationError('inference_timeout') from None
        result['seconds'] = round(time.monotonic() - start, 3)
        return result


def verify_gateway(url, api_key, *, mode='ready', timeout=60, capabilities=('image', 'llm')):
    """Check a gateway created by the caller. Only explicit inference modes submit a job."""
    _validate_node(url, api_key)
    if mode not in MODES or not math.isfinite(timeout) or timeout <= 0:
        raise VerificationError('invalid_options')
    if not isinstance(capabilities, (list, tuple)) or not any(c in capabilities for c in ('image', 'llm')):
        raise VerificationError('invalid_node')
    if mode != 'ready' and mode not in capabilities:
        raise VerificationError('unsupported_capability')
    try:
        return asyncio.run(_verify(url, api_key, mode, timeout, capabilities))
    except (httpx.HTTPError, httpx.InvalidURL):
        raise VerificationError('request_failed') from None


def main(argv=None):
    parser = argparse.ArgumentParser(description='验收已启动的自有 Koma 网关，输出一行脱敏 JSON。')
    parser.add_argument('--node', type=Path, default=Path('koma-notebook-runtime/node.json'),
                        help='启动器生成的私有 node.json 路径，默认 koma-notebook-runtime/node.json')
    parser.add_argument('--mode', choices=MODES, default='ready',
                        help='默认 ready 只读检查授权和服务。llm 做一次算术对话，image 用内置工作流生成一张 256×256 图片。')
    parser.add_argument('--timeout', type=float, help='等待和推理合计秒数，默认只读 60 秒、推理 900 秒。')
    args = parser.parse_args(argv)
    timeout = args.timeout if args.timeout is not None else (60 if args.mode == 'ready' else 900)
    try:
        node = json.loads(args.node.expanduser().read_text(encoding='utf-8-sig'))
        result = verify_gateway(node['url'], node['api_key'], mode=args.mode, timeout=timeout,
                                capabilities=node['capabilities'])
    except VerificationError as exc:
        result = {'ok': False, 'mode': args.mode, 'error': str(exc)}
    except (ValueError, TypeError, KeyError, OSError, RecursionError):
        result = {'ok': False, 'mode': args.mode, 'error': 'invalid_node'}
    print(json.dumps(result))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
