"""Run the actual GPU gateway against a delayed local ComfyUI protocol fixture."""
import argparse
import json
import os
from pathlib import Path
import sys
import threading
import time
from http.server import HTTPServer

import uvicorn

parser = argparse.ArgumentParser()
parser.add_argument('--port', type=int, required=True)
parser.add_argument('--comfy-port', type=int, required=True)
parser.add_argument('--workspace', type=Path, required=True)
args = parser.parse_args()
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
from support.mock_comfy import H, SEEN

stats = {'posts': 0, 'installations': 0}


class Comfy(H):
    def do_POST(self):
        if self.path.startswith('/prompt'):
            stats['posts'] += 1
        return super().do_POST()

    def do_GET(self):
        if self.path.startswith('/history/'):
            time.sleep(.35)
        if self.path.startswith('/object_info'):
            return self._json({
                'SaveImage': {'input': {'required': {'filename_prefix': ['STRING']}}},
                'CLIPTextEncode': {'input': {'required': {'text': ['STRING']}}},
                'LoraLoaderModelOnly': {'input': {'required': {'lora_name': [['mock-style.safetensors']], 'strength_model': ['FLOAT']}}},
            })
        return super().do_GET()


comfy = HTTPServer(('127.0.0.1', args.comfy_port), Comfy)
threading.Thread(target=comfy.serve_forever, daemon=True).start()
os.environ.update(COMFY_URL=f'http://127.0.0.1:{args.comfy_port}',
                  KOMA_API_KEY='standalone-fixture-gateway-key', KOMA_LORA='',
                  KOMA_OUT_DIR=str(args.workspace / 'images'), KOMA_WF_DIR=str(args.workspace / 'workflows'),
                  KOMA_KERNEL='test/direct-gpu', KOMA_DEFAULT_STEPS='8', KOMA_TIMEOUT='20')
import koma_api
from fastapi import Request
import importlib.util

os.environ['KOMA_EDGE_JOBS_DIR'] = str(args.workspace / 'jobs')
jobs_spec = importlib.util.spec_from_file_location('fixture_edge_jobs', ROOT / 'cloudflare/runtime-bootstrap/jobs.py')
edge_jobs = importlib.util.module_from_spec(jobs_spec)
jobs_spec.loader.exec_module(edge_jobs)
edge_jobs.attach_jobs(koma_api)


@koma_api.app.get('/__fixture/stats')
async def fixture_stats():
    return {**stats, 'prompt': SEEN['prompt']}


@koma_api.app.middleware('http')
async def count_install(request: Request, call_next):
    if request.url.path == '/workflow/install' and request.method == 'POST':
        stats['installations'] += 1
    return await call_next(request)


uvicorn.run(koma_api.app, host='127.0.0.1', port=args.port, log_level='error')
