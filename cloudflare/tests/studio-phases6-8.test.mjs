import {execFileSync} from 'node:child_process';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import test from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { mkdtemp, rm, writeFile, readFile } from 'node:fs/promises';
import { build } from 'esbuild';
import { Miniflare, convertV4MiniflareOptions } from 'miniflare';
import { makeSessionToken } from '../src/standalone/auth.js';
import { recordUsage, emitStudioEvent, healthNode, persistModelToR2, restoreModelFromR2, listR2Models } from '../src/standalone/studio-pool.js';
import { getRecord, saveRecord, saveSecrets } from '../src/standalone/studio-store.js';
import { RuntimeController } from '../src/standalone/runtime-core.js';
import { handleStudioApi } from '../src/standalone/studio.js';
import { upsertColabAccount } from '../src/standalone/colab-oauth.js';
import { handleQueueApi } from '../src/standalone/queue.js';
import { validateMediaSnapshot } from '../src/standalone/media-jobs.js';

const origin = 'https://studio.test', bindings = { KOMA_SECRET: 'studio-fixture-secret', KOMA_API_KEY: 'studio-fixture-api-key' };

test('Studio persists million-token context and rejects out-of-range settings', async t => {
  const { req, data } = await fixture(t);
  for (const context of [262144, 524288, 1048576]) {
    await data('/api/studio/settings', 'PUT', { llm: { context_length: context } });
    assert.equal((await data('/api/studio/settings')).settings.llm.context_length, context);
  }
  for (const context of [1048577, 511, true]) {
    assert.equal((await req('/api/studio/settings', 'PUT', { llm: { context_length: context } })).status, 400);
  }
  assert.equal((await data('/api/studio/settings')).settings.llm.context_length, 1048576);
  await data('/api/studio/settings', 'PUT', {llm:{context_length:524288,speculative_type:'draft-mtp',draft_tokens:3}});
  const llm = (await data('/api/studio/settings')).settings.llm;
  assert.equal(llm.speculative_type,'draft-mtp'); assert.equal(llm.draft_tokens,3);
  for (const patch of [{speculative_type:'draft-simple'},{draft_tokens:0},{draft_tokens:9},{draft_tokens:true}]) {
    assert.equal((await req('/api/studio/settings','PUT',{llm:patch})).status,400);
  }
});

test('private R2 model persistence streams verified GPU weights and restores them to the cache', async () => {
  const payload = new Uint8Array([1, 2, 3, 4, 5, 6]);
  const sha256 = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', payload)), value => value.toString(16).padStart(2, '0')).join('');
  const objects = new Map();
  const bucket = {
    async head(key) { return objects.has(key) ? { size: objects.get(key).bytes.length } : null; },
    async put(key, stream, options) {
      const bytes = new Uint8Array(await new Response(stream).arrayBuffer());
      objects.set(key, { bytes, customMetadata: options.customMetadata });
      return { key, size: bytes.length };
    },
    async get(key) {
      const item = objects.get(key);
      return item ? { body: new Response(item.bytes).body, size: item.bytes.length, customMetadata: item.customMetadata } : null;
    },
    async list({ prefix }) {
      return { objects: [...objects].filter(([key]) => key.startsWith(prefix)).map(([key, item]) => ({ key, size: item.bytes.length, customMetadata: item.customMetadata })) };
    },
  };
  const secrets = new Map();
  const env = {
    ...bindings,
    KOMA_IMAGES: bucket,
    KOMA_CONFIG: { async get(key) { return secrets.get(key) || null; }, async put(key, value) { secrets.set(key, value); }, async delete(key) { secrets.delete(key); } },
  };
  await saveSecrets(env, 'nodes', 'model-node', { api_key: 'gpu-secret' });
  const uploads = [];
  const context = {
    env,
    fetcher: async (url, init) => {
      assert.equal(init.headers.authorization, 'Bearer gpu-secret');
      if (new URL(url).pathname.endsWith('/cache/export')) {
        return new Response(payload, { headers: { 'content-length': String(payload.length), 'x-koma-model-name-b64': 'UTQvbW9kZWwuZ2d1Zg', 'x-koma-sha256': sha256 } });
      }
      uploads.push({ headers: init.headers, bytes: new Uint8Array(await new Response(init.body).arrayBuffer()) });
      return Response.json({ ok: true, sha256, bytes: payload.length });
    },
  };
  const node = { id: 'model-node', provider: 'external', url: 'https://gpu.example.com' };
  const saved = await persistModelToR2(context, node, 'Q4/model.gguf');
  assert.equal(saved.sha256, sha256);
  assert.deepEqual(objects.get(saved.key).bytes, payload);
  assert.equal((await listR2Models(context)).length, 1);
  const restored = await restoreModelFromR2(context, node, { name: saved.name, sha256, bytes: payload.length, target: 'diffusion_models/Q4/model.gguf' });
  assert.equal(restored.ok, true);
  assert.deepEqual(uploads[0].bytes, payload);
  assert.equal(uploads[0].headers['x-koma-model-target-b64'], 'ZGlmZnVzaW9uX21vZGVscy9RNC9tb2RlbC5nZ3Vm');
  await assert.rejects(() => restoreModelFromR2(context, node, { name: '../escape.gguf', sha256, bytes: payload.length }));
});

test('Studio R2 routes remain session-only and persist GPU-first LLM fingerprints', async t => {
  const digest = 'c'.repeat(64);
  const calls = [];
  const payload = new Uint8Array([9, 8, 7]);
  const { mf, req, data } = await fixture(t, async request => {
    const target = new URL(request.url); calls.push(target.pathname);
    assert.equal(request.headers.get('authorization'), 'Bearer fixture-key');
    if (target.pathname.endsWith('/llm/switch')) return Response.json({ config: { sha256: digest } });
    if (target.pathname.endsWith('/cache/export')) return new Response(payload, { headers: { 'content-length': String(payload.length), 'x-koma-model-name-b64': 'dGlueS5nZ3Vm', 'x-koma-sha256': digest } });
    if (target.pathname.endsWith('/cache/import')) {
      assert.deepEqual(new Uint8Array(await request.arrayBuffer()), payload);
      return Response.json({ ok: true, sha256: digest, bytes: payload.length });
    }
    return new Response('Unexpected upstream', { status: 500 });
  });
  await data('/api/studio/nodes', 'POST', { id: 'model-node', provider: 'external', url: 'https://gpu.fixture', api_key: 'fixture-key', capabilities: ['llm'] });
  assert.equal((await req('/api/studio/cache/r2', 'GET', undefined, { cookie: '' })).status, 401);
  const saved = await data('/api/studio/cache/persist-r2', 'POST', { name: 'tiny.gguf', node_id: 'model-node' });
  assert.equal(saved.sha256, digest);
  const stored = await data('/api/studio/cache/r2');
  const items = stored.items;
  assert.equal(items.length, 1);
  assert.equal(items[0].name, 'tiny.gguf');
  const restored = await data('/api/studio/cache/restore-r2', 'POST', { name: 'tiny.gguf', sha256: digest, bytes: 3, node_id: 'model-node' });
  assert.equal(restored.ok, true);
  await data('/api/studio/llm/switch', 'POST', {
    source: 'hf', repo: 'owner/model', filename: 'tiny.gguf', sha256: '', trust_on_first_use: true,
    size: 8 * 1024 ** 3, context_length: 8192, gpu_layers: 99, mode: 'exclusive', model: 'tiny', node_id: 'model-node',
  });
  const { settingsFor } = await import('../src/standalone/studio-store.js');
  const settings = await settingsFor({ KOMA_DB: await mf.getD1Database('KOMA_DB') });
  assert.equal(settings.llm.sha256, digest);
  assert.equal(settings.llm.trust_on_first_use, false);
  assert.deepEqual(calls, ['/cache/export', '/cache/import', '/llm/switch']);
});

test('P1-3 SeedVR2 native optional controls and continuation overlap', async()=>{
  const native=JSON.parse(await readFile(new URL('../../tests/fixtures/native_media_nodes.json',import.meta.url),'utf8'));
  const base={job_type:'seedvr2',wf:'native',media_type:'image',source_media:{provider:'colab',name:'koma_1_aaaaaaaa.png'},scale:2};
  const result=validateMediaSnapshot(base);for(const key of ['denoise','color_correction','tile_size','batch_size']) assert.equal(Object.hasOwn(result,key),false);
  for(const color of native.object_info.SeedVR2VideoUpscaler.input.required.color_correction[0]) assert.equal(validateMediaSnapshot({...base,color_correction:color}).color_correction,color);
  assert.equal(validateMediaSnapshot({job_type:'video',wf:'native',prompt:'go',profile:'minimax-h3',width:512,height:512,frames:124,fps:24,mode:'continuation',source_media:{provider:'colab',name:'koma_1_aaaaaaaa.mp4'}}).overlap_frames,undefined);
});

test('P1-1 LLM-only pool falls back to primary image and video and auto start', async t => {
  const {mf,data}=await fixture(t); await data('/api/studio/settings');
  const env={...bindings,KOMA_DB:await mf.getD1Database('KOMA_DB')};
  await saveRecord(env,'nodes','llm-only',{enabled:true,provider:'external',capabilities:['llm']});
  let phase='ready',submitted=0,started=0;
  const runtime={snapshot:async()=>({phase,policy:{auto_start:true}}),publicSnapshot:async()=>({phase,policy:{auto_start:true},max_concurrency:1}),submitGeneration:async()=>{submitted++;},power:async()=>{started++;},getGeneration:async()=>({phase:'running'})};
  env.KOMA_RUNTIMES={getByName:()=>runtime};
  const cookie='koma_session='+await makeSessionToken(bindings);
  const invoke=()=>handleQueueApi({env,provider:'kaggle',origin,base:'/koma',request:new Request(origin+'/koma/api/queue',{headers:{cookie}})},'/api/queue');
  for(const kind of ['image','video']){
    await env.KOMA_DB.prepare('DELETE FROM generation_queue').run();
    await env.KOMA_DB.prepare("INSERT INTO generation_queue(id,provider,title,status,snapshot_json,created_at,updated_at) VALUES (?,'kaggle','test','queued',?,1,1)").bind(kind,JSON.stringify({job_type:kind,prompt:'test'})).run();
    await invoke();
  }
  assert.equal(submitted,2);
  await env.KOMA_DB.prepare("UPDATE generation_queue SET status='queued'").run(); phase='off'; await invoke(); assert.equal(started,1);
});

test('P0-2 managed sampling uses bound account before boot and after rebind', async t => {
  const { mf, data } = await fixture(t); await data('/api/studio/settings');
  const env = { ...bindings, KOMA_DB: await mf.getD1Database('KOMA_DB'), KOMA_CONFIG: await mf.getKVNamespace('KOMA_CONFIG') };
  const creds = suffix => ({type:'authorized_user',client_id:'fake-client',client_secret:'fake-secret',refresh_token:'fake-refresh-account-'+suffix});
  const a = await upsertColabAccount(env, creds('A'));
  const b = await upsertColabAccount(env, creds('B'), { activate:false });
  const accounts = await (await import('../src/standalone/colab-oauth.js')).listColabAccounts(env);
  const [aid,bid] = accounts.accounts.map(item=>item.id);
  await saveRecord(env,'nodes','bound-node',{managed:true,provider:'colab',account_id:bid});
  const map = new Map(), storage = {get:async key=>structuredClone(map.get(key)),put:async(key,value)=>map.set(key,structuredClone(value)),list:async()=>new Map(),transaction:async fn=>fn(storage)};
  const tokens=[];
  const c = new RuntimeController({storage},env,{loadCredentials:async()=>({KOMA_COLAB_OAUTH:JSON.stringify(creds('A'))}),fetch:async(url,init)=>{
    if(url.includes('oauth2')) { tokens.push(new URLSearchParams(init.body).get('refresh_token')); return Response.json({access_token:'fake-access',expires_in:3600}); }
    return Response.json({currentBalance:20,consumptionRateHourly:1});
  }});
  await c.bindManagedNode('bound-node'); assert.equal((await c.sampleUsage('colab')).account_id,bid);
  assert.deepEqual(tokens,[creds('B').refresh_token]);
  await c.update({start_config:{KOMA_COLAB_OAUTH:JSON.stringify(creds('B'))},boot_at:123});
  await saveRecord(env,'nodes','bound-node',{managed:true,provider:'colab',account_id:aid});
  await c.bindManagedNode('bound-node');
  assert.equal((await c.read()).boot_at,0); assert.deepEqual((await c.read()).start_config,{});
  assert.equal((await c.sampleUsage('colab')).account_id,aid);
  assert.deepEqual(tokens,[creds('B').refresh_token,creds('A').refresh_token]);
  await c.update({boot_at:234,start_config:{private:'old'}}); await c.finishOff();
  assert.equal((await c.read()).boot_at,0); assert.deepEqual((await c.read()).start_config,{});
});

test('P2-1 managed node model_dataset is validated, persisted, and frozen into startup config', async t => {
  const { mf, req, data } = await fixture(t); await data('/api/studio/settings');
  const env = { ...bindings, KOMA_DB: await mf.getD1Database('KOMA_DB'), KOMA_CONFIG: await mf.getKVNamespace('KOMA_CONFIG') };
  const credentials = {type:'authorized_user',client_id:'fixture-client',client_secret:'fixture-secret',refresh_token:'fixture-refresh'};
  await upsertColabAccount(env, credentials);
  const account = (await (await import('../src/standalone/colab-oauth.js')).listColabAccounts(env)).accounts[0];
  const valid = 'fixture-owner/fixture-models';
  assert.equal((await req('/api/studio/nodes','POST',{name:'managed',provider:'colab',managed:true,account_id:account.id,model_dataset:valid})).status,200);
  assert.equal((await req('/api/studio/nodes','POST',{name:'bad',provider:'colab',managed:true,account_id:account.id,model_dataset:'../private'})).status,400);
  const node = (await data('/api/studio/nodes')).items.find(item=>item.name==='managed');
  assert.equal(node.model_dataset,valid);
  const map = new Map(), storage = {get:async key=>structuredClone(map.get(key)),put:async(key,value)=>map.set(key,structuredClone(value)),list:async()=>new Map(),transaction:async fn=>fn(storage),getAlarm:async()=>null,setAlarm:async()=>{}};
  const controller = new RuntimeController({storage},env,{loadCredentials:async()=>({KOMA_RUNTIME_SOURCE_URL:'https://assets.example/runtime.tar.gz',KOMA_RUNTIME_SOURCE_SHA256:'a'.repeat(64),KOMA_KAGGLE_CREDENTIALS:JSON.stringify({username:'fixture',key:'fixture'})}),loadWorkflow:async()=>null});
  await controller.bindManagedNode(node.id);
  await controller.power('colab','on',origin,'/koma-colab');
  assert.equal((await controller.read()).start_config.KOMA_MODEL_DATASET,valid);
});
const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC', 'base64');
test('P2-3 definite node rejection fails the job and releases its durable reservation', async t => {
  let attempts=0; const { mf, req, data } = await fixture(t, async request => { if (new URL(request.url).pathname.endsWith('/health')) return Response.json({status:'ok',vram_gb:24}); attempts++; return new Response('upstream rejected before receipt',{status:422}); }); await data('/api/studio/settings');
  const env = { ...bindings, KOMA_DB: await mf.getD1Database('KOMA_DB'), KOMA_CONFIG: await mf.getKVNamespace('KOMA_CONFIG') };
  await saveRecord(env,'nodes','failing-node',{enabled:true,provider:'external',url:'https://failing.example.com',capabilities:['image'],vram_gb:24,max_concurrency:1});
  await saveSecrets(env,'nodes','failing-node',{api_key:'fixture-node-key'});
  await env.KOMA_DB.prepare("INSERT INTO generation_queue(id,provider,title,status,snapshot_json,created_at,updated_at) VALUES ('retry-row','kaggle','retry','queued',?,1,1)").bind(JSON.stringify({prompt:'retry',assigned_node_id:'failing-node'})).run();
  const response=await req('/api/queue'); assert.equal(response.status,200); assert.equal(attempts,1);
  const row=await env.KOMA_DB.prepare('SELECT snapshot_json,do_job_id,status FROM generation_queue WHERE id=?').bind('retry-row').first();
  assert.equal(row.do_job_id,''); assert.equal(JSON.parse(row.snapshot_json).assigned_node_id,undefined); assert.equal(row.status,'failed');
});

for (const failure of [502, 503, 504, 'disconnect', 'invalid-json']) test(`P2-3 uncertain submission retains ownership after ${failure}`, async t => {
  let posts = 0, receiptId;
  const {mf, data} = await fixture(t, async request => {
    const url = new URL(request.url);
    if (url.pathname === '/health') return Response.json({ok:true,vram_gb:24,load:0});
    if (request.method === 'POST' && url.pathname === '/koma-jobs') {
      posts++;
      receiptId = (await request.json()).id;
      if (failure === 'disconnect') throw new Error('response lost after receipt');
      return new Response('response lost after receipt', {status:failure === 'invalid-json' ? 200 : failure});
    }
    assert.equal(url.pathname, '/koma-jobs/' + receiptId);
    return Response.json({id:receiptId,phase:'running'});
  });
  await data('/api/studio/nodes','POST',{id:'owned-node',provider:'external',url:'https://owned.example.com',api_key:'fixture',capabilities:['image'],max_concurrency:1});
  const submitted = await data('/api/queue','POST',{prompt:'uncertain'});
  for (let index=0; index<3; index++) await data('/api/queue');
  const row = await (await mf.getD1Database('KOMA_DB')).prepare('SELECT * FROM generation_queue WHERE id=?').bind(submitted.items[0].id).first();
  assert.equal(posts,1);
  assert.equal(row.status,'running');
  assert.equal(row.do_job_id,receiptId);
  assert.equal(JSON.parse(row.snapshot_json).assigned_node_id,'owned-node');
});

test('P2-3 a missing receipt retries only the original node and id', async t => {
  const posts = [];
  const {data} = await fixture(t, async request => {
    const url = new URL(request.url);
    if (url.pathname === '/health') return Response.json({ok:true,vram_gb:24,load:0});
    if (request.method === 'POST') {
      const body = await request.json();
      posts.push({node:url.hostname,id:body.id});
      return Response.json({id:body.id,phase:'running'}, {status:posts.length === 1 ? 503 : 200});
    }
    return posts.length === 1 ? Response.json({error:'job not found'},{status:404}) : Response.json({phase:'running'});
  });
  await data('/api/studio/nodes','POST',{id:'retry-node',provider:'external',url:'https://retry.example.com',api_key:'fixture',capabilities:['image'],max_concurrency:1});
  await data('/api/queue','POST',{prompt:'retry only after absence'});
  const queue = await data('/api/queue');
  assert.equal(queue.stats.running,1);
  assert.equal(posts.length,2);
  assert.deepEqual(posts[1],posts[0]);
});

test('P1-2 ready exclusive LLM activity is sampled as llm', async t => {
  const {mf, data} = await fixture(t);
  await data('/api/studio/settings');
  const env = {...bindings,KOMA_DB:await mf.getD1Database('KOMA_DB'),KOMA_CONFIG:await mf.getKVNamespace('KOMA_CONFIG')};
  const credentials = {type:'authorized_user',client_id:'fixture-client',client_secret:'fixture-secret',refresh_token:'fixture-llm-refresh'};
  const {account} = await upsertColabAccount(env,credentials);
  await saveRecord(env,'nodes','llm-managed',{managed:true,provider:'colab',account_id:account.id});
  const values = new Map();
  const storage = {get:async key=>structuredClone(values.get(key)),put:async(key,value)=>values.set(key,structuredClone(value)),list:async({prefix})=>new Map([...values].filter(([key])=>key.startsWith(prefix))),transaction:async fn=>fn(storage),getAlarm:async()=>null,setAlarm:async()=>{}};
  const now = Date.now();
  const controller = new RuntimeController({storage},env,{now:()=>now,fetch:async url=>String(url).includes('oauth2')?Response.json({access_token:'fixture-access',expires_in:3600}):Response.json({currentBalance:20,consumptionRateHourly:2})});
  await controller.bindManagedNode('llm-managed');
  await controller.update({phase:'ready',desired:'on',boot_at:now/1000-60,ready_at:now/1000,provider_checked_at:now/1000,origin,base:'/koma-colab',control_url:origin+'/koma-colab'});
  controller.gateway = async()=>({accepting:true,ready:true,pending:2,idle_seconds:0,llm:{phase:'ready',mode:'exclusive',active_chats:2}});
  await controller.advance();
  const usage = await env.KOMA_DB.prepare('SELECT * FROM usage_ledger WHERE account_id=?').bind(account.id).all();
  assert.equal(usage.results.length,1);
  assert.equal(usage.results[0].mode,'llm');
});
let script;
test('P2-2 queue merges saved workflow values, enforces locks, and rejects forged named bundles', async t => {
  const { mf, req, data } = await fixture(t); await data('/api/studio/settings');
  const db = await mf.getD1Database('KOMA_DB');
  const bundle = {format:'koma-workflow/v1',workflow:{'1':{class_type:'KSampler',inputs:{steps:20,cfg:1,seed:2}}},sources:{models:{},nodes:{}}};
  await db.prepare('INSERT INTO workflows(name,bundle,workflow_hash) VALUES (?,?,?)').bind('QueueForm',JSON.stringify(bundle),'c'.repeat(64)).run();
  await data('/api/studio/workflow-form','POST',{wf:'QueueForm',values:{'1.steps':25},locked:['1.steps']});
  const queued = await data('/api/queue','POST',{prompt:'draw',wf:'QueueForm',workflow_values:{'1.cfg':2}});
  const snapshot = queued.items[0].snapshot;
  assert.deepEqual(snapshot.workflow_values,{'1.steps':25,'1.cfg':2});
  assert.deepEqual(snapshot.workflow_bundle.locked_values,{'1.steps':25});
  assert.equal(snapshot.workflow_bundle.workflow['1'].inputs.steps,20);
  assert.equal((await req('/api/queue','POST',{prompt:'draw',wf:'QueueForm',workflow_values:{'1.steps':30}})).status,409);
  assert.equal((await req('/api/queue','POST',{prompt:'draw',wf:'QueueForm',workflow_bundle:{workflow:{'1':{class_type:'KSampler',inputs:{steps:99}}}}})).status,400);
});
async function fixture(t, outbound) {
  script ||= (await build({ entryPoints: [fileURLToPath(new URL('../src/standalone/router.js', import.meta.url))], bundle: true, write: false, format: 'esm', platform: 'browser', target: 'es2022', external: ['cloudflare:workers'] })).outputFiles[0].text;
  const mf = new Miniflare(convertV4MiniflareOptions({ name: 'studio-phases', modules: true, script, compatibilityDate: '2026-11-17', bindings, d1Databases: ['KOMA_DB'], kvNamespaces: ['KOMA_CONFIG'], r2Buckets: ['KOMA_IMAGES'], outboundService: outbound || (() => new Response('No upstream', { status: 503 })) }));
  t.after(() => mf.dispose()); const cookie = 'koma_session=' + await makeSessionToken(bindings);
  const req = (path, method = 'GET', body, headers = {}) => mf.dispatchFetch(origin + '/koma' + path, { method, headers: { cookie, origin, 'content-type': 'application/json', ...headers }, ...(body === undefined ? {} : { body: JSON.stringify(body) }) });
  const data = async (path, method = 'GET', body) => { const response = await req(path, method, body); const value = await response.json(); assert.equal(response.status, 200, JSON.stringify(value)); return value; };
  return { mf, req, data };
}
test('Studio sessions, settings, records, encrypted secrets and portable backup round trip', async t => {
  const { mf, req, data } = await fixture(t);
  assert.equal((await req('/api/studio/settings', 'GET', undefined, { cookie: '', authorization: 'Bearer ' + bindings.KOMA_API_KEY })).status, 401);
  assert.equal((await req('/api/studio/cards', 'POST', {}, { origin: 'https://evil.test' })).status, 403);
  assert.equal((await req('/api/studio/settings', 'PUT', { budgets: { daily_cu: -1 } })).status, 400);
  await data('/api/studio/settings', 'PUT', { budgets: { enabled: true, daily_cu: 2 } });
  const conversation = (await data('/api/studio/conversations', 'POST', { title: 'Storyboard', messages: [{ role: 'user', content: 'Draw' }] })).item;
  const card = (await data('/api/studio/cards', 'POST', { name: 'Moss', prompt: 'green coat', reference_images: [], loras: [{ name: 'moss.safetensors', strength: 0.7 }] })).item;
  assert.equal((await data('/api/studio/cards/' + card.id)).item.prompt, 'green coat');
  const node = (await data('/api/studio/nodes', 'POST', { name: 'Local tunnel', provider: 'external', url: 'https://gpu.example.com', api_key: 'super-private-token', capabilities: ['image','llm'] })).item;
  assert.equal(node.api_key, undefined); assert.equal(node.configured, true);
  const notification = (await data('/api/studio/notifications', 'POST', { name: 'Discord', type: 'discord', url: 'https://discord.com/api/webhooks/secret-path', token: 'notification-secret', enabled: true })).item;
  const kv = await mf.getKVNamespace('KOMA_CONFIG'); const encrypted = await kv.get('studio-secret:v1:nodes:' + node.id); assert.ok(!encrypted.includes('super-private-token'));
  const snapshot = await data('/api/studio/backup'); const serialized = JSON.stringify(snapshot); for (const secret of ['super-private-token','notification-secret','secret-path']) assert.ok(!serialized.includes(secret));
  assert.equal(snapshot.media_included, false); assert.equal((await data('/api/studio/backup', 'POST', { snapshot })).ok, true);
  assert.equal((await data('/api/studio/conversations/' + conversation.id)).item.messages.length, 1);
  await data('/api/studio/notifications/' + notification.id, 'DELETE'); await data('/api/studio/cards/' + card.id, 'DELETE');
  assert.equal((await req('/api/studio/cards/' + card.id)).status, 404);
  for (const url of ['http://gpu.example.com','https://127.0.0.1','https://169.254.169.254','https://user:pass@gpu.example.com','https://gpu.example.com/?token=secret']) assert.equal((await req('/api/studio/nodes', 'POST', { provider: 'external', url })).status, 400);
});
test('Notebook channels validate presets and dispatch authenticated jobs without runtime bindings', async t => {
  const calls = [], keys = new Map();
  const {data, req, mf} = await fixture(t, async request => {
    const url = new URL(request.url);
    calls.push(request.method + ' ' + url.host + url.pathname);
    assert.equal(request.headers.get('authorization'), 'Bearer ' + keys.get(url.host));
    if (url.pathname === '/health') return Response.json({status:'ok', comfy_ready:true, vram_total_gb:31.5, capabilities:['image','video']});
    if (url.pathname === '/v1/models') return Response.json({data:[{id:'moss-image'}]});
    if (url.pathname === '/koma-jobs' && request.method === 'POST') {
      const body = await request.json();
      return Response.json({id:body.id, phase:'running'});
    }
    if (url.pathname.startsWith('/koma-jobs/')) return Response.json({id:url.pathname.split('/')[2], phase:'running'});
    return Response.json({ok:true});
  });
  const combos = [['modelscope','cpu'],['modelscope','gpu'],['modelscope','amd'],['amd','gpu']];
  const nodes = [];
  for (const [provider, instance_type] of combos) {
    const host = provider + '-' + instance_type + '.example.com';
    const key = 'private-' + provider + '-' + instance_type;
    keys.set(host, key);
    const item = (await data('/api/studio/nodes', 'POST', {name:host, provider, instance_type,
      url:'https://' + host, api_key:key, capabilities:['image','video'], max_concurrency:1})).item;
    nodes.push(item);
    assert.equal(item.instance_type, instance_type);
    assert.equal(item.configured, true);
    assert.equal(item.api_key, undefined);
    const kv = await mf.getKVNamespace('KOMA_CONFIG');
    assert.ok(!(await kv.get('studio-secret:v1:nodes:' + item.id)).includes(key));
    const health = await data('/api/studio/nodes/' + item.id + '/health', 'POST', {});
    assert.equal(health.item.health.vram_gb, 31.5);
    assert.equal(health.item.health.auth_status, 'verified');
    assert.deepEqual(calls.slice(-2), ['GET ' + host + '/health', 'GET ' + host + '/v1/models']);
    assert.equal((await req('/api/studio/nodes/' + item.id + '/power', 'POST', {action:'on'})).status, 400);
  }
  for (const patch of [{provider:'amd',instance_type:'cpu'}, {provider:'modelscope',instance_type:'invalid'}, {provider:'amd',managed:true}]) {
    assert.equal((await req('/api/studio/nodes', 'POST', {...patch, url:'https://valid.example.com'})).status, 400);
  }
  for (let index=0; index<nodes.length; index++) {
    await data('/api/queue', 'POST', {snapshot:{prompt:'Notebook ' + index, route_requirements:{min_vram:30}}});
  }
  assert.equal(new Set(calls.filter(call => call.startsWith('POST ') && call.endsWith('/koma-jobs')).map(call => call.split(' ')[1].split('/')[0])).size, 4);
  const backup = await data('/api/studio/backup');
  for (const key of keys.values()) assert.ok(!JSON.stringify(backup).includes(key));
  for (const record of backup.records.filter(record => record.kind === 'nodes')) {
    assert.equal(record.value.enabled, false);
    assert.equal(record.value.url, undefined);
    assert.ok(record.value.instance_type);
  }
});

test('Notebook public health alone never enables routing', async t => {
  let modelStatus;
  const { data, req } = await fixture(t, async request => {
    const path = new URL(request.url).pathname;
    assert.equal(request.headers.get('authorization'), 'Bearer private-test-key');
    if (path === '/health') return Response.json({status:'ok', capabilities:['image']});
    assert.equal(path, '/v1/models');
    return Response.json({error:'private-test-key'}, {status:modelStatus});
  });
  for (const provider of ['amd', 'modelscope']) {
    const node = (await data('/api/studio/nodes', 'POST', {name:provider, provider, instance_type:'gpu',
      url:'https://' + provider + '.example.com', api_key:'private-test-key', capabilities:['image']})).item;
    for (const [status, expected] of [[401,'rejected'], [403,'rejected'], [502,'unverified'], [200,'unverified']]) {
      modelStatus = status;
      const result = await data('/api/studio/nodes/' + node.id + '/health', 'POST', {});
      assert.equal(result.item.health.auth_status, expected);
      assert.equal(result.item.health.online, false);
      assert.deepEqual(result.item.health.capabilities, []);
      assert.ok(!JSON.stringify(result).includes('private-test-key'));
      assert.equal((await req('/api/studio/nodes/route', 'POST', {mode:'image'})).status, 409);
    }
  }
});

test('Studio external node routes by capability, VRAM, cost and load and dispatches queue receipts', async t => {
  const calls = []; const jobs = new Map(); let completed = false;
  const { data, req, mf } = await fixture(t, async request => {
    const url = new URL(request.url); calls.push(request.method + ' ' + url.hostname + url.pathname);
    assert.equal(request.headers.get('authorization'), 'Bearer fixture-node-key');
    if (url.pathname === '/health') return Response.json({ ok: true, vram_gb: 24, load: 0 });
    if (url.pathname === '/koma-jobs' && request.method === 'POST') { const body = await request.json(); jobs.set(body.id, body); return Response.json({ id: body.id, phase: 'running' }); }
    if (url.pathname.startsWith('/koma-jobs/')) { const id = url.pathname.split('/')[2]; return Response.json(completed ? { id, phase: 'complete', result: { data: [{ url: 'https://' + url.hostname + '/files/koma_1234_abcdef12.png' }] } } : { id, phase: 'running' }); }
    if (url.pathname === '/files/koma_1234_abcdef12.png') return new Response(png, { headers: { 'content-type': 'image/png' } });
    return new Response('Unexpected', { status: 500 });
  });
  const create = (name, cost, capabilities) => data('/api/studio/nodes', 'POST', { name, provider: 'external', url: 'https://' + name + '.example.com', api_key: 'fixture-node-key', vram_gb: 24, capabilities, cost_per_hour: cost, max_concurrency: 1 });
  const cheap = (await create('cheap', 0.1, ['image','video'])).item; await create('expensive', 2, ['image','video']);
  assert.equal((await data('/api/studio/nodes/route', 'POST', { min_vram: 24, needs_video: true })).item.id, cheap.id);
  assert.ok(!calls.some(call => call.endsWith('/v1/models')));
  assert.equal((await req('/api/studio/nodes/route', 'POST', { min_vram: 80 })).status, 409);
  const first = await data('/api/queue', 'POST', { snapshot: { prompt: 'hello', route_requirements: { min_vram: 24 } } });
  assert.equal(first.queue.items[0].status, 'running');
  await data('/api/queue', 'POST', { snapshot: { prompt: 'second', route_requirements: { min_vram: 24 } } });
  assert.equal(jobs.size, 2); assert.equal(new Set(calls.filter(item => item.startsWith('POST ') && item.endsWith('/koma-jobs')).map(item => item.split(' ')[1].split('/')[0])).size, 2);
  completed = true; const queue = await data('/api/queue'); assert.equal(queue.items.filter(item => item.status === 'done').length, 2);
  assert.equal((await req('/files/koma_1234_abcdef12.png')).status, 200);
  assert.ok(await (await mf.getR2Bucket('KOMA_IMAGES')).head('images/kaggle/koma_1234_abcdef12.png'));
});
test('Studio chat streams OpenAI SSE and persists assistant content, protocol accepts API bearer', async t => {
  const { data, req } = await fixture(t, async request => {
    const url = new URL(request.url); if (url.pathname === '/health') return Response.json({ ok: true, vram_gb: 24 });
    if (url.pathname === '/v1/chat/completions') { const body = await request.json(); if (!body.stream) return Response.json({ id: 'chat-fixture', choices: [{ message: { role: 'assistant', content: 'Non streaming' } }] }); return new Response('data: {"choices":[{"delta":{"content":"Hello "}}]}\n\ndata: {"choices":[{"delta":{"content":"Moss"}}]}\n\ndata: [DONE]\n\n', { headers: { 'content-type': 'text/event-stream' } }); }
    if (url.pathname === '/v1/models') return Response.json({ data: [{ id: 'local-text', object: 'model' }] }); return new Response('Unexpected', { status: 500 });
  });
  const node = (await data('/api/studio/nodes', 'POST', { provider: 'external', url: 'https://llm.example.com', api_key: 'key', capabilities: ['llm'], vram_gb: 24 })).item;
  const response = await req('/api/studio/chat', 'POST', { messages: [{ role: 'user', content: 'Hi' }], model: 'local-text', stream: true }); assert.equal(response.status, 200); assert.ok((await response.text()).includes('[DONE]'));
  const id = response.headers.get('x-koma-conversation-id'); assert.equal((await data('/api/studio/conversations/' + id)).item.messages.at(-1).content, 'Hello Moss');
  const protocol = await req('/v1/chat/completions', 'POST', { messages: [{ role: 'user', content: 'Hi' }], node_id: node.id }, { cookie: '', authorization: 'Bearer ' + bindings.KOMA_API_KEY }); assert.equal(protocol.status, 200); assert.equal((await protocol.json()).choices[0].message.content, 'Non streaming');
});
test('Studio dynamic workflow form locks values and lineage joins image/video, malformed restore is atomic', async t => {
  const { data, req, mf } = await fixture(t); await data('/api/studio/settings'); const db = await mf.getD1Database('KOMA_DB');
  const bundle = { format: 'koma-workflow/v1', workflow: { '1': { class_type: 'KSampler', inputs: { steps: 20, cfg: 1, seed: 2 } }, '2': { class_type: 'CLIPTextEncode', inputs: { text: 'old' } } }, sources: { models: {}, nodes: {} } };
  await db.prepare('INSERT INTO workflows(name,bundle,workflow_hash) VALUES (?,?,?)').bind('Custom', JSON.stringify(bundle), 'a'.repeat(64)).run();
  assert.equal((await data('/api/studio/workflow-form?wf=Custom')).fields.length, 4);
  const form = await data('/api/studio/workflow-form', 'POST', { wf: 'Custom', values: { '1.steps': 12, '2.text': 'new' }, locked: ['1.steps'], hidden: ['1.seed'] }); assert.equal(form.bundle.workflow['1'].inputs.steps, 12);
  assert.equal((await req('/api/studio/workflow-form', 'POST', { wf: 'Custom', values: { '1.steps': 13 } })).status, 409);
  for (const [name, meta] of [['koma_1_aaaaaaaa.png', {}], ['koma_2_bbbbbbbb.mp4', { parent_id: 'kaggle:koma_1_aaaaaaaa.png', operation: 'ref2v' }]]) await db.prepare('INSERT INTO gallery_images(provider,name,t,metadata,r2_key) VALUES (?,?,?,?,?)').bind('kaggle', name, 1, JSON.stringify(meta), 'images/kaggle/' + name).run();
  const lineage = await data('/api/studio/lineage?id=kaggle:koma_2_bbbbbbbb.mp4'); assert.equal(lineage.items.length, 2); assert.equal(lineage.edges[0].operation, 'ref2v');
  const backup = await data('/api/studio/backup'); assert.equal((await data('/api/studio/backup', 'POST', { snapshot: backup })).ok, true);
  assert.equal((await req('/api/studio/backup', 'POST', { version: 1, records: [{ kind: 'cards', id: 'valid', value: { name: 'valid' } }, { kind: 'credentials', id: 'no', value: {} }] })).status, 400);
  assert.equal((await req('/api/studio/cards/valid')).status, 404);
});
test('Official CU sampling validates schema and derives account identity, ledger budget emits notification and shuts down', async t => {
  const storageMap = new Map(); const storage = { get: async key => storageMap.get(key), put: async (key,value) => storageMap.set(key,value), transaction: async fn => fn(storage), getAlarm: async () => null, setAlarm: async () => {} };
  const controller = new RuntimeController({ storage }, { KOMA_COLAB_OAUTH: JSON.stringify({ client_id: 'client', client_secret: 'secret', refresh_token: 'refresh-account-one' }) }, { loadCredentials: async () => ({}), fetch: async url => url.includes('oauth2') ? Response.json({ access_token: 'token', expires_in: 3600 }) : Response.json({ currentBalance: 12, consumptionRateHourly: 2.5, assignmentsCount: 1 }) });
  const sample = await controller.sampleUsage('colab', 'video'); assert.equal(sample.remaining, 12); assert.equal(sample.burn_rate, 2.5); assert.match(sample.account_id, /^colab_[a-f0-9]{16}$/);
  let notificationCalls = 0; const { data, mf, req } = await fixture(t, async () => { notificationCalls++; return Response.json({ ok: true }); });
  assert.equal((await req('/api/studio/usage/sample', 'POST', { account_id: 'forged', remaining: 0 })).status, 400);
  await data('/api/studio/settings', 'PUT', { budgets: { enabled: true, daily_cu: 1 } });
  await data('/api/studio/notifications', 'POST', { type: 'webhook', url: 'https://hooks.example.com/events', events: ['budget_exceeded'] });
  const env = { ...bindings, KOMA_DB: await mf.getD1Database('KOMA_DB'), KOMA_CONFIG: await mf.getKVNamespace('KOMA_CONFIG') }; let stopped = 0;
  const context = { env, provider: 'colab', origin, base: '/koma-colab', fetcher: async () => { notificationCalls++; return Response.json({ ok: true }); }, runtimeState: { boot_at: Date.now() / 1000 - 60 }, requestPowerOff: async () => { stopped++; } };
  await recordUsage(context, { ...sample, remaining: 12, consumed: 0 }); const second = await recordUsage(context, { ...sample, remaining: 10, timestamp: Date.now() });
  assert.equal(second.item.consumed, 2); assert.equal(second.budget_tripped, true); assert.equal(stopped, 1); assert.equal(notificationCalls, 1);
  const usage = await data('/api/studio/usage?period=week'); assert.equal(usage.summary.by_mode.video, 2); assert.equal(usage.summary.by_account[sample.account_id], 2);
});
test('Studio ZIP streams PNG/video across independent deployments, validates CRC and traversal before restore and clears old node secrets', async t => {
  const source = await fixture(t); const target = await fixture(t); await source.data('/api/studio/settings'); await target.data('/api/studio/settings');
  const picture = await source.data('/api/gallery/import', 'POST', { image: png.toString('base64') });
  const tiny=await readFile(new URL('../../tests/fixtures/tiny_video.mp4',import.meta.url));const mp4 = new Uint8Array(tiny.length+5 * 1024 * 1024+8);mp4.set(tiny);new DataView(mp4.buffer).setUint32(tiny.length,5*1024*1024+8);mp4.set(new TextEncoder().encode('free'),tiny.length+4);
  const cookie = 'koma_session=' + await makeSessionToken(bindings);
  const imported = await source.mf.dispatchFetch(origin + '/koma/api/gallery/media', { method: 'POST', headers: { cookie, origin, 'content-type': 'video/mp4' }, body: mp4 }); assert.equal(imported.status, 200); const video = (await imported.json()).item;
  const sourceDb=await source.mf.getD1Database('KOMA_DB');
  await sourceDb.prepare('UPDATE gallery_images SET metadata=? WHERE provider=? AND name=?').bind(JSON.stringify({poster_name:picture.item.name,parent_id:'kaggle:'+picture.item.name,operation:'ref2v',project:'ArchiveProject'}),'kaggle',video.name).run();
  await source.data('/api/gallery/projects','POST',{name:'ArchiveProject'});
  await source.data('/api/studio/cards','POST',{id:'archive-card',name:'Archive character',prompt:'green coat',reference_images:[{provider:'kaggle',name:picture.item.name}],loras:[]});
  await sourceDb.prepare('INSERT INTO workflows(name,bundle,workflow_hash) VALUES (?,?,?)').bind('ArchiveWorkflow',JSON.stringify({format:'koma-workflow/v1',workflow:{'1':{class_type:'CLIPTextEncode',inputs:{text:'archive'}}},sources:{models:{},nodes:{}}}),'a'.repeat(64)).run();
  await sourceDb.prepare('UPDATE artist_library SET entries=?,revision=revision+1 WHERE id=1').bind(JSON.stringify([{id:'archive-artist',name:'Archive Artist',prompt:'clean lineart'}])).run();
  const node = (await source.data('/api/studio/nodes', 'POST', { id: 'shared-node', provider: 'external', url: 'https://gpu.example.com', api_key: 'old-key', capabilities: ['image'] })).item;
  await target.data('/api/studio/nodes', 'POST', { id: node.id, provider: 'external', url: 'https://other.example.com', api_key: 'another-old-key', capabilities: ['image'] });
  const backup = await source.req('/api/studio/backup?format=zip'); assert.equal(backup.status,200); assert.equal(backup.headers.get('content-type'),'application/zip'); const zip = new Uint8Array(await backup.arrayBuffer()); assert.ok(zip.length > mp4.length);
  if (process.env.KOMA_EXPORT_CF_BACKUP) await writeFile(process.env.KOMA_EXPORT_CF_BACKUP,zip);
  const restore = body => target.mf.dispatchFetch(origin + '/koma/api/studio/backup/archive', { method: 'POST', headers: { cookie, origin, 'content-type': 'application/zip' }, body });
  const result = await restore(zip); const restored = await result.json(); assert.equal(result.status,200,JSON.stringify(restored)); assert.equal(restored.restored_media,2); assert.equal(restored.media_included,true);
  const file = await target.req('/files/' + video.name); assert.equal(file.status,200); assert.equal((await file.arrayBuffer()).byteLength,mp4.length); assert.equal((await target.req('/files/' + picture.item.name)).status,200);
  const targetDb=await target.mf.getD1Database('KOMA_DB');const restoredMeta=JSON.parse((await targetDb.prepare('SELECT metadata FROM gallery_images WHERE provider=? AND name=?').bind('kaggle',video.name).first()).metadata);assert.equal(restoredMeta.parent_id,'kaggle:'+picture.item.name);assert.equal(restoredMeta.poster_name,picture.item.name);assert.equal(restoredMeta.project,'ArchiveProject');assert.equal((await target.data('/api/studio/cards/archive-card')).item.prompt,'green coat');assert.ok(await targetDb.prepare("SELECT 1 FROM workflows WHERE name='ArchiveWorkflow'").first());assert.ok(await targetDb.prepare("SELECT 1 FROM gallery_projects WHERE name='ArchiveProject'").first());assert.equal(JSON.parse((await targetDb.prepare('SELECT entries FROM artist_library WHERE id=1').first()).entries)[0].name,'Archive Artist');
  const resetNode = (await target.data('/api/studio/nodes/' + node.id)).item; assert.equal(resetNode.enabled,false); assert.equal(resetNode.configured,false); assert.equal(resetNode.url,undefined); assert.equal(await (await target.mf.getKVNamespace('KOMA_CONFIG')).get('studio-secret:v1:nodes:'+node.id),null);
  const damaged = zip.slice(); const view = new DataView(damaged.buffer); let mediaOffset = -1; for(let i=0;i<damaged.length-30;i++) if(view.getUint32(i,true)===0x04034b50){const n=view.getUint16(i+26,true);const name=new TextDecoder().decode(damaged.subarray(i+30,i+30+n));if(name.endsWith('.mp4')){mediaOffset=i+30+n+view.getUint16(i+28,true);break;}} assert.ok(mediaOffset>0); damaged[mediaOffset+100]^=1; assert.equal((await restore(damaged)).status,400);
  const malicious = zip.slice(); const needle = new TextEncoder().encode('media/kaggle/'); for(let i=0;i<malicious.length-needle.length;i++){if(needle.every((byte,j)=>malicious[i+j]===byte)){malicious.set(new TextEncoder().encode('../xx/kaggle/'),i);}} assert.equal((await restore(malicious)).status,400);
  const bucket = await target.mf.getR2Bucket('KOMA_IMAGES'); assert.equal((await bucket.list({prefix:'studio-restore/'})).objects.length,0);
});
test('Studio live workflow form uses supplied frozen bundle and real range/enumeration schema without activation', async t => {
  const { mf,data }=await fixture(t);await data('/api/studio/settings'); const db=await mf.getD1Database('KOMA_DB'); const bundle={workflow:{'1':{class_type:'KSampler',inputs:{steps:20,sampler_name:'euler'}}}}; await db.prepare('INSERT INTO workflows(name,bundle,workflow_hash) VALUES (?,?,?)').bind('Live',JSON.stringify(bundle),'a'.repeat(64)).run();
  const env={...bindings,KOMA_DB:db,KOMA_CONFIG:await mf.getKVNamespace('KOMA_CONFIG'),KOMA_IMAGES:await mf.getR2Bucket('KOMA_IMAGES'),KOMA_RUNTIMES:{getByName(){return {snapshot:async()=>({phase:'ready',url:'https://gpu.fixture',gateway_key:'key'})};}}}; const calls=[];
  const context={env,provider:'kaggle',base:'/koma',origin,auth:{session:true},request:new Request(origin+'/koma/api/studio/workflow-form?wf=Live'),fetcher:async (url,options)=>{calls.push(new URL(url).pathname);const body=JSON.parse(options.body);assert.deepEqual(body.workflow_bundle,bundle);return Response.json({ok:true,bundle,form:{wf:'Live',groups:[{title:'Sampler',fields:[{id:'1.steps',node_id:'1',input:'steps',type:'number',value:20,min:1,max:50},{id:'1.sampler_name',node_id:'1',input:'sampler_name',type:'select',value:'euler',options:['euler','dpmpp']}]}],values:{'1.steps':20,'1.sampler_name':'euler'}}});}};
  const response=await handleStudioApi(context,'/api/studio/workflow-form'); const form=await response.json(); assert.equal(response.status,200);assert.equal(form.verified,true);assert.equal(form.fields[0].max,50);assert.deepEqual(form.fields[1].options,['euler','dpmpp']);assert.deepEqual(calls,['/workflow/form']);
});
test('Managed Colab nodes isolate Durable Objects, account credentials, allocation ownership, callbacks and confirmed shutdown', async t => {
  const root=fileURLToPath(new URL('../',import.meta.url));
  const managedScript=(await build({stdin:{contents:
    "import {handleRequest} from './src/standalone/router.js';import {KomaRuntime} from './src/standalone/runtime.js';export class TestRuntime extends KomaRuntime{async alarm(){}async tick(){const state=await this.controller.read();if(state.desired==='off')await this.controller.stop(state);else await this.controller.bootColab(state);}async inspect(){return this.controller.read();}}export default{async fetch(request,env,ctx){const url=new URL(request.url);if(url.pathname==='/__inspect'||url.pathname==='/__tick'){const stub=env.KOMA_RUNTIMES.getByName('node:'+url.searchParams.get('id'));if(url.pathname==='/__tick')await stub.tick();return Response.json(await stub.inspect());}return handleRequest(request,env,ctx);}};",
    resolveDir:root,sourcefile:'managed-test.js'},bundle:true,write:false,format:'esm',platform:'browser',target:'es2022',external:['cloudflare:workers']})).outputFiles[0].text;
  const allocationCalls=[],releaseCalls=[],assigned=new Map();
  const mf=new Miniflare(convertV4MiniflareOptions({name:'managed-studio',modules:true,script:managedScript,compatibilityDate:'2026-11-17',bindings:{...bindings,KOMA_MODEL_DATASET:'',KOMA_RUNTIME_SOURCE_URL:origin+'/api/runtime-source',KOMA_RUNTIME_SOURCE_SHA256:'a'.repeat(64)},durableObjects:{KOMA_RUNTIMES:{className:'TestRuntime',useSQLite:true}},d1Databases:['KOMA_DB'],kvNamespaces:['KOMA_CONFIG'],r2Buckets:['KOMA_IMAGES'],outboundService:async request=>{
    const url=new URL(request.url);
    if(url.hostname==='oauth2.googleapis.com'){const form=new URLSearchParams(await request.text());return Response.json({access_token:'access-'+form.get('refresh_token'),expires_in:3600});}
    const token=request.headers.get('authorization');
    if(url.pathname.endsWith('/assign')){if(request.method==='GET')return Response.json({token:'allocation-handshake'});const endpoint=token.endsWith('account-one')?'endpoint-one':'endpoint-two';allocationCalls.push({token,uuid:url.searchParams.get('nbh'),endpoint});assigned.set(token,endpoint);return Response.json({endpoint,accelerator:'T4'});}
    if(url.pathname.endsWith('/assignments'))return Response.json({assignments:assigned.has(token)?[{endpoint:assigned.get(token)}]:[]});
    if(url.pathname.includes('/unassign/')){const endpoint=url.pathname.split('/').at(-1);if(request.method==='POST'){releaseCalls.push({token,endpoint});assert.equal(assigned.get(token),endpoint);assigned.delete(token);return Response.json({ok:true});}return Response.json({token:'release-handshake'});}
    return new Response('Unexpected mock upstream',{status:500});
  }}));t.after(()=>mf.dispose());const cookie='koma_session='+await makeSessionToken(bindings);
  const req=(path,method='GET',body)=>mf.dispatchFetch(origin+path,{method,headers:{cookie,origin,'content-type':'application/json'},...(body===undefined?{}:{body:JSON.stringify(body)})});
  const data=async(path,method='GET',body)=>{const response=await req(path,method,body);const value=await response.json();assert.equal(response.status,200,JSON.stringify(value));return value;};
  const credentials=refresh_token=>({type:'authorized_user',client_id:'fixture.apps.googleusercontent.com',client_secret:'fixture-secret',refresh_token});
  const one=(await data('/koma/api/colab-accounts','POST',{credentials:credentials('account-one')})).account;const two=(await data('/koma/api/colab-accounts','POST',{credentials:credentials('account-two')})).account;
  const db=await mf.getD1Database('KOMA_DB');const bundle={workflow:{'1':{class_type:'CLIPTextEncode',inputs:{text:'hello'}}}};await db.prepare('INSERT INTO workflows(name,bundle,workflow_hash) VALUES (?,?,?)').bind('Managed',JSON.stringify(bundle),'b'.repeat(64)).run();await db.prepare("UPDATE workflow_selection SET active='Managed' WHERE provider='colab'").run();
  const nodeOne=(await data('/koma/api/studio/nodes','POST',{id:'managed-one',name:'Account one',provider:'colab',managed:true,account_id:one.id,accelerator:'T4',capabilities:['image','llm']})).item;
  const nodeTwo=(await data('/koma/api/studio/nodes','POST',{id:'managed-two',name:'Account two',provider:'colab',managed:true,account_id:two.id,accelerator:'T4',capabilities:['image']})).item;
  for(const node of [nodeOne,nodeTwo])assert.equal((await data('/koma/api/studio/nodes/'+node.id+'/power','POST',{action:'on'})).status.phase,'booting');
  const beforeOne=await data('/__inspect?id='+nodeOne.id),beforeTwo=await data('/__inspect?id='+nodeTwo.id);assert.notEqual(beforeOne.request_id,beforeTwo.request_id);assert.notEqual(beforeOne.gateway_key,beforeTwo.gateway_key);assert.equal(JSON.parse(beforeOne.start_config.KOMA_COLAB_OAUTH).refresh_token,'account-one');assert.equal(JSON.parse(beforeTwo.start_config.KOMA_COLAB_OAUTH).refresh_token,'account-two');assert.ok(beforeOne.control_url.includes('/__node/'+nodeOne.id));
  assert.equal((await req('/koma/api/studio/nodes/'+nodeOne.id,'PUT',{account_id:two.id})).status,409);assert.equal((await req('/koma/api/studio/nodes/'+nodeOne.id,'DELETE')).status,409);assert.equal((await req('/koma/api/colab-accounts/'+one.id,'DELETE')).status,409);
  for(const node of [nodeOne,nodeTwo]){await data('/__tick?id='+node.id,'POST',{});await data('/__tick?id='+node.id,'POST',{});}assert.equal(allocationCalls.length,2);assert.notEqual(allocationCalls[0].uuid,allocationCalls[1].uuid);assert.notEqual(allocationCalls[0].token,allocationCalls[1].token);
  const boot=await data('/koma/__node/'+nodeOne.id+'/api/runtime-bootstrap','POST',{provider:'colab',request_id:beforeOne.request_id,ticket:beforeOne.bootstrap_ticket});assert.ok(boot.source_url.includes('node_id=managed-one'));assert.equal(boot.gateway_key,beforeOne.gateway_key);assert.equal(JSON.stringify(boot).includes('account-one'),false);
  assert.equal((await req('/koma/__node/'+nodeTwo.id+'/api/runtime-bootstrap','POST',{provider:'colab',request_id:beforeOne.request_id,ticket:beforeOne.bootstrap_ticket})).status,403);
  assert.equal((await req('/koma/api/studio/nodes/'+nodeOne.id+'/power','POST',{action:'off'})).status,200);await data('/__tick?id='+nodeOne.id,'POST',{});assert.equal(releaseCalls.length,1);assert.equal(releaseCalls[0].endpoint,'endpoint-one');assert.equal((await data('/koma/api/studio/nodes/'+nodeOne.id+'/status')).status.phase,'stopping');await data('/__tick?id='+nodeOne.id,'POST',{});assert.equal((await data('/koma/api/studio/nodes/'+nodeOne.id+'/status')).status.confirmed,true);assert.equal((await data('/koma/api/studio/nodes/'+nodeTwo.id+'/status')).status.phase,'deploying');assert.equal(assigned.size,1);
});

test('Concurrent queue polling reserves node capacity atomically and retains uncertain submission ownership', async t => {
  const jobs=new Map(); let loseFirstResponse=true;
  const {mf,data,req}=await fixture(t,async request=>{
    const url=new URL(request.url);
    if(url.pathname==='/health')return Response.json({ok:true,vram_gb:24,load:0});
    if(url.pathname==='/koma-jobs'&&request.method==='POST'){
      const body=await request.json(); const previous=jobs.get(body.id); if(previous)assert.equal(previous,url.hostname,'an accepted job must never move to another node'); jobs.set(body.id,url.hostname);
      if(loseFirstResponse){loseFirstResponse=false;return Response.json({error:'response lost after acceptance'},{status:503});}
      return Response.json({id:body.id,phase:'running'});
    }
    if(url.pathname.startsWith('/koma-jobs/'))return Response.json({id:url.pathname.split('/')[2],phase:'running'});
    return new Response('Unexpected mock upstream',{status:500});
  });
  for(const id of ['node-one','node-two'])await data('/api/studio/nodes','POST',{id,provider:'external',url:'https://'+id+'.example.com',api_key:'key',capabilities:['image'],max_concurrency:1});
  const db=await mf.getD1Database('KOMA_DB');
  for(let index=0;index<3;index++)await db.prepare("INSERT INTO generation_queue(id,provider,title,status,snapshot_json,error,do_job_id,created_at,started_at,completed_at,updated_at) VALUES (?,'kaggle','race','queued',?,'','',?,0,0,?)").bind('race-'+index,JSON.stringify({prompt:'race '+index}),index+1,index+1).run();
  await Promise.all(Array.from({length:6},()=>data('/api/queue')));
  const queue=await data('/api/queue');assert.equal(queue.stats.running,2);assert.equal(queue.stats.queued,1);assert.equal(jobs.size,2);assert.equal(new Set(jobs.values()).size,2);
  const assigned=queue.items.filter(item=>item.status==='running');for(const item of assigned)assert.ok(item.snapshot.assigned_node_id);
  assert.equal((await req('/api/studio/nodes/'+assigned[0].snapshot.assigned_node_id,'DELETE')).status,409);
  assert.equal((await req('/api/studio/nodes/'+assigned[0].snapshot.assigned_node_id,'PUT',{url:'https://changed.example.com'})).status,409);
});

test('Cache settings preserve prefetch and safe model targets and proxy configuration/fetch to the chosen node', async t=>{
  const calls=[];const {data,req}=await fixture(t,async request=>{const url=new URL(request.url);calls.push({host:url.hostname,path:url.pathname,body:await request.json()});return Response.json({ok:true});});
  const node=(await data('/api/studio/nodes','POST',{id:'cache-node',provider:'external',url:'https://cache.example.com',api_key:'cache-key',capabilities:['image']})).item;
  const cache={max_gb:40,low_watermark_gb:4,drive_root:'/content/drive/MyDrive/models',prefetch:false,sources:[{name:'style.safetensors',source:'hf',repo:'owner/repo',filename:'style.safetensors',sha256:'a'.repeat(64),size:100,target:'loras/style.safetensors'}]};
  await data('/api/studio/cache/config','PUT',{cache,node_id:node.id});await data('/api/studio/cache/fetch','POST',{all:true,node_id:node.id});
  assert.equal((await data('/api/studio/settings')).settings.cache.prefetch,false);assert.deepEqual(calls.map(item=>item.path),['/cache/config','/cache/config','/cache/fetch']);assert.ok(calls.every(item=>item.host==='cache.example.com'));assert.equal(calls[0].body.sources[0].target,'loras/style.safetensors');assert.deepEqual(calls.at(-1).body,{all:true});
  assert.equal((await req('/api/studio/settings','PUT',{cache:{prefetch:'true'}})).status,400);
  for(const target of ['../bad.safetensors','loras/../bad.safetensors','loras//bad.safetensors','loras/a.exe','loras/a\\b.safetensors','loras/a:s.safetensors'])assert.equal((await req('/api/studio/settings','PUT',{cache:{sources:[{...cache.sources[0],target}]}})).status,400,target);
  for(const name of ['style','../style.safetensors','a//b.safetensors','a.exe'])assert.equal((await req('/api/studio/settings','PUT',{cache:{sources:[{...cache.sources[0],name}]}})).status,400,name);
  for(const override of [{sha256:''},{size:501*1024**3},{source:'r2',url:'http://cdn.example.com/model.safetensors'}])assert.equal((await req('/api/studio/settings','PUT',{cache:{sources:[{...cache.sources[0],...override}]}})).status,400);
});

test('JSON backup rejects tombstones and malformed collection containers before mutating records',async t=>{
  const {data,req,mf}=await fixture(t);await data('/api/studio/settings');const db=await mf.getD1Database('KOMA_DB');const name='koma_1234_abcdef12.png';await db.prepare('INSERT INTO gallery_deleted(provider,name,deleted_at) VALUES (?,?,?)').bind('kaggle',name,Date.now()).run();
  const record={kind:'cards',id:'should-stay-absent',value:{name:'No mutation'}};
  assert.equal((await req('/api/studio/backup','POST',{version:1,records:[record],gallery:[{provider:'kaggle',name,metadata:{}}]})).status,409);assert.equal((await req('/api/studio/cards/'+record.id)).status,404);
  assert.equal((await req('/api/studio/backup','POST',{version:1,records:[record],gallery:{bad:true}})).status,400);assert.equal((await req('/api/studio/cards/'+record.id)).status,404);
});

test('Python exported ZIP restores media and usage in a real Worker',async t=>{
  const directory=await mkdtemp(join(tmpdir(),'koma-migration-'));t.after(()=>rm(directory,{recursive:true,force:true}));
  const input=process.env.KOMA_IMPORT_PY_BACKUP||join(directory,'python.zip');
  const output=process.env.KOMA_EXPORT_CF_BACKUP||join(directory,'cloudflare.zip');
  if(!process.env.KOMA_IMPORT_PY_BACKUP)execFileSync('python',['-X','utf8','-m','pytest','tests/test_studio_backend.py','-k','test_streamed_archive_roundtrip_and_media_digest','-q'],{cwd:fileURLToPath(new URL('../../',import.meta.url)),env:{...process.env,KOMA_DISABLE_QUEUE_WORKER:'1',KOMA_EXPORT_PY_BACKUP:input},stdio:'pipe'});
  const {mf,data}=await fixture(t);await data('/api/studio/settings');const cookie='koma_session='+await makeSessionToken(bindings);
  const response=await mf.dispatchFetch(origin+'/koma/api/studio/backup/archive',{method:'POST',headers:{cookie,origin,'content-type':'application/zip'},body:await readFile(input)});const result=await response.json();assert.equal(response.status,200,JSON.stringify(result));assert.equal(result.restored_media,2);assert.equal((await (await mf.getD1Database('KOMA_DB')).prepare('SELECT COUNT(*) AS n FROM usage_ledger').first()).n,2);
  const db=await mf.getD1Database('KOMA_DB'),rows=(await db.prepare('SELECT * FROM gallery_images ORDER BY name').all()).results;const video=rows.find(row=>row.name.endsWith('.mp4'));assert.ok(video);assert.equal(rows.length,1);const meta=JSON.parse(video.metadata);assert.ok(meta.poster_name.endsWith('.png'));assert.equal(meta.parent_id,'kaggle:'+meta.poster_name);
  for(const path of ['/files/'+video.name,'/api/gallery/kaggle/'+video.name+'/thumbnail']){const asset=await mf.dispatchFetch(origin+'/koma'+path,{headers:{cookie}});assert.equal(asset.status,200,path);await asset.body.cancel();}
  const exported=await mf.dispatchFetch(origin+'/koma/api/studio/backup?format=zip',{headers:{cookie}});assert.equal(exported.status,200);await writeFile(output,Buffer.from(await exported.arrayBuffer()));
  assert.ok(await db.prepare("SELECT 1 FROM gallery_projects WHERE name='ArchiveProject'").first());assert.ok(await db.prepare("SELECT 1 FROM workflows WHERE name='ArchiveWorkflow'").first());assert.equal((await data('/api/studio/cards/archive-card')).item.prompt,'green coat');assert.equal(JSON.parse((await db.prepare('SELECT entries FROM artist_library WHERE id=1').first()).entries)[0].name,'Archive Artist');
  const archive=await readFile(input);for(const row of rows){const needle=Buffer.from('media/'+row.provider+'/'+row.name);let start=archive.indexOf(needle);assert.ok(start>=30);const header=start-30;assert.equal(archive.readUInt32LE(header),0x04034b50);const size=archive.readUInt32LE(header+18),offset=start+archive.readUInt16LE(header+26)+archive.readUInt16LE(header+28);const stored=archive.subarray(offset,offset+size);const asset=await (await mf.getR2Bucket('KOMA_IMAGES')).get('images/'+row.provider+'/'+row.name);assert.deepEqual(new Uint8Array(await asset.arrayBuffer()),new Uint8Array(stored));}
  if(!process.env.KOMA_EXPORT_CF_BACKUP)execFileSync('python',['-X','utf8','-m','pytest','tests/test_studio_backend.py','-k','test_cloudflare_exported_archive_restores_in_python','-q'],{cwd:fileURLToPath(new URL('../../',import.meta.url)),env:{...process.env,KOMA_DISABLE_QUEUE_WORKER:'1',KOMA_IMPORT_CF_BACKUP:output},stdio:'pipe'});
});

test('Every Studio management domain rejects bearer-only and cross-origin writes with no-store errors',async t=>{
  const {req}=await fixture(t);
  const paths=[['PUT','/settings'],['POST','/chat'],['POST','/usage/sample'],['POST','/nodes/route'],['POST','/nodes/missing/health'],['POST','/nodes/missing/power'],['POST','/nodes'],['POST','/cards'],['POST','/conversations'],['POST','/notifications'],['POST','/notifications/test'],['POST','/workflow-form'],['POST','/backup'],['POST','/backup/archive'],['PUT','/cache/config'],['POST','/cache/fetch'],['POST','/llm/start']];
  for(const [method,path] of paths){const route='/api/studio'+path;for(const headers of [{cookie:'',authorization:'Bearer '+bindings.KOMA_API_KEY},{origin:'https://evil.test'},{origin:''}]){const response=await req(route,method,{},headers);assert.equal(response.status,headers.cookie===''?401:403,method+' '+route);assert.equal(response.headers.get('cache-control'),'no-store');}}
});

test('Queue notifications attach controlled R2 image bytes to Telegram, Discord and ntfy without private URLs',async t=>{
  const {mf,data}=await fixture(t);const picture=(await data('/api/gallery/import','POST',{image:png.toString('base64')})).item;
  for(const type of ['telegram','discord','ntfy','webhook'])await data('/api/studio/notifications','POST',{type,token:type==='telegram'?'12345:fixture-token':'fixture-token',...(type==='telegram'?{chat_id:'123'}:{url:'https://hooks.example.com/'+type}),events:['queue_complete']});
  const calls=[];const context={env:{...bindings,KOMA_DB:await mf.getD1Database('KOMA_DB'),KOMA_CONFIG:await mf.getKVNamespace('KOMA_CONFIG'),KOMA_IMAGES:await mf.getR2Bucket('KOMA_IMAGES')},origin,provider:'kaggle',base:'/koma',fetcher:async(url,options)=>{calls.push({url:String(url),...options});return Response.json({ok:true});}};
  assert.ok((await emitStudioEvent(context,'queue_complete',{message:'1件作品完成',thumbnail:'/koma/api/gallery/kaggle/'+picture.name+'/thumbnail'},'notify-image')).every(item=>item.ok));assert.equal(calls.length,4);
  const telegram=calls.find(call=>call.url.endsWith('/sendPhoto'));assert.ok(telegram.body instanceof FormData);assert.deepEqual(new Uint8Array(await telegram.body.get('photo').arrayBuffer()),new Uint8Array(png));assert.equal(telegram.body.get('chat_id'),'123');
  const discord=calls.find(call=>call.url.endsWith('/discord'));assert.ok(discord.body instanceof FormData);assert.ok(discord.body.get('files[0]'));assert.ok(!discord.body.get('payload_json').includes('/api/gallery'));
  const ntfy=calls.find(call=>new URL(call.url).pathname==='/ntfy');assert.ok(ntfy.body instanceof ArrayBuffer);assert.equal(ntfy.headers.authorization,'Bearer fixture-token');assert.ok(new URL(ntfy.url).searchParams.get('message').includes('1件作品完成'));for(const call of calls)new Headers(call.headers);
  const webhook=calls.find(call=>call.url.endsWith('/webhook'));assert.ok(!webhook.body.includes('/api/gallery'));assert.ok(calls.every(call=>!JSON.stringify(call.headers).includes(bindings.KOMA_API_KEY)));
  assert.deepEqual(await emitStudioEvent(context,'queue_complete',{thumbnail:'https://evil.example.com/api/gallery/kaggle/'+picture.name+'/thumbnail'},'notify-image'),[]);
});

test('Routing rejects degraded HTTP-200 engines and intersects live capabilities with configured capabilities',async t=>{
  const {data,req}=await fixture(t,async request=>{const host=new URL(request.url).hostname;return Response.json(host.startsWith('degraded')?{status:'degraded',comfy_ready:false}:{status:'ok',comfy_ready:false,llm_ready:true,capabilities:['llm']});});
  await data('/api/studio/nodes','POST',{id:'degraded',provider:'external',url:'https://degraded.example.com',api_key:'key',capabilities:['image','video','llm']});
  await data('/api/studio/nodes','POST',{id:'llm-only',provider:'external',url:'https://llm.example.com',api_key:'key',capabilities:['image','video','llm']});
  assert.equal((await req('/api/studio/nodes/route','POST',{mode:'image'})).status,409);assert.equal((await req('/api/studio/nodes/route','POST',{needs_video:true})).status,409);assert.equal((await data('/api/studio/nodes/route','POST',{mode:'llm'})).item.id,'llm-only');assert.equal((await data('/api/studio/nodes/degraded')).item.health.online,false);
});

test('Session CU budgets count only the sampled account and mode transitions charge the previous interval',async t=>{
  const {data,mf}=await fixture(t);await data('/api/studio/settings','PUT',{budgets:{enabled:true,session_cu:5}});const env={...bindings,KOMA_DB:await mf.getD1Database('KOMA_DB'),KOMA_CONFIG:await mf.getKVNamespace('KOMA_CONFIG')};let stopped=0;const now=Date.now();const context={env,provider:'colab',origin,base:'/koma-colab',runtimeState:{boot_at:(now-10000)/1000},requestPowerOff:async()=>{stopped++;}};
  await recordUsage(context,{account_id:'other',mode:'image',remaining:10,consumed:9,timestamp:now-5000});stopped=0;
  await recordUsage(context,{account_id:'sampled',mode:'image',remaining:20,timestamp:now-4000});const first=await recordUsage(context,{account_id:'sampled',mode:'video',remaining:18,timestamp:now-3000});assert.equal(first.budget_tripped,false);assert.equal(stopped,0);assert.equal(first.item.mode,'image');
  const second=await recordUsage(context,{account_id:'sampled',mode:'llm',remaining:14,timestamp:now-2000});assert.equal(second.item.mode,'video');assert.equal(second.budget_tripped,true);assert.equal(stopped,1);
});

test('Budget guard persists in D1, freezes queued dispatch and protocols until budget values change',async t=>{
  let submitted=0;const {data,req,mf}=await fixture(t,async request=>{if(new URL(request.url).pathname==='/health')return Response.json({ok:true});submitted++;return Response.json({phase:'running'});});
  await data('/api/studio/nodes','POST',{id:'budget-node',provider:'external',url:'https://budget.example.com',api_key:'key',capabilities:['image']});
  await data('/api/studio/settings','PUT',{budgets:{enabled:true,daily_cu:1}});
  const env={...bindings,KOMA_DB:await mf.getD1Database('KOMA_DB'),KOMA_CONFIG:await mf.getKVNamespace('KOMA_CONFIG')};
  await recordUsage({env,provider:'colab',origin,base:'/koma-colab',requestPowerOff:async()=>{}},{account_id:'budget-account',mode:'idle',remaining:10,consumed:2});
  assert.equal((await getRecord(env,'guards','budget')).blocked,true);
  const queued=await data('/api/queue','POST',{snapshot:{prompt:'remain queued'}});assert.equal(queued.queue.stats.queued,1);assert.equal(queued.queue.stats.running,0);assert.equal(submitted,0);
  await data('/api/queue');assert.equal(submitted,0);
  assert.equal((await req('/api/studio/chat','POST',{messages:[{role:'user',content:'blocked'}]})).status,409);
  assert.equal((await req('/v1/images/generations','POST',{prompt:'blocked'})).status,409);
  const map=new Map(),storage={get:async key=>map.get(key),put:async(key,value)=>map.set(key,value),transaction:async fn=>fn(storage),getAlarm:async()=>null,setAlarm:async()=>{}};const controller=new RuntimeController({storage},env,{loadCredentials:async()=>({})});
  await assert.rejects(controller.power('colab','on',origin,'/koma-colab'),error=>error.status===409);
  await data('/api/studio/settings','PUT',{llm:{context_length:8192}});assert.equal((await getRecord(env,'guards','budget')).blocked,true);
  await data('/api/studio/settings','PUT',{budgets:{daily_cu:1}});assert.equal((await getRecord(env,'guards','budget')).blocked,true);
  await data('/api/studio/settings','PUT',{budgets:{daily_cu:3}});assert.equal(await getRecord(env,'guards','budget'),null);
  await data('/api/queue');assert.equal(submitted,1);
});

test('Concurrent account balance samples charge each CU once and ignore stale samples',async t=>{
  const {data,mf}=await fixture(t);await data('/api/studio/settings');const env={...bindings,KOMA_DB:await mf.getD1Database('KOMA_DB'),KOMA_CONFIG:await mf.getKVNamespace('KOMA_CONFIG')};const context={env,provider:'colab',origin,base:'/koma-colab'},now=Date.now();
  await recordUsage(context,{account_id:'shared',mode:'video',remaining:20,timestamp:now-5000});
  await Promise.all(Array.from({length:6},(_,index)=>recordUsage(context,{account_id:'shared',mode:'image',remaining:18,timestamp:now-4000+index})));
  const stale=await recordUsage(context,{account_id:'shared',mode:'llm',remaining:20,timestamp:now-4500});assert.equal(stale.ignored,true);
  await recordUsage(context,{account_id:'shared',mode:'idle',remaining:17,timestamp:now-2000});
  const rows=(await env.KOMA_DB.prepare('SELECT * FROM usage_ledger WHERE account_id=? ORDER BY timestamp').bind('shared').all()).results;assert.equal(rows.reduce((sum,row)=>sum+row.consumed,0),3);assert.equal(rows.filter(row=>row.consumed===2).length,1);assert.equal(rows.find(row=>row.consumed===2).mode,'video');
});

test('Daily CU guard includes charges outside the bounded display history',async t=>{
  const {data,mf}=await fixture(t);await data('/api/studio/settings','PUT',{budgets:{enabled:true,daily_cu:4}});const env={...bindings,KOMA_DB:await mf.getD1Database('KOMA_DB'),KOMA_CONFIG:await mf.getKVNamespace('KOMA_CONFIG')};const now=Date.now();
  await env.KOMA_DB.prepare("WITH RECURSIVE seq(x) AS (SELECT 0 UNION ALL SELECT x+1 FROM seq WHERE x<10000) INSERT INTO usage_ledger(id,account_id,mode,timestamp,remaining,burn_rate,consumed) SELECT 'history_'||x,'history-account','idle',?-20000+x,20,0,CASE WHEN x=0 THEN 5 ELSE 0 END FROM seq").bind(now).run();
  let stops=0;const sample=await recordUsage({env,provider:'colab',origin,base:'/koma-colab',requestPowerOff:async()=>{stops++;}},{account_id:'current-account',mode:'idle',remaining:20,timestamp:now});assert.equal(sample.budget_tripped,true);assert.equal(stops,1);
});

test('A budget trip stops all owned primary and managed runtimes and alarms retry a failed stop request',async t=>{
  const {data,mf}=await fixture(t);await data('/api/studio/settings','PUT',{budgets:{enabled:true,daily_cu:1}});const controllers=new Map(),env={...bindings,KOMA_DB:await mf.getD1Database('KOMA_DB'),KOMA_CONFIG:await mf.getKVNamespace('KOMA_CONFIG')};
  for(const [id,provider] of [['kaggle','kaggle'],['colab','colab'],['node:budget-one','colab'],['node:budget-two','colab']]){const map=new Map(),storage={get:async key=>structuredClone(map.get(key)),put:async(key,value)=>map.set(key,structuredClone(value)),list:async({prefix})=>new Map([...map].filter(([key])=>key.startsWith(prefix))),transaction:async fn=>fn(storage),getAlarm:async()=>null,setAlarm:async()=>{}};const controller=new RuntimeController({storage},env,{loadCredentials:async()=>({})});await controller.initialize(provider);await controller.update({phase:'ready',desired:'on',endpoint:id+'-owned',origin,base:provider==='colab'?'/koma-colab':'/koma',...(id.startsWith('node:')?{node_id:id.slice(5),account_id:id}:{} )});controllers.set(id,controller);}
  for(const id of ['budget-one','budget-two'])await saveRecord(env,'nodes',id,{managed:true,provider:'colab',account_id:'account-'+id});
  env.KOMA_RUNTIMES={getByName(id){const controller=controllers.get(id);return {bindManagedNode:async()=>{},snapshot:async()=>controller.read(),power:async(provider,action,...args)=>{if(id==='node:budget-two')throw new Error('transient RPC unavailable');return controller.power(provider,action,...args);}};}};
  const result=await recordUsage({env,provider:'colab',origin,base:'/koma-colab',runtimeState:await controllers.get('colab').read(),requestPowerOff:()=>controllers.get('colab').power('colab','off',origin,'/koma-colab')},{account_id:'budget-account',mode:'video',remaining:10,consumed:2});assert.equal(result.budget_tripped,true);
  for(const id of ['kaggle','colab','node:budget-one']){const state=await controllers.get(id).read();assert.equal(state.desired,'off',id);assert.equal(state.phase,'stopping',id);assert.ok(state.endpoint,'official release has not been confirmed');}
  const delayed=controllers.get('node:budget-two');assert.equal((await delayed.read()).desired,'on');let stopped=0;delayed.stop=async state=>{assert.equal(state.desired,'off');stopped++;};await delayed.advance();assert.equal(stopped,1);assert.equal((await delayed.read()).desired,'off');assert.equal((await delayed.read()).phase,'stopping');
});

test('Colab runtimes sharing an account aggregate fresh mode markers without mixing other accounts',async t=>{
  const {data,mf}=await fixture(t);await data('/api/studio/settings');const env={...bindings,KOMA_DB:await mf.getD1Database('KOMA_DB'),KOMA_CONFIG:await mf.getKVNamespace('KOMA_CONFIG'),KOMA_COLAB_OAUTH:JSON.stringify({client_id:'client',client_secret:'secret',refresh_token:'fixture-refresh'})};let now=Date.now();
  const shared = await upsertColabAccount(env,{type:'authorized_user',client_id:'client',client_secret:'secret',refresh_token:'fixture-shared-refresh'});
  const separate = await upsertColabAccount(env,{type:'authorized_user',client_id:'client',client_secret:'secret',refresh_token:'fixture-separate-refresh'},{activate:false});
  const runtime=async(id,account)=>{const map=new Map(),storage={get:async key=>map.get(key),put:async(key,value)=>map.set(key,value),transaction:async fn=>fn(storage),getAlarm:async()=>null,setAlarm:async()=>{}};const controller=new RuntimeController({storage},env,{now:()=>now,loadCredentials:async()=>({}),fetch:async url=>String(url).includes('oauth2')?Response.json({access_token:'fixture-access',expires_in:3600}):Response.json({currentBalance:20,consumptionRateHourly:2})});await controller.initialize('colab');await controller.update({node_id:id,account_id:account,boot_at:now/1000-60});return controller;};
  const image=await runtime('same-one',shared.account.id),video=await runtime('same-two',shared.account.id),other=await runtime('other-one',separate.account.id);
  assert.equal((await image.sampleUsage('colab','image')).mode,'image');assert.equal((await other.sampleUsage('colab','video')).mode,'video');assert.equal((await image.sampleUsage('colab','idle')).mode,'idle');assert.equal((await video.sampleUsage('colab','video')).mode,'video');assert.equal((await image.sampleUsage('colab','image')).mode,'video');now+=151000;assert.equal((await image.sampleUsage('colab','idle')).mode,'idle');
});

test('Kaggle ready tick samples official quota and deduplicates low quota notifications',async t=>{
  let sends=0;const {data,mf}=await fixture(t);await data('/api/studio/settings','PUT',{budgets:{enabled:true,low_remaining_kaggle_hours:2}});await data('/api/studio/notifications','POST',{type:'webhook',url:'https://hooks.example.com/quota',events:['quota_low']});
  const env={...bindings,KOMA_DB:await mf.getD1Database('KOMA_DB'),KOMA_CONFIG:await mf.getKVNamespace('KOMA_CONFIG')};const map=new Map(),storage={get:async key=>structuredClone(map.get(key)),put:async(key,value)=>map.set(key,structuredClone(value)),list:async({prefix})=>new Map([...map].filter(([key])=>key.startsWith(prefix))),transaction:async fn=>fn(storage),getAlarm:async()=>null,setAlarm:async()=>{}};let now=Math.floor(Date.now()/3600000)*3600000+300000;
  const controller=new RuntimeController({storage},env,{now:()=>now,fetch:async()=>{sends++;return Response.json({ok:true});}});await controller.initialize('kaggle');await controller.update({phase:'ready',desired:'on',boot_at:now/1000-1,ready_at:now/1000,origin,base:'/koma',control_url:origin+'/koma',provider_checked_at:now/1000});controller.gateway=async()=>({ready:true,pending:0,idle_seconds:0});controller.clients=()=>({kaggle:{quota:async()=>({available_seconds:3600,time_used:10,time_reserved:0,total_time_allowed:3610}),status:async()=> 'running'}});
  await controller.advance();assert.equal(sends,1);assert.equal((await controller.read()).quota.available_seconds,3600);now+=61000;await controller.advance();assert.equal(sends,1);
});

test('Delayed node health cannot overwrite a concurrent disable or resurrect a deleted node',async t=>{
  const {mf,data}=await fixture(t);const node=(await data('/api/studio/nodes','POST',{id:'health-race',provider:'external',url:'https://race.example.com',api_key:'key',capabilities:['image']})).item;
  const env={...bindings,KOMA_DB:await mf.getD1Database('KOMA_DB'),KOMA_CONFIG:await mf.getKVNamespace('KOMA_CONFIG')};
  const changed=await healthNode({env,fetcher:async()=>{await saveRecord(env,'nodes',node.id,{...node,enabled:false,name:'Disabled during health'});return Response.json({ok:true});}},node);assert.equal(changed.item.enabled,false);assert.equal(changed.item.name,'Disabled during health');
  await assert.rejects(healthNode({env,fetcher:async()=>{await env.KOMA_DB.prepare("DELETE FROM studio_records WHERE kind='nodes' AND id=?").bind(node.id).run();return Response.json({ok:true});}},changed.item),error=>error.status===404);assert.equal(await getRecord(env,'nodes',node.id),null);
});

test('P1-4 media accepts canonical LoRAs and rejects unsafe overrides',()=>{
 const base={job_type:'seedvr2',wf:'native',media_type:'image',scale:2,source_media:{provider:'colab',name:'koma_1_aaaaaaaa.png'}};
 const lora={node_id:'7',lora_name:'characters/moss.safetensors',strength_model:.7,enabled:true};
 assert.deepEqual(validateMediaSnapshot({...base,loras:[lora]}).loras,[lora]);
 for(const patch of [{lora_name:'../secret'},{strength_model:NaN},{strength_model:5},{enabled:'yes'}])assert.throws(()=>validateMediaSnapshot({...base,loras:[{...lora,...patch}]}));
});

test('P1-9 budget edits recompute the ledger before releasing a tripped guard',async t=>{
 const {data,mf}=await fixture(t);await data('/api/studio/settings','PUT',{budgets:{enabled:true,daily_cu:10}});
 const env={...bindings,KOMA_DB:await mf.getD1Database('KOMA_DB'),KOMA_CONFIG:await mf.getKVNamespace('KOMA_CONFIG')};
 const {recordUsage}=await import('../src/standalone/studio-pool.js');
 await recordUsage({env,provider:'colab',origin,base:'/koma-colab',requestPowerOff:async()=>{}},{account_id:'fixture',mode:'idle',remaining:88,consumed:12,timestamp:Date.now()});
 const {budgetBlocked,getRecord}=await import('../src/standalone/studio-store.js');
 assert.equal(await budgetBlocked(env),true);
 await data('/api/studio/settings','PUT',{budgets:{enabled:true,daily_cu:5}});
 assert.equal(await budgetBlocked(env),true);
 await data('/api/studio/settings','PUT',{budgets:{enabled:true,daily_cu:20}});
 assert.equal(await budgetBlocked(env),false);assert.equal(await getRecord(env,'guards','budget'),null);
 await data('/api/studio/settings','PUT',{budgets:{enabled:true,daily_cu:10}});
 await recordUsage({env,provider:'colab',origin,base:'/koma-colab',requestPowerOff:async()=>{}},{account_id:'fixture',mode:'idle',remaining:76,consumed:12,timestamp:Date.now()+1});
 assert.equal(await budgetBlocked(env),true);
 await data('/api/studio/settings','PUT',{budgets:{enabled:false,daily_cu:5}});
 assert.equal(await budgetBlocked(env),false);assert.equal(await getRecord(env,'guards','budget'),null);
});

test('Multimodal chat accepts image_url data URLs, derives safe title, and rejects remote SSRF image URLs', async t => {
 const img = 'data:image/png;base64,iVBORw0KGgo=';
 const parts = [{ type: 'image_url', image_url: { url: img } }, { type: 'text', text: '识别构图' }];
 const { data, req } = await fixture(t, async request => {
  const url = new URL(request.url);
  if (url.pathname === '/health') return Response.json({ status: 'ok', comfy_ready: true, vram_total_gb: 24, capabilities: ['llm'] });
  if (url.pathname === '/v1/chat/completions') {
   const body = await request.json();
   const content = body.messages[0].content;
   assert.ok(Array.isArray(content) && content[0]?.type === 'image_url');
   return Response.json({ choices: [{ message: { role: 'assistant', content: '画面主体清晰' } }] });
  }
  return Response.json({ ok: true });
 });
 await data('/api/studio/nodes', 'POST', { name: 'Vision node', provider: 'external', url: 'https://vision.example.com', api_key: 'vision-key', capabilities: ['llm'] });
 assert.equal((await req('/api/studio/chat', 'POST', { messages: [{ role: 'user', content: [{ type: 'image_url', image_url: { url: 'https://evil.invalid/pic.png' } }] }] })).status, 400);
 const reply = await data('/api/studio/chat', 'POST', { messages: [{ role: 'user', content: parts }], stream: false });
 assert.equal(reply.choices[0].message.content, '画面主体清晰');
 const saved = await data('/api/studio/conversations/' + reply.conversation_id);
 assert.equal(saved.item.title, '识别构图');
 assert.deepEqual(saved.item.messages[0].content, parts);
 const imageOnly = await data('/api/studio/chat', 'POST', { messages: [{ role: 'user', content: [{ type: 'image_url', image_url: { url: img } }] }], stream: false });
 const imageOnlySaved = await data('/api/studio/conversations/' + imageOnly.conversation_id);
 assert.equal(imageOnlySaved.item.title, '[图片对话]');
});
