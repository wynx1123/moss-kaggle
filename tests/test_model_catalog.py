import asyncio
from types import SimpleNamespace

import httpx
import pytest

from panel import model_catalog as catalog


GIB = 1024**3
REPO = 'master-is-six/Qwen4-35B-A3B-RP-Uncensored-GGUF'
SHA = 'a' * 64
REV = 'c' * 40


def weight(filename, size=3 * GIB, sha=SHA):
    return {'rfilename': filename, 'size': size, 'lfs': {'sha256': sha, 'size': size}}


def metadata(*files, **patch):
    return {'id': REPO, 'sha': REV, 'pipeline_tag': 'image-text-to-text', 'siblings': list(files), **patch}


@pytest.fixture
def network(monkeypatch):
    requests = []
    responses = []

    def respond(request):
        requests.append(request)
        return responses.pop(0)

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: client(transport=httpx.MockTransport(respond), **kw))
    monkeypatch.setattr(catalog, '_CATALOG', {})
    return requests, responses


@pytest.mark.parametrize('query', [REPO, 'https://huggingface.co/' + REPO + '/',
                                   'https://hf-mirror.com/' + REPO + '/tree/main',
                                   'https://hf.co/' + REPO + '/blob/main/file.gguf?download=true'])
def test_direct_search_extracts_repo_without_contacting_url(query, network):
    assert asyncio.run(catalog.search_models(query)) == {
        'direct': True, 'items': [{'repo': REPO, 'likes': 0, 'downloads': 0}],
    }
    assert not network[0]


@pytest.mark.parametrize('bad', [None, ' ', 'a' * 121, 'foo/..', 'foo/../bar', 'foo/%2e%2e',
                                 'https://huggingface.co@other.invalid/' + REPO,
                                 'https://huggingface.co.invalid/' + REPO,
                                 'http://huggingface.co/' + REPO, 'https://huggingface.co/a/b/tree/../c'])
def test_invalid_inputs_are_rejected_locally(bad, network):
    with pytest.raises(ValueError):
        asyncio.run(catalog.search_models(bad))
    with pytest.raises(ValueError):
        asyncio.run(catalog.model_options(bad, 'hf'))
    assert not network[0]


def test_keyword_search_limits_and_filters_public_gguf_results(network):
    requests, responses = network
    results = [{'id': 'x/private', 'private': True}, {'id': 'x/gated', 'gated': 'manual'},
               {'id': 'x/video', 'pipeline_tag': 'text-to-video'}, {'id': '../x'},
               {'id': REPO, 'downloads': 500, 'likes': 12}] + [{'id': f'x/{i}'} for i in range(15)]
    responses.append(httpx.Response(200, json=results))
    data = asyncio.run(catalog.search_models('通义千问35ba3b角色扮演无审查版'))
    params = requests[0].url.params
    assert params['search'] == 'Qwen 35b a3b RP Uncensored'
    assert params['filter'] == 'gguf' and params['sort'] == 'downloads'
    assert not data['direct'] and len(data['items']) == 12
    assert data['items'][0] == {'repo': REPO, 'downloads': 500, 'likes': 12}


def test_uses_official_metadata_with_mirror_fallback_and_never_follows_redirects(network):
    requests, responses = network
    responses.extend([httpx.Response(302, headers={'location': 'https://other.invalid/'}),
                      httpx.Response(200, json=metadata(weight('Q5_K_M/chat.gguf')))])
    options = asyncio.run(catalog.model_options(REPO, 'hf-mirror'))
    assert [r.url.host for r in requests] == ['huggingface.co', 'hf-mirror.com']
    assert all(r.url.path == '/api/models/' + REPO and r.url.params['blobs'] == 'true' for r in requests)
    assert options['revision'] == REV and options['source'] == 'hf-mirror'
    assert options['files'][0]['quant'] == 'Q5_K_M'


def test_only_main_single_gguf_with_verified_size_and_hash_is_offered(network):
    _, responses = network
    invalid = ['README.md', 'model.safetensors', 'model-00001-of-00002.gguf', 'model-part2.gguf',
               'vision/mmproj-F16.gguf', 'draft-model.gguf', 'mtp/qwen.gguf', 'lora/model.gguf',
               'projector.gguf', '../other.gguf', '/other.gguf', 'other?key.gguf', 'evil\n.gguf']
    data = metadata(*(weight(f) for f in invalid), weight('missing.gguf', sha=None),
                    weight('empty.gguf', size=0), weight('bad.gguf', size=True), weight('big.gguf', size=501 * GIB),
                    {**weight('mismatch.gguf'), 'size': 10}, {'rfilename': 'unverified.gguf'},
                    weight('nested/model-q5_k_m.GGUF', sha=SHA.upper()))
    responses.append(httpx.Response(200, json=data))
    files = asyncio.run(catalog.model_options(REPO, 'hf', 12 * GIB, 15 * GIB))['files']
    assert files == [{'filename': 'nested/model-q5_k_m.GGUF', 'sha256': SHA, 'size': 3 * GIB,
                      'quant': 'Q5_K_M', 'recommended': True, 'warning': '', 'blocked': False, 'cached': False}]


@pytest.mark.parametrize('patch', [{'sha': 'main'}, {'private': True}, {'gated': 'auto'}, {'id': 'x/y'},
                                  {'pipeline_tag': 'text-to-image'}, {'siblings': [weight('mmproj.gguf')]}])
def test_rejects_incompatible_or_unverified_metadata(patch, network):
    network[1].append(httpx.Response(200, json=metadata(weight('model.gguf'), **patch)))
    with pytest.raises(ValueError):
        asyncio.run(catalog.model_options(REPO, 'hf'))


def test_cache_only_reuses_metadata_and_always_rechecks_node_fit(network, monkeypatch):
    requests, responses = network
    clock = SimpleNamespace(monotonic=lambda: 123)
    monkeypatch.setattr(catalog, 'time', clock)
    data = metadata(weight('nople/model-Q5_K_M.gguf', 23 * GIB), weight('model-Q4_K_M.gguf', 33 * GIB),
                    weight('model-Q5_K_M.gguf', 38 * GIB))
    responses.append(httpx.Response(200, json=data))

    def options(gpu=48, disk=55, **kw):
        return asyncio.run(catalog.model_options(REPO, 'hf', gpu * GIB, disk * GIB, **kw))['files']

    first = options()[0]
    assert first['filename'] == 'model-Q5_K_M.gguf' and first['recommended']
    first['sha256'] = 'edited'
    assert options()[0]['sha256'] == SHA
    assert options(32)[0]['filename'].startswith('nople/')
    assert not any(f['recommended'] for f in options(12))
    assert all('显存不足' in f['warning'] for f in options(12))
    assert options(0)[0]['quant'] == 'Q4_K_M' and '未知' in options(0)[0]['warning']
    assert all(not f['blocked'] and not f['recommended'] and '续传' in f['warning'] for f in options(disk=27))
    assert options(disk=27, min_free_bytes=GIB)[0]['recommended']
    assert all(f['blocked'] and not f['recommended'] for f in options(cache_remaining_bytes=0))
    assert options(cache_remaining_bytes=30 * GIB)[0]['filename'].startswith('nople/')
    cached = [{'name': f'gguf/{SHA}/model-Q5_K_M.gguf', 'bytes': 38 * GIB}]
    assert options(disk=1, cache_remaining_bytes=0, cached_files=cached)[0]['cached']
    cached[0]['sha256'] = 'b' * 64
    assert not any(f['cached'] for f in options(disk=1, cached_files=cached))
    assert len(requests) == 1
    clock.monotonic = lambda: 424
    responses.append(httpx.Response(200, json=metadata(weight('new.gguf'))))
    assert options()[0]['filename'] == 'new.gguf' and len(requests) == 2


def test_clear_error_when_both_sources_fail_or_repo_is_restricted(network):
    requests, responses = network
    responses.extend([httpx.Response(503), httpx.Response(200, text='not JSON'), httpx.Response(401)])
    with pytest.raises(ValueError, match='稍后重试'):
        asyncio.run(catalog.search_models('chat'))
    with pytest.raises(ValueError, match='公开模型'):
        asyncio.run(catalog.model_options(REPO, 'hf'))
    with pytest.raises(ValueError, match='下载源'):
        asyncio.run(catalog.model_options(REPO, 'https://other.invalid'))
    assert len(requests) == 3


def test_primary_403_falls_back_to_mirror_before_reporting_restricted(network):
    requests, responses = network
    responses.extend([httpx.Response(403), httpx.Response(200, json=metadata(weight('model-Q5_K_M.gguf')))])
    options = asyncio.run(catalog.model_options(REPO, 'hf-mirror'))
    assert [r.url.host for r in requests] == ['huggingface.co', 'hf-mirror.com']
    assert options['files'][0]['filename'] == 'model-Q5_K_M.gguf'
    catalog._CATALOG.clear()
    responses.extend([httpx.Response(403), httpx.Response(403)])
    with pytest.raises(ValueError, match='公开模型'):
        asyncio.run(catalog.model_options(REPO, 'hf'))
