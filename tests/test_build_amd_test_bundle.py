"""Exercise the Jupyter upload outside the checkout without a GPU or downloads."""
import hashlib
import json
import os
from pathlib import Path
import shlex
import site
import subprocess
import sys
import tempfile
import zipfile

import pytest

from scripts import build_amd_test_bundle as bundle


def test_bundle_includes_only_runtime_sources(tmp_path):
    inventory = json.loads((bundle.ROOT / 'colab/source-files.json').read_text(encoding='utf-8'))
    assert (set(bundle.FILES) - {'__main__.py'}) | {'scripts/amd_zip_main.py'} <= set(inventory)
    checkout = tmp_path / 'source'
    private = ['.env', 'panel/.secret', 'panel/workflow_data/artists.sqlite3', 'batch/koma_batch.ipynb',
               'notebooks/custom.json', 'scripts/extra.py', 'colab/local-config.json', 'panel/cache.js',
               'koma-notebook-runtime/node.json', 'private-run/llm/bootstrap.log', 'node.token',
               'colab/model.gguf', 'output/result.png', 'panel/__pycache__/panel.pyc']
    for name in [*bundle.FILES, *private]:
        source = checkout / ('scripts/amd_zip_main.py' if name == '__main__.py' else name)
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text('private' if name in private else 'source')
    (checkout / 'colab/source-files.json').write_text(json.dumps([*bundle.FILES, *private]))
    result = bundle.build_bundle(tmp_path / 'test.zip', root=checkout)
    assert result['civitai_web'] is False
    with zipfile.ZipFile(result['archive']) as archive:
        assert archive.namelist() == sorted(set(bundle.FILES))
        assert all(archive.read(name) == b'source' for name in archive.namelist())
    with pytest.raises(FileExistsError):
        bundle.build_bundle(result['archive'], root=checkout)
    assert hashlib.sha256(Path(result['archive']).read_bytes()).hexdigest() == result['sha256']
    (checkout / 'scripts/verify_deployment.py').unlink()
    with pytest.raises(ValueError, match='verify_deployment'):
        bundle.build_bundle(tmp_path / 'incomplete.zip', root=checkout)
    assert not (tmp_path / 'incomplete.zip').exists()


def test_separate_web_build_only_replaces_the_two_frontend_files(tmp_path):
    dist = tmp_path / 'independent web build'
    dist.mkdir()
    (dist / '.env').write_text('private')
    (dist / 'studio-app.js.map').write_text('private')
    (dist / 'studio-app.css').write_text('.civ-caption{}')
    (dist / 'studio-app.js').write_text('old bundle')
    output = tmp_path / 'test.zip'
    with pytest.raises(ValueError, match='Civitai'):
        bundle.build_bundle(output, web_dist=dist)
    assert not output.exists()
    (dist / 'studio-app.js').write_text('const url = "api/studio/loras"')
    report = bundle.build_bundle(output, web_dist=dist)
    assert report['civitai_web'] is True
    with zipfile.ZipFile(output) as archive:
        assert archive.namelist() == sorted(set(bundle.FILES))
        for name in ('studio-app.js', 'studio-app.css'):
            assert archive.read('panel/' + name) == (dist / name).read_bytes()
        assert archive.read('panel/civitai.py') == (bundle.ROOT / 'panel/civitai.py').read_bytes()
        assert archive.read('__main__.py') == (bundle.ROOT / 'scripts/amd_zip_main.py').read_bytes()
        assert archive.read('panel/civitai_archive.json') == (bundle.ROOT / 'panel/civitai_archive.json').read_bytes()


def test_rejects_redirected_source(tmp_path, monkeypatch):
    real = tmp_path / 'runtime.py'
    real.write_text('local')
    monkeypatch.setattr(bundle, 'FILES', ('alias.py',))
    try:
        (tmp_path / 'alias.py').symlink_to(real)
    except OSError:
        # Windows may disallow symbolic links. A hard link must also be rejected.
        (tmp_path / 'alias.py').hardlink_to(real)
    with pytest.raises(ValueError, match='alias.py'):
        bundle.build_bundle(tmp_path / 'test.zip', root=tmp_path)


def test_default_bundle_runs_from_an_independent_directory(tmp_path):
    result = subprocess.run([sys.executable, str(bundle.ROOT / 'scripts/build_amd_test_bundle.py')],
                            cwd=tmp_path, capture_output=True, encoding='utf-8', check=True,
                            env={**os.environ, 'PYTHONUTF8': '1', 'PYTHONDONTWRITEBYTECODE': '1'}, timeout=30)
    report = json.loads(result.stdout)
    upload = Path(report['archive'])
    assert upload.parent.resolve() == Path(tempfile.gettempdir()).resolve()
    root = tmp_path / 'independent upload'
    try:
        assert hashlib.sha256(upload.read_bytes()).hexdigest() == report['sha256']
        assert report['launch_command'] == 'python ./' + upload.name
        assert shlex.split(report['llm_launch_command']) == [
            'python', './' + upload.name, '--llm-preset', 'qwen4-amd-verified', '--connect',
        ]
        path = './koma-amd-' + report['sha256'][:12]
        assert shlex.split(report['llm_benchmark_command']) == [
            'python', path + '/scripts/benchmark_llm.py', '--work', path + '/koma-notebook-runtime',
        ]
        help_text = subprocess.run([sys.executable, str(upload), '--help'], cwd=tmp_path, capture_output=True,
                                   env={**os.environ, 'PYTHONUTF8': '1'}, encoding='utf-8', check=True, timeout=15).stdout
        assert '--connect' in help_text and '--download-connections' in help_text
        assert all(flag in help_text for flag in ('--llm-preset', '--template-file', '--llm-source', '--with-panel'))
        with zipfile.ZipFile(upload) as archive:
            assert archive.testzip() is None
            assert report['files'] == len(archive.namelist())
            archive.extractall(root)
    finally:
        upload.unlink()
    env = {k: v for k, v in os.environ.items() if k.upper() in {'PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP'}}
    env.update(PYTHONUTF8='1', KAGGLE_CONFIG_DIR=str(tmp_path / 'empty-config'),
               HOME=str(tmp_path), USERPROFILE=str(tmp_path), PYTHONUSERBASE=site.getuserbase())
    def run(*args):
        proc = subprocess.run([sys.executable, *args], cwd=root, env=env, capture_output=True,
                              encoding='utf-8', timeout=35)
        assert proc.returncode == 0, proc.stderr
        return proc.stdout
    checks, measure = (shlex.split(cmd) for cmd in report['command'].split(' && '))
    assert checks == ['python', 'tests/test_measure_notebook.py', '-q']
    assert measure == ['python', 'scripts/measure_notebook.py', '--work', './private-run',
                       '--minutes', '90', '--max-gib', '40']
    run(*checks[1:])
    assert '--max-gib' in run(*measure[1:], '--help')
    assert '--smoke-image' in run('notebooks/bootstrap.py', '--help')
    assert '--work' in run('scripts/benchmark_llm.py', '--help')
    assert '--node' in run('scripts/verify_deployment.py', '--help')
    run('-c', ISOLATED_PROBE, *measure[2:])


ISOLATED_PROBE = '''
import json, os, sys
from pathlib import Path
from unittest.mock import patch
from notebooks import bootstrap, llm_presets
from scripts import measure_notebook, verify_deployment
from colab import start_services, start_llm
from notebook_channels import channel_for
root = Path.cwd().resolve()
assert bootstrap.ROOT == measure_notebook.ROOT == root
assert channel_for('amd', 'gpu')['backend'] == 'rocm'
platforms = json.loads((root/'notebooks/platform_templates.json').read_text(encoding='utf-8'))['platforms']
default = next(p for p in platforms if p['id'] == 'amd:gpu')['default_options']['llmPreset']
assert default == 'qwen4-amd-verified'
assert set(llm_presets.get_template(default)['smoke_tests']) == {'math', 'chinese', 'coding'}
llm_id = 'qwen4-35b-a3b-rp-uncensored-q5'
shared = llm_presets.export_template(llm_id, root / 'shared.template.json')
assert llm_presets.get_template(shared) == llm_presets.get_template(llm_id)
# Exercise the exact printed command, stopping at the budget check without any download.
with (patch.object(measure_notebook, 'enable_supervision'),
      patch.object(measure_notebook, 'Budget', side_effect=measure_notebook.StopRun('stop')) as budget):
    assert measure_notebook.main(sys.argv[1:]) == 1
    budget.assert_called_once_with(root / 'private-run', 90, 40)
work = root / 'check'
os.environ.update(llm_presets.panel_env_for(work, 'http://127.0.0.1:8000', 'fixture-key', provider='amd')[0])
os.environ.update(KOMA_NOTEBOOK_WORK=str(work), KOMA_OUT_DIR=str(work/'out'), KOMA_WF_DIR=str(work/'wf'),
                  KOMA_MODEL_CACHE=str(work/'cache'), KOMA_EDGE_JOBS_DIR=str(work/'jobs'), KOMA_ENABLE_JOBS='1',
                  KOMA_COMFY_ROOT=str(work/'ComfyUI'), KOMA_DEPLOY_PROFILE='image-lite', KOMA_MODEL_SOURCE='huggingface')
from colab import runtime_setup
manifest = json.loads((root/'colab/model-manifest-huggingface.json').read_text(encoding='utf-8'))
assert len(runtime_setup.selected_manifest_entries(manifest, 'image-lite')) == 4
with patch('threading.Thread.start'), patch('socket.socket.connect', side_effect=AssertionError('network')):
    import koma_api
    from panel import panel
for module in (panel, koma_api, runtime_setup, start_services, start_llm, verify_deployment):
    assert Path(module.__file__).resolve().is_relative_to(root)
assert panel.CFG['runtime_provider'] == 'amd'
for name in ('index.html', 'login.html', 'prompt_catalog.json', *panel._HTML_ASSETS.values()):
    assert (panel.BASE / name).stat().st_size
from fastapi.testclient import TestClient
from workflow_support import normalize_workflow
for name in ('marker_512_test', 'anime_8step_2x', 'marker_512_amd'):
    graph = json.loads((root/'workflows'/(name + '.json')).read_text(encoding='utf-8'))
    assert normalize_workflow(graph)['workflow']
assert graph['9']['inputs']['steps'] == 8 and graph['9']['inputs']['model'] == ['12', 0]
assert graph['12']['inputs']['model'] == ['1', 0]
assert graph['12']['inputs']['lora_name'] == 'MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors'
# The LoRA module loads on the first request. Importing the Panel alone misses a broken archive.
# On Windows, asyncio initializes its own loopback socket pair when the clients start.
with (TestClient(panel.app, headers={'Origin': 'http://testserver'}) as client,
      TestClient(koma_api.app, headers={'Authorization': 'Bearer fixture-key'}) as gateway,
      patch('socket.socket.connect', side_effect=AssertionError('network'))):
    assert client.get('/healthz').json()['ok']
    assert client.post('/login', data={'password': panel.PASSWORD}, follow_redirects=False).status_code == 302
    assert client.get('/').status_code == 200
    assert client.get('/studio-app.js').content == (panel.BASE / 'studio-app.js').read_bytes()
    catalog = '/api/studio/loras/'
    assert client.get(catalog+'library').json() == {'items': [], 'configured': False}
    assert client.put(catalog+'library/3449403', json={'saved': False}).json()['ok']
    assert client.get(catalog+'search?sort=invalid').status_code == 400
    for path in ('check', 'install'):
        assert client.post(catalog+path, json={'node_id': 'primary'}).status_code == 400
    assert Path(sys.modules['panel.civitai'].__file__).resolve() == root/'panel/civitai.py'
    assert gateway.get('/v1/models').json()['data'][0]['id'] == 'moss-image'
    assert gateway.post('/loras/check', json={'files': [{}]}).status_code == 400
'''
