"""Both completion modes reject invalid prompts before sending any SSE headers."""
import asyncio
import json
from types import SimpleNamespace

from fastapi import FastAPI
import httpx
import pytest

from koma_power import ActivityTracker
from llm_runtime import attach_llm, _prefill_stream
from model_cache import ModelCache


OVERFLOW = 'request (109045 tokens) exceeds the available context size (32768 tokens), try increasing it'


def test_keepalive_only_before_first_chunk_and_cancels_pending_read():
    async def exercise():
        ready, closed = asyncio.Event(), asyncio.Event()

        async def chunks():
            try:
                await ready.wait()
                yield b'data: [DO'
                await asyncio.sleep(.01)
                yield b'NE]\n\n'
            finally:
                closed.set()

        response = SimpleNamespace(aiter_bytes=chunks)
        stream = _prefill_stream(response, .001)
        assert await anext(stream) == b': keep-alive\n\n'
        await stream.aclose()
        assert closed.is_set()
        stream = _prefill_stream(response, .001)
        assert await anext(stream) == b': keep-alive\n\n'
        ready.set()
        assert b''.join([chunk async for chunk in stream]) == b'data: [DONE]\n\n'

    asyncio.run(exercise())


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('status,payload,expected,kind', [
    (400, {'error': {'code': 400, 'message': OVERFLOW + ' private prompt'}}, 400, 'overflow'),
    (500, {'error': {'type': 'exceed_context_size_error', 'n_prompt_tokens': 109045,
                     'n_ctx': 32768, 'message': 'private prompt'}}, 400, 'overflow'),
    (400, OVERFLOW + ' private prompt', 400, 'overflow'),
    (400, {'error': {'code': 'context_length_exceeded', 'n_prompt_tokens': 'private',
                     'n_ctx': 32768, 'message': 'private prompt'}}, 400, 'no_counts'),
    (400, {'error': {'message': 'image input is not supported - launch with --mmproj private'}}, 400, 'vision'),
    (400, {'error': {'message': 'private prompt'}}, 400, 'other'),
    (422, 'private malformed upstream response', 422, 'other'),
    (429, {'error': 'private overload details'}, 429, 'rate_limit'),
    (503, {'error': 'private backend failure'}, 502, 'server'),
])
def test_completion_errors(tmp_path, monkeypatch, stream, status, payload, expected, kind):
    gateway = SimpleNamespace(app=FastAPI(), MODEL_CACHE=ModelCache(tmp_path), ACTIVITY=ActivityTracker(),
                              TIMEOUT=5, check_auth=lambda request: None)
    attach_llm(gateway)
    gateway.LLM_MANAGER.phase = 'ready'
    client = httpx.AsyncClient
    calls = []

    def upstream(request):
        calls.append(json.loads(request.content)['stream'])
        text = payload if isinstance(payload, str) else json.dumps(payload)
        return httpx.Response(status, text=text)

    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: client(transport=httpx.MockTransport(upstream), **kw))

    async def exercise():
        async with client(transport=httpx.ASGITransport(app=gateway.app), base_url='http://test', trust_env=False) as api:
            return await api.post('/v1/chat/completions', json={
                'stream': stream, 'messages': [{'role': 'user', 'content': 'private prompt'}],
            })

    response = asyncio.run(exercise())
    assert response.status_code == expected and response.headers['content-type'] == 'application/json'
    assert 'private' not in response.text and '流式' not in response.text and 'try increasing' not in response.text
    assert gateway.LLM_MANAGER.active_chats == gateway.ACTIVITY.pending == 0
    assert calls == [stream]
    error = response.json()['error']
    assert error['type'] == {'server': 'server_error', 'rate_limit': 'rate_limit_error'}.get(kind, 'invalid_request_error')
    if kind in ('overflow', 'no_counts'):
        assert error['code'] == 'context_length_exceeded'
        assert '压缩历史' in error['message'] and '新建会话' in error['message']
        if kind == 'overflow':
            assert '109045' in error['message'] and '32768' in error['message']
    else:
        assert 'code' not in error
        assert ('mmproj' in error['message']) == (kind == 'vision')
