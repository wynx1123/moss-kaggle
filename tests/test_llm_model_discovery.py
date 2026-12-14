"""Model discovery for OpenAI clients that select the first advertised model."""
import pytest
from fastapi.testclient import TestClient

from test_regressions import KEY, services


@pytest.mark.parametrize('llm_only, running, expected', [
    ('1', True, ['test-llm']),
    ('1', False, []),
    ('0', True, ['moss-image', 'moss-image-anime', 'test-llm']),
    (None, False, ['moss-image', 'moss-image-anime']),
])
def test_gateway_lists_models_for_deployment(services, monkeypatch, llm_only, running, expected):
    gateway, _ = services
    if llm_only is None:
        monkeypatch.delenv('KOMA_LLM_ONLY', raising=False)
    else:
        monkeypatch.setenv('KOMA_LLM_ONLY', llm_only)
    monkeypatch.setitem(gateway.LLM_MANAGER.config, 'model', 'test-llm')
    monkeypatch.setattr(gateway.LLM_MANAGER, 'status', lambda: {'running': running})
    client = TestClient(gateway.app)
    assert client.get('/v1/models').status_code == 401
    result = client.get('/v1/models', headers={'Authorization': 'Bearer ' + KEY})
    assert result.status_code == 200
    payload = result.json()
    assert payload['object'] == 'list'
    assert [item['id'] for item in payload['data']] == expected
    for item in payload['data']:
        assert item['object'] == 'model' and isinstance(item['created'], int)
        assert item['owned_by'] == ('llama.cpp' if item['id'] == 'test-llm' else 'openmoss')
