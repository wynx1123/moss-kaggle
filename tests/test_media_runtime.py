"""Real FFmpeg media tests plus the authenticated ComfyUI boundary."""
import asyncio
import hashlib
import io
import json
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from PIL import Image
import pytest

from media_runtime import checked_bindings, infer_bindings, patch_graph, validate_job
from model_cache import CacheError, ModelCache
from video_support import MediaError, controlled_path, extract_frames, probe, run_ffmpeg, stitch, tool
from workflow_forms import apply_workflow_values, describe_form
from workflow_support import WorkflowError, normalize_workflow
from test_regressions import KEY, services

AUTH = {'Authorization':'Bearer '+KEY}
FIXTURES = Path(__file__).parent/'fixtures'
H3_WORKFLOW = Path(__file__).resolve().parents[1] / 'workflows' / 'minimax-h3-t2v.json'


def test_h3_workflow_matches_pinned_model_manifest():
    bundle = normalize_workflow(json.loads(H3_WORKFLOW.read_text(encoding='utf-8')))
    graph = bundle['workflow']
    manifest = json.loads(H3_WORKFLOW.with_suffix('.manifest.json').read_text(encoding='utf-8'))
    assert {node['class_type'] for node in graph.values()} == set(manifest['runtime_nodes']['core_nodes'])
    assert graph['13']['inputs']['images'] == ['11', 0]
    assert graph['13']['inputs']['audio'] == ['12', 0]
    assert graph['14']['inputs']['video'] == ['13', 0]
    assert graph['14']['inputs']['codec'] == 'auto'
    profiles = manifest['model_profiles']
    for profile in profiles.values():
        assert sum(file['bytes'] for file in profile['files']) == profile['weight_bytes_total']
        for file in profile['files']:
            assert len(bytes.fromhex(file['sha256'])) == 32
            assert file['url'].endswith('/'.join([manifest['derived_from']['model_revision'], file['folder'], file['filename']]))
    files = profiles['int8_convrot_candidate']['files']
    assert bundle['sources']['models'] == {file['folder'] + '/' + file['filename']: file['url'] for file in files}
    assert {file['filename'] for file in files} == {
        value for node in graph.values() for key, value in node['inputs'].items()
        if key in {'unet_name', 'clip_name', 'vae_name'}
    }


@pytest.fixture
def video(tmp_path):
    if not tool('ffmpeg'):
        pytest.skip('requires installed ffmpeg or imageio-ffmpeg')
    path = tmp_path/'koma_1_1234abcd.mp4'
    run_ffmpeg(['-f','lavfi','-i','testsrc=size=32x32:rate=16','-frames:v','5',
                '-c:v','libx264','-pix_fmt','yuv420p','-movflags','+faststart',path])
    return path


def test_real_frame_extraction_and_exact_overlap(video,tmp_path):
    assert probe(video)['frame_count']==5
    paths=extract_frames(video,tmp_path/'frames',tail_frames=2)
    assert len(paths)==2 and all(probe(path)['width']==32 for path in paths)
    output=tmp_path/'joined.mp4'
    result=stitch([video,video],output,overlap_frames=2)
    assert result['frame_count']==8
    assert result['fps']==16
    with output.open('rb') as source:
        header=source.read(4096)
    assert header.index(b'moov') < header.index(b'mdat')


@pytest.mark.parametrize('transition',['fade','optical_flow'])
def test_real_transitions_are_valid_videos(video,tmp_path,transition):
    result=stitch([video,video],tmp_path/(transition+'.mp4'),transition=transition)
    assert result['media_type']=='video' and result['frame_count']>0


def test_frame_and_stitch_boundaries(video,tmp_path):
    for timestamps in [[-1],[float('nan')],[999],[],[True]]:
        with pytest.raises(MediaError):extract_frames(video,tmp_path,timestamps_sec=timestamps)
    with pytest.raises(MediaError):stitch([video,video],tmp_path/'bad.mp4',overlap_frames=5)
    with pytest.raises(MediaError):controlled_path(tmp_path,'../private.mp4')
    with pytest.raises(MediaError):controlled_path(tmp_path,'https://example.com/a.mp4')


def test_partial_frame_from_failed_encoder_is_removed(video, tmp_path, monkeypatch):
    import video_support
    folder = tmp_path / 'failed-frames'
    def fail(arguments, **kwargs):
        Path(arguments[-1]).write_bytes(b'partial frame')
        raise MediaError('encoder failed')
    monkeypatch.setattr(video_support, 'run_ffmpeg', fail)
    with pytest.raises(MediaError):
        extract_frames(video, folder, timestamps_sec=[0])
    assert list(folder.iterdir()) == []


def test_cancelled_request_waits_for_owned_encoder(tmp_path):
    import anyio
    import threading
    import time
    from media_runtime import bounded_thread
    entered, release, exited = threading.Event(), threading.Event(), threading.Event()
    target = tmp_path / 'partial.mp4'
    def encode():
        entered.set()
        release.wait(2)
        target.write_bytes(b'encoded')
        exited.set()
    async def exercise():
        with anyio.CancelScope() as scope:
            async def disconnect():
                while not entered.is_set():
                    await anyio.sleep(.001)
                scope.cancel()
                await anyio.sleep(.01)
            async with anyio.create_task_group() as group:
                group.start_soon(disconnect)
                try:
                    await bounded_thread(encode)
                finally:
                    assert exited.is_set()
                    target.unlink(missing_ok=True)
        assert not target.exists()
    timer = threading.Timer(.08, release.set)
    timer.start()
    try:
        anyio.run(exercise, backend='asyncio')
    finally:
        release.set(); timer.join()


def test_asgi_disconnect_waits_for_encoder_before_cleanup(tmp_path):
    import anyio
    import threading
    from starlette.responses import StreamingResponse
    from media_runtime import bounded_thread
    entered, release, exited = threading.Event(), threading.Event(), threading.Event()
    target = tmp_path / 'owned.mp4'
    def encode():
        entered.set()
        release.wait(2)
        target.write_bytes(b'encoded')
        exited.set()
    async def exercise():
        async def body():
            try:
                await bounded_thread(encode)
                yield b'done'
            finally:
                assert exited.is_set()
                target.unlink(missing_ok=True)
        async def receive():
            while not entered.is_set():
                await anyio.sleep(.001)
            return {'type': 'http.disconnect'}
        async def send(message):
            pass
        await StreamingResponse(body())({'type': 'http', 'asgi': {'spec_version': '2.0'}}, receive, send)
        assert exited.is_set() and not target.exists()
    timer = threading.Timer(.08, release.set)
    timer.start()
    try:
        anyio.run(exercise, backend='asyncio')
    finally:
        release.set(); timer.join()


@pytest.mark.parametrize('route', ['extract-frames', 'stitch'])
def test_media_routes_roll_back_files_when_recording_fails(services, monkeypatch, video, route):
    gateway, _ = services
    source = gateway.OUT_DIR / video.name
    source.write_bytes(video.read_bytes())
    before = {path for path in gateway.OUT_DIR.iterdir() if path.is_file()}
    original = Path.write_text
    def fail_sidecar(path, *args, **kwargs):
        if path.name.endswith('.json.tmp'):
            raise OSError('disk full')
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'write_text', fail_sidecar)
    body = {'source_media': source.name, 'timestamps_sec': [0, .1]} if route == 'extract-frames' else {'segments': [source.name, source.name]}
    with TestClient(gateway.app, raise_server_exceptions=False) as client:
        response = client.post('/video/' + route, json=body, headers=AUTH)
        assert response.status_code == 500
    assert {path for path in gateway.OUT_DIR.iterdir() if path.is_file()} == before
    assert gateway.ACTIVITY.pending == 0


INFO={
 'LoadImage':{'input':{'required':{'image':[['a.png','b.png'],{}]}}},
 'KSampler':{'input':{'required':{'seed':['INT',{'min':0,'max':100}], 'steps':['INT',{'min':1,'max':50}], 'cfg':['FLOAT',{'min':0,'max':20}]}}},
 'CLIPTextEncode':{'input':{'required':{'text':['STRING',{'multiline':True}]}, 'optional':{'clip':['CLIP',{}]}}},
 'EmptyLatentImage':{'input':{'required':{'width':['INT',{'min':32}], 'height':['INT',{'min':32}], 'length':['INT',{'min':5}]}}},
 'CreateVideo':{'input':{'required':{'fps':['FLOAT',{'min':1}]}}},
 'SaveVideo':{'input':{'required':{}}},
}
GRAPH={
 '1':{'class_type':'LoadImage','inputs':{'image':'a.png'}},
 '2':{'class_type':'KSampler','inputs':{'seed':0,'steps':20,'cfg':1.0}},
 '3':{'class_type':'CLIPTextEncode','inputs':{'text':'old'},'_meta':{'title':'positive'}},
 '4':{'class_type':'EmptyLatentImage','inputs':{'width':32,'height':32,'length':5}},
 '5':{'class_type':'CreateVideo','inputs':{'fps':16}},
 '6':{'class_type':'SaveVideo','inputs':{}},
}


def test_dynamic_forms_enforce_real_node_types_and_preserve_connections():
    bundle={'workflow':GRAPH}
    form=describe_form(bundle,INFO,name='movie')
    assert form['values']['2.steps']==20
    changed=apply_workflow_values(bundle,INFO,{'2.steps':8,'3.text':'new'})
    assert changed['workflow']['2']['inputs']['steps']==8
    assert GRAPH['2']['inputs']['steps']==20
    for values in [{'2.steps':'8'},{'2.steps':100},{'1.image':'unknown'},{'2.model':'x'}]:
        with pytest.raises(WorkflowError):apply_workflow_values(bundle,INFO,values)
    with pytest.raises(WorkflowError):apply_workflow_values(bundle,INFO,{'2.steps':9},locked=['2.steps'])


def test_media_semantic_bindings_reject_unknown_and_apply_selected_controls():
    bindings=checked_bindings(GRAPH,INFO,infer_bindings(GRAPH,INFO))
    graph=patch_graph(GRAPH,INFO,bindings,{'reference_images':['koma_1_abcdef12.png'],'prompt':'new','frames':22,'seed':9})
    assert graph['1']['inputs']['image']=='koma_1_abcdef12.png'
    assert graph['3']['inputs']['text']=='new'
    assert graph['4']['inputs']['length']==22
    assert graph['2']['inputs']['seed']==9
    with pytest.raises(MediaError):checked_bindings(GRAPH,INFO,{'bad':{'node_id':'1','input':'image'}})
    with pytest.raises(MediaError):checked_bindings(GRAPH,INFO,{'prompt':{'node_id':'1','input':'missing'}})


def test_gpu_media_stage_and_real_mock_comfy_generation(services,monkeypatch,video,tmp_path):
    gateway,_=services
    requests=[]
    png=io.BytesIO();Image.new('RGB',(32,32),'red').save(png,format='PNG')
    bundle={'format':'koma-workflow/v1','workflow':GRAPH,'sources':{'models':{},'nodes':{}}}
    (gateway.WF_DIR/'movie.json').write_text(json.dumps(bundle),encoding='utf-8')
    original=httpx.AsyncClient
    def upstream(request):
        requests.append(request)
        if request.url.path=='/object_info':return httpx.Response(200,json=INFO)
        if request.url.path=='/upload/image':return httpx.Response(200,json={'name':'koma_1_1234abcd.png','subfolder':''})
        if request.url.path=='/prompt':
            graph=json.loads(request.content)['prompt']; assert graph['3']['inputs']['text']=='pan left'
            assert graph['2']['inputs']['seed']==123
            return httpx.Response(200,json={'prompt_id':'media-test'})
        if request.url.path=='/history/media-test':return httpx.Response(200,json={'media-test':{'status':{'completed':True},'outputs':{'6':{'videos':[{'filename':'movie.mp4','type':'output'}]}}}})
        if request.url.path=='/view':return httpx.Response(200,content=video.read_bytes())
        return httpx.Response(404)
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kwargs:original(transport=httpx.MockTransport(upstream),**kwargs))
    class Monitor:
        client_id='test'; connected=False
        def __init__(self,*args):pass
        async def start(self):pass
        async def stop(self):pass
        def bind(self,pid):pass
    import koma_progress
    monkeypatch.setattr(koma_progress,'ComfyProgress',Monitor)
    with TestClient(gateway.app) as client:
        name='koma_1_1234abcd.png'
        assert client.put('/media/inputs/'+name,content=png.getvalue(),headers={'Content-Type':'image/png'}).status_code==401
        assert client.put('/media/inputs/'+name,content=png.getvalue(),headers={**AUTH,'Content-Type':'image/png'}).status_code==200
        result=client.post('/media/generate',headers=AUTH,json={'job_type':'video','mode':'ref2v','wf':'movie','profile':'wan','width':32,'height':32,'frames':5,'fps':16,'seed':'123','prompt':'pan left','reference_images':[{'provider':'colab','name':name}]})
        assert result.status_code==200,result.text
        item=result.json()['images'][0]
        assert item['frame_count']==5 and item['poster_name'].endswith('.png')
        response=client.get('/files/'+item['name'],headers={**AUTH,'Range':'bytes=0-31'})
        assert response.status_code==206 and len(response.content)==32
        assert client.get('/files/'+item['name']).status_code==401
        assert client.get('/files/'+item['poster_name']+'?format=webp',headers=AUTH).headers['content-type']=='image/webp'
    assert sum(request.url.path=='/prompt' for request in requests)==1


def test_h3_text_video_capabilities_and_execution_bind_parameters_without_upload(services, monkeypatch, tmp_path):
    import koma_progress
    if not tool('ffmpeg'):
        pytest.skip('requires installed ffmpeg or imageio-ffmpeg')
    video = tmp_path / 'h3.mp4'
    run_ffmpeg(['-f', 'lavfi', '-i', 'testsrc=size=32x32:rate=24', '-frames:v', '22',
                '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-movflags', '+faststart', video])
    gateway, _ = services
    bundle = normalize_workflow(json.loads(H3_WORKFLOW.read_text(encoding='utf-8')))
    graph = bundle['workflow']
    kinds = {
        'prompt': 'STRING', 'width': 'INT', 'height': 'INT', 'length': 'INT',
        'steps': 'INT', 'noise_seed': 'INT', 'fps': 'FLOAT', 'images': 'IMAGE',
        'denoise': 'FLOAT', 'bit_depth': 'INT',
        'unet_name': [graph['1']['inputs']['unet_name']],
        'clip_name': [graph['2']['inputs']['clip_name']],
        'vae_name': [graph[nid]['inputs']['vae_name'] for nid in ('3', '4')],
    }
    info = {}
    for node in graph.values():
        fields = {key: [kinds.get(key, 'STRING'), {}] for key in node['inputs']}
        info[node['class_type']] = {'input': {'required': fields}}
    workflow_path = gateway.WF_DIR / 'local-h3.json'
    workflow_path.write_text(json.dumps(bundle), encoding='utf-8')
    requests = []
    captured = []
    real_client = httpx.AsyncClient
    def upstream(request):
        requests.append(request.url.path)
        if request.url.path == '/object_info':
            return httpx.Response(200, json=info)
        if request.url.path == '/upload/image':
            pytest.fail('pure text generation must not upload reference media')
        if request.url.path == '/prompt':
            captured.append(json.loads(request.content)['prompt'])
            return httpx.Response(200, json={'prompt_id': 'h3'})
        if request.url.path == '/history/h3':
            return httpx.Response(200, json={'h3': {'status': {'completed': True}, 'outputs': {
                '14': {'images': [{'filename': 'h3.mp4', 'type': 'output'}]}}}})
        if request.url.path == '/view':
            return httpx.Response(200, content=video.read_bytes())
        return httpx.Response(404)
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: real_client(
        transport=httpx.MockTransport(upstream), **kwargs))
    async def skip_websocket(_self):
        pass
    monkeypatch.setattr(koma_progress.ComfyProgress, 'start', skip_websocket)
    with TestClient(gateway.app) as client:
        capabilities = client.get('/media/capabilities', headers=AUTH)
        assert capabilities.status_code == 200, capabilities.text
        workflow, = [entry for entry in capabilities.json()['media_workflows'] if entry['name'] == 'local-h3']
        assert workflow['ready'] is True
        assert workflow['modes'] == ['t2v']
        assert workflow['defaults'] == {
            'width': 512, 'height': 896, 'frames': 124, 'fps': 24, 'steps': 20, 'seed': 1}
        response = client.post('/media/generate', headers=AUTH, json={
            'job_type': 'video', 'mode': 't2v', 'operation': 't2v', 'profile': 'minimax-h3',
            'wf': 'local-h3', 'prompt': 'A quiet coastal village at dawn',
            'width': 32, 'height': 32, 'frames': 22, 'fps': 24, 'steps': 12, 'seed': '42',
        })
        assert response.status_code == 200, response.text
    generated, = captured
    assert generated['5']['inputs']['prompt'] == 'A quiet coastal village at dawn'
    assert generated['5']['inputs']['width'] == 32
    assert generated['5']['inputs']['height'] == 32
    assert generated['5']['inputs']['length'] == 22
    assert generated['7']['inputs']['steps'] == 12
    assert generated['8']['inputs']['noise_seed'] == 42
    assert generated['13']['inputs']['fps'] == 24
    assert generated['13']['inputs']['images'] == ['11', 0]
    result, = response.json()['images']
    assert result['operation'] == 't2v' and 'parent_id' not in result
    assert result['size'] == '32x32' and result['steps'] == 12
    assert result['frame_count'] == 22 and result['fps'] == 24
    assert probe(gateway.OUT_DIR / result['poster_name'])['width'] == 32
    assert requests == ['/object_info', '/object_info', '/prompt', '/history/h3', '/view']


def test_drive_cache_integrity_and_protected_eviction(tmp_path):
    async def exercise():
        cache=ModelCache(tmp_path/'cache')
        drive=tmp_path/'drive';drive.mkdir()
        (drive/'tiny.gguf').write_bytes(b'GGUF test model')
        entry={'source':'drive','name':'tiny.gguf','sha256':hashlib.sha256(b'GGUF test model').hexdigest(),'size':15}
        cache.configure({'drive_root':str(drive),'min_free_bytes':0,'max_bytes':100})
        first=await cache.fetch(entry);second=await cache.fetch(entry)
        assert first['cached'] is False and second['cached'] is True
        cache.protected.add(first['path']);cache.configure({'max_bytes':0})
        assert cache.cleanup()['items']
        cache.protected.clear();assert cache.cleanup()['items']==[]
        with pytest.raises(CacheError):await cache.fetch({**entry,'sha256':'0'*64})
        assert not list(cache.root.rglob('*.part'))
    asyncio.run(exercise())


def test_llm_nonstream_and_stream_do_not_drop_activity_lease(services,monkeypatch):
    gateway,_=services
    manager=gateway.LLM_MANAGER
    monkeypatch.setattr(manager,'phase','ready')
    monkeypatch.setattr(manager,'process',None)
    original=httpx.AsyncClient
    def upstream(request):
        body=json.loads(request.content)
        if body.get('stream'):
            return httpx.Response(200,content=b'data: {"id":"chat-1","choices":[{"delta":{"content":"hello"}}]}\n\ndata: [DONE]\n\n',headers={'Content-Type':'text/event-stream'})
        return httpx.Response(200,json={'id':'chat-1','object':'chat.completion','choices':[{'message':{'role':'assistant','content':'hello'},'finish_reason':'stop'}]})
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kwargs:original(transport=httpx.MockTransport(upstream),**kwargs))
    with TestClient(gateway.app) as client:
        body={'model':'koma-llm','messages':[{'role':'user','content':'hi'}]}
        assert client.post('/v1/chat/completions',json=body).status_code==401
        assert client.post('/v1/chat/completions',json=body,headers=AUTH).json()['choices'][0]['message']['content']=='hello'
        response=client.post('/v1/chat/completions',json={**body,'stream':True},headers=AUTH)
        assert response.status_code==200 and '[DONE]' in response.text
        assert manager.active_chats==0 and gateway.ACTIVITY.pending==0
        assert any(item['id']=='koma-llm' for item in client.get('/v1/models',headers=AUTH).json()['data'])
        assert client.post('/media/generate',json={'job_type':'bad'},headers=AUTH).status_code==400


def test_cold_cache_links_verified_models_and_preserves_active_assets(tmp_path, monkeypatch):
    async def exercise():
        monkeypatch.setenv('KOMA_COMFY_ROOT', str(tmp_path/'ComfyUI'))
        cache=ModelCache(tmp_path/'cache');drive=tmp_path/'drive';drive.mkdir()
        data=b'small verified weights';(drive/'tiny.safetensors').write_bytes(data)
        entry={'source':'drive','filename':'tiny.safetensors','name':'tiny.safetensors',
               'target':'loras/character.safetensors','size':len(data),'sha256':hashlib.sha256(data).hexdigest()}
        cache.configure({'drive_root':str(drive),'entries':[entry],'max_bytes':100,'min_free_bytes':0})
        await cache.prefetch()
        target=cache.comfy_root/'models/loras/character.safetensors'
        assert target.read_bytes()==data and cache.prefetch_state['phase']=='ready'
        assert (await cache.fetch({'name':'tiny.safetensors'}))['cached']
        cache.configure({'max_bytes':0});cache.active_jobs=1
        assert cache.cleanup()['items'] and target.exists()
        cache.active_jobs=0
        assert cache.cleanup()['items']==[] and not target.exists()
        with pytest.raises(CacheError):cache.configure({'entries':[{**entry,'target':'../escape.safetensors'}]})
    asyncio.run(exercise())


def test_p1_3_native_seedvr2_route_converts_scale(services, monkeypatch):
    gateway,_=services
    native=json.loads((FIXTURES/'native_media_nodes.json').read_text(encoding='utf8'))
    graph=native['workflows']['SeedVR2VideoUpscaler'];info=native['object_info']
    # Keep native opaque model sockets connected; GPU weights are not executed here.
    graph['2']['inputs'].update(dit=['3',0],vae=['4',0])
    graph.update({'3':{'class_type':'SeedVR2LoadDiTModel','inputs':{}},'4':{'class_type':'SeedVR2LoadVAEModel','inputs':{}}})
    info.update({name:{'input':{'required':{}}} for name in ['SeedVR2LoadDiTModel','SeedVR2LoadVAEModel']})
    bundle={'format':'koma-workflow/v1','workflow':graph,'sources':{'models':{},'nodes':{}}}
    (gateway.WF_DIR/'native.json').write_text(json.dumps(bundle),encoding='utf8')
    original=httpx.AsyncClient
    def upstream(request):
        if request.url.path=='/object_info':return httpx.Response(200,json=info)
        if request.url.path=='/upload/image':return httpx.Response(200,json={'name':'koma_1_1234abcd.png'})
        return httpx.Response(404)
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:original(transport=httpx.MockTransport(upstream),**kw))
    captured=[]
    async def execute(gateway,graph,*args):
        captured.append(graph)
        out=gateway.OUT_DIR/'koma_2_aaaaaaaa.png';Image.new('RGB',(128,128)).save(out);return out
    import media_runtime
    monkeypatch.setattr(media_runtime,'execute_graph',execute)
    image=io.BytesIO();Image.new('RGB',(64,64)).save(image,format='PNG')
    with TestClient(gateway.app) as client:
        assert client.put('/media/inputs/koma_1_1234abcd.png',headers={**AUTH,'Content-Type':'image/png'},content=image.getvalue()).status_code==200
        response=client.post('/media/generate',headers=AUTH,json={'job_type':'seedvr2','wf':'native','media_type':'image','scale':2,'source_media':{'provider':'colab','name':'koma_1_1234abcd.png'}})
        assert response.status_code==200,response.text
    assert captured[0]['2']['inputs']['resolution']==128
    assert captured[0]['2']['inputs']['color_correction']=='lab'
    assert not {'denoise','tile_size'} & captured[0]['2']['inputs'].keys()


@pytest.mark.parametrize('kind',['video','seedvr2'])
def test_p1_4_runtime_applies_loras(services,monkeypatch,video,kind):
    import copy,media_runtime
    gateway,_=services
    graph=copy.deepcopy(GRAPH);info=copy.deepcopy(INFO)
    graph['7']={'class_type':'LoraLoaderModelOnly','inputs':{'model':['2',0],'lora_name':'moss.safetensors','strength_model':1.}}
    info['LoraLoaderModelOnly']={'input':{'required':{'model':['MODEL',{}],'lora_name':[['moss.safetensors'],{}],'strength_model':['FLOAT',{'min':-4,'max':4}]}}}
    (gateway.WF_DIR/'lora.json').write_text(json.dumps({'format':'koma-workflow/v1','workflow':graph,'sources':{'models':{},'nodes':{}}}),encoding='utf8')
    original=httpx.AsyncClient
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:original(transport=httpx.MockTransport(lambda req:httpx.Response(200,json=info if req.url.path=='/object_info' else {'name':'koma_1_1234abcd.png'})),**kw))
    captured=[]
    async def execute(gateway,graph,*args):
        captured.append(graph)
        out=gateway.OUT_DIR/('koma_2_aaaaaaaa.mp4' if kind=='video' else 'koma_2_aaaaaaaa.png')
        if kind=='video':out.write_bytes(video.read_bytes())
        else:Image.new('RGB',(64,64)).save(out)
        return out
    monkeypatch.setattr(media_runtime,'execute_graph',execute)
    source=gateway.OUT_DIR/'koma_1_1234abcd.png';Image.new('RGB',(32,32)).save(source)
    request={'job_type':kind,'wf':'lora','profile':'wan','width':32,'height':32,'frames':5,'fps':16,'prompt':'go','loras':[{'node_id':'7','lora_name':'moss.safetensors','strength_model':.7}]}
    if kind=='video':request['reference_images']=[{'provider':'colab','name':source.name}]
    else:request.update(media_type='image',scale=2,source_media={'provider':'colab','name':source.name})
    with TestClient(gateway.app) as client:
        response=client.post('/media/generate',headers=AUTH,json=request);assert response.status_code==200,response.text
    assert captured[0]['7']['inputs']['strength_model']==.7
