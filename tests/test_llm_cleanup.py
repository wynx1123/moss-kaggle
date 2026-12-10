"""Disconnects must release upstream sockets and the GPU activity lease."""
import asyncio
import json

import anyio
import httpx
import pytest

from test_regressions import KEY, services


@pytest.mark.parametrize('disconnect', ['headers', 'chunk', 'send_error', 'close_error'])
def test_llm_stream_disconnect_releases_resources(services, monkeypatch, disconnect):
    gateway, _ = services
    monkeypatch.setattr(gateway.LLM_MANAGER, 'phase', 'ready')
    monkeypatch.setattr(gateway.LLM_MANAGER, 'process', None)
    closed = []
    original = httpx.AsyncClient

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[]}\n\n'
            await anyio.sleep_forever()

        async def aclose(self):
            await anyio.sleep(0)
            closed.append('response')
            if disconnect == 'close_error':
                raise httpx.ReadError('private upstream close failure')

    class Client(original):
        async def aclose(self):
            await anyio.sleep(0)
            closed.append('client')
            await super().aclose()

    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=Stream())), **kwargs))

    async def exercise():
        body = json.dumps({'model': 'koma-llm', 'messages': [{'role': 'user', 'content': 'hello'}], 'stream': True}).encode()
        scope = {'type': 'http', 'asgi': {'version': '3.0', 'spec_version': '2.0'},
                 'http_version': '1.1', 'method': 'POST', 'scheme': 'http',
                 'path': '/v1/chat/completions', 'raw_path': b'/v1/chat/completions',
                 'query_string': b'', 'server': ('koma.test', 80), 'client': ('127.0.0.1', 1),
                 'headers': [(b'host', b'koma.test'), (b'authorization', ('Bearer ' + KEY).encode()),
                             (b'content-type', b'application/json')]}
        disconnect_event = anyio.Event()
        consumed = False

        async def receive():
            nonlocal consumed
            if not consumed:
                consumed = True
                return {'type': 'http.request', 'body': body, 'more_body': False}
            await disconnect_event.wait()
            return {'type': 'http.disconnect'}

        async def send(message):
            if message['type'] == 'http.response.start':
                if disconnect == 'send_error':
                    raise asyncio.CancelledError()
                if disconnect == 'headers':
                    disconnect_event.set()
                    await anyio.sleep(0)
            elif message['type'] == 'http.response.body' and message.get('body'):
                disconnect_event.set()
                await anyio.sleep(0)

        if disconnect == 'send_error':
            try:
                await gateway.app(scope, receive, send)
            except asyncio.CancelledError:
                pass
        else:
            with anyio.fail_after(3):
                await gateway.app(scope, receive, send)
        assert gateway.LLM_MANAGER.active_chats == 0
        assert gateway.ACTIVITY.pending == 0
        assert closed == ['response', 'client']

    asyncio.run(exercise())


def test_llm_stream_upstream_failure_releases_client_and_lease(services, monkeypatch):
    gateway, _ = services
    monkeypatch.setattr(gateway.LLM_MANAGER, 'phase', 'ready')
    monkeypatch.setattr(gateway.LLM_MANAGER, 'process', None)
    original = httpx.AsyncClient
    closed = []

    class Client(original):
        async def send(self, *args, **kwargs):
            raise httpx.ConnectError('private upstream failure')

        async def aclose(self):
            await anyio.sleep(0)
            closed.append(True)
            await super().aclose()

    async def exercise():
        async with original(transport=httpx.ASGITransport(app=gateway.app), base_url='http://koma.test') as local:
            monkeypatch.setattr(httpx, 'AsyncClient', Client)
            response = await local.post('/v1/chat/completions', headers={'Authorization': 'Bearer ' + KEY},
                                        json={'messages': [{'role': 'user', 'content': 'hello'}], 'stream': True})
            assert response.status_code == 502
            assert 'private upstream' not in response.text
        assert closed == [True]
        assert gateway.LLM_MANAGER.active_chats == 0
        assert gateway.ACTIVITY.pending == 0

    asyncio.run(exercise())
