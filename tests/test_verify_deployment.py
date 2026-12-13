"""Real loopback HTTP, with no cloud account, model weights or GPU required."""
import base64
import io
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PIL import Image

from scripts import verify_deployment as verify


def png(size=256, blank=False):
    image = Image.new('RGB', (size, size))
    if not blank:
        image.putpixel((0, 0), (255, 0, 0))
    output = io.BytesIO()
    image.save(output, format='PNG')
    return base64.b64encode(output.getvalue()).decode()


@pytest.fixture
def gateway(tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            self.server.calls.append((self.command, self.path, json.loads(body) if body else None))
            status, payload = self.server.routes.get(self.path, (404, {}))
            if self.path != '/node/health' and self.headers.get('Authorization') != 'Bearer test-private-key':
                status, payload = 401, {'message': 'private login details'}
            if callable(payload):
                payload = payload()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            try:
                self.wfile.write(json.dumps(payload).encode())
            except (ConnectionError, OSError):
                pass  # Intentional client timeout.

        do_POST = do_GET

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        server.calls = []
        server.url = f'http://127.0.0.1:{server.server_port}/node'
        server.path = tmp_path / 'node.json'
        server.node = {'url': server.url, 'api_key': 'test-private-key', 'capabilities': ['image', 'llm']}
        server.health = {'status': 'ok', 'llm_ready': True, 'comfy_ready': True,
                         'capabilities': ['image', 'llm', 'video'], 'loaded_llm': 'private-model', 'workflow': None}
        server.routes = {
            '/node/v1/models': (200, {'data': [{'id': 'private-model'}]}),
            '/node/health': (200, server.health),
            '/node/workflow': (200, {'active': None}),
            '/node/v1/chat/completions': (200, {'choices': [{'message': {'content': '391'}}]}),
            '/node/v1/images/generations': (200, {'data': [{'b64_json': png()}]}),
        }
        worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join()


def run(gateway, capsys, *args, error=None):
    gateway.path.write_text(json.dumps(gateway.node), encoding='utf-8')
    code = verify.main(['--node', str(gateway.path), *args])
    output = capsys.readouterr()
    assert not output.err and 'private' not in output.out and gateway.url not in output.out
    assert len(output.out.splitlines()) == 1
    result = json.loads(output.out)
    assert code == (1 if error else 0)
    assert result['ok'] is (error is None) and result.get('error') == error
    return result


def test_ready_is_read_only_and_reports_only_declared_capabilities(gateway, capsys):
    gateway.node['capabilities'] = ['llm']
    result = run(gateway, capsys)
    assert result['mode'] == 'ready' and result['ready'] == ['llm']
    assert gateway.calls == [('GET', '/node/v1/models', None), ('GET', '/node/health', None)]


def test_authentication_is_required_even_when_health_is_public(gateway, capsys):
    gateway.node['api_key'] = 'stale-private-key'
    run(gateway, capsys, '--mode', 'image', error='auth_failed')
    assert len(gateway.calls) == 1 and gateway.calls[0][0] == 'GET'


def test_local_or_https_urls_and_declared_capability_required(gateway, capsys):
    gateway.node['capabilities'] = ['image']
    run(gateway, capsys, '--mode', 'llm', error='unsupported_capability')
    for url in ('http://example.invalid', 'https://example.invalid/?private', 'not-a-url'):
        gateway.node['url'] = url
        run(gateway, capsys, error='invalid_node')
    assert not gateway.calls


def test_wait_for_requested_engine_before_llm_request(gateway, capsys):
    responses = iter([{**gateway.health, 'llm_ready': False}, gateway.health])
    gateway.routes['/node/health'] = (200, lambda: next(responses))
    result = run(gateway, capsys, '--mode', 'llm', '--timeout', '5')
    assert result['math_passed'] and result['seconds'] >= 1
    posts = [(path, data) for method, path, data in gateway.calls if method == 'POST']
    assert len(posts) == 1 and posts[0][0] == '/node/v1/chat/completions'
    assert posts[0][1]['model'] == 'private-model' and not posts[0][1]['stream']


def test_wrong_llm_response_is_not_disclosed_or_retried(gateway, capsys):
    gateway.routes['/node/v1/chat/completions'] = (200, {'choices': [{'message': {'content': 'private reply'}}]})
    run(gateway, capsys, '--mode', 'llm', error='unexpected_reply')
    assert sum(method == 'POST' for method, *_ in gateway.calls) == 1


def test_wait_timeout_and_single_inference_attempt(gateway, capsys):
    gateway.health['status'] = 'degraded'
    run(gateway, capsys, '--timeout', '0.15', error='ready_timeout')
    gateway.health['status'] = 'ok'
    gateway.routes['/node/v1/chat/completions'] = (200, lambda: time.sleep(0.8))
    run(gateway, capsys, '--mode', 'llm', '--timeout', '0.4', error='inference_timeout')
    assert sum(method == 'POST' for method, *_ in gateway.calls) == 1


def test_image_is_verified_without_writing_files_or_switching_workflows(gateway, capsys):
    result = run(gateway, capsys, '--mode', 'image')
    assert (result['width'], result['height']) == (256, 256) and result['bytes'] > 0
    assert list(gateway.path.parent.iterdir()) == [gateway.path]
    posts = [(path, data) for method, path, data in gateway.calls if method == 'POST']
    assert len(posts) == 1 and posts[0][0] == '/node/v1/images/generations'
    body = posts[0][1]
    assert body['n'] == 1 and body['size'] == '256x256' and body['response_format'] == 'b64_json'
    assert body['steps'] == 8 and body['upscale'] is False


def test_active_workflow_blocks_image_request(gateway, capsys):
    gateway.routes['/node/workflow'] = (200, {'active': 'private-workflow'})
    run(gateway, capsys, '--mode', 'image', error='custom_workflow_active')
    assert all(method == 'GET' for method, *_ in gateway.calls)


@pytest.mark.parametrize('payload,error', [
    ('not valid base64', 'invalid_image'), (png(16), 'wrong_image_size'), (png(blank=True), 'blank_image'),
])
def test_failed_image_validation(gateway, capsys, payload, error):
    gateway.routes['/node/v1/images/generations'] = (200, {'data': [{'b64_json': payload}]})
    run(gateway, capsys, '--mode', 'image', error=error)


def test_generation_bad_gateway_is_not_retried(gateway, capsys):
    gateway.routes['/node/v1/images/generations'] = (502, {'message': 'private error details'})
    run(gateway, capsys, '--mode', 'image', error='http_502')
    assert sum(method == 'POST' for method, *_ in gateway.calls) == 1
