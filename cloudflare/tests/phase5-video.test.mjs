import assert from 'node:assert/strict';
import test from 'node:test';
import { readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import { Miniflare, convertV4MiniflareOptions } from 'miniflare';
import { makeSessionToken } from '../src/standalone/auth.js';
import { validateSnapshot } from '../src/standalone/queue.js';
import { metadata } from '../src/standalone/storage.js';
import { validateVideoRequest } from '../../web/src/videoUtils.js';
import { RuntimeController } from '../src/standalone/runtime-core.js';
import { cacheVideoStream, MAX_VIDEO_BYTES } from '../src/standalone/media-storage.js';

const origin = 'https://video-preflight.test';
const bindings = {
  KOMA_SECRET: 'phase5-fixture-session-secret',
  KOMA_API_KEY: 'phase5-fixture-api-key',
};
let bundledRouter;

async function createWorker(t, { storage = false, outbound } = {}) {
  if (!bundledRouter) {
    bundledRouter = (await build({
      entryPoints: [fileURLToPath(new URL('../src/standalone/router.js', import.meta.url))],
      bundle: true,
      write: false,
      format: 'esm',
      platform: 'browser',
      target: 'es2022',
      external: ['cloudflare:workers'],
    })).outputFiles[0].text;
  }
  let outboundCalls = 0;
  const mf = new Miniflare(convertV4MiniflareOptions({
    name: 'koma-phase5-preflight',
    modules: true,
    script: bundledRouter,
    compatibilityDate: '2026-11-17',
    bindings,
    ...(storage ? { d1Databases: ['KOMA_DB'], kvNamespaces: ['KOMA_CONFIG'], r2Buckets: ['KOMA_IMAGES'] } : {}),
    outboundService(request) { outboundCalls += 1; return outbound?outbound(request):new Response('unexpected outbound request', { status: 503 }); },
  }));
  t.after(() => mf.dispose());
  const cookie = 'koma_session=' + await makeSessionToken(bindings);
  const req = (path, { method = 'GET', body, auth = 'session', headers = {}, base = '/koma' } = {}) => {
    const hdrs = { ...headers };
    if (auth === 'session') hdrs.cookie = cookie;
    if (auth === 'bearer') hdrs.authorization = 'Bearer ' + bindings.KOMA_API_KEY;
    if (!['GET', 'HEAD'].includes(method) && !('origin' in hdrs)) hdrs.origin = origin;
    const init = { method, headers: hdrs };
    if (body !== undefined) {
      if (typeof body === 'string' || body instanceof Uint8Array || body instanceof ReadableStream) init.body = body;
      else init.body = JSON.stringify(body);
      if (body instanceof ReadableStream) init.duplex = 'half';
      if (!('content-type' in hdrs)) hdrs['content-type'] = 'application/json';
    }
    return mf.dispatchFetch(origin + base + path, init);
  };
  return { mf, req, outboundCalls: () => outboundCalls };
}

test('video preflight works on both provider routes without D1, R2, KV or GPU access', async t => {
  const { req, outboundCalls } = await createWorker(t);
  for (const base of ['/koma', '/koma-colab']) {
    const response = await req('/api/video/profiles', { base });
    assert.equal(response.status, 200);
    assert.equal(response.headers.get('cache-control'), 'no-store');
    assert.equal((await response.json()).preflight_only, true);
  }
  assert.equal(outboundCalls(), 0);
});

test('video preflight requires a session, same-origin POST and the declared method', async t => {
  const { req } = await createWorker(t);
  for (const auth of ['none', 'bearer']) {
    assert.equal((await req('/api/video/profiles', { auth })).status, 401);
    assert.equal((await req('/api/video/validate', { method: 'POST', body: {}, auth })).status, 401);
  }
  for (const headers of [{ origin: 'https://elsewhere.test' }, { origin: '' }, { 'sec-fetch-site': 'cross-site' }]) {
    assert.equal((await req('/api/video/validate', { method: 'POST', body: {}, headers })).status, 403);
  }
  for (const [path, method] of [['/api/video/profiles', 'POST'], ['/api/video/validate', 'GET'], ['/api/video/validate', 'DELETE'], ['/api/video/validate', 'OPTIONS']]) {
    const response = await req(path, { method });
    assert.equal(response.status, 405);
    assert.equal(response.headers.get('cache-control'), 'no-store');
  }
});

test('video and SeedVR2 preflight return normalized parameters, warnings and structured validation errors', async t => {
  const { req, outboundCalls } = await createWorker(t);
  const video = await req('/api/video/validate', { method: 'POST', body: {
    job_type: 'video', profile: 'minimax-h3', width: 512, height: 896, frames: 124, fps: 24, vram_gb: 15,
  } });
  assert.equal(video.status, 200);
  assert.equal(video.headers.get('cache-control'), 'no-store');
  const videoBody = await video.json();
  assert.equal(videoBody.ok, true);
  assert.equal(videoBody.preflight_only, true);
  assert.equal(videoBody.job_type, 'video');
  assert.equal(videoBody.parameters.duration_sec, 5.166667);
  assert.deepEqual(videoBody.errors, []);
  assert.equal(videoBody.warnings[0].code, 'low_vram');
  const seedvr2 = await req('/api/video/validate', { method: 'POST', base: '/koma-colab', body: {
    job_type: 'seedvr2', media_type: 'video', scale: 2, batch_size: 5,
  } });
  assert.equal(seedvr2.status, 200);
  assert.deepEqual(await seedvr2.json(), {
    ok: true, job_type: 'seedvr2', preflight_only: true,
    parameters: { media_type: 'video', batch_size: 5, scale: 2 },
    errors: [], warnings: [],
  });
  const invalid = await req('/api/video/validate', { method: 'POST', body: {
    job_type: 'video', profile: 'minimax-h3', width: 513, height: 896, frames: 23, fps: 24,
  } });
  assert.equal(invalid.status, 400);
  const invalidBody = await invalid.json();
  assert.equal(invalidBody.ok, false);
  assert.equal(invalidBody.preflight_only, true);
  assert.equal(invalidBody.parameters, null);
  assert.deepEqual(invalidBody.errors.map(error => [error.field, error.code]), [['width', 'alignment'], ['frames', 'alignment']]);
  assert.equal(outboundCalls(), 0);
});

test('real Worker API matches all shared preflight vectors and capabilities', async t => {
  const { req, outboundCalls } = await createWorker(t);
  const fixture = JSON.parse(await readFile(new URL('../../tests/fixtures/video_preflight_cases.json', import.meta.url), 'utf8'));
  const profiles = await req('/api/video/profiles');
  assert.equal(profiles.status, 200);
  assert.deepEqual(await profiles.json(), { ...fixture.capabilities, preflight_only: true });
  for (const entry of fixture.cases) {
    assert.deepEqual(validateVideoRequest(entry.input), entry.expected, entry.name);
    const response = await req('/api/video/validate', { method: 'POST', body: entry.input });
    assert.equal(response.status, entry.expected.ok ? 200 : 400, entry.name);
    if (!entry.input || typeof entry.input !== 'object' || Array.isArray(entry.input)) {
      assert.deepEqual(await response.json(), { error: '请提交有效 JSON 对象' }, entry.name);
    } else assert.deepEqual(await response.json(), { ...entry.expected, preflight_only: true }, entry.name);
  }
  assert.equal(outboundCalls(), 0);
});

test('video preflight rejects wrong MIME, invalid JSON and oversized bodies without echoing input', async t => {
  const { req } = await createWorker(t);
  const post = options => req('/api/video/validate', { method: 'POST', ...options });
  assert.equal((await post({ body: '{}', headers: { 'content-type': 'text/plain' } })).status, 415);
  const validBody = new TextEncoder().encode(JSON.stringify({ job_type: 'seedvr2', media_type: 'image' }));
  const withBom = new Uint8Array(validBody.byteLength + 3);
  withBom.set([0xef, 0xbb, 0xbf]);
  withBom.set(validBody, 3);
  assert.equal((await post({ body: withBom })).status, 400);
  for (const body of ['{"private-marker":', 'null', '[]', '123', '', Uint8Array.from([0xff, 0xfe])]) {
    const response = await post({ body });
    assert.equal(response.status, 400);
    assert.doesNotMatch(await response.text(), /private-marker/);
  }
  const response = await post({ body: JSON.stringify({ padding: 'x'.repeat(16 * 1024) }) });
  assert.equal(response.status, 413);
  const stream = new ReadableStream({
    start(controller) {
      controller.enqueue(new TextEncoder().encode('{"padding":"'));
      controller.enqueue(new Uint8Array(16 * 1024).fill(0x78));
      controller.enqueue(new TextEncoder().encode('"}'));
      controller.close();
    },
  });
  assert.equal((await post({ body: stream })).status, 413);
});

test('image queue explicitly rejects video and SeedVR2 before persisting or dispatching', async t => {
  const { req, mf, outboundCalls } = await createWorker(t, { storage: true });
  const marker = 'untrusted-job-type-marker';
  for (const job_type of ['video', 'seedvr2', marker, null, false]) {
    const response = await req('/api/queue', { method: 'POST', body: { snapshot: { job_type, prompt: 'test image' } } });
    assert.equal(response.status, 400);
    assert.doesNotMatch(await response.text(), /untrusted-job-type-marker/);
  }
  const mixedBatch = await req('/api/queue', { method: 'POST', body: {
    items: [{ snapshot: { prompt: 'ordinary image' } }, { snapshot: { prompt: 'video', job_type: 'video' } }],
  } });
  assert.equal(mixedBatch.status, 400);
  const database = await mf.getD1Database('KOMA_DB');
  assert.equal((await database.prepare('SELECT COUNT(*) AS count FROM generation_queue').first()).count, 0);
  assert.equal(outboundCalls(), 0);
  assert.equal(validateSnapshot({ prompt: 'ordinary image' }).mode, 'txt2img');
  assert.equal(validateSnapshot({ prompt: 'explicit image', job_type: 'image' }).job_type, 'image');
});

const PNG_BYTES=Uint8Array.from(Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jf9cAAAAASUVORK5CYII=','base64'));
function mp4Bytes(size=64){const bytes=new Uint8Array(size);const view=new DataView(bytes.buffer);view.setUint32(0,24);bytes.set(new TextEncoder().encode('ftypisom'),4);bytes.set(new TextEncoder().encode('isommp42'),16);view.setUint32(24,size-24);bytes.set(new TextEncoder().encode('mdat'),28);return bytes;}
const videoSnapshot=source=>({job_type:'video',profile:'minimax-h3',width:512,height:896,frames:124,fps:24,mode:'ref2v',prompt:'camera moves',wf:'Video_Test',bindings:{prompt:{node_id:'1',input:'text'}},reference_images:[source]});

test('video import streams multipart R2, preserves metadata, serves ranges and poster, exports ZIP and prevents resurrection',async t=>{
  const {req,mf}=await createWorker(t,{storage:true});
  const source=await (await req('/api/gallery/import',{method:'POST',body:{image:Buffer.from(PNG_BYTES).toString('base64')}})).json();
  const fields={duration_sec:5.166667,fps:24,frame_count:124,poster_name:source.item.name,parent_id:'kaggle:'+source.item.name,operation:'ref2v'};
  const bytes=mp4Bytes(5*1024*1024+64);
  const response=await req('/api/gallery/media',{method:'POST',body:bytes,headers:{'content-type':'video/mp4','x-koma-metadata':encodeURIComponent(JSON.stringify(fields))}});
  assert.equal(response.status,200);const item=(await response.json()).items[0];
  assert.equal(item.media_type,'video');assert.equal(item.mime_type,'video/mp4');assert.equal(item.frame_count,124);assert.match(item.name,/\.mp4$/);
  const full=await req('/files/'+item.name);assert.equal(full.status,200);assert.equal(full.headers.get('content-type'),'video/mp4');assert.equal(Number(full.headers.get('content-length')),bytes.length);
  await full.body.cancel();
  const range=await req('/files/'+item.name,{headers:{range:'bytes=16-31'}});assert.equal(range.status,206);assert.equal(range.headers.get('content-range'),'bytes 16-31/'+bytes.length);assert.deepEqual(new Uint8Array(await range.arrayBuffer()),bytes.subarray(16,32));
  const head=await req('/files/'+item.name,{method:'HEAD'});assert.equal(head.status,200);assert.equal((await head.arrayBuffer()).byteLength,0);
  const invalid=await req('/files/'+item.name,{headers:{range:'bytes=99999999-'}});assert.equal(invalid.status,416);
  const poster=await req('/api/gallery/kaggle/'+item.name+'/thumbnail');assert.equal(poster.headers.get('content-type'),'image/png');assert.deepEqual(new Uint8Array(await poster.arrayBuffer()),PNG_BYTES);
  const zip=await req('/api/gallery/batch',{method:'POST',body:{action:'zip',items:[{provider:'kaggle',name:item.name}]}});assert.equal(zip.status,200);assert.equal(zip.headers.get('content-type'),'application/zip');const zipBytes=new Uint8Array(await zip.arrayBuffer());assert.equal(new DataView(zipBytes.buffer).getUint32(0,true),0x04034b50);assert.ok(new TextDecoder().decode(zipBytes.subarray(0,200)).includes(item.name));
  const push=await req('/api/cloud-gallery/push',{method:'POST',body:{provider:'kaggle',name:item.name}});assert.equal(push.status,415);
  const deleted=await req('/api/gallery/kaggle/'+item.name,{method:'DELETE'});assert.equal(deleted.status,200);assert.equal((await req('/files/'+item.name)).status,404);
  const db=await mf.getD1Database('KOMA_DB');assert.equal((await db.prepare('SELECT COUNT(*) AS count FROM gallery_deleted WHERE name=?').bind(item.name).first()).count,1);
});

test('video import enforces sessions, same origin, metadata and MIME, and removes failed uploads',async t=>{
  const {req,mf}=await createWorker(t,{storage:true});const base={method:'POST',body:mp4Bytes(),headers:{'content-type':'video/mp4'}};
  for(const auth of ['none','bearer'])assert.equal((await req('/api/gallery/media',{...base,auth})).status,401);
  assert.equal((await req('/api/gallery/media',{...base,headers:{...base.headers,origin:'https://foreign.test'}})).status,403);
  assert.equal((await req('/api/gallery/media',{...base,body:new TextEncoder().encode('<html>not-video</html>')})).status,415);
  assert.equal((await req('/api/gallery/media',{...base,headers:{'content-type':'video/ogg'}})).status,415);
  for(const fields of [{fps:0},{duration_sec:Infinity},{frame_count:1.5},{poster_name:'../private.png'},{parent_id:'https://untrusted.test/video'},{mime_type:'video/webm'}]){
    const invalid=await req('/api/gallery/media',{...base,headers:{...base.headers,'x-koma-metadata':encodeURIComponent(JSON.stringify(fields))}});assert.equal(invalid.status,400);
  }
  assert.equal((await req('/api/gallery/media',{...base,headers:{...base.headers,'x-koma-metadata':'x'.repeat(16385)}})).status,413);
  const bucket=await mf.getR2Bucket('KOMA_IMAGES');assert.equal((await bucket.list({prefix:'images/'})).objects.length,0);
  const db=await mf.getD1Database('KOMA_DB');assert.equal((await db.prepare('SELECT COUNT(*) AS count FROM gallery_images').first()).count,0);
});

test('media queue freezes workflow and accepts video or SeedVR2 without a live GPU, rejects remote sources',async t=>{
  const {req,mf}=await createWorker(t,{storage:true});
  const source=await (await req('/api/gallery/import',{method:'POST',body:{image:Buffer.from(PNG_BYTES).toString('base64')}})).json();
  const asset={provider:'kaggle',name:source.item.name};const db=await mf.getD1Database('KOMA_DB');
  const bundle={workflow:{'1':{class_type:'CLIPTextEncode',inputs:{text:'example'}},'2':{class_type:'LoadImage',inputs:{image:'example.png'}}}};
  await db.prepare('INSERT INTO workflows(name,bundle,workflow_hash) VALUES (?,?,?)').bind('Video_Test',JSON.stringify(bundle),'a'.repeat(64)).run();
  const enqueued=await req('/api/queue',{method:'POST',body:{items:[{snapshot:videoSnapshot(asset)},{snapshot:{job_type:'seedvr2',media_type:'image',wf:'Video_Test',bindings:{image:{node_id:'2',input:'image'}},source_media:asset}}]}});
  assert.equal(enqueued.status,200);const items=(await enqueued.json()).items;assert.equal(items.length,2);assert.deepEqual(items[0].snapshot.workflow_bundle,bundle);assert.equal(items[1].snapshot.job_type,'seedvr2');
  const rejected=await req('/api/queue',{method:'POST',body:{snapshot:{...videoSnapshot(asset),reference_images:[{provider:'kaggle',name:'https://untrusted.test/file.png'}]}}});assert.equal(rejected.status,400);
});

const h3Snapshot = {job_type:'video',profile:'minimax-h3',width:512,height:896,frames:124,fps:24,
  mode:'t2v',prompt:'camera moves',wf:'minimax-h3-t2v',bindings:{prompt:{node_id:'5',input:'prompt'}}};
const h3Bundle = JSON.parse(await readFile(new URL('../../workflows/minimax-h3-t2v.json', import.meta.url), 'utf8'));

test('H3 prompt-only video freezes the workflow without source assets or parent', async t => {
  const {req,mf,outboundCalls} = await createWorker(t,{storage:true});
  const asset = {provider:'kaggle',name:'koma_123_11223344.png'};
  for (const patch of [{reference_images:[asset]},{source_media:asset},{parent_id:'kaggle:'+asset.name},
      {profile:'wan',frames:81},{frames:3609},{operation:'ref2v'},{mode:'ref2v'},{prompt:'   '},
      {negative_prompt:'rain'},{cfg_scale:2},{offload:true},{vae_tiling:true}]) {
    assert.throws(() => validateSnapshot({...h3Snapshot,...patch}));
  }
  assert.equal(metadata({operation:'t2v'}).operation,'t2v');
  await req('/api/queue');
  const db = await mf.getD1Database('KOMA_DB');
  await db.prepare('INSERT INTO workflows(name,bundle,workflow_hash) VALUES (?,?,?)')
    .bind(h3Snapshot.wf,JSON.stringify(h3Bundle),'b'.repeat(64)).run();
  const result = await req('/api/queue',{method:'POST',body:{snapshot:h3Snapshot}});
  assert.equal(result.status,200);
  const [{snapshot}] = (await result.json()).items;
  assert.deepEqual(snapshot.workflow_bundle,h3Bundle);
  assert.equal(snapshot.operation,'t2v');
  assert.deepEqual(snapshot.reference_images,[]);
  assert.ok(!snapshot.parent_id && !snapshot.source_media);
  assert.equal(outboundCalls(),0);
});

test('selected H3 node works without a primary runtime or pre-imported workflow', async t => {
  const videoName = 'koma_1700000000_1234abcd.mp4';
  const capabilities = {ffmpeg:true,media_workflows:[{name:h3Snapshot.wf,modes:['t2v'],ready:true}]};
  const calls = [];
  let submitted;
  const {req,mf} = await createWorker(t,{storage:true,outbound:async request => {
    const url = new URL(request.url);
    assert.equal(url.hostname,'video.example.com');
    assert.equal(request.headers.get('authorization'),'Bearer private-video-key');
    calls.push(url.pathname);
    if (url.pathname === '/media/capabilities') return Response.json(capabilities);
    if (url.pathname === '/workflow/export/' + h3Snapshot.wf) return Response.json(h3Bundle);
    if (url.pathname === '/health') return Response.json({status:'ok',comfy_ready:true,capabilities:['video']});
    if (url.pathname === '/koma-jobs') {
      submitted = await request.json();
      return Response.json({id:submitted.id,phase:'queued'});
    }
    if (url.pathname === '/koma-jobs/' + submitted.id) return Response.json({id:submitted.id,phase:'complete',
      result:{images:[{name:videoName,operation:'t2v',frame_count:124,fps:24,duration_sec:124/24,steps:20}]}});
    if (url.pathname === '/files/' + videoName) return new Response(mp4Bytes(),{headers:{'content-type':'video/mp4'}});
    assert.fail('Unexpected GPU request ' + url.pathname);
  }});
  const node = {id:'video-node',provider:'external',url:'https://video.example.com',api_key:'private-video-key',capabilities:['video']};
  const create = await req('/api/studio/nodes',{method:'POST',body:node});
  assert.equal(create.status,200);
  assert.equal((await req('/api/video/capabilities?node_id=primary')).status,503);
  assert.equal((await req('/api/video/capabilities?node_id=missing')).status,404);
  assert.equal((await req('/api/video/capabilities?node_id=video-node',{auth:'none'})).status,401);
  assert.deepEqual(await (await req('/api/video/capabilities?node_id=video-node')).json(),capabilities);
  const route = {node_id:node.id,mode:'video',needs_video:true};
  const submit = patch => req('/api/queue',{method:'POST',body:{...h3Snapshot,route_requirements:route,...patch}});
  assert.equal((await submit({route_requirements:{...route,node_id:'missing'}})).status,404);
  assert.equal((await submit({workflow_bundle:h3Bundle})).status,400);
  const result = await submit({});
  assert.equal(result.status,200);
  const response = await result.json();
  assert.deepEqual(response.items[0].snapshot.workflow_bundle,h3Bundle);
  assert.doesNotMatch(JSON.stringify(response),/private-video-key/);
  assert.equal(submitted.protocol,'media');
  assert.deepEqual(submitted.body.workflow_bundle,h3Bundle);
  const queue = await (await req('/api/queue')).json();
  assert.equal(queue.items[0].status,'done');
  assert.equal(queue.items[0].result.operation,'t2v');
  assert.deepEqual(calls,['/media/capabilities','/workflow/export/'+h3Snapshot.wf,'/health','/koma-jobs',
    '/koma-jobs/'+submitted.id,'/files/'+videoName]);
  const db = await mf.getD1Database('KOMA_DB');
  assert.equal((await db.prepare('SELECT COUNT(*) AS count FROM workflows').first()).count,0);
});

test('media Durable Object receipts are idempotent, skip global workflow switching and preserve cancellation',async()=>{
  const map=new Map();const store={async get(key){return map.get(key);},async put(key,value){map.set(key,structuredClone(value));},async list({prefix=''}){return new Map([...map].filter(([key])=>key.startsWith(prefix)));},async transaction(fn){return fn(store);},async setAlarm(){},async getAlarm(){return null;}};
  const state={provider:'kaggle',phase:'ready',desired:'on',instance:'instance-1',url:'https://gpu.test',gateway_key:'key',origin:'https://test',base:'/koma',control_url:'https://test'};await store.put('runtime',state);
  const controller=new RuntimeController({storage:store},{},{persistResult:async(_context,result)=>result});
  const id='a'.repeat(32),input={id,protocol:'media',body:{job_type:'seedvr2',media_type:'image'},origin:'https://test',base:'/koma'};
  assert.equal((await controller.submitGeneration(input)).phase,'queued');assert.equal((await controller.submitGeneration(input)).id,id);
  await assert.rejects(controller.submitGeneration({...input,body:{job_type:'video'}}),error=>error.status===409);
  const cancelled=await controller.cancelGeneration(id);assert.equal(cancelled.cancelled,true);assert.equal((await controller.getGeneration(id)).phase,'error');
});

test('multipart video cache bounds memory and aborts oversized streams or cleans a deletion race',async()=>{
  let deleted=false,aborts=0,removals=0,maxPart=0,complete=0;
  const bucket={async createMultipartUpload(){return {async uploadPart(partNumber,bytes){maxPart=Math.max(maxPart,bytes.length);return {partNumber,etag:'part-'+partNumber};},async complete(){complete++;deleted=true;},async abort(){aborts++;}};},async delete(){removals++;}};
  const env={KOMA_IMAGES:bucket,KOMA_DB:{prepare(){return {bind(){return {async first(){return deleted?{present:1}:null;}};}};}}};
  const context={env,provider:'kaggle'};
  const stream=new ReadableStream({start(controller){controller.enqueue(mp4Bytes());controller.close();}});
  await assert.rejects(cacheVideoStream(context,{name:'koma_123_aabbccdd.mp4',stream}),error=>error.status===409);
  assert.equal(complete,1);assert.equal(removals,1);
  deleted=false;
  let emitted=0;
  const tooBig=new ReadableStream({pull(controller){if(emitted++===0)controller.enqueue(mp4Bytes(1024*1024));else if(emitted<=102)controller.enqueue(new Uint8Array(1024*1024));else controller.close();}});
  await assert.rejects(cacheVideoStream(context,{name:'koma_123_11223344.mp4',stream:tooBig}),error=>error.status===413);
  assert.equal(aborts,1);assert.ok(maxPart<=5*1024*1024);
  await assert.rejects(cacheVideoStream(context,{name:'koma_123_33445566.mp4',stream:new ReadableStream(),contentLength:MAX_VIDEO_BYTES+1}),error=>error.status===413);
});

test('real DO media queue stages R2 input, submits once, caches generated video and WebP poster, and proxies extract/stitch',async t=>{
  const root=fileURLToPath(new URL('../',import.meta.url));
  const script=(await build({stdin:{contents:
    "import {handleRequest} from './src/standalone/router.js'; import {KomaRuntime} from './src/standalone/runtime.js'; export class TestRuntime extends KomaRuntime {async seed(state){await this.controller.ctx.storage.put('runtime',state);} async tick(){await this.controller.drainJobs(await this.controller.read());} async alarm(){}} export default {async fetch(request,env,ctx){const path=new URL(request.url).pathname;if(path==='/__seed'){await env.KOMA_RUNTIMES.getByName('kaggle').seed(await request.json());return Response.json({ok:true});}if(path==='/__tick'){await env.KOMA_RUNTIMES.getByName('kaggle').tick();return Response.json({ok:true});}return handleRequest(request,env,ctx);}};",
    resolveDir:root,sourcefile:'phase5-integration.js'},bundle:true,write:false,format:'esm',platform:'browser',target:'es2022',external:['cloudflare:workers']})).outputFiles[0].text;
  const videoName='koma_1700000000_aabbccdd.mp4',posterName='koma_1700000000_11223344.png',frameName='koma_1700000000_55667788.png';
  const calls=[];const videoRequests=[];let submitted;
  const mf=new Miniflare(convertV4MiniflareOptions({name:'koma-phase5-generation',modules:true,script,compatibilityDate:'2026-11-17',bindings,durableObjects:{KOMA_RUNTIMES:{className:'TestRuntime',useSQLite:true}},d1Databases:['KOMA_DB'],r2Buckets:['KOMA_IMAGES'],kvNamespaces:['KOMA_CONFIG'],
    async outboundService(request){
      const url=new URL(request.url);calls.push(request.method+' '+url.pathname+url.search);assert.equal(request.headers.get('authorization'),'Bearer fixture-gpu-key');
      if(url.pathname.startsWith('/media/inputs/')){assert.deepEqual(new Uint8Array(await request.arrayBuffer()),url.pathname.endsWith('.png')?PNG_BYTES:mp4Bytes());return Response.json({ok:true});}
      if(url.pathname==='/koma-jobs'&&request.method==='POST'){submitted=await request.json();return Response.json({phase:'complete',result:{images:[{name:videoName,url:'https://gpu.fixture/files/'+videoName,media_type:'video',mime_type:'video/mp4',fps:24,duration_sec:5.166667,frame_count:124,poster_name:posterName,operation:'ref2v'}]}});}
      if(url.pathname.startsWith('/koma-jobs/'))return new Response('missing',{status:404});
      if(url.pathname==='/files/'+videoName)return new Response(mp4Bytes(),{headers:{'content-type':'video/mp4'}});
      if(url.pathname==='/files/'+posterName&&url.search){return new Response(Uint8Array.from(Buffer.from('UklGRiIAAABXRUJQVlA4IBYAAAAwAQCdASoBAAEADsD+JaQAA3AAAAAA','base64')),{headers:{'content-type':'image/webp'}});}
      if(url.pathname==='/files/'+posterName||url.pathname==='/files/'+frameName)return new Response(PNG_BYTES,{headers:{'content-type':'image/png'}});
      if(url.pathname==='/media/capabilities')return Response.json({available:true,ffmpeg:true,media_workflows:[]});
      if(url.pathname.startsWith('/video/'))videoRequests.push({path:url.pathname,body:await request.clone().json()});
      if(url.pathname==='/video/extract-frames')return Response.json({ok:true,images:[{name:frameName,url:'https://gpu.fixture/files/'+frameName,media_type:'image',mime_type:'image/png',operation:'extract'}]});
      if(url.pathname==='/video/stitch')return Response.json({ok:true,images:[{name:videoName,url:'https://gpu.fixture/files/'+videoName,media_type:'video',mime_type:'video/mp4',poster_name:posterName,operation:'stitch'}]});
      return new Response('unexpected',{status:500});
    }}));t.after(()=>mf.dispose());
  const cookie='koma_session='+await makeSessionToken(bindings);
  const req=(path,method='GET',body)=>mf.dispatchFetch(origin+path,{method,headers:{cookie,origin,'content-type':'application/json'},...(body===undefined?{}:{body:JSON.stringify(body)})});
  await req('/__seed','POST',{provider:'kaggle',phase:'ready',desired:'on',instance:'instance-1',url:'https://gpu.fixture',gateway_key:'fixture-gpu-key',origin,base:'/koma',control_url:origin,policy:{auto_start:false},max_concurrency:1});
  const source=await (await req('/koma/api/gallery/import','POST',{image:Buffer.from(PNG_BYTES).toString('base64')})).json();
  const db=await mf.getD1Database('KOMA_DB'),bundle={workflow:{'1':{class_type:'CLIPTextEncode',inputs:{text:'frozen'}}}};
  await db.prepare('INSERT INTO workflows(name,bundle,workflow_hash) VALUES (?,?,?)').bind('Video_Test',JSON.stringify(bundle),'a'.repeat(64)).run();
  const enqueued=await req('/koma/api/queue','POST',{snapshot:videoSnapshot({provider:'kaggle',name:source.item.name})});assert.equal(enqueued.status,200);const job=(await enqueued.json()).items[0];
  const tick=await req('/__tick','POST',{});assert.equal(tick.status,200);
  const queue=await (await req('/koma/api/queue')).json();const finished=queue.items.find(item=>item.id===job.id);assert.equal(finished.status,'done');assert.equal(finished.result.media_type,'video');assert.equal(submitted.protocol,'media');assert.deepEqual(submitted.body.workflow_bundle,bundle);
  await req('/__tick','POST',{});await req('/koma/api/queue');assert.equal(calls.filter(call=>call==='POST /koma-jobs').length,1);
  const video=await req('/koma/files/'+videoName);assert.equal(video.status,200);assert.equal(video.headers.get('content-type'),'video/mp4');await video.body.cancel();
  const poster=await req('/koma/api/gallery/kaggle/'+videoName+'/thumbnail');assert.equal(poster.headers.get('content-type'),'image/webp');await poster.body.cancel();
  assert.equal((await req('/koma/api/video/capabilities')).status,200);
  const extracted=await req('/koma/api/video/extract-frames','POST',{source_media:{provider:'kaggle',name:videoName},tail_frames:1});assert.equal(extracted.status,200);assert.equal((await extracted.json()).images[0].name,frameName);
  const stitched=await req('/koma/api/video/stitch','POST',{segments:[{provider:'kaggle',name:videoName},{provider:'kaggle',name:videoName}],fps:24,overlap_frames:0});assert.equal(stitched.status,200);
  // P1-6: both timestamp spellings preserve the GPU contract and lineage.
  for(const key of ['timestamps_sec','timestamps']){
    const response=await req('/koma/api/video/extract-frames','POST',{source_media:{provider:'kaggle',name:videoName},[key]:[.1,.2]});assert.equal(response.status,200,await response.text());
    assert.deepEqual(videoRequests.at(-1).body.timestamps_sec,[.1,.2]);assert.equal('tail_frames' in videoRequests.at(-1).body,false);
  }
  assert.equal(JSON.parse((await db.prepare('SELECT metadata FROM gallery_images WHERE name=?').bind(frameName).first()).metadata).parent_id,'kaggle:'+videoName);
  for(const transition of ['optical-flow','optical_flow'])assert.equal((await req('/koma/api/video/stitch','POST',{segments:[{provider:'kaggle',name:videoName},{provider:'kaggle',name:videoName}],transition})).status,200);
  assert.equal(JSON.parse((await db.prepare('SELECT metadata FROM gallery_images WHERE name=?').bind(videoName).first()).metadata).parent_id,'kaggle:'+videoName);

});
