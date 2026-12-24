"""An unmanaged Colab panel observes the GPU; it never restores over a VPS."""
import copy
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from panel.workflow_library import WorkflowLibrary, LibraryError
from workflow_support import normalize_workflow, workflow_hash
from test_workflows import Gateway
from test_regressions import services


GRAPH = {'1': {'class_type': 'SaveImage', 'inputs': {'filename_prefix': 'remote'}}}


class HashedGateway(Gateway):
    def __call__(self, url, method, path, body=None):
        result = super().__call__(url, method, path, body)
        if method == 'GET' and path == 'workflow':
            result['workflow_hash'] = workflow_hash(self.saved[self.active]) if self.active else None
        return result


def test_empty_selection_mirrors_remote_without_writing_to_gateway(tmp_path):
    gateway = HashedGateway()
    gateway.saved['remote'] = normalize_workflow(GRAPH)
    gateway.active = 'remote'
    library = WorkflowLibrary(tmp_path / 'library.json', gateway)
    library.upload({'name': 'local-draft', 'workflow': GRAPH})
    assert library.listing()['active'] is None
    gateway.calls.clear()
    library.observe('http://colab', 'instance')
    state = library.listing('http://colab')
    assert state['active'] == gateway.active == 'remote'
    assert state['runtime_verified'] and state['workflow_hash'] == workflow_hash(GRAPH)
    assert state['names'] == ['local-draft', 'remote']
    assert library.export('remote') == gateway.saved['remote']
    assert all(method == 'GET' for _, method, _, _ in gateway.calls)
    before = library.path.read_bytes()
    gateway.calls.clear()
    library.observe('http://colab', 'instance')
    assert len(gateway.calls) == 1 and library.path.read_bytes() == before


def test_observer_updates_same_name_hash_and_adds_new_catalog_entries(tmp_path):
    gateway = HashedGateway()
    gateway.saved['remote'] = normalize_workflow(GRAPH)
    gateway.active = 'remote'
    library = WorkflowLibrary(tmp_path / 'library.json', gateway)
    library.observe('http://colab', 'instance')
    replacement = copy.deepcopy(GRAPH)
    replacement['1']['inputs']['filename_prefix'] = 'replacement'
    gateway.saved['remote'] = normalize_workflow(replacement)
    library.observe('http://colab', 'instance')
    assert library.export('remote') == gateway.saved['remote']
    assert library.listing('http://colab')['runtime_verified']
    gateway.saved['new'] = normalize_workflow(GRAPH)
    library.observe('http://colab', 'instance')
    assert 'new' in library.listing()['names']
    gateway.active = None
    library.observe('http://colab', 'instance')
    assert library.listing('http://colab')['active'] is None
    assert library.export('remote') == normalize_workflow(replacement)
    assert all(method == 'GET' for _, method, _, _ in gateway.calls)


def test_observer_does_not_persist_an_export_from_a_racing_selection(tmp_path):
    gateway = HashedGateway()
    gateway.saved['remote'] = normalize_workflow(GRAPH)
    gateway.active = 'remote'
    library = WorkflowLibrary(tmp_path / 'library.json', gateway)
    library.observe('http://colab', 'instance')
    before = library.path.read_bytes()
    def racing(url, method, path, body=None):
        result = gateway(url, method, path, body)
        if path == 'workflow':
            result['workflow_hash'] = '0' * 64
        return result
    library.call = racing
    with pytest.raises(LibraryError, match='读取期间'):
        library.observe('http://colab', 'instance')
    assert library.path.read_bytes() == before
    assert library.listing('http://colab')['sync_error']


@pytest.mark.parametrize('operation', ['poll', 'generate'])
def test_observer_panel_never_restores_old_local_selection_over_server(services, monkeypatch, tmp_path, operation):
    _, panel = services
    gateway = HashedGateway()
    library = WorkflowLibrary(tmp_path/'observer.json', gateway)
    library.upload({'name':'local-old', 'workflow':GRAPH})
    library.use('local-old', 'http://colab')
    # The VPS selected another workflow after this observer saved its old copy.
    gateway.saved['server-selected'] = normalize_workflow(GRAPH)
    gateway.active = 'server-selected'
    gateway.calls.clear()
    monkeypatch.setattr(panel, 'WORKFLOW_LIBRARY', library)
    monkeypatch.setattr(library, 'sync', lambda *_: pytest.fail('Observer called the restoring sync path'))
    monkeypatch.setitem(panel.CFG, 'runtime_provider', 'colab')
    monkeypatch.setitem(panel.CFG, 'force_url', 'http://colab')
    monkeypatch.setattr(panel, 'COLAB_CONTROL', None)
    monkeypatch.setitem(panel.STATE, 'url', 'http://colab')
    monkeypatch.setattr(panel, 'health', lambda _: {'status':'ok','comfy_ready':True,'instance':'vm'})
    if operation == 'poll':
        panel.poll_colab()
    else:
        real_client = httpx.AsyncClient
        monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: real_client(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json={'ok':True})), **kwargs))
        client = TestClient(panel.app)
        client.post('/login', data={'password':'regression-password'})
        assert client.post('/api/generate', json={'prompt':'test'}).status_code == 200
    assert gateway.active == 'server-selected'
    assert library.listing('http://colab')['active'] == 'server-selected'
    assert gateway.calls and all(method == 'GET' for _, method, _, _ in gateway.calls)


@pytest.mark.parametrize('provider', ['kaggle', 'colab'])
def test_managing_panel_preserves_workflow_restore_before_generation(services, monkeypatch, provider):
    _, panel = services
    monkeypatch.setitem(panel.CFG, 'runtime_provider', provider)
    monkeypatch.setattr(panel, 'COLAB_CONTROL', Mock() if provider == 'colab' else None)
    monkeypatch.setitem(panel.STATE, 'url', 'https://runtime.trycloudflare.com')
    restore = Mock()
    monkeypatch.setattr(panel.WORKFLOW_LIBRARY, 'sync', restore)
    monkeypatch.setattr(panel.WORKFLOW_LIBRARY, 'observe', lambda *_: pytest.fail('Managing provider must restore its saved workflow'))
    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: real_client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={'ok':True})), **kwargs))
    client = TestClient(panel.app)
    client.post('/login', data={'password':'regression-password'})
    assert client.post('/api/generate', json={'prompt':'test'}).status_code == 200
    restore.assert_called_once_with('https://runtime.trycloudflare.com')
