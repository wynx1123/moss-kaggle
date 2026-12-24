import test from 'node:test';
import assert from 'node:assert/strict';
import {buildUserMessageContent,creativePrompt,isMmprojFilename,markdownBlocks,messageImages,messageText,normalizeWorkflowForm,parseSSEEvent,qwenChatOptions,streamChat,stripSecrets,validateServerUrl,workflowFormWarning} from './studioUtils.js';
import {createDemoFetch,createDemoState,demoImageUrl} from './demoMock.js';
test('SSE consumes split UTF-8 chunks, CRLF blocks, heartbeats and DONE',async()=>{
  const encoder=new TextEncoder(),bytes=encoder.encode(': heartbeat\r\n\r\ndata: {"choices":[{"delta":{"content":"山间"}}]}\r\n\r\ndata: {"choices":[{"delta":{"content":"的风"}}]}\n\ndata: [DONE]\n\n'),chunks=[];
  const response=new Response(new ReadableStream({start(controller){for(let i=0;i<bytes.length;i+=3)controller.enqueue(bytes.slice(i,i+3));controller.close();}}),{headers:{'content-type':'text/event-stream'}});
  let request;const text=await streamChat({conversation_id:'one',messages:[]},{fetcher:async(...args)=>{request=args;return response;},onText:chunk=>chunks.push(chunk)});
  assert.equal(text,'山间的风');assert.deepEqual(chunks,['山间','的风']);assert.equal(request[1].credentials,'same-origin');assert.equal(JSON.parse(request[1].body).stream,true);
  assert.equal(parseSSEEvent(': heartbeat'),null);assert.throws(()=>parseSSEEvent('data: {"error":{"message":"offline"}}'),/offline/);
});
test('chat propagates HTTP errors and permits nonstream compatible responses',async()=>{
  await assert.rejects(()=>streamChat({}, {fetcher:async()=>new Response(JSON.stringify({error:'GPU 离线'}),{status:503,headers:{'content-type':'application/json'}})}),/GPU 离线/);
  assert.equal(await streamChat({}, {fetcher:async()=>new Response(JSON.stringify({choices:[{message:{content:'hello'}}]}),{headers:{'content-type':'application/json'}})}),'hello');
  await assert.rejects(()=>streamChat({}, {fetcher:async()=>new Response('data: {"choices":[{"delta":{"content":"partial"}}]}\n\n',{headers:{'content-type':'text/event-stream'}})}),/提前结束/);
});
test('Markdown keeps raw HTML inert and preserves fenced code',()=>{
  const fence=String.fromCharCode(96).repeat(3),blocks=markdownBlocks('### 镜头\n<script>alert(1)</script>\n'+fence+'js\nconst value = 1;\n'+fence);assert.deepEqual(blocks[0],{type:'heading',level:3,text:'镜头'});assert.equal(blocks[1].type,'text');assert.equal(blocks[1].text,'<script>alert(1)</script>');assert.equal(blocks[2].type,'code');assert.equal(blocks[2].language,'js');assert.equal(blocks[2].text,'const value = 1;');
});
test('creative actions extract first shot prompts instead of sending Markdown headings to the GPU',()=>{assert.deepEqual(creativePrompt('### 分镜 1\n正向：red coat, mountains\n负向：blur\n\n### 分镜 2\n正向：wide shot'),{prompt:'red coat, mountains',negative_prompt:'blur'});});
test('dynamic workflow controls normalize GPU groups and saved values',()=>{
  const form=normalizeWorkflowForm({form:{groups:[{title:'Sampler',fields:[{id:'3.steps',value:8,type:'number',locked:true},{id:'3.seed',value:42,hidden:true}]}],values:{'3.steps':16}}});assert.equal(form.fields[0].key,'3.steps');assert.equal(form.fields[0].group,'Sampler');assert.equal(form.values['3.steps'],16);assert.deepEqual(form.locked,['3.steps']);assert.deepEqual(form.hidden,['3.seed']);
});

test('P0-3 untouched workflow forms submit only explicit overrides',()=>{
  const form=normalizeWorkflowForm({groups:[{fields:[{id:'1.seed',value:42},{id:'2.text',value:'default'}]}],overrides:{'2.text':'edited'}});
  assert.deepEqual(form.values,{'2.text':'edited'});
  assert.equal(form.fields[0].value,42);
});
test('server list rejects credentialed, active and query-bearing URLs',()=>{
  assert.equal(validateServerUrl('https://studio.example/path'),'https://studio.example/path/');for(const raw of ['javascript:alert(1)','file:///etc/passwd','https://user:secret@example.com/','https://example.com/?token=x','https://example.com/#secret'])assert.throws(()=>validateServerUrl(raw));
});
test('snapshots recursively strip credentials while retaining creative metadata',()=>{
  const clean=stripSecrets({name:'test',settings:{api_key:'secret',repo:'owner/model'},items:[{password:'pw',prompt:'a girl',oauth:{refresh_token:'private'}}]});assert.deepEqual(clean,{name:'test',settings:{repo:'owner/model'},items:[{prompt:'a girl'}]});
});
test('offline Demo API persists CRUD, workflow settings and local chat without network fallback',async()=>{
  const state=createDemoState(),saved=[],fetcher=createDemoFetch({state,persist:value=>saved.push(value)}),call=async(path,method='GET',body)=>{const response=await fetcher(path,{method,...(body?{body:JSON.stringify(body)}:{})});assert.equal(response.ok,true);return response.json();};
  const created=(await call('api/studio/conversations','POST',{title:'new',messages:[]})).item;assert.ok(created.id);await call('api/studio/conversations/'+created.id,'PUT',{title:'renamed',messages:[{role:'user',content:'hi'}]});assert.equal((await call('api/studio/conversations/'+created.id)).item.title,'renamed');assert.match(await streamChat({conversation_id:created.id,messages:[]},{fetcher}),/分镜 1/);
  await call('api/studio/cards','POST',{name:'hero',api_key:'never persisted',prompt:'red coat'});assert.equal(saved.at(-1).cards.some(item=>item.api_key),false);
  const form=await call('api/studio/workflow-form?wf=demo');assert.ok(form.fields.length);await call('api/studio/workflow-form','POST',{wf:'demo',values:{'3.steps':20},locked:['3.steps'],hidden:[]});assert.equal((await call('api/studio/workflow-form?wf=demo')).values['3.steps'],20);
  await call('api/queue','POST',{items:[{title:'test',snapshot:{prompt:'scene'}}]});assert.equal((await call('api/queue')).items.length,1);state.queue[0].createdAt-=2000;assert.equal((await call('api/queue')).items[0].status,'done');assert.equal((await call('api/gallery')).items.length,4);
  assert.match(demoImageUrl('koma_1000_aaaaaaaa.png'),/^data:image\/svg\+xml/);await call('api/studio/conversations/'+created.id,'DELETE');assert.equal((await call('api/studio/conversations')).items.length,0);assert.equal((await call('api/unknown-demo-operation')).available,false);
  assert.match(await (await fetcher(demoImageUrl('sample'))).text(),/<svg/);
});


test('workflow form marks offline validation while keeping verified forms clear',()=>{
  assert.match(workflowFormWarning(normalizeWorkflowForm({form:{verified:false,groups:[]}})),/尚未连接 GPU/);
  assert.equal(workflowFormWarning({offline:true,warning:'离线仅检查基础类型'}),'离线仅检查基础类型');
  assert.equal(workflowFormWarning({verified:true,fields:[]}), '');
});

test('multimodal chat helpers extract text, images and recognize mmproj GGUF files',async()=>{
  const img='data:image/png;base64,iVBORw0KGgo=';
  assert.equal(buildUserMessageContent('  hello  ',[]),'hello');
  const parts=buildUserMessageContent('分析构图',[img]);
  assert.deepEqual(parts,[{type:'image_url',image_url:{url:img}},{type:'text',text:'分析构图'}]);
  assert.equal(messageText(parts),'分析构图');
  assert.deepEqual(messageImages(parts),[img]);
  assert.deepEqual(buildUserMessageContent('',[img]),[{type:'image_url',image_url:{url:img}}]);
  assert.equal(isMmprojFilename('mmproj-Qwen4-35B-A3B-f16.gguf'),true);
  assert.equal(isMmprojFilename('sub/mmproj-model-bf16.gguf'),true);
  assert.equal(isMmprojFilename('Qwen4-35B-A3B-Q3_K_M.gguf'),false);
  const fetcher=createDemoFetch();
  const reply=await streamChat({messages:[{role:'user',content:parts}]},{fetcher});
  assert.match(reply,/参考图片/);
});

const primaryQ5 = {phase:'ready', llm_ready:true, loaded_llm:'qwen3.5-35b-a3b-uncensored-q5'};
const pooledQ6 = {id:'gpu1', health:{online:true, loaded_llm:'qwen3.5-35b-a3b-uncensored-q6'}};

test('Qwen fast mode is default and deep mode forwards a boolean on the selected route', async () => {
  const ctx = {status:primaryQ5, nodes:[]};
  assert.deepEqual(qwenChatOptions(ctx), {enable_thinking:false});
  assert.deepEqual(qwenChatOptions({...ctx, nodeId:'primary', nodes:[pooledQ6], thinking:true}), {enable_thinking:true});
  assert.deepEqual(qwenChatOptions({nodes:[pooledQ6], model:pooledQ6.health.loaded_llm}), {enable_thinking:false});
  const nodes = [pooledQ6, {id:'other'}];
  for (const thinking of [false,true]) {
    const options = qwenChatOptions({nodes, nodeId:'gpu1', thinking});
    let request;
    await streamChat({messages:[],chat_template_kwargs:options}, {fetcher:async (_, init)=>{
      request=JSON.parse(init.body);
      return new Response(JSON.stringify({content:'ok'}));
    }});
    assert.deepEqual(request.chat_template_kwargs, {enable_thinking:thinking});
    assert.equal(request.stream,true);
  }
});

test('unknown routes, external APIs, other models and offline nodes keep existing defaults', () => {
  for (const override of [
    {external:{model:'third-party'}}, {model:'another-model'}, {nodes:undefined},
    {status:{...primaryQ5,llm_ready:false}}, {status:{...primaryQ5,phase:'off'}},
    {status:{...primaryQ5,loaded_llm:'qwen3.5-4b-vision'}}, {nodeId:'missing'},
    {nodes:[pooledQ6,{id:'other'}]}, {nodes:[{id:'gpu1',health:{...pooledQ6.health,online:false}}]},
    {nodes:[pooledQ6],model:primaryQ5.loaded_llm},
  ]) {
    const options=qwenChatOptions({status:primaryQ5,nodes:[],...override});
    assert.equal(JSON.stringify({chat_template_kwargs:options}), '{}');
  }
});
