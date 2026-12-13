"""Offline checks of the commands handed to each notebook provider."""
import ast
import importlib.util
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(('dataset', 'source', 'profile'), [
    ('', 'huggingface', 'image-lite'), ('huggingface', 'huggingface', 'image-lite'),
    ('example/models', 'kaggle', 'hybrid'),
])
def test_colab_deploy_passes_model_source_through_service_start(monkeypatch, tmp_path, dataset, source, profile):
    commands = []
    kaggle = tmp_path / 'kaggle.json'
    kaggle.write_text('{}')
    def fake_run(cmd, **options):
        code = options.get('input') or ''
        commands.append((cmd, code))
        marker = re.search(r'KOMA_EXEC_OK_[a-f0-9]{32}', code)
        return SimpleNamespace(stdout='{"status":"ready"}\n' + marker[0] + '\n' if marker else '')
    monkeypatch.setattr(subprocess, 'run', fake_run)
    monkeypatch.setattr(os, 'environ', dict(KOMA_COLAB_CLI='fake', KOMA_COLAB_OUTPUT_DIR=str(tmp_path),
                                           KOMA_COLAB_MODEL_DATASET=dataset))
    monkeypatch.setattr(sys, 'argv', ['deploy.py', '--kaggle-config', str(kaggle), '--tunnel', '--refresh-gateway', '--verify'])
    runpy.run_path(str(ROOT / 'colab/deploy.py'), run_name='__main__')
    assert any(cmd[-1] == '/content/kaggle.json' for cmd, _ in commands) == (source == 'kaggle')
    for script in ('runtime_setup.py', 'start_services.py'):
        payload = next(code for _, code in commands if script in code)
        code = ast.literal_eval(ast.parse(payload).body[0].value.args[0].args[0])
        env = ast.literal_eval(ast.parse(code).body[1].value.args[0])
        assert env['KOMA_MODEL_SOURCE'] == source
        assert env['KOMA_DEPLOY_PROFILE'] == profile
    launched = []
    monkeypatch.setattr(runpy, 'run_path', lambda script, run_name: launched.append((script, run_name)))
    for script in ('reload_gateway.py', 'start_tunnel.py', 'smoke_test.py'):
        payload = next(code for _, code in commands if script in code)
        exec(payload, {})
        assert launched[-1] == ('/content/koma-studio/colab/' + script, '__main__')


@pytest.fixture
def runtime():
    spec = importlib.util.spec_from_file_location('runtime', ROOT / 'cloudflare/runtime-bootstrap/main.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('provider', ['colab', 'kaggle'])
def test_worker_public_models_need_no_kaggle_file(runtime, monkeypatch, tmp_path, provider):
    runtime.CONFIG.update(provider=provider, setup_mode='huggingface', model_dataset='huggingface')
    received = {}
    def fake_run(command, env):
        assert Path(command[-1]) == ROOT / 'colab/runtime_setup.py'
        received.update(env)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(subprocess, 'run', fake_run)
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    runtime.setup_runtime(ROOT, tmp_path)
    assert received['KOMA_MODEL_SOURCE'] == 'huggingface'
    assert received['KOMA_DEPLOY_PROFILE'] == 'image-lite'
    assert received['KOMA_NOTEBOOK_WORK'] == str(tmp_path)
    assert not (tmp_path / '.kaggle').exists()


@pytest.mark.parametrize(('service', 'ready'), [('comfy', {'devices': [{'type': 'cuda'}]}), ('gateway', {'status': 'ok'})])
def test_worker_waits_for_service_specific_json(runtime, monkeypatch, tmp_path, service, ready):
    process = SimpleNamespace(pid=123, poll=lambda: None)
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **kw: process)
    replies = iter([{}, {'status': 'degraded'}, ready])
    sleeps = []
    monkeypatch.setattr(runtime, 'request_json', lambda *a, **kw: next(replies))
    monkeypatch.setattr(runtime.time, 'sleep', sleeps.append)
    assert runtime.start(service, [], tmp_path, tmp_path, {}, 'local') is process
    assert sleeps == [2, 2]
