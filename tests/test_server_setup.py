"""Offline server installation, ownership isolation and HTTP streaming regressions."""
import json
import os
from pathlib import Path
import sys
import subprocess
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from scripts import setup_server as setup
from scripts import run_server as run
from colab.process_utils import exclusive_lock, lock_is_held, log_redactor


@pytest.fixture
def credentials(tmp_path):
    kaggle, google = tmp_path / 'kaggle-import.json', tmp_path / 'google-import.json'
    setup.write_json(kaggle, {'username': 'example', 'key': 'private-kaggle', 'irrelevant': 'drop'})
    setup.write_json(google, {'type': 'authorized_user', 'client_id': 'client', 'client_secret': 'private-google',
                              'refresh_token': 'private-refresh', 'access_token': 'short-lived-drop'})
    return kaggle, google


def configure(tmp_path, credentials, **values):
    kaggle, google = credentials
    return setup.prepare_config(tmp_path / 'data', ('kaggle', 'colab'), password='private-password',
                                kaggle_file=kaggle, google_file=google, url='https://server.example',
                                build=False, **values)


def test_provider_credentials_gateway_keys_and_persistent_settings(tmp_path, credentials):
    path, config = configure(tmp_path, credentials)
    kaggle, colab = (config['providers'][p]['env'] for p in ('kaggle', 'colab'))
    assert kaggle['MOSS_POWER_STATE_FILE'] != colab['MOSS_POWER_STATE_FILE']
    assert kaggle['MOSS_WORKFLOW_LIBRARY'] != colab['MOSS_WORKFLOW_LIBRARY']
    assert kaggle['MOSS_IMAGE_CACHE'] != colab['MOSS_IMAGE_CACHE']
    assert run.provider_environment(config, 'kaggle')['MOSS_GALLERY_DB'] == run.provider_environment(config, 'colab')['MOSS_GALLERY_DB']
    access = setup.read_json(colab['MOSS_COLAB_ACCESS_FILE'])
    assert colab['MOSS_GATEWAY_KEY'] == access['api_key']
    assert colab['MOSS_GATEWAY_KEY'] != config['shared']['MOSS_API_KEY']
    assert kaggle['MOSS_GATEWAY_KEY'] != colab['MOSS_GATEWAY_KEY']
    assert Path(colab['MOSS_COLAB_KAGGLE_CONFIG']).name == 'kaggle.json'
    assert 'access_token' not in setup.read_json(colab['GOOGLE_APPLICATION_CREDENTIALS'])
    assert 'irrelevant' not in setup.read_json(Path(kaggle['KAGGLE_CONFIG_DIR']) / 'kaggle.json')
    assert 'MOSS_COLAB_STATE' not in run.provider_environment(config, 'kaggle')
    assert Path(colab['MOSS_COLAB_CLI_CONFIG']).parent == Path(colab['MOSS_COLAB_STATE']).parent
    for key in ('MOSS_POWER_STATE_FILE', 'MOSS_WORKFLOW_LIBRARY'):
        setup.write_json(colab[key], {'owned_endpoint': 'keep', 'desired': 'off'})
    before = {key: Path(colab[key]).read_bytes() for key in ('MOSS_POWER_STATE_FILE', 'MOSS_WORKFLOW_LIBRARY')}
    _, rerun = setup.prepare_config(path.parent, ('colab',), password=None, build=False)
    assert rerun['shared']['MOSS_API_KEY'] == config['shared']['MOSS_API_KEY']
    assert rerun['shared']['MOSS_SECRET'] == config['shared']['MOSS_SECRET']
    assert rerun['providers']['colab']['env']['MOSS_GATEWAY_KEY'] == access['api_key']
    assert rerun['providers']['kaggle'] == config['providers']['kaggle']
    assert all(Path(colab[key]).read_bytes() == content for key, content in before.items())
    assert run.load_config(path)['enabled'] == ['colab']
    if os.name != 'nt':
        assert path.stat().st_mode & 0o777 == 0o600


def test_invalid_oauth_or_access_does_not_replace_existing_configuration(tmp_path, credentials):
    path, config = configure(tmp_path, credentials)
    original = path.read_bytes()
    setup.write_json(credentials[1], {'type': 'service_account', 'private_key': 'secret'})
    with pytest.raises(setup.SetupError, match='authorized_user'):
        setup.prepare_config(path.parent, ('colab',), google_file=credentials[1], build=False)
    assert path.read_bytes() == original
    access_path = config['providers']['colab']['env']['MOSS_COLAB_ACCESS_FILE']
    access = setup.read_json(access_path)
    access['api_key'] = 'incorrect-key'
    setup.write_json(access_path, access)
    with pytest.raises(setup.SetupError, match='不一致'):
        setup.prepare_config(path.parent, ('colab',), build=False)
    assert path.read_bytes() == original


def test_private_notebook_uses_new_sources_and_server_not_old_author(tmp_path):
    directory = tmp_path / 'server batch'
    setup.prepare_batch(setup.ROOT, directory, 'example/my-kernel', 'example/model-copy',
                        'https://server.example/moss', 'unique-topic')
    notebook = setup.read_json(directory / 'moss_batch.ipynb')
    source = next(''.join(c['source']) for c in notebook['cells'] if '# ===== 配置 =====' in ''.join(c.get('source', [])))
    assert "KERNEL_ID = 'example/my-kernel'" in source
    assert "CONTROL_URL = 'https://server.example/moss'" in source
    assert "DATASET_MOUNT = 'model-copy'" in source
    assert "NTFY_TOPIC = 'unique-topic'" in source
    assert notebook['cells'][1]['source'][0].startswith('%%writefile /kaggle/working/moss_power.py')
    meta = setup.read_json(directory / 'kernel-metadata.json')
    assert meta['id'] == 'example/my-kernel' and meta['is_private'] is True
    assert meta['dataset_sources'] == ['example/model-copy']
    assert 'private-password' not in json.dumps(notebook)
    assert json.dumps(notebook).count('__MOSS_BOOTSTRAP_TICKET__') == 1


def test_systemd_arbitrary_user_paths_and_platform_executables(tmp_path, credentials):
    path, config = configure(tmp_path, credentials)
    config['root'] = str(tmp_path / '我的项目 100% $cost "quoted"')
    config['python'] = config['root'] + '/server-data/.venv/bin/python'
    text = setup.systemd_unit(path, config)
    assert 'User=ubuntu' not in text and '/home/ubuntu' not in text
    assert 'WorkingDirectory=' + config['root'].replace('\\', '\\\\').replace('%', '%%') in text
    assert '100%% $$cost \\"quoted\\"' in text
    assert '--config' in text and '--in-venv' in text
    assert 'private-password' not in text
    assert setup.executables(tmp_path, windows=True)[0] == tmp_path / 'Scripts/python.exe'
    assert setup.executables(tmp_path, windows=False)[1] == tmp_path / 'bin/colab'
    with pytest.raises(setup.SetupError):
        setup.systemd_argument('/tmp/path\nExecStart=evil')


def test_lock_and_log_redaction_without_sdk_calls(tmp_path, credentials):
    path, config = configure(tmp_path, credentials)
    lock_path = tmp_path / 'ownership.lock'
    with exclusive_lock(lock_path) as acquired:
        assert acquired
        assert lock_is_held(lock_path)
    assert not lock_is_held(lock_path)
    env = run.provider_environment(config, 'colab')
    setup.write_json(env['MOSS_COLAB_CLI_CONFIG'], {'session': {'token': 'runtime-proxy-secret'}})
    clean = log_redactor(env)
    assert clean('private-password private-google private-refresh private-kaggle runtime-proxy-secret Bearer temporary-secret') == (
        '<redacted> <redacted> <redacted> <redacted> <redacted> Bearer <redacted>')


def test_single_port_routing_auth_headers_escaped_paths_and_streaming(tmp_path, credentials, monkeypatch):
    path, config = configure(tmp_path, credentials)
    seen = []
    class FakePanels:
        ports = {'kaggle': 12001, 'colab': 12002}
        async def start(self): pass
        async def stop(self): pass
    class Chunks(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: first\n\n'
            yield b'data: second\n\n'
    async def handler(request):
        seen.append((request.url, request.headers, await request.aread()))
        return httpx.Response(200, headers=[('content-type', 'text/event-stream'), ('set-cookie', 'a=1'),
                                           ('set-cookie', 'b=2'), ('transfer-encoding', 'chunked')], stream=Chunks())
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))
    with TestClient(run.create_app(config, FakePanels()), base_url='https://server.example') as client:
        response = client.post('/moss-colab/api/workflows/%E7%94%BB%E5%B8%88?test=1', content=b'payload',
                               headers={'origin': 'https://server.example', 'cookie': 'moss_session=private',
                                        'authorization': 'Bearer client-key', 'x-forwarded-host': 'attacker.example'})
        assert response.status_code == 200
        assert response.content == b'data: first\n\ndata: second\n\n'
        assert response.headers.get_list('set-cookie') == ['a=1', 'b=2']
        assert 'transfer-encoding' not in response.headers
        url, headers, body = seen[-1]
        assert url.port == 12002 and url.raw_path == b'/api/workflows/%E7%94%BB%E5%B8%88?test=1'
        assert headers['host'] == 'server.example' and headers['origin'] == 'https://server.example'
        assert headers['authorization'] == 'Bearer client-key' and body == b'payload'
        assert headers['cookie'] == 'moss_session=private' and 'x-forwarded-host' not in headers
        assert client.get('/moss/healthz').status_code == 200 and seen[-1][0].port == 12001
        assert client.get('/unknown', follow_redirects=False).status_code == 404
        assert client.get('/', follow_redirects=False).headers['location'] == '/moss/'


def test_foreground_launcher_starts_two_isolated_http_processes_without_gpu(tmp_path, credentials):
    path, config = configure(tmp_path, credentials)
    root = tmp_path / 'HTTP fixture project'
    (root / 'panel').mkdir(parents=True)
    (root / 'panel/__init__.py').write_text('')
    (root / 'panel/panel.py').write_text('''import os
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
app = FastAPI()
@app.get('/healthz')
def health(): return {'provider':os.environ['MOSS_RUNTIME_PROVIDER']}
@app.get('/stream')
def stream(): return StreamingResponse(iter([b'data: first\\n\\n', b'data: second\\n\\n']), media_type='text/event-stream')
''', encoding='utf-8')
    config.update(root=str(root), python=sys.executable, port=run.free_port())
    setup.write_json(path, config)
    process = subprocess.Popen([sys.executable, str(setup.ROOT / 'scripts/run_server.py'), '--config', str(path), '--in-venv'],
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{config["port"]}', timeout=1, trust_env=False) as client:
            for attempt in range(100):
                if process.poll() is not None:
                    raise AssertionError(process.stdout.read().decode(errors='replace'))
                try:
                    response = client.get('/moss/healthz')
                    if response.status_code == 200: break
                except httpx.HTTPError: pass
                time.sleep(.1)
            else: raise AssertionError('foreground launch timed out')
            assert response.json()['provider'] == 'kaggle'
            assert client.get('/moss-colab/healthz').json()['provider'] == 'colab'
            assert client.get('/moss-colab/stream').content == b'data: first\n\ndata: second\n\n'
    finally:
        # On Windows graceful uvicorn signals are unavailable via terminate();
        # explicitly stop the fixture process tree so no listener survives.
        from colab.process_utils import terminate_tree
        if os.name == 'nt': terminate_tree(process)
        else:
            process.terminate()
            process.wait(timeout=20)
