import {stripSecrets} from './studioUtils.js';
import {H3_INPUTS, textToVideoDefaults} from './videoConfig.js';
const demoSvg=(index=0)=>'<svg xmlns="http://www.w3.org/2000/svg" width="768" height="1024" viewBox="0 0 768 1024"><defs><linearGradient id="sky" x2="0" y2="1"><stop stop-color="'+['#253c49','#6e433e','#46534b'][index%3]+'"/><stop offset="1" stop-color="#cda67c"/></linearGradient></defs><rect width="768" height="1024" fill="url(#sky)"/><circle cx="540" cy="260" r="112" fill="#eac28f" opacity=".8"/><path d="M0 650 170 390 390 690 540 480 768 720V1024H0" fill="#202c30" opacity=".75"/><path d="M0 820 250 640 430 840 768 680V1024H0" fill="#17252b"/><path d="M350 1024 364 565Q382 520 400 565L448 1024" fill="#111b25"/><circle cx="386" cy="520" r="32" fill="#161f28"/><path d="M386 552 327 765 430 765Z" fill="#aa5b43"/><g fill="#ead7b5" font-family="serif"><text x="54" y="82" font-size="22" letter-spacing="6">KOMA / SAMPLE '+(index+1)+'</text><text x="54" y="952" font-size="34">'+['雨后，山间的风','落日与归途','初夏的余光'][index%3]+'</text><text x="54" y="985" font-size="13" letter-spacing="3">OFFLINE STUDIO · LOCAL DEMO</text></g></svg>';
export const demoImageUrl=name=>'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(demoSvg(Number(String(name).match(/\d+/)?.[0] || 0)%3));
export function createDemoState(){return {version:1,settings:{llm:{repo:'demo/local-model',filename:'demo.gguf',sha256:'0'.repeat(64),context_length:4096,gpu_layers:32,mode:'exclusive'},cache:{max_gb:40,low_watermark_gb:30,sources:[]},budgets:{enabled:false,daily_cu:20,session_cu:10,low_remaining_cu:10}},gallery:[0,1,2].map(index=>({provider:'imported',name:'koma_'+(1000+index)+'_'+['aaaaaaaa','bbbbbbbb','cccccccc'][index]+'.png',prompt:['anime landscape, mountain at sunset, red coat, cinematic lighting','soft summer light, solitary traveller','quiet valley, warm rim lighting'][index],width:768,height:1024,size:'768x1024',media_type:'image',project:'离线样片',favorite:index===0,t:Date.now()-index*10000,operation:index?'img2img':'txt2img',...(index?{parent_id:'imported:koma_1000_aaaaaaaa.png'}:{})})),projects:['离线样片'],queue:[],workflows:{names:['示例 · 动漫静帧','示例 · 视频镜头','示例 · SeedVR2'],active:null},forms:{},conversations:[],cards:[{id:'demo-character',name:'红衣旅人',prompt:'a traveller in a red coat, short black hair',negative_prompt:'inconsistent outfit',reference_images:[{provider:'imported',name:'koma_1000_aaaaaaaa.png'}],loras:[]}],nodes:[{id:'demo-node',name:'离线演示节点',provider:'external',enabled:true,vram_gb:40,capabilities:['image','video','llm'],health:{online:true},url:'http://localhost/'}],notifications:[],artists:[],usage:Array.from({length:7},(_,index)=>({id:'usage-'+index,account_id:'demo-account',mode:['image','video','llm','idle'][index%4],consumed:0.8+index*0.17,remaining:96-index,created_at:new Date(Date.now()-(6-index)*86400000).toISOString()})),phase:'ready',llm:{state:'stopped'}};}
export function createDemoFetch({state=createDemoState(),persist=()=>{},videoUrl='',assetUrl=demoImageUrl}={}) {
  const nativeLocalFetch=globalThis.fetch;
  const provider = () => state.provider === 'colab' ? 'colab' : 'kaggle';
  const engineSetup = () => ({
    editable: false, current_provider: provider(), demo: true,
    kaggle: {configured: true}, colab: {configured: true},
    message: '离线演示使用本地样例；连接真实服务器后可配置平台凭据。',
  });
  const status = () => ({
    phase: provider() === 'colab' ? state.colabPhase || 'ready' : state.phase,
    runtime_provider: provider(), gpu_name: '离线演示 · 40 GB', single_panel_switch: true,
    queue_depth: state.queue.filter(item => item.status === 'queued').length,
  });
  const json=(value,status=200)=>new Response(JSON.stringify(value),{status,headers:{'content-type':'application/json','cache-control':'no-store'}}),save=()=>persist(stripSecrets(state)),id=()=>Date.now().toString(36)+Math.random().toString(16).slice(2,8);
  const asset=(video=false)=>{const name='koma_'+Date.now()+'_'+Math.random().toString(16).slice(2,10).padEnd(8,'0')+(video?'.webm':'.png');const item={provider:'imported',name,media_type:video?'video':'image',mime_type:video?'video/webm':'image/svg+xml',width:768,height:1024,size:'768x1024',t:Date.now(),project:'离线样片',...(video?{duration_sec:1,fps:12,frame_count:12,poster_name:state.gallery[0]?.name}:{})};state.gallery.unshift(item);return item;};
  return async function demoFetch(input,options={}) {
    if (/^(data:|blob:)/.test(typeof input==='string'?input:input.url)) return nativeLocalFetch(input,options);
    if(options.signal?.aborted)throw new DOMException('已取消','AbortError');const url=new URL(typeof input==='string'?input:input.url,'https://demo.local/'),path=url.pathname.replace(/^.*?(?=\/api\/|\/files\/)/,''),method=options.method || 'GET';let body={};try{body=typeof options.body==='string'?JSON.parse(options.body):{};}catch{}
    if(path.startsWith('/files/')||/\/thumbnail$|\/preview$/.test(path)){const name=decodeURIComponent(path.split('/').filter(Boolean).find(part=>/^koma_/.test(part)) || '');return new Response(demoSvg(Number(name.match(/\d+/)?.[0])%3),{headers:{'content-type':'image/svg+xml'}});}
    if (path === '/api/status') return json(status());
    if (path === '/api/power') {
      const phase = body.action === 'on' ? 'ready' : 'off';
      if (provider() === 'colab') state.colabPhase = phase;
      else state.phase = phase;
      state.runtimeTimes ??= {};
      state.runtimeTimes[provider()] = phase === 'ready'
        ? {boot_at: Date.now() / 1000, confirmed: false}
        : {...state.runtimeTimes[provider()], confirmed_at: Date.now() / 1000, confirmed: true};
      save();
      return json({ok: true, phase, msg: phase === 'off' ? '离线演示已模拟释放 GPU' : '离线演示节点已就绪'});
    }
    if (path === '/api/power-settings') {
      if (method === 'POST') { state.policy = body; save(); }
      return json({runtime_provider: provider(), phase: status().phase, ...state.runtimeTimes?.[provider()],
        settings: {auto_start: true, idle_minutes: 30, startup_minutes: 20, max_runtime_minutes: 120, ...state.policy}});
    }
    if(path==='/api/recent-results')return json({available:true,items:[]});
    if (path === '/api/engine-setup/provider' && method === 'POST') {
      if (!['kaggle', 'colab'].includes(body.provider)) return json({error: '演示仅支持 Kaggle 和 Colab 切换'}, 400);
      state.provider = body.provider;
      save();
      return json({ok: true, status: status(), setup: engineSetup()});
    }
    if(path==='/api/engine-setup'||path.startsWith('/api/engine-setup/'))return json(engineSetup());
    if(path==='/api/artist-library'){if(method==='PUT')state.artists=body.entries || [];save();return json({entries:state.artists,revision:1});}
    if(path==='/api/prompt-library')return json({groups:[],categories:[],entries:[]});
    if(path.startsWith('/api/cloud-gallery'))return json({enabled:false,configured:false,message:'离线模式不会上传到云端图库'});
    if(path==='/api/gallery/projects'){if(method==='POST'){state.projects.push(body.name);save();}return json({projects:state.projects});}
    if(path.startsWith('/api/gallery/projects/')){const name=decodeURIComponent(path.split('/').pop());state.projects=state.projects.filter(item=>item!==name);if(method!=='DELETE')state.projects.push(body.name);save();return json({ok:true,projects:state.projects});}
    if (path.startsWith('/api/gallery/') && path.endsWith('/cached')) {
      const [, , , source, name] = path.split('/');
      return json({cached: provider() === source && state.gallery.some(item =>
        item.provider === source && item.name === name && item.media_type === 'image')});
    }
    if(path==='/api/gallery/import'||path==='/api/gallery/media'){const item=asset(path.endsWith('media'));save();return json({ok:true,item,items:[item]});}
    if(path==='/api/gallery/batch'){const targets=body.items || [];for(const target of targets){const item=state.gallery.find(entry=>entry.name===target.name);if(item){if(body.action==='delete')state.gallery=state.gallery.filter(entry=>entry!==item);else if(body.action==='move')item.project=body.project || '';else if(body.action==='tag')item.tags=body.tags || [];else if(body.action==='favorite')item.favorite=body.favorite!==false;}}save();return json({ok:true});}
    if(path==='/api/gallery'){if(method==='POST'){const found=state.gallery.find(item=>item.name===body.name);if(found)Object.assign(found,body);else state.gallery.unshift(body);save();return json({ok:true,item:found || body});}return json({items:state.gallery,projects:state.projects,total:state.gallery.length});}
    if(path.startsWith('/api/gallery/')){const name=decodeURIComponent(path.split('/').find(part=>/^koma_/.test(part)) || '');const item=state.gallery.find(entry=>entry.name===name);if(method==='DELETE')state.gallery=state.gallery.filter(entry=>entry!==item);else if(item)Object.assign(item,body);save();return json({ok:true,item});}
    if (path === '/api/queue') {
      if (method === 'POST') {
        for (const entry of body.items || []) state.queue.unshift({
          id: id(), provider: provider(), title: entry.title, snapshot: entry.snapshot,
          status: 'queued', createdAt: Date.now(), progress: null,
        });
      }
      const now = Date.now();
      for (const job of state.queue) {
        if (['queued', 'running'].includes(job.status) && now - job.createdAt > 1800) {
          const s = job.snapshot;
          const result = asset(s.job_type === 'video' || s.media_type === 'video');
          Object.assign(result, {
            provider: job.provider || provider(), node_id: s.route_requirements?.node_id || 'primary',
            prompt: s.prompt, basePrompt: s.basePrompt, neg: s.negative_prompt,
            seed: String(s.seed === '' || s.seed == null ? now : s.seed),
            steps: s.steps, wf: s.wf, parent_id: s.parent_id, operation: s.operation || 'txt2img',
            ...(s.width && s.height ? {width: s.width, height: s.height, size: s.width + 'x' + s.height} : {}),
          });
          job.status = 'done';
          job.completed_at = now;
          job.result = result;
        } else if (job.status === 'queued') job.status = 'running';
      }
      save();
      return json({items: state.queue, concurrency: state.concurrency || 1, max_concurrency: 2, durable: true});
    }
    if (path === '/api/queue/settings') {
      state.concurrency = body.concurrency;
      save();
      return json({concurrency: state.concurrency, max_concurrency: 2});
    }
    if (path === '/api/workflows/credentials') {
      const configured = state.downloadAccess || {huggingface: false, civitai: false, github: false};
      if (method === 'PUT') {
        for (const key of Object.keys(configured)) {
          if (key in body) configured[key] = Boolean(body[key]);
        }
        state.downloadAccess = configured;
        save();
      }
      return json({configured});
    }
    if(path==='/api/queue/clear'){state.queue=state.queue.filter(job=>['queued','running'].includes(job.status));save();return json({ok:true});}
    if(path.startsWith('/api/queue/')){const [,jobId,action]=path.slice('/api/'.length).split('/');const job=state.queue.find(entry=>entry.id===jobId);if(job){if(method==='DELETE')state.queue=state.queue.filter(entry=>entry!==job);else if(action==='cancel')job.status='cancelled';else if(action==='retry'){job.status='queued';job.createdAt=Date.now();}}save();return json({ok:true});}
    if(path==='/api/workflows')return json({...state.workflows,online:true,runtime_verified:true,sync_state:state.workflows.active?'active':'builtin'});
    if(path==='/api/workflows/check')return json({report:{name:body.name,ready:true,ok:true,nodes:8,dependencies:[],node_dependencies:[],loras:[],missing:[],mode:'api'}});
    if(path==='/api/workflows/use'){state.workflows.active=body.name;save();return json({ok:true});}
    if(path==='/api/workflows/off'){state.workflows.active=null;save();return json({ok:true});}
    if(path.startsWith('/api/workflows')){if(method==='POST'&&body.name&&!state.workflows.names.includes(body.name))state.workflows.names.push(body.name);save();return json({ok:true,report:{ready:true,dependencies:[],node_dependencies:[]}});}
    if(path==='/api/video/capabilities'){
      const bind=keys=>Object.fromEntries(keys.map((key,index)=>[key,{node_id:String(index+1),input:key}]));
      const bindings=bind(['prompt','negative_prompt','width','height','frames','fps','seed','steps','cfg_scale','reference_images','source_media','tail_images','end_image','motion_strength','scale','target_short_edge','denoise','color_correction','tile_size','batch_size']);
      const workflows=state.workflows.names.slice(1).map((name,index)=>({name,job_types:[index?'seedvr2':'video'],profiles:['minimax-h3','wan','ltx-video'],modes:['ref2v','storyboard','continuation'],bindings,parameters:Object.keys(bindings),ready:true}));
      workflows.push({name:'示例 · MiniMax H3',job_types:['video'],profiles:['minimax-h3'],modes:['t2v'],bindings:bind(H3_INPUTS),parameters:H3_INPUTS,defaults:textToVideoDefaults(),ready:true});
      return json({available:true,ffmpeg:true,ffprobe:true,media_workflows:workflows});
    }
    if(path==='/api/video/extract-frames'||path==='/api/video/stitch'){const item=asset(path.endsWith('stitch'));item.parent_id=body.source_media?body.source_media.provider+':'+body.source_media.name:undefined;item.operation=path.endsWith('stitch')?'stitch':'extract';save();return json({ok:true,items:[item]});}
    if (path === '/api/studio/settings' || path === '/api/studio/cache/config') {
      if (method === 'PUT') {
        for (const [group, updates] of Object.entries(body.settings || body)) {
          if (['cache', 'budgets', 'llm'].includes(group)) Object.assign(state.settings[group], updates);
        }
        save();
      }
      return json({ok: true, settings: state.settings});
    }
    if(path==='/api/studio/chat'){const hasImage=(body.messages || []).some(msg=>Array.isArray(msg.content)&&msg.content.some(part=>part?.type==='image_url'));const text=hasImage?'### 分镜 1：画面解析\n正向：anime illustration matching uploaded reference image, vibrant lighting, detailed outfit\n负向：blurry, lowres\n\n已接收到你的参考图片（离线演示模式由本地脚本模拟响应；连接真实视觉模型后可精准识别画面）。':'### 分镜 1：雨后山谷\n正向：anime landscape, a traveller in a red coat, misty mountains, slow camera push, cinematic lighting\n负向：blurry, lowres\n\n### 分镜 2：远山的光\n正向：same traveller, warm rim light, wide shot, gentle wind\n负向：inconsistent outfit\n\n离线演示使用本地脚本回复；连接真实模型后可自由对话。';const encoder=new TextEncoder();return new Response(new ReadableStream({start(controller){for(const chunk of text.match(/.{1,16}|\n/g) || [])controller.enqueue(encoder.encode('data: '+JSON.stringify({choices:[{delta:{content:chunk}}]})+'\n\n'));controller.enqueue(encoder.encode('data: [DONE]\n\n'));controller.close();}}),{headers:{'content-type':'text/event-stream'}});}
    if(path.startsWith('/api/studio/llm/')){if(path.endsWith('/start'))state.llm={state:'running',running:true};if(path.endsWith('/stop'))state.llm={state:'stopped',running:false};save();return json(state.llm);}
    if(path.startsWith('/api/studio/cache/'))return json({ok:true,used_gb:2.4,items:[],message:'离线演示缓存状态'});
    if (path === '/api/studio/probe') return json({
      ok: true, probed_at: Date.now(), nodes: state.nodes,
      primary: {id: 'primary', is_primary: true, provider: provider(), name: '主引擎 · 离线演示',
        enabled: true, phase: status().phase, health: {online: status().phase === 'ready', latency_ms: 12}},
    });
    if (path.startsWith('/api/studio/usage')) return json({
      items: state.usage,
      summary: {consumed: state.usage.reduce((sum, item) => sum + item.consumed, 0), remaining: 90,
        burn_rate: 1.2, by_mode: {image: 3.2, video: 4.1, llm: 1.4, idle: 0.5}, by_account: {'demo-account': 9.2}},
      project_usage: {
        rows: [{project: '离线样片', jobs: 2, inference_ms: 92000, download_bytes: 1820000000, inference_cost: null}],
        idle_ms: 60000, idle_cu: 0.5, budget_enabled: Boolean(state.settings.budgets.enabled),
      },
    });
    if(path==='/api/studio/workflow-form'){const wf=body.wf || url.searchParams.get('wf'),form=state.forms[wf] || {wf,fields:[{key:'6.text',node_id:'6',input:'text',label:'画面提示词',group:'CLIP Text Encode',type:'text',value:'anime landscape, cinematic light'},{key:'3.steps',node_id:'3',input:'steps',label:'采样步数',group:'KSampler',type:'number',min:1,max:150,value:8},{key:'3.cfg',node_id:'3',input:'cfg',label:'CFG',group:'KSampler',type:'number',min:0,max:30,step:0.1,value:1}],values:{},locked:[],hidden:[]};if(method==='POST')Object.assign(form,body);state.forms[wf]=form;save();return json(form);}
    if(path==='/api/studio/lineage')return json({items:state.gallery,edges:state.gallery.filter(item=>item.parent_id).map(item=>({id:item.provider+':'+item.name,parent_id:item.parent_id,operation:item.operation}))});
    if(path==='/api/colab-accounts')return json({accounts:[{id:'demo-account',label:'离线演示账户',email:'demo@example.invalid'}],active_id:'demo-account'});
    if(path==='/api/studio/backup/archive'){const {unzipSync,strFromU8}=await import('fflate');const files=unzipSync(new Uint8Array(await options.body.arrayBuffer()),{filter:file=>file.name==='manifest.json'&&file.originalSize<10*1024*1024});if(!files['manifest.json'])return json({error:'离线样例备份缺少清单'},400);const manifest=JSON.parse(strFromU8(files['manifest.json']));if(!manifest.demo)return json({error:'离线模式只导入离线演示备份'},400);Object.assign(state,stripSecrets(manifest.snapshot));save();return json({ok:true});}
    if(path==='/api/studio/backup'){if(method==='POST'){Object.assign(state,stripSecrets(body.snapshot || body));save();return json({ok:true});}if(url.searchParams.get('format')==='zip'){const {zipSync,strToU8}=await import('fflate'),files={'manifest.json':strToU8(JSON.stringify({demo:true,version:1,snapshot:stripSecrets(state)}))};for(const item of state.gallery){if(item.media_type==='video'&&videoUrl)files['media/'+item.name]=new Uint8Array(await(await nativeLocalFetch(videoUrl)).arrayBuffer());else files['media/'+item.name+'.svg']=strToU8(demoSvg(Number(item.name.match(/\d+/)?.[0])%3));}return new Response(zipSync(files,{level:0}),{headers:{'content-type':'application/zip'}});}return json(stripSecrets({...state,version:1}));}
    const nodeAction=/^\/api\/studio\/nodes\/([^/]+)\/(power|status)$/.exec(path);if(nodeAction){const item=state.nodes.find(node=>node.id===decodeURIComponent(nodeAction[1]));if(!item)return json({error:'节点不存在'},404);if(method==='POST')item.runtime_phase=body.action==='on'?'ready':'off';save();return json({item,status:{phase:item.runtime_phase || 'off',confirmed:item.runtime_phase==='off'}});}
    const collection=/^\/api\/studio\/(conversations|cards|nodes|notifications)(?:\/([^/]+))?(?:\/(health|test|route))?$/.exec(path);
    if(collection){let [,kind,key,action]=collection;key=key?decodeURIComponent(key):'';if(key==='route'){action='route';key='';}const items=state[kind] || (state[kind]=[]),item=items.find(entry=>entry.id===key);if(action==='route')return items.some(entry=>entry.enabled)?json({item:items.find(entry=>entry.enabled)}):json({error:'没有匹配节点'},409);if(action==='health')return json({item,health:{online:true,message:'离线样例节点健康'}});if(action==='test')return json({ok:true,message:'离线演示已记录测试推送'});if(method==='GET')return key?item?json({item}):json({error:'记录不存在'},404):json({items});if(method==='DELETE'){state[kind]=items.filter(entry=>entry!==item);save();return json({ok:true});}const next=stripSecrets({...body,id:item?.id || id(),updated_at:new Date().toISOString()});if(item)Object.assign(item,next);else items.unshift(next);save();return json({item:item || next});}
    return json({ok:true,available:false,items:[],message:'此操作在离线演示中使用本地样例'});
  };
}
async function createSampleVideo(){if(typeof MediaRecorder==='undefined'||typeof document==='undefined')return '';try{const canvas=document.createElement('canvas');canvas.width=384;canvas.height=512;const context=canvas.getContext('2d'),stream=canvas.captureStream(12),recorder=new MediaRecorder(stream,{mimeType:MediaRecorder.isTypeSupported('video/webm;codecs=vp8')?'video/webm;codecs=vp8':'video/webm'}),chunks=[];return await new Promise(resolve=>{recorder.ondataavailable=event=>chunks.push(event.data);recorder.onstop=()=>{stream.getTracks().forEach(track=>track.stop());resolve(URL.createObjectURL(new Blob(chunks,{type:'video/webm'})));};recorder.start();let frame=0;const draw=()=>{context.fillStyle='#243c47';context.fillRect(0,0,384,512);context.fillStyle='#dbb584';context.beginPath();context.arc(240+frame*2,150,58,0,Math.PI*2);context.fill();context.fillStyle='#15252e';context.beginPath();context.moveTo(0,400);context.lineTo(100,240);context.lineTo(250,410);context.lineTo(384,300);context.lineTo(384,512);context.lineTo(0,512);context.fill();context.fillStyle='#e6d1ae';context.font='16px serif';context.fillText('KOMA · OFFLINE MOTION',28,470);if(++frame<12)setTimeout(draw,80);else setTimeout(()=>recorder.stop(),80);};draw();});}catch{return '';}}
export async function installDemoMock(){globalThis.KOMA_DEMO_MODE=true;globalThis.KOMA_DEMO_IMAGE=demoImageUrl;let state;try{state=JSON.parse(localStorage.getItem('koma.demo.v1') || 'null');}catch{}if(!state?.version)state=createDemoState();globalThis.KOMA_DEMO_VIDEO=await createSampleVideo();if(globalThis.KOMA_DEMO_VIDEO&&!state.gallery.some(item=>item.media_type==='video'))state.gallery.push({provider:'imported',name:'koma_1003_dddddddd.webm',media_type:'video',mime_type:'video/webm',poster_name:state.gallery[0]?.name,duration_sec:1,fps:12,frame_count:12,parent_id:'imported:koma_1000_aaaaaaaa.png',operation:'ref2v',project:'离线样片',t:Date.now()});globalThis.fetch=createDemoFetch({state,videoUrl:globalThis.KOMA_DEMO_VIDEO,persist:value=>{try{localStorage.setItem('koma.demo.v1',JSON.stringify(value));}catch{}}});}
