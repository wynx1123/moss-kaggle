"""Offline checks of the MiniMax H3 installer, launch lifecycle and media checks."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import os
import ssl
from types import SimpleNamespace
import urllib.error
import urllib.request
from unittest.mock import Mock
import zipfile

import pytest

from koma_security import identity_proof
from notebooks import amd_h3 as h3
from video_support import run_ffmpeg, tool


def config_file(work, **changes):
    settings = dict(profile='minimax-h3', mode='t2v', width=320, height=384, frames=39, fps=24, steps=6)
    settings.update(changes)
    path = work / 'video.json'
    path.write_text(json.dumps(dict(format='koma-video-config', version=1, settings=settings)), encoding='utf-8-sig')
    return path


def test_portable_config_keeps_pinned_models_and_seed(tmp_path):
    standard, pinned = h3.load_template()
    custom, models = h3.load_template(config_file(tmp_path))
    assert models == pinned and len(models) == 4
    assert sum(item['bytes'] for item in models) == 51528041760
    assert standard['sources'] == custom['sources']
    assert standard['workflow']['8'] == custom['workflow']['8']
    graph = custom['workflow']
    assert (graph['5']['inputs']['width'], graph['5']['inputs']['height'], graph['5']['inputs']['length']) == (320, 384, 39)
    assert graph['7']['inputs']['steps'] == 6 and graph['13']['inputs']['fps'] == 24


@pytest.mark.parametrize('settings', [dict(url='https://example.org/'), dict(seed=1), dict(mode='ref2v'),
                                      dict(profile='wan'), dict(frames=3610), dict(fps=16), dict(steps=True),
                                      dict(width=513), dict(steps=0), dict(steps=151), dict(prompt='private')])
def test_config_rejects_unsupported_fields_and_values(tmp_path, settings):
    with pytest.raises(ValueError):
        h3.load_template(config_file(tmp_path, **settings))


def test_weights_retry_source_then_skip_unchanged_files(tmp_path, monkeypatch):
    model = dict(folder='vae', filename='test.bin', bytes=3, sha256=hashlib.sha256(b'abc').hexdigest(),
                 url='https://huggingface.co/owner/repo/file')
    requests = []

    def fake_download(url, dest, size, sha, pool, progress):
        assert isinstance(pool, ThreadPoolExecutor) and pool._max_workers == 128
        assert (size, sha) == (3, model['sha256'])
        requests.append(url)
        if len(requests) == 1:
            raise OSError('mirror unavailable')
        dest.parent.mkdir(parents=True)
        dest.write_bytes(b'abc')
        progress(downloaded_bytes=size)

    monkeypatch.setattr(h3, 'download_ranges', fake_download)
    monkeypatch.setattr(h3.time, 'sleep', lambda _: None)
    verify = Mock(wraps=h3._complete)
    monkeypatch.setattr(h3, '_complete', verify)
    h3.prepare_weights(tmp_path, [model], 128)
    h3.prepare_weights(tmp_path, [model], 128)
    assert requests == ['https://hf-mirror.com/owner/repo/file', model['url']]
    verify.assert_not_called()
    (tmp_path / 'h3-weights.json').write_text('bad state')
    h3.prepare_weights(tmp_path, [model], 128)
    verify.assert_called_once()
    path = tmp_path / 'models/vae/test.bin'
    original = path.stat()
    path.write_bytes(b'xyz')
    os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns + 10**9))
    with pytest.raises(ValueError, match='保留原文件'):
        h3.prepare_weights(tmp_path, [model], 128)
    assert path.read_bytes() == b'xyz' and len(requests) == 2


def test_comfy_archive_reuse_preserves_modified_checkout(tmp_path, monkeypatch):
    archive = tmp_path / 'comfy.zip'
    with zipfile.ZipFile(archive, 'w') as package:
        package.writestr(f'ComfyUI-{h3.COMMIT}/main.py', b'# pinned')
    monkeypatch.setattr(h3, 'COMFY_BYTES', archive.stat().st_size)
    monkeypatch.setattr(h3, 'COMFY_SHA', hashlib.sha256(archive.read_bytes()).hexdigest())
    source = h3.prepare_comfy(tmp_path)
    assert source == h3.prepare_comfy(tmp_path)
    (source / 'main.py').write_bytes(b'# modified')
    with pytest.raises(ValueError, match='源码'):
        h3.prepare_comfy(tmp_path)
    assert (source / 'main.py').read_bytes() == b'# modified'


def test_install_is_idempotent_and_keeps_existing_workflows(tmp_path):
    bundle, _ = h3.load_template()
    other, _ = h3.load_template(config_file(tmp_path))
    h3.install_workflow(tmp_path, bundle, True)
    h3.install_workflow(tmp_path, bundle, True)
    path = tmp_path / 'workflows' / h3.WORKFLOW.name
    library = tmp_path / 'panel-data/library.json'
    data = json.loads(library.read_bytes())
    assert data['revision'] == 1 and data['workflows'][h3.NAME] == json.loads(path.read_bytes()) == bundle
    with pytest.raises(ValueError, match='工作区内已有'):
        h3.install_workflow(tmp_path, other, True)
    assert json.loads(path.read_bytes()) == bundle
    path.unlink()
    with pytest.raises(ValueError, match='面板库已有'):
        h3.install_workflow(tmp_path, other, True)
    assert json.loads(library.read_bytes()) == data and not path.exists()


def test_unknown_listener_is_never_reused(tmp_path, monkeypatch):
    class OpenPort:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def connect_ex(self, _):
            return 0

    monkeypatch.setattr(h3.socket, 'socket', OpenPort)
    with pytest.raises(RuntimeError, match='8000'):
        h3.service_ports(tmp_path, False)
    monkeypatch.setattr(h3, '_managed_service_running', lambda work, name, url: True)
    assert h3.service_ports(tmp_path, True) == (8188, {'comfy', 'panel', 'gateway'})


def test_gateway_checks_identity_and_anonymous_denial_before_sending_key(monkeypatch):
    instance, key = 'a' * 32, 'test-key'
    challenge = 'b' * 32
    monkeypatch.setattr(h3.secrets, 'token_hex', lambda _: challenge)
    proof = identity_proof(challenge, instance, 'amd:gpu', key)
    workflow = {'name': h3.NAME, 'ready': True, 'modes': ['t2v'], 'profiles': ['minimax-h3']}
    opener = Mock()
    monkeypatch.setattr(urllib.request, 'build_opener', lambda *_: opener)

    def replies(*values):
        opener.reset_mock()
        opener.open.side_effect = [value if isinstance(value, Exception) else io.BytesIO(json.dumps(value).encode())
                                   for value in values]

    replies(proof)
    with pytest.raises(RuntimeError, match='身份'):
        h3.check_gateway(h3.GATEWAY, key, 'd' * 32)
    assert opener.open.call_count == 1
    replies(proof, {})
    with pytest.raises(RuntimeError, match='匿名'):
        h3.check_gateway(h3.GATEWAY, key, instance)
    assert opener.open.call_count == 2
    replies(proof, urllib.error.HTTPError('', 401, '', None, None), {'media_workflows': [workflow]})
    assert h3.check_gateway(h3.GATEWAY, key, instance) == instance
    calls = [call.args[0] for call in opener.open.call_args_list]
    assert all(type(value) is str and key not in value for value in calls[:2])
    assert calls[2].get_header('Authorization') == 'Bearer ' + key


@pytest.mark.parametrize('reused', [set(), {'comfy', 'gateway'}])
def test_tunnel_failure_rolls_back_just_our_children(tmp_path, monkeypatch, reused):
    args = SimpleNamespace(work=tmp_path, panel=True, template_file=None, download_connections=128,
                           lowvram=False, no_smoke=False, tunnel=True)
    python = tmp_path / 'venv/bin/python'
    python.parent.mkdir(parents=True)
    python.touch()
    monkeypatch.setattr(h3, 'service_ports', lambda *_: (8188, reused))
    monkeypatch.setattr(h3, 'prepare_environment', Mock(return_value=python))
    monkeypatch.setattr(h3, 'prepare_weights', Mock())
    monkeypatch.setattr(h3, 'check_gateway', Mock(return_value='a' * 32))
    monkeypatch.setattr(h3, 'smoke_test', Mock(return_value={'frames': 22}))
    monkeypatch.setattr(h3, 'start_tunnel', Mock(return_value=None))
    monkeypatch.setattr(h3, 'verify_tunnel', Mock(side_effect=RuntimeError('bad tunnel')))
    children = []
    stopped = []

    def start(name, command, cwd, env, health_url, *, work):
        assert '--lowvram' not in command
        if name == 'panel':
            assert env['KOMA_VIDEO_MODEL'] == 'MiniMax H3 FL2VA'
        children.append(name)
        return name

    monkeypatch.setattr(h3, 'start', start)
    monkeypatch.setattr(h3, 'stop_process', stopped.append)
    (tmp_path / 'node.json').write_text('prior receipt')
    with pytest.raises(RuntimeError, match='bad tunnel'):
        h3.launch(args, {'vram_gb': 48})
    assert children == (['panel'] if reused else ['comfy', 'gateway', 'panel'])
    assert stopped == children[::-1]
    assert (tmp_path / 'node.json').read_text() == 'prior receipt'
    monkeypatch.setattr(h3, 'verify_tunnel', Mock(return_value=('https://node.radeon.firstdg.ai', bool(reused))))
    token = h3.launch(args, {'vram_gb': 48})
    node = json.loads((tmp_path / 'node.json').read_bytes())
    assert node['capabilities'] == ['video'] and node['instance_id'] == 'a' * 32
    assert token.startswith('koma-node://') and node['api_key'] not in token
    state = json.loads((tmp_path / 'h3-bootstrap.json').read_bytes())
    assert state['public_verified'] == node['public_verified'] == bool(reused)
    assert state['smoke']['frames'] == 22
    assert not reused or h3.prepare_environment.call_count == 0


def test_tunnel_defers_only_unreachable_public_identity(tmp_path, monkeypatch, capsys):
    instance = 'a' * 32
    url = 'https://node.radeon.firstdg.ai'
    (tmp_path / 'tunnel.json').write_text(json.dumps({'url': url}))
    opener = Mock()
    monkeypatch.setattr(urllib.request, 'build_opener', lambda *_: opener)
    monkeypatch.setattr(h3.time, 'sleep', Mock())
    opener.open.side_effect = [urllib.error.URLError(TimeoutError()), urllib.error.HTTPError(url, 503, '', None, None)]
    assert h3.verify_tunnel(tmp_path, 'key', instance) == (url, False)
    assert '待本机' in capsys.readouterr().out
    assert opener.open.call_count == 2 and all(call.kwargs['timeout'] == 5 for call in opener.open.call_args_list)
    for error in (urllib.error.URLError(ssl.SSLError()), urllib.error.HTTPError(url, 403, '', None, None)):
        opener.open.side_effect = error
        with pytest.raises(urllib.error.URLError):
            h3.verify_tunnel(tmp_path, 'key', instance)
    opener.open.side_effect = [io.BytesIO(b'{}')]
    with pytest.raises(RuntimeError, match='身份'):
        h3.verify_tunnel(tmp_path, 'key', instance)
    opener.open.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        h3.check_gateway(h3.GATEWAY, 'key')


def test_inspect_clip_decodes_video_and_audio_and_rejects_silent_container(tmp_path):
    pytest.importorskip('av')
    if not tool('ffmpeg'):
        pytest.skip('ffmpeg is unavailable')
    clip = tmp_path / 'smoke.mp4'
    silent = tmp_path / 'silent.mp4'
    run_ffmpeg(['-f', 'lavfi', '-i', 'color=red:s=256x256:r=24:d=1', '-f', 'lavfi', '-i',
                'sine=frequency=400:duration=1', '-c:v', 'libx264', '-c:a', 'aac', '-frames:v', '22', clip])
    result = h3.inspect_clip(clip)
    assert result['frames'] == 22 and result['audio_samples'] > 0 and result['audio_codec'] == 'aac'
    run_ffmpeg(['-i', clip, '-an', '-c:v', 'copy', silent])
    with pytest.raises(ValueError, match='音轨'):
        h3.inspect_clip(silent)
