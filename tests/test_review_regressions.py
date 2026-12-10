"""Minimal reproductions from the independent review; no external services."""
import asyncio
import copy
import json
from pathlib import Path

import httpx
import pytest

from test_regressions import services  # noqa: F401
from workflow_forms import describe_form
from fastapi.testclient import TestClient

@pytest.mark.parametrize('klass,semantic,input_name', [('SeedVR2VideoUpscaler','reference_images','image'),('WanFirstLastFrameToVideo','end_image','end_image'),('LTXVAddGuide','tail_images','image')])
def test_p1_3_native_image_sockets(klass,semantic,input_name):
    from media_runtime import infer_bindings,patch_graph
    fixture=json.loads((Path(__file__).parent/'fixtures/native_media_nodes.json').read_text(encoding='utf-8'))
    graph,info=fixture['workflows'][klass],fixture['object_info']
    bindings=infer_bindings(graph,info)
    assert {'node_id':'2','input':input_name} in bindings[semantic]
    patched=patch_graph(graph,info,bindings,{semantic:['new.png']})
    assert patched['2']['inputs'][input_name]!=['1',0]

def test_p1_3_optional_seed_controls_and_tail_default():
    from panel.queue_store import validate_snapshot
    base={'job_type':'seedvr2','wf':'native','media_type':'image','source_media':{'provider':'colab','name':'koma_1_aaaaaaaa.png'},'scale':2}
    result=validate_snapshot(base)
    assert not {'denoise','color_correction','tile_size','batch_size'} & result.keys()
    for color in ['lab','wavelet_adaptive','hsv','none']:
        assert validate_snapshot({**base,'color_correction':color})['color_correction']==color
    result=validate_snapshot({'job_type':'video','wf':'native','prompt':'go','profile':'minimax-h3','width':512,'height':512,'frames':124,'fps':24,'mode':'continuation','source_media':{'provider':'colab','name':'koma_1_aaaaaaaa.mp4'}})
    assert result.get('overlap_frames') is None

def test_p1_2_exclusive_health_and_llm_only_idle_shutdown(services, monkeypatch):
    gateway, _ = services
    manager=gateway.LLM_MANAGER
    monkeypatch.setattr(manager,'phase','ready')
    monkeypatch.setattr(manager,'config',{**manager.config,'mode':'exclusive'})
    monkeypatch.setattr(manager,'active_chats',2)
    async def ready(): return True
    async def unavailable(): return None
    monkeypatch.setattr(gateway,'comfy_ready',ready)
    async def gpu_info(): return {}
    monkeypatch.setattr(gateway,'_comfy_gpu_info',gpu_info)
    client=TestClient(gateway.app);client.headers['Authorization']='Bearer '+gateway.API_KEY
    health=client.get('/health').json()
    assert health['comfy_ready'] is False and health['capabilities']==['llm']
    monkeypatch.setenv('KOMA_LLM_ONLY','1')
    monkeypatch.setattr(gateway,'comfy_queue_size',unavailable)
    activity=client.get('/activity').json()
    assert activity['llm']['active_chats']==2 and activity['llm']['mode']=='exclusive'
    assert activity['pending']>=2
    assert client.post('/shutdown-if-idle',json={'idle_seconds':1}).status_code==409
    monkeypatch.setattr(manager,'active_chats',0)
    monkeypatch.setattr(gateway.ACTIVITY,'ready',True)
    monkeypatch.setattr(gateway.ACTIVITY,'last',gateway.ACTIVITY.clock()-100)
    stopped=[];monkeypatch.setattr(gateway,'write_stop_file',lambda:stopped.append(True))
    assert client.get('/activity').json()['ready'] is True
    assert client.post('/shutdown-if-idle',json={'idle_seconds':1}).status_code==200
    assert stopped==[True]


def test_p0_3_placeholder_fields_are_not_form_defaults():
    bundle = {'workflow': {'7': {'class_type': 'KSampler', 'inputs': {'seed': '%seed%'}}}}
    info = {'KSampler': {'input': {'required': {'seed': ['INT', {'min': 0}]}}}}
    assert describe_form(bundle, info)['values'] == {}


@pytest.mark.parametrize('placeholder', [False, True])
def test_p0_3_generation_overrides_precede_prompt_seed_and_lora(services, monkeypatch, placeholder):
    gateway, _ = services
    graph = {'1': {'class_type': 'CLIPTextEncode', 'inputs': {'text': 'default'}},
             '2': {'class_type': 'KSampler', 'inputs': {'seed': 1, 'positive':['1',0], 'model':['3',0]}},
             '3': {'class_type': 'LoraLoader', 'inputs': {'lora_name': 'old.safetensors', 'strength_model': 1., 'strength_clip': 1.}}}
    info = {node['class_type']: {'input': {'required': {key: ['INT' if type(value) is int else 'FLOAT' if type(value) is float else 'STRING', {}] for key, value in node['inputs'].items() if not isinstance(value,list)}}} for node in graph.values()}
    if placeholder:
        graph['2']['inputs']['seed'] = '%seed%'
        graph['1']['inputs']['text'] = '%prompt%'
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=info))))
    captured = []
    async def run(wf, *args, **kwargs): captured.append(copy.deepcopy(wf)); return b'png'
    monkeypatch.setattr(gateway, '_run_once', run)
    asyncio.run(gateway.generate('user prompt', '', 512, 512, 20, 7, 123,
        workflow_bundle={'format':'koma-workflow/v1','workflow': graph}, workflow_values={'3.strength_model': .2} if placeholder else {'1.text': 'default', '2.seed': 1, '3.strength_model': .2},
        loras=[{'node_id':'3','lora_name': 'new.safetensors', 'strength_model': .8}]))
    assert captured[0]['1']['inputs']['text'] == 'user prompt'
    assert captured[0]['2']['inputs']['seed'] == 123
    assert captured[0]['3']['inputs']['strength_model'] == .8


@pytest.mark.parametrize('kind',['video','seedvr2'])
def test_p1_4_media_loras_are_validated(kind):
    from panel.queue_store import validate_snapshot,QueueError
    base={'job_type':'seedvr2','wf':'native','media_type':'image','scale':2,'source_media':{'provider':'colab','name':'koma_1_aaaaaaaa.png'}} if kind=='seedvr2' else {'job_type':'video','wf':'native','prompt':'go','profile':'wan','width':512,'height':512,'frames':5,'fps':16,'reference_images':[{'provider':'colab','name':'koma_1_aaaaaaaa.png'}]}
    lora={'node_id':'7','lora_name':'characters/moss.safetensors','strength_model':.7,'enabled':True}
    assert validate_snapshot({**base,'loras':[lora]})['loras']==[lora]
    for patch in [{'lora_name':'../secret'},{'strength_model':float('nan')},{'strength_model':5},{'enabled':'yes'}]:
        with pytest.raises(QueueError):validate_snapshot({**base,'loras':[{**lora,**patch}]})
