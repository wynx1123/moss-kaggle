"""Real panel HTTP fixture with only the GPU boundary mocked; no GPU/power calls."""
import argparse
import asyncio
import base64
import importlib
import io
import json
import os
from pathlib import Path
import struct
import sys
from unittest.mock import patch
import zipfile
import zlib

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

parser = argparse.ArgumentParser()
parser.add_argument('--port', type=int, required=True)
parser.add_argument('--provider', choices=['kaggle', 'colab'], required=True)
parser.add_argument('--workspace', type=Path, required=True)
args = parser.parse_args()
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
private = args.workspace / args.provider
private.mkdir(parents=True, exist_ok=True)
base = '/moss' if args.provider == 'kaggle' else '/moss-colab'
os.environ.update({
    'MOSS_PANEL_PASSWORD': 'cloudflare-test-password',
    'MOSS_SECRET': 'cloudflare-offline-test-secret',
    'MOSS_API_KEY': 'cloudflare-test-api-key',
    'MOSS_GATEWAY_KEY': 'cloudflare-offline-test-gateway-key',
    'MOSS_BASE_PATH': base,
    'MOSS_RUNTIME_PROVIDER': args.provider,
    'MOSS_KERNEL': 'test/offline-kernel',
    'MOSS_POWER_STATE_FILE': str(private / 'power.json'),
    'MOSS_WORKFLOW_LIBRARY': str(private / 'workflows.json'),
    'MOSS_IMAGE_CACHE': str(private / 'images'),
    'MOSS_GALLERY_DB': str(args.workspace / 'gallery.sqlite3'),
    'ARTIST_LIBRARY_DB': str(args.workspace / 'artists.sqlite3'),
    'MOSS_PROVIDER_LINKS': json.dumps({'kaggle': '/moss/', 'colab': '/moss-colab/'}),
})
# Do not inherit user's deployment targets or managed-Colab setup into tests.
for key in ['MOSS_FORCE_URL', 'MOSS_COLAB_STATE', 'MOSS_COLAB_PYTHON']:
    os.environ.pop(key, None)
with patch('threading.Thread.start'):
    panel = importlib.import_module('panel.panel')
from workflow_support import inspect_workflow, normalize_workflow, workflow_hash

if args.provider == 'colab':
    panel.COLAB_CONTROL = object()  # Managed image cache/restore semantics, no controller.
panel.kaggle_status = lambda: 'COMPLETE'
panel.kaggle_quota = lambda: None
gateway_url = f'http://127.0.0.1:{args.port}/__gpu'


def chunk(kind, value):
    return struct.pack('>I', len(value)) + kind + value + struct.pack('>I', zlib.crc32(kind + value) & 0xffffffff)


width, height = (3, 2) if args.provider == 'kaggle' else (2, 3)
pixel = b'\x00\x00\xff' if args.provider == 'kaggle' else b'\xff\x00\x00'
PNG = (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
       + chunk(b'IDAT', zlib.compress((b'\x00' + pixel * width) * height)) + chunk(b'IEND', b''))
SEED_NAME = 'moss_1234567890_a1b2c3d4.png'
GENERATED_NAME = 'moss_1234567891_b1b2c3d4.png'
(panel.IMAGE_CACHE.path / SEED_NAME).write_bytes(PNG)
INFO = {
    'LoraLoaderModelOnly': {'input': {'required': {'lora_name': [['mock-style.safetensors', 'mapped-style.safetensors']], 'strength_model': ['FLOAT']}}},
    'SaveImage': {'input': {'required': {'filename_prefix': ['STRING']}}},
    'CLIPTextEncode': {'input': {'required': {'text': ['STRING']}}},
}
saved = {}
active = None
stats = {'generations': 0, 'stream_cancelled': 0, 'stream_complete': 0, 'installations': 0}
gpu = FastAPI()


@gpu.api_route('/workflow/{action:path}', methods=['GET', 'POST'])
@gpu.api_route('/workflow', methods=['GET', 'POST'])
async def workflow(request: Request, action: str = ''):
    global active
    assert request.headers.get('authorization') == 'Bearer cloudflare-offline-test-gateway-key'
    body = await request.json() if request.method == 'POST' else {}
    if action == 'check':
        return inspect_workflow(normalize_workflow(body['workflow']), INFO)
    if action == 'install':
        if request.method == 'POST':
            stats['installations'] += 1
            stats['credentials_received'] = sorted(body.get('credentials', {}))
        return {'state': 'complete', 'items': [], 'mock_gpu_boundary': True}
    if action == 'off':
        active = None
        return {'ok': True}
    if action.startswith('export/'):
        return saved[action[7:]]
    if not action and request.method == 'POST':
        bundle = normalize_workflow(body['workflow'])
        report = inspect_workflow(bundle, INFO)
        if body.get('use') and not report['ok']:
            return JSONResponse({'error': 'missing dependencies', 'report': report}, status_code=409)
        saved[body['name']] = bundle
        if body.get('use'):
            active = body['name']
        return {'ok': True}
    if not action:
        return {'names': sorted(saved), 'active': active,
                'workflow_hash': workflow_hash(saved[active]) if active else None,
                'workflow_hashes': {name: workflow_hash(bundle) for name, bundle in saved.items()}}
    return JSONResponse({'error': 'mock GPU route missing'}, status_code=404)


@gpu.get('/files/{name}')
async def file(name: str, request: Request):
    assert request.headers.get('authorization') == 'Bearer cloudflare-offline-test-gateway-key'
    if name not in {SEED_NAME, GENERATED_NAME}:
        return JSONResponse({'error': 'missing image'}, status_code=404)
    return Response(PNG, media_type='image/png')


@gpu.api_route('/v1/models', methods=['GET'])
@gpu.api_route('/v1/images/generations', methods=['POST'])
@gpu.api_route('/images/generations', methods=['POST'])
@gpu.api_route('/ai/generate-image', methods=['POST'])
@gpu.api_route('/ai/upscale', methods=['POST'])
@gpu.api_route('/generate-stream', methods=['POST'])
@gpu.api_route('/ai/generate-image-stream', methods=['POST'])
async def generate(request: Request):
    assert request.headers.get('authorization') == 'Bearer cloudflare-offline-test-gateway-key'
    if request.method == 'GET':
        return {'object': 'list', 'data': [{'id': 'moss-image', 'object': 'model'}]}
    body = await request.json()
    stats['generations'] += 1
    stats['prompt'] = body.get('prompt')
    public = request.headers.get('x-moss-public-base', gateway_url)
    stats['public_base'] = public
    data = {'data': [{'url': public + '/files/' + GENERATED_NAME}]}
    if 'stream' in request.url.path:
        async def events():
            complete = False
            try:
                yield 'event: progress\ndata: {"value":3,"max":8}\n\n'
                await asyncio.sleep(10 if body.get('fixture_cancel') else 0.3)
                yield 'event: result\ndata: ' + json.dumps(data) + '\n\n'
                complete = True
                stats['stream_complete'] += 1
            finally:
                if not complete:
                    stats['stream_cancelled'] += 1
        return StreamingResponse(events(), media_type='text/event-stream', headers={'x-moss-progress': '1'})
    if request.url.path.startswith('/ai/'):
        if body.get('response_format') == 'json':
            return JSONResponse({'output': base64.b64encode(PNG).decode()}, status_code=201)
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as archive:
            archive.writestr('image.png', PNG)
        return Response(stream.getvalue(), status_code=201, media_type='application/zip')
    if body.get('response_format') == 'b64_json':
        return {'data': [{'b64_json': base64.b64encode(PNG).decode()}]}
    return data


@panel.app.middleware('http')
async def power_boundary(request: Request, call_next):
    if request.url.path in {'/api/power', '/api/admin/force-power', '/api/bootstrap-key'} or request.url.path.startswith('/api/up/'):
        return JSONResponse({'error': 'fixture never starts/stops GPU or runs GPU admin mutations'}, status_code=503)
    return await call_next(request)


panel.STATE.update(phase='ready', kaggle='COMPLETE', url=gateway_url, since=0,
                   detail='Local integration fixture; GPU boundary mocked')


async def app(scope, receive, send):
    if scope['type'] != 'http':
        await panel.app(scope, receive, send)
        return
    path = scope['path']
    if path.startswith('/__fixture/'):
        request = Request(scope, receive)
        if request.headers.get('x-fixture-key') != 'local-test-only':
            response = JSONResponse({'error': 'invalid fixture key'}, status_code=403)
        elif path == '/__fixture/stats':
            response = JSONResponse(stats)
        elif path == '/__fixture/control' and request.method == 'POST':
            body = await request.json()
            online = body.get('online', True)
            panel.STATE.update(phase='ready' if online else 'off', url=gateway_url if online else None)
            response = JSONResponse({'online': online})
        else:
            response = JSONResponse({'error': 'fixture route missing'}, status_code=404)
        await response(scope, receive, send)
        return
    rewritten = dict(scope)
    if path.startswith('/__gpu/'):
        rewritten['path'] = path[len('/__gpu'):]
        target = gpu
    elif path == base or path.startswith(base + '/'):
        rewritten['path'] = path[len(base):] or '/'
        target = panel.app
    else:
        await JSONResponse({'error': 'fixture route missing'}, status_code=404)(scope, receive, send)
        return
    rewritten['raw_path'] = rewritten['path'].encode('utf-8')
    rewritten['root_path'] = ''
    await target(rewritten, receive, send)


if __name__ == '__main__':
    uvicorn.run(app, host='127.0.0.1', port=args.port, log_level='warning')
