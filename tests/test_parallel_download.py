"""Verify actual bytes, concurrency, and interrupted HTTP range recovery."""
import asyncio
import hashlib
import json
import re

import httpx
import pytest

import model_cache


PAYLOAD = bytes(range(256)) * 4096


def setup_cache(tmp_path, monkeypatch, handler):
    cache = model_cache.ModelCache(tmp_path / 'cache')
    cache.config['min_free_bytes'] = 0
    monkeypatch.setattr(model_cache, 'public_https', lambda url: url)
    monkeypatch.setattr(model_cache._ModelTransfer, 'parallel_min_bytes', 1)
    monkeypatch.setattr(model_cache._ModelTransfer, 'block_bytes', 4096)
    monkeypatch.setattr(model_cache._ModelTransfer, 'retry_delays', (0, 0))
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    return cache


def start(cache, **extra):
    return cache.start_download({'source': 'hf-mirror', 'repo': 'demo/model', 'filename': 'weights.gguf',
                                 'target_dir': 'llm', 'sha256': hashlib.sha256(PAYLOAD).hexdigest(), **extra})['task']['id']


def ranged(request, *, content=None, etag='"model-v1"'):
    first, last = map(int, re.fullmatch(r'bytes=(\d+)-(\d+)', request.headers['range']).groups())
    return httpx.Response(206, headers={'Content-Range': f'bytes {first}-{last}/{len(PAYLOAD)}', 'ETag': etag},
                          content=PAYLOAD[first:last + 1] if content is None else content)


@pytest.mark.parametrize('requested', [4, 32, 64, 128, None])
def test_ranges_overlap_in_time_and_publish_exact_file(tmp_path, monkeypatch, requested):
    connections = 128 if requested is None else requested
    active = maximum = 0
    seen = []
    all_connected = asyncio.Event()

    async def handler(request):
        nonlocal active, maximum
        seen.append(request.headers['range'])
        if request.headers['range'] == 'bytes=0-0':
            return ranged(request)
        active += 1
        maximum = max(maximum, active)
        if active == connections:
            all_connected.set()
        await asyncio.wait_for(all_connected.wait(), 2)
        active -= 1
        return ranged(request)

    cache = setup_cache(tmp_path, monkeypatch, handler)

    async def run():
        tid = start(cache) if requested is None else start(cache, connections=requested)
        await cache._download_tasks[tid]
        return cache.downloads[tid]

    task = asyncio.run(run())
    assert task['requested_connections'] == task['connections'] == connections
    assert maximum == connections
    assert len(seen) == connections + 1  # Probe plus disjoint requests.
    assert task['status'] == 'done'
    assert task['downloaded_bytes'] == len(PAYLOAD)
    assert (cache.root / 'weights.gguf').read_bytes() == PAYLOAD
    assert not list((cache.root / '_downloads').rglob('*.part'))


def test_transport_retry_continues_from_written_offset(tmp_path, monkeypatch):
    seen = []
    broken = False

    class Interrupted(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield PAYLOAD[:4096]
            raise httpx.ReadError('connection lost')

    def handler(request):
        nonlocal broken
        seen.append(request.headers['range'])
        if request.headers['range'] != 'bytes=0-0' and not broken:
            broken = True
            return httpx.Response(206, headers={'Content-Range': f'bytes 0-{len(PAYLOAD)-1}/{len(PAYLOAD)}',
                                               'ETag': '"model-v1"'}, stream=Interrupted())
        return ranged(request)

    cache = setup_cache(tmp_path, monkeypatch, handler)

    async def run():
        tid = start(cache, connections=1)
        await cache._download_tasks[tid]
        return cache.downloads[tid]

    task = asyncio.run(run())
    assert task['status'] == 'done'
    assert task['retries'] == 1
    assert seen[-1] == f'bytes=4096-{len(PAYLOAD)-1}'
    assert (cache.root / 'weights.gguf').read_bytes() == PAYLOAD


def test_long_ranges_use_bounded_requests_without_gaps(tmp_path, monkeypatch):
    seen = []

    def handler(request):
        seen.append(tuple(map(int, re.fullmatch(r'bytes=(\d+)-(\d+)', request.headers['range']).groups())))
        return ranged(request)

    cache = setup_cache(tmp_path, monkeypatch, handler)
    monkeypatch.setattr(model_cache._ModelTransfer, 'request_bytes', 16384)

    async def run():
        tid = start(cache)
        await cache._download_tasks[tid]
        return cache.downloads[tid]

    task = asyncio.run(run())
    spans = sorted(seen[1:])
    assert spans[0][0] == 0 and spans[-1][1] == len(PAYLOAD) - 1
    assert all(last - first + 1 <= 16384 for first, last in spans)
    assert all(before[1] + 1 == after[0] for before, after in zip(spans, spans[1:]))
    assert task['status'] == 'done'
    assert (cache.root / 'weights.gguf').read_bytes() == PAYLOAD


def test_trickling_stream_is_reconnected_and_resumes_written_bytes(tmp_path, monkeypatch):
    seen = []
    stalled = False
    normal_timeout = model_cache._ModelTransfer.range_request_seconds
    class Trickling(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield PAYLOAD[:4096]
            await asyncio.Event().wait()
    def handler(request):
        nonlocal stalled
        seen.append(request.headers['range'])
        if request.headers['range'] != 'bytes=0-0' and not stalled:
            stalled = True
            # The first transfer is already under the short deadline. Give the
            # resumed request its normal budget even on busy CI machines.
            monkeypatch.setattr(model_cache._ModelTransfer, 'range_request_seconds', normal_timeout)
            return httpx.Response(206, headers={'Content-Range': f'bytes 0-{len(PAYLOAD)-1}/{len(PAYLOAD)}',
                                               'ETag': '"model-v1"'}, stream=Trickling())
        return ranged(request)
    cache = setup_cache(tmp_path, monkeypatch, handler)
    monkeypatch.setattr(model_cache._ModelTransfer, 'range_request_seconds', .02)
    async def run():
        tid = start(cache, connections=1)
        await cache._download_tasks[tid]
        return cache.downloads[tid]
    result = asyncio.run(run())
    assert result['status'] == 'done' and result['retries'] == 1
    assert seen[-1] == f'bytes=4096-{len(PAYLOAD)-1}'
    assert (cache.root / 'weights.gguf').read_bytes() == PAYLOAD


def test_cancel_and_new_cache_instance_resume_without_persisting_credentials(tmp_path, monkeypatch):
    blocked = asyncio.Event()
    release = asyncio.Event()
    seen = []
    interrupt = True

    class Waiting(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield PAYLOAD[:4096]
            blocked.set()
            await release.wait()

    def handler(request):
        seen.append(request.headers['range'])
        if request.headers['range'] != 'bytes=0-0' and interrupt:
            return httpx.Response(206, headers={'Content-Range': f'bytes 0-{len(PAYLOAD)-1}/{len(PAYLOAD)}',
                                               'ETag': '"model-v1"'}, stream=Waiting())
        return ranged(request)

    cache = setup_cache(tmp_path, monkeypatch, handler)

    async def run():
        nonlocal interrupt
        tid = start(cache, connections=1, token='secret-test-token')
        await asyncio.wait_for(blocked.wait(), 2)
        cache.cancel_download(tid)
        await cache._download_tasks[tid]
        assert cache.downloads[tid]['status'] == 'cancelled'
        state = next((cache.root / '_downloads').rglob('_state.json')).read_text()
        assert 'secret-test-token' not in state
        assert json.loads(state)['offsets'] == [4096]
        interrupt = False
        restarted = model_cache.ModelCache(cache.root)
        restarted.config['min_free_bytes'] = 0
        tid = start(restarted, connections=1, token='another-token')
        await restarted._download_tasks[tid]
        return restarted.downloads[tid]

    task = asyncio.run(run())
    assert task['status'] == 'done'
    assert task['resumed_bytes'] == 4096
    assert seen[-1] == f'bytes=4096-{len(PAYLOAD)-1}'
    assert (cache.root / 'weights.gguf').read_bytes() == PAYLOAD


@pytest.mark.parametrize('behavior', ['ignore', 'wrong-range', 'wrong-version', 'truncated'])
def test_unsafe_range_responses_cannot_publish_corrupt_model(tmp_path, monkeypatch, behavior):
    def handler(request):
        if request.headers['range'] == 'bytes=0-0':
            return ranged(request)
        if behavior == 'ignore':
            return httpx.Response(200, content=PAYLOAD)
        if behavior == 'wrong-range':
            return httpx.Response(206, headers={'Content-Range': f'bytes 1-99/{len(PAYLOAD)}'}, content=PAYLOAD[1:100])
        if behavior == 'wrong-version':
            return ranged(request, etag='"changed"')
        return ranged(request, content=b'')

    # Full-body fallback has no Range header.
    def transport(request):
        return handler(request) if 'range' in request.headers else httpx.Response(200, content=PAYLOAD)

    cache = setup_cache(tmp_path, monkeypatch, transport)

    async def run():
        tid = start(cache)
        await cache._download_tasks[tid]
        return cache.downloads[tid]

    task = asyncio.run(run())
    if behavior == 'ignore':
        assert task['status'] == 'done'
        assert task['connections'] == 1
        assert (cache.root / 'weights.gguf').read_bytes() == PAYLOAD
    else:
        assert task['status'] == 'failed'
        assert not (cache.root / 'weights.gguf').exists()


def test_cross_host_redirect_strips_auth_and_does_not_persist_signed_url(tmp_path, monkeypatch):
    captured = []

    def handler(request):
        captured.append((request.url.host, request.headers.get('authorization')))
        if request.url.host == 'hf-mirror.com':
            return httpx.Response(302, headers={'Location': 'https://cdn.example/weights?signature=private-value'})
        return ranged(request)

    cache = setup_cache(tmp_path, monkeypatch, handler)

    async def run():
        tid = start(cache, token='secret-test-token')
        with pytest.raises(model_cache.CacheError, match='同名'):
            start(cache)
        await cache._download_tasks[tid]
        return cache.downloads[tid]

    task = asyncio.run(run())
    assert task['status'] == 'done'
    assert captured[0][1] == 'Bearer secret-test-token'
    assert all(auth is None for host, auth in captured if host == 'cdn.example')
    assert 'private-value' not in json.dumps(cache.list_downloads())


def test_wrong_sha_discards_partial_and_never_replaces_existing_model(tmp_path, monkeypatch):
    cache = setup_cache(tmp_path, monkeypatch, ranged)
    existing = cache.root / 'weights.gguf'
    existing.write_bytes(b'previous verified model')

    async def run():
        tid = start(cache, sha256='a' * 64)
        await cache._download_tasks[tid]
        return cache.downloads[tid]

    task = asyncio.run(run())
    assert task['status'] == 'failed'
    assert existing.read_bytes() == b'previous verified model'
    assert not list((cache.root / '_downloads').rglob('*.part'))


def cache_entry(**extra):
    return {'name': 'weights.gguf', 'source': 'hf', 'repo': 'demo/model',
            'size': len(PAYLOAD), 'sha256': hashlib.sha256(PAYLOAD).hexdigest(), **extra}


@pytest.mark.parametrize('prefetch', [False, True])
def test_cache_http_fetch_defaults_to_128_and_reuses_verified_model(tmp_path, monkeypatch, prefetch):
    active = peak = requests = 0
    connected = asyncio.Event()

    async def handler(request):
        nonlocal active, peak, requests
        requests += 1
        if request.headers['range'] != 'bytes=0-0':
            active += 1
            peak = max(peak, active)
            if active == 128:
                connected.set()
            await asyncio.wait_for(connected.wait(), 3)
            active -= 1
        return ranged(request)

    cache = setup_cache(tmp_path, monkeypatch, handler)
    entry = cache_entry()
    if prefetch:
        entry = cache_entry(source='r2', url='https://example.test/a', sha256='', trust_on_first_use=True)
    cache.configure({'entries': [entry]})

    async def run():
        if prefetch:
            assert (await cache.prefetch())['prefetch'] == {'phase': 'ready', 'completed': 1}
        else:
            assert not (await cache.fetch(entry))['cached']
        return await cache.fetch({'name': 'weights.gguf'})

    result = asyncio.run(run())
    assert result['cached'] and result['sha256'] == hashlib.sha256(PAYLOAD).hexdigest()
    assert requests == 129 and peak == 128
    assert (cache.root / 'weights.gguf').read_bytes() == PAYLOAD
    assert not list(cache.root.rglob('*.part'))


@pytest.mark.parametrize('fetch_first', [False, True])
def test_cache_and_background_download_cannot_publish_same_destination_concurrently(tmp_path, monkeypatch, fetch_first):
    started, release = asyncio.Event(), asyncio.Event()

    async def handler(request):
        started.set()
        await release.wait()
        return httpx.Response(200, content=PAYLOAD)

    cache = setup_cache(tmp_path, monkeypatch, handler)

    async def run():
        task = asyncio.create_task(cache.fetch(cache_entry())) if fetch_first else cache._download_tasks[start(cache)]
        await asyncio.wait_for(started.wait(), 2)
        with pytest.raises(model_cache.CacheError, match='同名'):
            if fetch_first:
                start(cache)
            else:
                await cache.fetch(cache_entry())
        release.set()
        await task
        assert (await cache.fetch(cache_entry()))['cached']

    asyncio.run(run())
    assert (cache.root / 'weights.gguf').read_bytes() == PAYLOAD


@pytest.mark.parametrize('reason', ['range-size', 'bad-length', 'sha256'])
def test_cache_fetch_preserves_prior_file_and_background_checkpoint_on_error(tmp_path, monkeypatch, reason):
    calls = []

    def handler(request):
        calls.append(request)
        if reason == 'bad-length':
            return httpx.Response(200, headers={'Content-Length': 'bad'}, content=PAYLOAD)
        return ranged(request)

    cache = setup_cache(tmp_path, monkeypatch, handler)
    existing = cache.root / 'weights.gguf'
    existing.write_bytes(b'previous model')
    spec = model_cache.resolve_download_spec({'source': 'hf', 'repo': 'demo/model',
                                              'filename': 'weights.gguf', 'sha256': '0'*64})
    staged = model_cache._ModelTransfer(cache, spec, {})
    staged.work.mkdir(parents=True)
    staged.partial.write_bytes(b'other partial')
    entry = cache_entry(size=len(PAYLOAD) - (reason == 'range-size'), sha256='0'*64)
    with pytest.raises(model_cache.CacheError):
        asyncio.run(cache.fetch(entry))
    assert len(calls) == (129 if reason == 'sha256' else 1)
    assert existing.read_bytes() == b'previous model'
    assert staged.partial.read_bytes() == b'other partial'
    assert list(cache.root.rglob('*.part')) == [staged.partial]
