"""Loopback-only deployment checks with real sockets, disk checkpoints and child processes."""
import asyncio
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from koma_power import ActivityTracker
import llm_runtime
import model_cache


WEIGHTS = b'GGUF' + bytes(range(256)) * 128
BLOCK = 4096
REQUEST = {'repo': 'test/model', 'revision': 'a' * 40, 'filename': 'new.gguf', 'model': 'new',
           'size': len(WEIGHTS), 'sha256': hashlib.sha256(WEIGHTS).hexdigest()}

# Exercise the actual health check and first generated reply for each owned process.
ENGINE = '''
from http.server import BaseHTTPRequestHandler, HTTPServer
import json, os, sys
from pathlib import Path

def arg(flag):
    return sys.argv[sys.argv.index(flag) + 1]

alias = arg('--alias')
assert Path(arg('--model')).read_bytes().startswith(b'GGUF')
if alias == 'cannot-start':
    sys.exit(1)

class Engine(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path == '/health' else 404)
        self.end_headers()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        assert self.path == '/v1/chat/completions' and body['model'] == alias
        self.send_response(500 if alias == 'cannot-reply' else 200)
        self.end_headers()
        reply = {'choices': [{'message': {'content': f'{alias}-{os.getpid()}'}}]}
        self.wfile.write(json.dumps(reply).encode())

HTTPServer((arg('--host'), int(arg('--port'))), Engine).serve_forever()
'''


@pytest.fixture
def node(tmp_path, monkeypatch):
    source = SimpleNamespace(interrupt=False, hold=threading.Event(), ranges=[])

    class Weights(BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.path == '/new.gguf' and 'Authorization' not in self.headers
            first, last = map(int, self.headers['Range'].removeprefix('bytes=').split('-'))
            self.send_response(206)
            self.send_header('ETag', '"fixture-v1"')
            self.send_header('Content-Range', f'bytes {first}-{last}/{len(WEIGHTS)}')
            self.send_header('Content-Length', str(last - first + 1))
            self.end_headers()
            if last:
                source.ranges.append((first, last, self.headers.get('If-Range')))
                if source.interrupt:
                    self.wfile.write(WEIGHTS[:BLOCK])
                    source.hold.wait(timeout=10)
                    return  # End the stream early despite the advertised Content-Length.
            self.wfile.write(WEIGHTS[first:last + 1])

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Weights)
    url = f'http://127.0.0.1:{server.server_port}/new.gguf'

    def resolve(body):
        return {**model_cache.resolve_download_spec(body), 'url': url, 'use_proxy': False}

    def allow_fixture_only(target):
        assert target == url

    children = []

    def spawn(command, **options):
        options['env'] = {k: os.environ[k] for k in ('SYSTEMROOT', 'WINDIR') if k in os.environ}
        child = subprocess.Popen([sys.executable, '-I', '-c', ENGINE, *command[1:]], **options)
        children.append(child)
        return child

    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        monkeypatch.setenv('KOMA_LLAMA_PORT', str(sock.getsockname()[1]))
    monkeypatch.setenv('KOMA_LLAMA_SERVER', sys.executable)
    monkeypatch.setenv('KOMA_LLM_ONLY', '1')
    monkeypatch.setenv('KOMA_GPU_TOTAL_BYTES', '0')
    monkeypatch.setattr(llm_runtime, 'subprocess', SimpleNamespace(**{**vars(subprocess), 'Popen': spawn}))
    monkeypatch.setattr(llm_runtime, 'resolve_download_spec', resolve)
    monkeypatch.setattr(model_cache, 'public_https', allow_fixture_only)
    monkeypatch.setattr(model_cache._ModelTransfer, 'block_bytes', BLOCK)
    monkeypatch.setattr(model_cache._ModelTransfer, 'retry_delays', ())
    cache = model_cache.ModelCache(tmp_path / 'cache')
    cache.config['min_free_bytes'] = 0
    manager = llm_runtime.LLMManager(SimpleNamespace(MODEL_CACHE=cache, ACTIVITY=ActivityTracker()))
    old = cache.root / 'old.gguf'
    old.write_bytes(b'GGUF-old')
    manager.configure({'source': 'local', 'model': 'old', 'filename': old.name,
                       'size': old.stat().st_size, 'sha256': model_cache.digest(old)})
    thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
    thread.start()
    try:
        yield manager, source, children
    finally:
        source.hold.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)


@pytest.mark.parametrize('cancel', [False, True])
def test_interrupted_download_keeps_engine_and_resumes_from_disk(node, cancel):
    manager, source, children = node
    deploy = manager.deployment
    root = manager.gateway.MODEL_CACHE.root

    async def exercise():
        await manager.start()
        old = manager.process
        source.interrupt = True
        job = deploy.submit(REQUEST)
        async with asyncio.timeout(5):
            while not (parts := list(root.rglob('data.part'))) or parts[0].read_bytes()[:BLOCK] != WEIGHTS[:BLOCK]:
                await asyncio.sleep(.01)
        assert deploy.busy and await deploy._smoke('old') == f'old-{old.pid}'
        if cancel:
            await deploy.cancel(job['id'])
        source.hold.set()
        await asyncio.gather(deploy.task, return_exceptions=True)
        state = deploy.status()
        assert state['state'] == ('cancelled' if cancel else 'failed')
        assert state['rollback'] == 'unchanged' and children == [old] and old.poll() is None
        assert await deploy._smoke('old') == f'old-{old.pid}'
        assert json.loads(manager.path.read_text())['model'] == 'old'
        assert not (root / 'new.gguf').exists()
        checkpoint = parts[0].with_name('_state.json')
        assert json.loads(checkpoint.read_text())['offsets'] == [BLOCK]

        source.interrupt = False
        deploy.submit(REQUEST)
        await deploy.task
        result = deploy.status()
        assert result['state'] == 'ready' and result['answer'] == f'new-{manager.process.pid}'
        assert source.ranges == [(start, len(WEIGHTS) - 1, '"fixture-v1"') for start in (0, BLOCK)]
        assert old.poll() is not None and Path(manager.model_path).read_bytes() == WEIGHTS
        assert not checkpoint.exists() and not parts[0].exists()
        assert json.loads(manager.path.read_text()) == manager.config
        assert manager.gateway.ACTIVITY.pending == 0
        await manager.stop()

    asyncio.run(asyncio.wait_for(exercise(), timeout=40))


@pytest.mark.parametrize('alias', ['cannot-start', 'cannot-reply'])
def test_bad_engine_restores_live_chat_and_saved_configuration(node, alias):
    manager, source, children = node

    async def exercise():
        await manager.start()
        saved = manager.path.read_bytes()
        manager.deployment.submit({**REQUEST, 'model': alias})
        await manager.deployment.task
        state = manager.deployment.status()
        assert state['state'] == 'failed' and state['rollback'] == 'restored'
        assert len(children) == 3 and all(child.poll() is not None for child in children[:2])
        assert state['current_model'] == 'old' and manager.process is children[2]
        assert await manager.deployment._smoke('old') == f'old-{children[2].pid}'
        assert manager.path.read_bytes() == saved and manager.config == json.loads(saved)
        assert manager.gateway.ACTIVITY.pending == 0
        await manager.stop()

    asyncio.run(asyncio.wait_for(exercise(), timeout=40))
