"""Local AMD connector tests. No cloud account, browser, or GPU is involved."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from koma_security import identity_proof
from scripts import connect_amd_llm as connect

KEY = 'private-test-gateway-key'
INSTANCE = 'a' * 32
MODEL = 'qwen35-35b-a3b-uncensored-q6'
NODE = {'provider': 'amd', 'instance_type': 'gpu', 'managed': False, 'capabilities': ['llm'],
        'url': 'https://unit-test.radeon.firstdg.ai/', 'api_key': KEY}
HEALTH = {'status': 'ok', 'llm_ready': True, 'comfy_ready': False,
          'capabilities': ['llm'], 'loaded_llm': MODEL}


def write_node(tmp_path, **patch):
    path = tmp_path / 'node.json'
    path.write_text(json.dumps({**NODE, **patch}), encoding='utf-8-sig')
    path.chmod(0o600)
    return path


@pytest.mark.parametrize('patch', [
    {'instance_type': 'cpu'}, {'provider': 'kaggle'}, {'managed': True}, {'managed': 0},
    {'capabilities': ['image']}, {'capabilities': 'llm'}, {'api_key': 'short'},
    {'api_key': KEY + '\n'}, {'instance_id': 'bad'}, {'url': 42},
    {'url': 'https://evil.example'}, {'url': 'https://user@unit-test.trycloudflare.com'},
    {'url': 'http://127.0.0.1:8765'}, {'url': NODE['url'] + '?x=' + KEY},
    {'url': 'https://' + KEY + '.trycloudflare.com'}, {'url': NODE['url'] + 'private'},
])
def test_invalid_node_is_rejected_before_network_or_workspace(tmp_path, patch, capsys):
    path = write_node(tmp_path, **patch)
    work = tmp_path / 'panel'
    assert connect.main(['--node-file', str(path), '--work', str(work)]) == 1
    result = capsys.readouterr()
    assert not work.exists() and not result.out and result.err and KEY not in result.err


def test_node_size_duplicate_keys_and_non_object(tmp_path):
    path = write_node(tmp_path)
    assert connect.load_node(path)['url'] == NODE['url'].rstrip('/')
    for content in ['{', '[]', '{"provider":"amd","provider":"amd"}', ' ' * (connect.MAX_NODE_BYTES + 1)]:
        path.write_text(content, encoding='utf-8')
        with pytest.raises(connect.ConnectError):
            connect.load_node(path)
    with pytest.raises(connect.ConnectError):
        connect.load_node(tmp_path)


@pytest.mark.skipif(os.name != 'posix', reason='POSIX file modes and symlinks')
def test_node_and_workspace_permissions(tmp_path):
    node = write_node(tmp_path)
    link = tmp_path / 'copy'
    link.symlink_to(node)
    with pytest.raises(connect.ConnectError):
        connect.load_node(link)
    node.chmod(0o644)
    with pytest.raises(connect.ConnectError):
        connect.load_node(node)
    work = connect.prepare_work(tmp_path / 'work')
    (work / 'panel-data').symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(connect.ConnectError):
        connect.prepare_work(work)


def test_nonempty_workspace_and_corrupt_access_are_never_overwritten(tmp_path):
    old = tmp_path / 'server.json'
    old.write_text('other-workspace', encoding='utf-8')
    with pytest.raises(connect.ConnectError):
        connect.prepare_work(tmp_path)
    assert old.read_text() == 'other-workspace' and list(tmp_path.iterdir()) == [old]
    work = connect.prepare_work(tmp_path / 'new')
    access = work / 'panel-access.json'
    access.write_text('bad', encoding='utf-8')
    access.chmod(0o600)
    with pytest.raises(connect.ConnectError):
        connect.prepare_work(work)
    assert access.read_text() == 'bad'


def test_scrubbed_environment_private_reusable_password_and_isolated_stores(tmp_path):
    work = connect.prepare_work(tmp_path / 'new')
    old = {'KOMA_KERNEL': 'wrong', 'KOMA_SECRET': 'old-secret', 'KOMA_BASE_PATH': '/other',
           'KOMA_PANEL_PASSWORD': 'old-password', 'KOMA_DISABLE_QUEUE_WORKER': '0', 'KAGGLE_KEY': 'old-key',
           'GOOGLE_APPLICATION_CREDENTIALS': 'old-location', 'ARTIST_LIBRARY_DB': 'old-db',
           'KOMA_STUDIO_DB': 'old-studio', 'KOMA_PROVIDER_LINKS': 'old-links', 'PATH': 'untouched'}
    env, access = connect.panel_environment(NODE, work, source_env=old)
    assert env['KOMA_PANEL_PASSWORD'] != old['KOMA_PANEL_PASSWORD'] and env['PATH'] == 'untouched'
    assert env['KOMA_KERNEL'] == 'amd:gpu' and env['KOMA_RUNTIME_PROVIDER'] == 'amd'
    assert env['KOMA_FORCE_URL'] == NODE['url'] and env['KOMA_GATEWAY_KEY'] == KEY
    assert not env['KOMA_API_KEY'] and env['KOMA_DISABLE_QUEUE_WORKER'] == '1'
    assert not set(env) & {'KOMA_SECRET', 'KAGGLE_KEY', 'KOMA_BASE_PATH', 'KOMA_PROVIDER_LINKS', 'GOOGLE_APPLICATION_CREDENTIALS'}
    for name, value in env.items():
        if name.endswith(('_DIR', '_DB', '_FILE', '_CACHE', '_CONFIG', '_LIBRARY')):
            assert Path(value).is_relative_to(work)
    assert Path(access).parent == work and KEY not in Path(access).read_text()
    other, _ = connect.panel_environment(NODE, connect.prepare_work(work), source_env={})
    assert env['KOMA_PANEL_PASSWORD'] == other['KOMA_PANEL_PASSWORD']


def test_panel_only_adds_its_verified_gateway_to_proxy_exceptions(tmp_path):
    proxy = 'http://127.0.0.1:9999'
    env, _ = connect.panel_environment(NODE, connect.prepare_work(tmp_path / 'proxy'), source_env={
        'no_proxy': 'localhost,127.0.0.1', 'NO_PROXY': 'example.org,localhost', 'HTTPS_PROXY': proxy,
    })
    assert env['NO_PROXY'].split(',') == ['example.org', 'localhost', '127.0.0.1', 'unit-test.radeon.firstdg.ai']
    assert 'no_proxy' not in env and env['HTTPS_PROXY'] == proxy


def mock_gateway(monkeypatch, *, health=HEALTH, kernel='amd:gpu', anonymous=401, workflows=None):
    calls = []

    def handle(req):
        calls.append(req)
        assert KEY not in str(req.url)
        auth = req.headers.get('authorization')
        if req.url.path == '/identity':
            assert not auth
            proof = identity_proof(req.url.params['challenge'], INSTANCE, kernel, KEY)
            return httpx.Response(200, json=proof)
        if req.url.path == '/health':
            assert not auth
            return httpx.Response(200, json=health)
        if req.url.path == '/v1/models':
            return httpx.Response(200 if auth == 'Bearer ' + KEY else anonymous, json={'data': [{'id': MODEL}]})
        if req.url.path == '/video/capabilities':
            return httpx.Response(200 if auth == 'Bearer ' + KEY else anonymous, json={'media_workflows': workflows})
        assert req.url.path == '/v1/chat/completions' and auth == 'Bearer ' + KEY
        assert json.loads(req.content)['model'] == MODEL
        return httpx.Response(200, json={'choices': [{'message': {'content': '391'}}]})

    def make_client(cls):
        def client(**options):
            assert not options['trust_env'] and not options['follow_redirects']
            return cls(transport=httpx.MockTransport(handle), **options)
        return client

    for cls in (httpx.Client, httpx.AsyncClient):
        monkeypatch.setattr(httpx, cls.__name__, make_client(cls))
    return calls


VIDEO_HEALTH = {'status': 'ok', 'comfy_ready': True, 'capabilities': ['video']}
H3 = {'ready': True, 'profiles': ['minimax-h3'], 'modes': ['t2v']}


def test_h3_connector_verifies_protected_workflow_and_enables_queue(tmp_path, monkeypatch):
    path = write_node(tmp_path, capabilities=['video'], instance_id=INSTANCE)
    with pytest.raises(connect.ConnectError):
        connect.load_node(path)
    node = connect.load_node(path, h3=True)
    calls = mock_gateway(monkeypatch, health=VIDEO_HEALTH, workflows=[H3])
    assert connect.verify_node(node, h3=True)['model'] == connect.H3_MODEL
    assert [r.url.path for r in calls] == ['/identity', '/health', '/video/capabilities', '/video/capabilities']
    assert [r.headers.get('authorization') for r in calls] == [None] * 3 + ['Bearer ' + KEY]
    work = connect.prepare_work(tmp_path / 'video')
    env, _ = connect.panel_environment(node, work, source_env={'KOMA_DISABLE_QUEUE_WORKER': '1'}, h3=True)
    assert env['KOMA_VIDEO_MODEL'] == connect.H3_MODEL
    assert env.get('KOMA_DISABLE_QUEUE_WORKER') != '1' and env['KOMA_GATEWAY_KEY'] == KEY


@pytest.mark.parametrize('options,count', [
    ({'kernel': 'wrong'}, 1), ({'health': HEALTH}, 2), ({'anonymous': 200}, 3),
    ({'workflows': []}, 4), ({'workflows': [{**H3, 'modes': ['ref2v']}]}, 4),
    ({'workflows': [{**H3, 'ready': False}]}, 4), ({'workflows': [{**H3, 'profiles': 'minimax-h3'}]}, 4),
])
def test_h3_connector_rejects_unverified_or_wrong_workflows(monkeypatch, options, count):
    calls = mock_gateway(monkeypatch, **{'health': VIDEO_HEALTH, 'workflows': [H3], **options})
    with pytest.raises(connect.ConnectError) as exc:
        connect.verify_node(NODE, h3=True)
    assert len(calls) == count and KEY not in str(exc.value)
    assert all('authorization' not in req.headers for req in calls[:3])


def test_identity_then_public_access_check_models_and_inference(tmp_path, monkeypatch):
    calls = mock_gateway(monkeypatch)
    node = connect.load_node(write_node(tmp_path, instance_id=INSTANCE))
    result = connect.verify_node(node)
    assert result['model'] == MODEL and result['verification']['math_passed']
    assert [req.url.path for req in calls] == ['/identity', '/health', '/v1/models', '/v1/models', '/v1/chat/completions']
    assert [r.headers.get('authorization') for r in calls] == [None] * 3 + ['Bearer ' + KEY] * 2


@pytest.mark.parametrize('options,expected_requests', [
    ({'kernel': 'local:win32'}, 1), ({'health': []}, 2), ({'health': {**HEALTH, 'capabilities': None}}, 2),
    ({'health': {**HEALTH, 'llm_ready': False}}, 2), ({'health': {**HEALTH, 'loaded_llm': KEY}}, 2),
    ({'anonymous': 200}, 3),
])
def test_failed_preflight_never_submits_a_chat(monkeypatch, options, expected_requests):
    calls = mock_gateway(monkeypatch, **options)
    with pytest.raises(connect.ConnectError) as exc:
        connect.verify_node(NODE)
    assert len(calls) == expected_requests and all('authorization' not in req.headers for req in calls)
    assert KEY not in str(exc.value)


def test_loopback_panel_login_and_streaming_chat(tmp_path):
    """Exercise the real panel and connector in a fresh process against a loopback fixture."""
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urlsplit(self.path)
            calls.append(path.path)
            auth = self.headers.get('Authorization') == 'Bearer ' + KEY
            if path.path == '/identity':
                proof = identity_proof(parse_qs(path.query)['challenge'][0], INSTANCE, 'amd:gpu', KEY)
                return self.reply(200, proof)
            if path.path == '/health':
                return self.reply(200, HEALTH)
            if path.path == '/v1/models':
                return self.reply(200 if auth else 401, {'data': [{'id': MODEL}]})
            if path.path == '/v1/chat/completions' and auth:
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                if not body['stream']:
                    return self.reply(200, {'choices': [{'message': {'content': '391'}}]})
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.end_headers()
                self.wfile.write(b'data: {"choices":[{"delta":{"content":"391"}}]}\n\ndata: [DONE]\n\n')
                return
            self.reply(404, {})

        do_POST = do_GET

        def reply(self, status, value):
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(value).encode())

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server, socket.socket() as sock:
        worker = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
        worker.start()
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
        sock.close()
        node = write_node(tmp_path, url=f'http://127.0.0.1:{server.server_port}')
        work, log = tmp_path / 'isolated', tmp_path / 'connector.log'
        # Only the fixture process accepts loopback in place of the two supported HTTPS domains.
        script = """import re
from scripts import connect_amd_llm, verify_deployment
connect_amd_llm.PUBLIC_TUNNEL = verify_deployment.PUBLIC_TUNNEL = re.compile(r'http://127[.]0[.]0[.]1:[0-9]+')
raise SystemExit(connect_amd_llm.main())"""
        command = [sys.executable, '-X', 'utf8', '-u', '-c', script, '--node-file', str(node),
                   '--port', str(port), '--work', str(work)]
        with log.open('wb') as output:
            process = subprocess.Popen(command, cwd=connect.ROOT, stdout=output, stderr=subprocess.STDOUT)
        try:
            url = f'http://127.0.0.1:{port}'
            deadline = time.monotonic() + 30
            while url not in log.read_text(encoding='utf-8'):
                assert process.poll() is None and time.monotonic() < deadline, log.read_text(encoding='utf-8')
                time.sleep(.1)
            password = json.loads((work / 'panel-access.json').read_text())['password']
            with httpx.Client(base_url=url, trust_env=False, timeout=10) as client:
                assert client.get('/api/status').status_code == 401
                assert client.get('/v1/models', headers={'Authorization': 'Bearer ' + KEY}).status_code == 401
                assert client.post('/login', data={'password': password}).status_code == 302
                state = client.get('/api/status').json()
                assert state['runtime_provider'] == 'amd' and state['runtime_managed'] is False
                assert state['llm_ready'] and state['loaded_llm'] == MODEL
                assert client.post('/api/power-settings', json={}, headers={'Origin': url}).status_code == 409
                payload = {'stream': True, 'node_id': 'primary', 'model': MODEL,
                           'messages': [{'role': 'user', 'content': '17 * 23'}]}
                reply = client.post('/api/studio/chat', headers={'Origin': url}, json=payload)
                assert reply.status_code == 200 and '391' in reply.text and 'data: [DONE]' in reply.text
            assert calls.count('/v1/chat/completions') == 2
            assert (work / 'panel-data' / 'studio.sqlite3').is_file()
            assert KEY not in log.read_text(encoding='utf-8') and password not in log.read_text(encoding='utf-8')
        finally:
            process.terminate()
            process.wait(timeout=10)
            server.shutdown()
            worker.join(timeout=5)
        assert not any('shutdown' in path for path in calls)
