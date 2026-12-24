"""Protocol fixture for tests only: HTTP history plus timed ComfyUI WebSocket events."""
import asyncio
import time
import uuid

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import Response, JSONResponse

from support.mock_comfy import PNG

app = FastAPI()
sockets, completed, workers = {}, set(), set()
state = {'posts': 0, 'connections': 0, 'sent_step_at': 0, 'complete': False}


@app.get('/system_stats')
def stats(): return {'system': {'device': 'test'}, 'devices': []}


@app.get('/test/state')
def test_state(): return state


@app.websocket('/ws')
async def websocket(socket: WebSocket, clientId: str):
    await socket.accept()
    sockets[clientId] = socket
    state['connections'] += 1
    try:
        while True: await socket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        if sockets.get(clientId) is socket: sockets.pop(clientId, None)


async def perform(client, pid):
    async def send(kind, **data):
        await sockets[client].send_json({'type': kind, 'data': {'prompt_id': pid, **data}})
    await asyncio.sleep(.2)
    await send('executing', node='7')
    await sockets[client].send_json({'type': 'progress', 'data': {'prompt_id': 'other-job', 'node': '7', 'value': 99, 'max': 100}})
    await send('progress', node='7', value=1, max=8)
    # Real WebSocket closure exercises the gateway's reconnect loop.
    await sockets[client].close()
    deadline = time.monotonic() + 4
    while (client not in sockets or state['connections'] < 2) and time.monotonic() < deadline:
        await asyncio.sleep(.02)
    await send('executing', node='7')
    state['sent_step_at'] = time.time()
    await send('progress', node='7', value=3, max=8)
    await asyncio.sleep(1.2)
    await send('progress', node='7', value=8, max=8)
    await send('executing', node='8')
    await asyncio.sleep(.3)
    await send('executing', node='9')
    await send('execution_success')
    completed.add(pid)
    state['complete'] = True


@app.post('/prompt')
async def prompt(body: dict):
    client = body.get('client_id')
    if client not in sockets: return JSONResponse({'error': 'websocket must connect before submit'}, status_code=400)
    state['posts'] += 1
    pid = uuid.uuid4().hex
    worker = asyncio.create_task(perform(client, pid))
    workers.add(worker)
    worker.add_done_callback(workers.discard)
    return {'prompt_id': pid, 'node_errors': {}}


@app.get('/history/{pid}')
def history(pid: str):
    return {pid: {'status': {'status_str': 'success', 'completed': True},
                  'outputs': {'9': {'images': [{'filename': 'test.png', 'type': 'output'}]}}}} if pid in completed else {}


@app.get('/view')
def view(): return Response(PNG, media_type='image/png')
