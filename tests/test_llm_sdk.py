"""Exercise the public chat protocol through the real OpenAI Python SDK."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import threading
import time

import httpx
import pytest

from test_regressions import KEY, services


def test_openai_python_sdk_nonstream_stream_and_models(services, monkeypatch):
    openai = pytest.importorskip('openai')
    gateway, _ = services
    monkeypatch.setattr(gateway.LLM_MANAGER, 'phase', 'ready')
    monkeypatch.setattr(gateway.LLM_MANAGER, 'process', None)
    original = httpx.AsyncClient

    def upstream(request):
        body = json.loads(request.content)
        assert request.url.port == 8090
        assert body['messages'][0]['content'] == 'hello'
        common = {'id': 'chatcmpl-sdk', 'created': 1, 'model': 'koma-llm'}
        if body.get('stream'):
            chunks = [
                {**common, 'object':'chat.completion.chunk', 'choices':[{'index':0,'delta':{'role':'assistant','content':'world'},'finish_reason':None}]},
                {**common, 'object':'chat.completion.chunk', 'choices':[{'index':0,'delta':{},'finish_reason':'stop'}]},
            ]
            return httpx.Response(200, text=''.join('data: '+json.dumps(item)+'\n\n' for item in chunks)+'data: [DONE]\n\n', headers={'Content-Type':'text/event-stream'})
        return httpx.Response(200, json={**common, 'object':'chat.completion', 'choices':[{'index':0,'message':{'role':'assistant','content':'world'},'finish_reason':'stop'}], 'usage':{'prompt_tokens':1,'completion_tokens':1,'total_tokens':2}})

    async def exercise():
        transport = httpx.ASGITransport(app=gateway.app)
        async with original(transport=transport, base_url='http://koma.test') as local:
            client = openai.AsyncOpenAI(api_key=KEY, base_url='http://koma.test/v1', http_client=local, max_retries=0)
            monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs:original(transport=httpx.MockTransport(upstream), **kwargs))
            response = await client.chat.completions.create(model='koma-llm',messages=[{'role':'user','content':'hello'}])
            assert response.choices[0].message.content == 'world'
            stream = await client.chat.completions.create(model='koma-llm',messages=[{'role':'user','content':'hello'}],stream=True)
            parts = [chunk async for chunk in stream]
            assert parts[0].choices[0].delta.content == 'world'
            assert parts[-1].choices[0].finish_reason == 'stop'
            models = await client.models.list()
            assert 'koma-llm' in [item.id for item in models.data]
            assert gateway.LLM_MANAGER.active_chats == 0
            assert gateway.ACTIVITY.pending == 0

    asyncio.run(exercise())


def test_openai_javascript_sdk_nonstream_stream_and_models(services, monkeypatch):
    if not shutil.which('node') or not (Path(__file__).parents[1]/'web/node_modules/openai').is_dir():
        pytest.skip('npm --prefix web ci installs the JavaScript SDK test dependency')
    import uvicorn
    gateway, _ = services
    monkeypatch.setattr(gateway.LLM_MANAGER, 'phase', 'ready')
    monkeypatch.setattr(gateway.LLM_MANAGER, 'process', None)
    original = httpx.AsyncClient
    def upstream(request):
        body=json.loads(request.content)
        assert body['messages'][0]['content']=='hello'
        common={'id':'chatcmpl-js','created':1,'model':'koma-llm'}
        if body.get('stream'):
            chunks=[{**common,'object':'chat.completion.chunk','choices':[{'index':0,'delta':{'role':'assistant','content':'world'},'finish_reason':None}]},
                    {**common,'object':'chat.completion.chunk','choices':[{'index':0,'delta':{},'finish_reason':'stop'}]}]
            return httpx.Response(200,text=''.join('data: '+json.dumps(item)+'\n\n' for item in chunks)+'data: [DONE]\n\n',headers={'Content-Type':'text/event-stream'})
        return httpx.Response(200,json={**common,'object':'chat.completion','choices':[{'index':0,'message':{'role':'assistant','content':'world'},'finish_reason':'stop'}]})
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kwargs:original(transport=httpx.MockTransport(upstream),**kwargs))
    listener=socket.socket();listener.bind(('127.0.0.1',0));port=listener.getsockname()[1]
    server=uvicorn.Server(uvicorn.Config(gateway.app,log_level='error',lifespan='off'))
    thread=threading.Thread(target=server.run,kwargs={'sockets':[listener]},daemon=True);thread.start()
    try:
        deadline=time.monotonic()+5
        while not server.started and time.monotonic()<deadline:time.sleep(.01)
        assert server.started
        result=subprocess.run(['node',str(Path(__file__).with_name('openai_sdk.mjs'))],env={**os.environ,'KOMA_TEST_SDK_KEY':KEY,'KOMA_TEST_SDK_URL':f'http://127.0.0.1:{port}/v1'},capture_output=True,text=True,timeout=20)
        assert result.returncode==0,result.stderr
        assert 'passed' in result.stdout
        assert gateway.LLM_MANAGER.active_chats==0 and gateway.ACTIVITY.pending==0
    finally:
        server.should_exit=True;thread.join(timeout=5);listener.close()


def test_llm_manager_owns_real_child_and_rejects_an_occupied_port(services,monkeypatch,tmp_path):
    from llm_runtime import LLMError
    gateway,_=services;manager=gateway.LLM_MANAGER
    monkeypatch.setattr(manager,'phase','stopped');monkeypatch.setattr(manager,'process',None)
    monkeypatch.setattr(manager,'config',{**manager.config,'filename':'test.gguf','mode':'coexist','trust_on_first_use':True})
    model=tmp_path/'test.gguf';model.write_bytes(b'GGUF lifecycle fixture')
    monkeypatch.setenv('KOMA_LLAMA_SERVER',__import__('sys').executable)
    async def fetched(entry):return {'path':str(model)}
    monkeypatch.setattr(gateway.MODEL_CACHE,'fetch',fetched)
    original=subprocess.Popen
    processes=[]
    def child(command,**kwargs):
        assert '--host' in command and '127.0.0.1' in command and '--port' in command
        result=original([__import__('sys').executable,str(Path(__file__).parent/'support/fake_llama.py')],**kwargs)
        processes.append(result);return result
    monkeypatch.setattr(subprocess,'Popen',child)
    async def exercise():
        with socket.socket() as occupied:
            occupied.bind(('127.0.0.1',8090));occupied.listen()
            with pytest.raises(LLMError,match='已有进程'):await manager.start()
            assert not processes
        try:
            status=await manager.start();assert status['running'] and len(processes)==1
            assert str(model.resolve()) in gateway.MODEL_CACHE.protected
            async with manager.chat():
                with pytest.raises(LLMError,match='对话'):await manager.stop()
            await manager.stop()
            assert processes[0].poll() is not None and not manager.status()['running']
            assert str(model.resolve()) not in gateway.MODEL_CACHE.protected
        finally:
            for process in processes:
                if process.poll() is None:process.kill();process.wait()
    asyncio.run(exercise())


def test_llm_manager_loads_mmproj_and_translates_missing_vision_error(services, monkeypatch, tmp_path):
    import hashlib
    from llm_runtime import LLMError
    gateway, _ = services
    manager = gateway.LLM_MANAGER
    monkeypatch.setattr(manager, 'phase', 'stopped')
    monkeypatch.setattr(manager, 'process', None)
    monkeypatch.setenv('KOMA_LLAMA_SERVER', __import__('sys').executable)

    model = tmp_path / 'qwen4.gguf'
    mmproj = tmp_path / 'mmproj-qwen4-f16.gguf'
    model.write_bytes(b'GGUF main')
    mmproj.write_bytes(b'GGUF mmproj')
    mmproj_sha = hashlib.sha256(b'GGUF mmproj').hexdigest()

    async def fetched(entry):
        if entry['filename'] == 'mmproj-qwen4-f16.gguf':
            return {'path': str(mmproj), 'sha256': mmproj_sha}
        return {'path': str(model), 'sha256': hashlib.sha256(b'GGUF main').hexdigest()}

    monkeypatch.setattr(gateway.MODEL_CACHE, 'fetch', fetched)
    monkeypatch.setattr(manager, 'config', {
        **manager.config,
        'filename': 'qwen4.gguf',
        'trust_on_first_use': True,
        'mmproj_filename': 'mmproj-qwen4-f16.gguf',
        'mmproj_trust_on_first_use': True,
        'mode': 'coexist',
    })

    original_popen = subprocess.Popen
    commands = []
    processes = []

    def fake_popen(command, **kwargs):
        commands.append(command)
        proc = original_popen([__import__('sys').executable, str(Path(__file__).parent / 'support/fake_llama.py')], **kwargs)
        processes.append(proc)
        return proc

    monkeypatch.setattr(subprocess, 'Popen', fake_popen)

    async def exercise():
        try:
            status = await manager.start()
            assert status['running'] and status['multimodal'] is True
            assert '--mmproj' in commands[0] and str(mmproj) in commands[0]
            assert manager.config['mmproj_sha256'] == mmproj_sha
            assert manager.config['mmproj_trust_on_first_use'] is False
            assert str(mmproj.resolve()) in gateway.MODEL_CACHE.protected
            await manager.stop()
            assert str(mmproj.resolve()) not in gateway.MODEL_CACHE.protected
            # Switching main model without mmproj clears stale mmproj config.
            manager.configure({'filename': 'other.gguf', 'trust_on_first_use': True})
            assert manager.config['mmproj_filename'] == '' and manager.config['mmproj_sha256'] == ''
        finally:
            for proc in processes:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()

    asyncio.run(exercise())

    # Validate multimodal chat forwarding, SSRF URL rejection, and actionable mmproj error translation.
    monkeypatch.setattr(manager, 'phase', 'ready')
    monkeypatch.setattr(manager, 'process', None)
    original_client = httpx.AsyncClient

    def vision_upstream(request):
        body = json.loads(request.content)
        content = body['messages'][0]['content']
        assert isinstance(content, list) and content[0]['type'] == 'image_url'
        if body.get('model') == 'no-mmproj':
            return httpx.Response(400, json={'error': {'message': 'image input is not supported - launch server with --mmproj'}})
        return httpx.Response(200, json={'choices': [{'message': {'role': 'assistant', 'content': 'cat seen'}}]})

    async def exercise_chat():
        transport = httpx.ASGITransport(app=gateway.app)
        async with original_client(transport=transport, base_url='http://koma.test') as client:
            monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: original_client(transport=httpx.MockTransport(vision_upstream), **kwargs))
            img = 'data:image/png;base64,iVBORw0KGgo='
            ok = await client.post('/v1/chat/completions', headers={'Authorization': f'Bearer {KEY}'},
                                   json={'model': 'qwen4', 'messages': [{'role': 'user', 'content': [{'type': 'image_url', 'image_url': {'url': img}}, {'type': 'text', 'text': 'what'}]}]})
            assert ok.status_code == 200 and ok.json()['choices'][0]['message']['content'] == 'cat seen'

            missing_mmproj = await client.post('/v1/chat/completions', headers={'Authorization': f'Bearer {KEY}'},
                                               json={'model': 'no-mmproj', 'messages': [{'role': 'user', 'content': [{'type': 'image_url', 'image_url': {'url': img}}]}]})
            assert missing_mmproj.status_code == 400 and 'mmproj' in missing_mmproj.json()['error']['message']

            bad_ssrf = await client.post('/v1/chat/completions', headers={'Authorization': f'Bearer {KEY}'},
                                         json={'model': 'qwen4', 'messages': [{'role': 'user', 'content': [{'type': 'image_url', 'image_url': {'url': 'http://169.254.169.254/latest'}}]}]})
            assert bad_ssrf.status_code == 409

    asyncio.run(exercise_chat())
