import test from 'node:test';
import assert from 'node:assert/strict';
import { Miniflare, convertV4MiniflareOptions } from 'miniflare';
import { makeSessionToken } from '../src/standalone/auth.js';
import { saveCredentials } from '../src/standalone/credentials.js';
import { handleQueueApi } from '../src/standalone/queue.js';
import { ensureSchema } from '../src/standalone/schema.js';
import { putWorkflow } from '../src/standalone/storage.js';
import { saveRecord, saveSecrets } from '../src/standalone/studio-store.js';
import { handleStudioApi } from '../src/standalone/studio.js';

const origin = 'https://studio.test';
const sha256 = 'a1'.repeat(32);
const file = {
  id: 123, name: 'film.safetensors', primary: true, type: 'Model', metadata: { format: 'SafeTensor' },
  hashes: { SHA256: sha256.toUpperCase() }, sizeKB: 1.25, pickleScanResult: 'Success', virusScanResult: 'Success',
  downloadUrl: 'https://civitai.com/api/download/models/42?type=Model&format=SafeTensor&size=full',
};
const model = { id: 12, name: 'Film', type: 'LORA', nsfw: false, tags: ['film'], creator: { username: 'artist' } };
const version = {
  id: 42, modelId: model.id, name: 'Base', model, status: 'Published', usageControl: 'Download',
  baseModel: 'MOSS Image', stats: { downloadCount: 51 }, trainedWords: ['analog'], files: [file],
};
const runtime = { phase: 'ready', gateway_key: 'gateway-fixture', url: 'https://primary.test' };
const install = { versionId: 42, fileId: file.id, sha256, instance: 'gpu-01', base_name: 'moss.safetensors', wf: null, node_id: 'primary' };
const filmDigest = 'df4be87eaf369e8d10ff734e60bf2a86321f237c6efd947e1ff9a103dd0bf6fe';
const filmDownload = 'https://civitai.com/api/download/models/3449403';
const filmArchive = 'https://hf-mirror.com/mossloras/moss-image-lora-archive/resolve/main/' +
  '2026-11-03/MOSS-Image/3035672_MOSS-35mm/3449403/MOSS_35mm_film_style_v2_000000552.safetensors';
const filmFile = { ...file, id: 3349094, name: filmArchive.split('/').at(-1), downloadUrl: filmDownload,
  sizeKB: 145157248 / 1024, hashes: { SHA256: filmDigest.toUpperCase() } };
const filmVersion = { ...version, id: 3449403, modelId: 3035672, model: { ...model, id: 3035672 }, files: [filmFile] };
const filmInstall = { ...install, versionId: 3449403, fileId: 3349094, sha256: filmDigest };
const report = {
  ok: true, instance: install.instance, base_name: install.base_name, workflow_hash: '', active_loras: ['style.safetensors'],
  workflow_ready: true, workflow_reason: '',
  can_append: true, can_clip: false, free_bytes: 2048, reason: '', items: [{ available: false, lora_name: '', sha256 }],
};

function fixture(fetcher, env = {}) {
  return async (suffix, method = 'GET', body, { session = true, source = origin } = {}) => {
    const url = new URL('/api/studio/loras/' + suffix, origin);
    const request = new Request(url, {
      method, headers: { origin: source, 'content-type': 'application/json' }, body: JSON.stringify(body),
    });
    const response = await handleStudioApi({ request, env, runtime, origin, base: '/koma', provider: 'kaggle', auth: { session }, fetcher }, url.pathname);
    return { status: response.status, data: await response.json() };
  };
}

async function storage(context) {
  const emulator = new Miniflare(convertV4MiniflareOptions({
    name: 'civitai-test', modules: true, script: 'export default {fetch() {return new Response();}}',
    compatibilityDate: '2026-11-17', d1Databases: ['KOMA_DB'], kvNamespaces: ['KOMA_CONFIG'],
  }));
  context.after(() => emulator.dispose());
  const env = { KOMA_DB: await emulator.getD1Database('KOMA_DB'), KOMA_CONFIG: await emulator.getKVNamespace('KOMA_CONFIG'), KOMA_SECRET: 'fixture' };
  await ensureSchema(env);
  return env;
}

async function queueRequest(env, fetcher, body) {
  const request = new Request(origin + '/api/queue', {
    method: body ? 'POST' : 'GET', body: JSON.stringify(body),
    headers: { origin, 'content-type': 'application/json', cookie: 'koma_session=' + await makeSessionToken(env) },
  });
  const response = await handleQueueApi({ request, env, origin, base: '/koma', provider: 'kaggle', fetcher }, '/api/queue');
  return { status: response.status, data: await response.json() };
}

function imageSnapshot(workflowHash, nodeId = 'chosen') {
  const name = `civ_42_123_${sha256.slice(0, 12)}.safetensors`;
  return {
    prompt: 'film', wf: workflowHash ? 'film' : null, route_requirements: { node_id: nodeId, mode: 'image' },
    loras: [{ lora_name: name, strength_model: 0.8, enabled: true }],
    lora_context: {
      instance: report.instance, base_name: report.base_name, workflow_hash: workflowHash,
      files: [{ sha256, lora_name: name, versionId: version.id, fileId: file.id }],
    },
  };
}

test('LoRA routes require a Studio session and same-origin writes', async () => {
  const request = fixture(() => assert.fail('Unexpected upstream call'));
  assert.equal((await request('search', 'GET', undefined, { session: false })).status, 401);
  assert.equal((await request('library/42', 'PUT', { saved: true }, { source: 'https://other.test' })).status, 403);
  assert.equal((await request('search?sort=bad')).status, 400);
  assert.equal((await request('search?ids=' + Array(13).fill('12').join(','))).status, 400);
  assert.equal((await request('search?versionId=12.1')).status, 400);
  assert.equal((await request('check', 'POST', { files: [] })).status, 400);
  assert.equal((await request('check', 'POST', { node_id: 'primary', files: [{ filename: '../style.safetensors', size: 4, sha256 }] })).status, 400);
});

test('search returns a flat list of safe published versions and forwards only supported public filters', async () => {
  const calls = [];
  const listed = {
    ...version, status: undefined, usageControl: undefined, publishedAt: '2024-11-01T00:00:00Z', availability: 'Public',
    images: [
      { type: 'video', nsfwLevel: 1, url: 'https://image.civitai.com/video' },
      { type: 'image', nsfwLevel: 4, url: 'https://image.civitai.com/hidden' },
      { type: 'image', nsfwLevel: 1, nsfw: 'X', url: 'https://image.civitai.com/flagged' },
      { type: 'image', nsfwLevel: 1, url: 'https://image.civitai.com.other.test/spoof' },
      { type: 'image', nsfwLevel: 1, url: 'https://image.civitai.com/preview.jpg?signature=temporary' },
    ],
    files: [file, ...[{ virusScanResult: 'Danger' }, { pickleScanResult: null }, { hashes: {} }, { type: 'Config' },
      { metadata: { format: 'PickleTensor' } }, { name: 'bad.bin' }].map(changes => ({ ...file, ...changes }))],
  };
  const entry = {
    ...model, availability: 'Public', modelVersions: [listed, { ...version, id: 43 }, { ...version, id: 44, baseModel: 'SDXL 1.0' },
      { ...version, id: 45, status: 'Draft' }, { ...version, id: 46, usageControl: 'Generation' }],
  };
  const request = fixture(async (url, init) => {
    calls.push({ url: new URL(url), init });
    if (url.endsWith('/models/12')) return Response.json(entry);
    if (url.endsWith('/model-versions/42')) return Response.json(version);
    return Response.json({ items: [entry, { ...entry, nsfw: true }, { ...entry, type: 'Checkpoint' }, { ...entry, mode: 'TakenDown' }], metadata: { nextCursor: 'abc+/=' } });
  });
  const result = await request('search?query=film&baseModels=MOSS+Image&sort=Highest+Rated&tag=style&username=artist&ids=12,18&cursor=old%2B&token=ignored');
  assert.equal(result.status, 200);
  assert.deepEqual(result.data.items.map(item => item.versionId), [42, 43]);
  assert.equal(result.data.nextCursor, 'abc+/=');
  assert.deepEqual(result.data.items[0], {
    modelId: 12, versionId: 42, name: 'Film', version: 'Base', baseModel: 'MOSS Image', creator: 'artist', tags: ['film'], trainedWords: ['analog'],
    preview: 'https://image.civitai.com/preview.jpg', downloads: 51, files: [{ fileId: 123, name: 'film.safetensors', size: 1280, sha256, primary: true }],
  });
  assert.deepEqual(Object.fromEntries(calls[0].url.searchParams), {
    types: 'LORA', nsfw: 'false', limit: '12', query: 'film', baseModels: 'MOSS Image', tag: 'style', username: 'artist',
    sort: 'Highest Rated', cursor: 'old+', ids: '12,18',
  });
  assert.equal(calls[0].init.headers.authorization, undefined);
  assert.equal(calls[0].init.redirect, 'manual');
  assert.deepEqual((await request('search?modelId=12')).data.items.map(item => item.versionId), [42, 43, 44]);
  assert.equal((await request('search?modelId=12&versionId=42')).data.items[0].versionId, 42);
  assert.equal((await request('search?modelId=11&versionId=42')).status, 409);
});

test('favorites use canonical version metadata in D1 and remain available with the GPU and upstream offline', async context => {
  const env = await storage(context);
  let calls = 0;
  const request = fixture(async () => { calls++; return Response.json(version); }, env);
  assert.deepEqual((await request('library')).data, { configured: false, items: [] });
  await saveCredentials(env, { civitai: 'civitai-fixture' });
  assert.equal((await request('library/42', 'PUT', { saved: true, name: 'forged', url: 'https://other.test' })).status, 400);
  const saved = await request('library/42', 'PUT', { saved: true });
  assert.equal(saved.data.item.name, model.name);
  assert.deepEqual((await request('library')).data, { configured: true, items: [saved.data.item] });
  const stored = await env.KOMA_DB.prepare('SELECT value FROM studio_records WHERE id=?').bind('42').first();
  assert.doesNotMatch(stored.value, /downloadUrl|civitai-fixture|forged/);
  assert.deepEqual((await request('library/42', 'PUT', { saved: false })).data, { ok: true });
  assert.deepEqual((await request('library')).data.items, []);
  assert.equal(calls, 1);
});

test('preflight targets an enabled image node with the saved graph, locked fields and submitted overrides', async context => {
  const env = await storage(context);
  const graph = { '1': { class_type: 'UNETLoader', inputs: { unet_name: 'base.safetensors', weight_dtype: 'default' } } };
  await env.KOMA_DB.prepare('INSERT INTO workflows(name,bundle,workflow_hash) VALUES (?,?,?)').bind('film', JSON.stringify({ workflow: graph }), 'hash').run();
  await saveRecord(env, 'workflow-form', 'film', { locked: ['1.weight_dtype'], values: { '1.weight_dtype': 'fp8' } });
  await saveRecord(env, 'nodes', 'gpu', { provider: 'external', url: 'https://gpu.test', enabled: true, capabilities: ['image'] });
  await saveSecrets(env, 'nodes', 'gpu', { api_key: 'image-fixture' });
  const calls = [];
  const request = fixture(async (url, init) => {
    calls.push({ url: String(url), body: JSON.parse(init.body), auth: init.headers.authorization });
    return Response.json({ ...report, items: [], can_clip: true, workflow_hash: 'c'.repeat(64) });
  }, env);
  const body = { node_id: 'gpu', wf: 'film', files: [], workflow_values: { '1.unet_name': 'next.safetensors' } };
  const result = await request('check', 'POST', body);
  assert.equal(result.status, 200);
  assert.equal(result.data.can_clip, true);
  assert.equal(result.data.workflow_hash, 'c'.repeat(64));
  assert.equal(result.data.workflow_ready, true);
  assert.equal(result.data.workflow_reason, '');
  assert.equal(calls[0].url, 'https://gpu.test/loras/check');
  assert.equal(calls[0].auth, 'Bearer image-fixture');
  assert.deepEqual(calls[0].body.workflow.workflow, graph);
  assert.deepEqual(calls[0].body.workflow.locked_values, { '1.weight_dtype': 'fp8' });
  assert.deepEqual(calls[0].body.workflow_values, { '1.weight_dtype': 'fp8', ...body.workflow_values });
  assert.equal((await request('check', 'POST', { ...body, workflow_values: { '1.weight_dtype': 'fp16' } })).status, 409);
  assert.equal((await request('check', 'POST', { ...body, node_id: 'unknown' })).status, 404);
  await saveRecord(env, 'nodes', 'gpu', { enabled: false });
  assert.equal((await request('check', 'POST', body)).status, 409);
  assert.equal(calls.length, 1);
});

test('workflow readiness includes missing dependency details and defaults to unverified with older gateways', async () => {
  for (const [ready, reason] of [[false, '缺少 UNET 模型'], [undefined, undefined]]) {
    const request = fixture(async () => Response.json({ ...report, workflow_ready: ready, workflow_reason: reason, items: [] }));
    const result = await request('check', 'POST', { node_id: 'primary', files: [] });
    assert.equal(result.status, 200);
    assert.equal(result.data.workflow_ready, false);
    assert.equal(result.data.workflow_reason, reason || '');
  }
});

test('a pinned GPU receives the checked graph, saved locks and submitted overrides after waiting in the queue', async context => {
  const env = await storage(context);
  const graph = {
    '1': { class_type: 'UNETLoader', inputs: { unet_name: 'before.safetensors' } },
    '2': { class_type: 'LoraLoaderModelOnly', inputs: { model: ['1', 0], lora_name: 'original.safetensors', strength_model: 0.5 } },
    '3': { class_type: 'KSampler', inputs: { model: ['2', 0], steps: 20, seed: 1, cfg: 3 } },
  };
  const saved = await putWorkflow(env, 'film', graph);
  const form = { values: { '1.unet_name': report.base_name, '3.steps': 25, '3.seed': 5 }, locked: ['3.steps', '3.cfg'] };
  await saveRecord(env, 'workflow-form', 'film', form);
  const chosen = { provider: 'external', url: 'https://chosen.test', enabled: true, capabilities: ['image'] };
  await saveRecord(env, 'nodes', 'chosen', { ...chosen, health: { online: false, checked_at: Date.now() } });
  await saveRecord(env, 'nodes', 'other', { ...chosen, url: 'https://other.test', health: { online: true, checked_at: Date.now() } });
  await saveSecrets(env, 'nodes', 'chosen', { api_key: 'chosen-fixture' });
  await saveSecrets(env, 'nodes', 'other', { api_key: 'other-fixture' });
  const snapshot = imageSnapshot(saved.workflow_hash);
  snapshot.loras.unshift({ node_id: '2', lora_name: 'original.safetensors', strength_model: 0.65, enabled: true });
  snapshot.workflow_values = { '3.seed': 7 };
  const calls = [];
  const fetcher = async (url, init) => {
    calls.push({ url: String(url), body: JSON.parse(init.body), authorization: init.headers.authorization });
    if (String(url).endsWith('/loras/check')) {
      return Response.json({ ...report, workflow_hash: saved.workflow_hash, items: [{ ...snapshot.lora_context.files[0], available: true }] });
    }
    return Response.json({ phase: 'queued' });
  };
  const check = await fixture(fetcher, env)('check', 'POST', {
    node_id: 'chosen', wf: 'film', workflow_values: snapshot.workflow_values, files: [{ filename: file.name, size: 1280, sha256 }],
  });
  assert.equal(check.status, 200);
  const queued = await queueRequest(env, fetcher, { snapshot: { ...snapshot, assigned_node_id: 'other' } });
  assert.equal(queued.status, 200);
  assert.equal(queued.data.queue.items[0].status, 'queued');
  assert.equal(queued.data.queue.items[0].snapshot.assigned_node_id, undefined);
  assert.equal(calls.length, 1);
  await putWorkflow(env, 'film', { '1': { class_type: 'SaveImage', inputs: {} } }, { overwrite: true });
  await saveRecord(env, 'workflow-form', 'film', { values: {}, locked: [] });
  await saveRecord(env, 'nodes', 'chosen', { ...chosen, health: { online: true, checked_at: Date.now() } });
  const running = await queueRequest(env, fetcher);
  assert.equal(running.data.items[0].status, 'running');
  const frozen = running.data.items[0].snapshot;
  assert.equal(frozen.assigned_node_id, 'chosen');
  assert.deepEqual(calls.map(call => call.url), ['https://chosen.test/loras/check', 'https://chosen.test/koma-jobs']);
  assert.ok(calls.every(call => call.authorization === 'Bearer chosen-fixture'));
  const dispatched = calls[1].body.body;
  assert.equal(calls[1].body.protocol, 'openai');
  assert.deepEqual(dispatched.lora_context, snapshot.lora_context);
  assert.deepEqual(dispatched.loras, snapshot.loras);
  assert.deepEqual(dispatched.workflow_bundle, frozen.workflow_bundle);
  assert.deepEqual(dispatched.workflow_bundle, calls[0].body.workflow);
  assert.deepEqual(dispatched.workflow_bundle.workflow, graph);
  assert.deepEqual(dispatched.workflow_values, { ...form.values, ...snapshot.workflow_values });
  assert.deepEqual(dispatched.workflow_values, calls[0].body.workflow_values);
  assert.deepEqual(dispatched.workflow_bundle.locked_values, { '3.steps': 25, '3.cfg': 3 });
});

test('managed LoRA queues reject a missing node pin or changed workflow before inserting a batch', async context => {
  const env = await storage(context);
  const saved = await putWorkflow(env, 'film', { '1': { class_type: 'KSampler', inputs: { steps: 20 } } });
  await saveRecord(env, 'workflow-form', 'film', { values: { '1.steps': 25 }, locked: ['1.steps'] });
  await saveRecord(env, 'nodes', 'disabled', { enabled: false, capabilities: ['image'] });
  await saveRecord(env, 'nodes', 'chat', { enabled: true, capabilities: ['llm'] });
  const snapshot = imageSnapshot(saved.workflow_hash, 'primary');
  const invalid = [
    [{ workflow_values: { '1.steps': 30 } }, 409],
    [{ _locked_values: { '1.steps': 30 } }, 400],
    [{ workflow_bundle: saved.bundle }, 400],
    [{ route_requirements: undefined }, 400],
    [{ route_requirements: { mode: 'image' } }, 400],
    [{ route_requirements: { node_id: 'missing' } }, 404],
    [{ route_requirements: { node_id: 'disabled' } }, 409],
    [{ route_requirements: { node_id: 'chat' } }, 409],
    [{ wf: '../film' }, 400],
    [{ lora_context: [] }, 400],
    [{ lora_context: { ...snapshot.lora_context, workflow_hash: undefined } }, 409],
    [{ lora_context: { ...snapshot.lora_context, workflow_hash: '0'.repeat(64) } }, 409],
    [{ wf: 'missing' }, 404],
    [{ wf: null }, 409],
  ];
  for (const [patch, status] of invalid) {
    const response = await queueRequest(env, null, { items: [snapshot, { ...snapshot, ...patch }] });
    assert.equal(response.status, status, JSON.stringify(patch));
  }
  await saveRecord(env, 'workflow-form', 'film', { values: { '1.missing': 25 }, locked: ['1.missing'] });
  assert.equal((await queueRequest(env, null, snapshot)).status, 409);
  assert.equal((await env.KOMA_DB.prepare('SELECT COUNT(*) AS total FROM generation_queue').first()).total, 0);
});

test('primary LoRA jobs reject internal lock overrides and preserve managed metadata for built-in and named workflows', async context => {
  const env = await storage(context);
  const jobs = [];
  const actor = {
    snapshot: async () => runtime, publicSnapshot: async () => runtime,
    submitGeneration: async input => jobs.push(input.body),
    getGeneration: async () => ({ phase: 'complete', result: {} }),
  };
  env.KOMA_RUNTIMES = { getByName: () => actor };
  await saveRecord(env, 'nodes', 'other', { provider: 'external', enabled: true, capabilities: ['image'], url: 'https://other.test' });
  const saved = await putWorkflow(env, 'film', { '1': { class_type: 'KSampler', inputs: { steps: 20 } } });
  for (const hash of ['', saved.workflow_hash]) {
    const snapshot = imageSnapshot(hash, 'primary');
    const fetcher = () => assert.fail('Incorrect node');
    assert.equal((await queueRequest(env, fetcher, { ...snapshot, _locked_values: { '1.steps': 99 } })).status, 400);
    const response = await queueRequest(env, fetcher, snapshot);
    assert.equal(response.status, 200);
    const frozen = response.data.items[0].snapshot;
    assert.equal(frozen._locked_values, undefined);
    assert.equal(frozen.workflow_bundle?.locked_values, undefined);
    assert.deepEqual(jobs.at(-1).lora_context, snapshot.lora_context);
    assert.deepEqual(jobs.at(-1).workflow_bundle, hash ? saved.bundle : undefined);
  }
  assert.equal(jobs.length, 2);
});

test('install verifies file ownership, digest, node context and space, and reuses verified aliases without downloading', async () => {
  let result = report;
  const calls = [];
  const request = fixture(async url => {
    calls.push(String(url));
    return Response.json(String(url).endsWith('/loras/check') ? result : version);
  });
  for (const patch of [{ fileId: 999 }, { sha256: '0'.repeat(64) }]) {
    assert.equal((await request('install', 'POST', { ...install, ...patch })).status, 409);
  }
  assert.equal(calls.length, 2);
  for (const patch of [{ instance: 'new' }, { base_name: 'other' }, { workflow_hash: 'new' }, { can_append: false }, { workflow_ready: false }, { free_bytes: 100 }]) {
    result = { ...report, ...patch };
    assert.equal((await request('install', 'POST', { ...install, workflow_hash: '' })).status, 409);
  }
  result = { ...report, free_bytes: 1, items: [{ available: true, lora_name: 'moss/胶片.safetensors', sha256 }] };
  assert.deepEqual((await request('install', 'POST', install)).data, { lora_name: 'moss/胶片.safetensors' });
  assert.ok(calls.every(url => url.endsWith('/model-versions/42') || url.endsWith('/loras/check')));
});

test('MOSS install rejects explicit base family and known Base/SFT mismatches even when the file is cached', async () => {
  const cases = [
    ['moss.safetensors', 'SDXL 1.0', 42, 409],
    ['models/MOSS-Image-SFT.safetensors', 'MOSS Image', 3412961, 409],
    ['MOSS-Image-SFT.safetensors', 'MOSS Image', 3414043, 409],
    ['MOSS-Image-Base.safetensors', 'MOSS Image', 3429014, 409],
    ['MOSS-Image-SFT.safetensors', 'MOSS Image', 3429014, 200],
    ['MOSS-Image-Base.safetensors', 'MOSS Image', 3414043, 200],
    ['models\\PornMasterMoss.safetensors', 'MOSS Image', 3508328, 409],
    ['MOSS-Image-Base.safetensors', 'MOSS Image', 3429070, 409],
    ['MOSS-Image-SFT.safetensors', 'MOSS Image', 3429070, 200],
    ['MOSS-Image-Base.safetensors', 'MOSS Image', 3412961, 200],
    ['MOSS-Image-Base.safetensors', 'MOSS Image', 3478963, 409, 'MossSFT_8steps_dmd_latest'],
    ['MOSS-Image-SFT.safetensors', 'MOSS Image', 3506143, 409, 'MOSS-Base-Distill-4stepv1'],
    ['MOSS-Image-Base.safetensors', 'MOSS Image', 123, 200, 'Base / SFT'],
    ['MOSS-Image.safetensors', 'Other', 3429070, 200],
    ['MOSS-Image.safetensors', '', 42, 200],
    ['moss/sdxl.safetensors', 'SDXL 1.0', 42, 200],
  ];
  for (const [base_name, baseModel, versionId, expected, name = version.name] of cases) {
    const request = fixture(async url => {
      if (String(url).endsWith('/loras/check')) return Response.json({ ...report, base_name, items: [{ available: true, lora_name: file.name, sha256 }] });
      if (String(url).endsWith('/model-versions/' + versionId)) return Response.json({ ...version, id: versionId, baseModel, name });
      assert.fail('Unexpected download');
    });
    assert.equal((await request('install', 'POST', { ...install, base_name, versionId })).status, expected, `${base_name} / ${baseModel} / ${versionId}`);
  }
});

test('authenticated install confines the token to Civitai, keeps the chosen file parameters and hides the signed redirect', async context => {
  const env = await storage(context);
  await saveCredentials(env, { civitai: 'civitai-fixture' });
  const calls = [];
  const signed = 'https://bucket.r2.cloudflarestorage.com/film?X-Amz-Signature=temporary';
  const request = fixture(async (url, init) => {
    calls.push({ url: String(url), init });
    switch (new URL(url).pathname) {
      case '/api/v1/model-versions/42': return Response.json({ ...version, files: [{ ...file, id: 1, downloadUrl: 'https://other.test' }, file] });
      case '/loras/check': return Response.json(report);
      case '/api/download/models/42': return Response.redirect(signed, 307);
      case '/cache/download': return Response.json({ task: { id: 'dl_1', url: signed, error: signed } });
      default: throw new Error('Unexpected fetch');
    }
  }, env);
  assert.equal((await request('install', 'POST', { ...install, url: 'https://other.test/forged' })).status, 400);
  const result = await request('install', 'POST', install);
  const filename = `civ_42_123_${sha256.slice(0, 12)}.safetensors`;
  assert.deepEqual(result, { status: 200, data: { task: { id: 'dl_1', filename } } });
  assert.deepEqual(calls.map(call => call.url), ['https://civitai.com/api/v1/model-versions/42', 'https://primary.test/loras/check', file.downloadUrl, 'https://primary.test/cache/download']);
  assert.deepEqual(calls.map(call => call.init.headers.authorization), [undefined, 'Bearer gateway-fixture', 'Bearer civitai-fixture', 'Bearer gateway-fixture']);
  assert.ok(calls.every(call => call.init.redirect === 'manual'));
  assert.deepEqual(JSON.parse(calls[1].init.body), { files: [{ filename, sha256, size: 1280 }] });
  assert.deepEqual(JSON.parse(calls[3].init.body), { source: 'url', target_dir: 'loras', filename, sha256, url: signed });
});

test('a pinned archive requires opt-in even on official 403 and only sends a fixed download to the GPU', async context => {
  const env = await storage(context);
  await saveCredentials(env, { civitai: 'civitai-fixture' });
  const calls = [];
  const request = fixture(async (url, init) => {
    calls.push({ url: String(url), init });
    switch (new URL(url).pathname) {
      case '/api/v1/model-versions/3449403': return Response.json(filmVersion);
      case '/loras/check': return Response.json({ ...report, free_bytes: 145157248, items: [{ sha256: filmDigest, available: false }] });
      case '/api/download/models/3449403': return new Response(null, { status: 403 });
      case '/cache/download': return Response.json({ task: { id: 'archive-1', url: filmArchive } });
      default: throw new Error('Unexpected fetch');
    }
  }, env);
  for (const extra of [{ source: 'other' }, { source: 'hf-mirror', url: 'https://other.test/file' }]) {
    assert.equal((await request('install', 'POST', { ...filmInstall, ...extra })).status, 400);
  }
  assert.equal(calls.length, 0);
  const checks = ['https://civitai.com/api/v1/model-versions/3449403', 'https://primary.test/loras/check'];
  assert.equal((await request('install', 'POST', filmInstall)).status, 403);
  assert.deepEqual(calls.map(call => call.url), [...checks, filmDownload]);
  calls.length = 0;
  const result = await request('install', 'POST', { ...filmInstall, source: 'hf-mirror' });
  const filename = 'civ_3449403_3349094_df4be87eaf36.safetensors';
  assert.deepEqual(result, { status: 200, data: { task: { id: 'archive-1', filename } } });
  assert.deepEqual(calls.map(call => call.url), [...checks, 'https://primary.test/cache/download']);
  assert.deepEqual(calls.map(call => call.init.headers.authorization), [undefined, 'Bearer gateway-fixture', 'Bearer gateway-fixture']);
  assert.deepEqual(JSON.parse(calls[1].init.body), { files: [{ filename, sha256: filmDigest, size: 145157248 }] });
  assert.deepEqual(JSON.parse(calls[2].init.body), { source: 'url', target_dir: 'loras', filename, sha256: filmDigest, url: filmArchive });
});

test('archives must match current, public, scanned metadata and a pinned version, file, size and digest', async () => {
  for (const [versionChange, fileChange] of [
    [{ id: 42 }, {}], [{}, { id: 123 }], [{}, { sizeKB: filmFile.sizeKB + 1 }], [{}, { hashes: { SHA256: sha256 } }],
    [{ availability: 'Private' }, {}], [{}, { virusScanResult: 'Pending' }],
  ]) {
    const selected = { ...filmFile, ...fileChange };
    const current = { ...filmVersion, ...versionChange, files: [selected] };
    const digest = selected.hashes.SHA256.toLowerCase();
    const paths = [];
    const request = fixture(async url => {
      const path = new URL(url).pathname;
      paths.push(path);
      if (path === '/api/v1/model-versions/' + current.id) return Response.json(current);
      if (path === '/loras/check') return Response.json({ ...report, free_bytes: 2 ** 30, items: [{ sha256: digest, available: false }] });
      throw new Error('Unexpected download');
    });
    // Keep the request in sync with Civitai to exercise the separate manifest check.
    const result = await request('install', 'POST', { ...filmInstall, source: 'hf-mirror', versionId: current.id, fileId: selected.id, sha256: digest });
    assert.equal(result.status, 409);
    if (versionChange.availability || fileChange.virusScanResult) {
      assert.deepEqual(paths, ['/api/v1/model-versions/3449403']);
    } else {
      assert.match(JSON.stringify(result.data), /公开归档/);
      assert.deepEqual(paths, ['/api/v1/model-versions/' + current.id, '/loras/check']);
    }
  }
});

test('only the official B2 file redirect may use a single opaque Authorization signature', async context => {
  const env = await storage(context);
  const token = 'civitai-fixture';
  await saveCredentials(env, { civitai: token });
  const signature = 'B2._~-7'.padEnd(111, 'z');
  const endpoint = 'https://b2.civitai.com/file/models/film.safetensors';
  const signed = endpoint + '?Authorization=' + signature;
  const disposition = 'b2ContentDisposition=attachment%3B%20filename%3D%22film.safetensors%22';
  const redirects = [signed, signed + '&' + disposition, endpoint + '?' + disposition + '&Authorization=' + signature + '&extra=1'];
  let location = signed, source = file.downloadUrl;
  const downloads = [];
  const request = fixture(async (url, init) => {
    switch (new URL(url).pathname) {
      case '/api/v1/model-versions/42': return Response.json({ ...version,
        images: [{ type: 'image', nsfwLevel: 1, url: 'https://image.civitai.com/preview?Authorization=' + signature }],
        files: [{ ...file, downloadUrl: source }] });
      case '/loras/check': return Response.json(report);
      case '/api/download/models/42': return new Response(null, { status: 307, headers: { location } });
      case '/cache/download':
        downloads.push({ url: JSON.parse(init.body).url, auth: init.headers.authorization });
        return Response.json({ task: { id: 'dl_1', url: location } });
      default: throw new Error('Unexpected fetch');
    }
  }, env);
  assert.equal((await request('search?versionId=42')).data.items[0].preview, '');
  for (location of redirects) {
    const result = await request('install', 'POST', install);
    assert.equal(result.status, 200);
    assert.ok(!JSON.stringify(result.data).includes(signature));
  }
  assert.deepEqual(downloads, redirects.map(url => ({ url, auth: 'Bearer gateway-fixture' })));
  for (location of [
    signed.replace('b2.', 'cdn.'), signed.replace('/file/', '/files/'), signed.replace('.safetensors', '.bin'),
    signed.replace('Authorization', 'authorization'), signed + '&Authorization=' + signature,
    signed + '&token=another', signed + '&api_key=another', signed + '&' + disposition + '&access_token=another',
    signed + '&' + disposition + '&%41uthorization=' + signature, signed + '&b2ContentDisposition=prefix-civitai%2Dfixture',
    endpoint + '?key=another&Authorization=' + signature,
    signed.replace(signature, 'x'.repeat(63)), signed.replace(signature, 'x'.repeat(513)), signed + '+',
    signed.replace(signature, signature + token + 'x'), signed.replace('film', 'civitai%2Dfixture'),
    endpoint + '?X-Amz-Signature=prefix-civitai%2Dfixture-suffix',
  ]) {
    assert.equal((await request('install', 'POST', install)).status, 502);
  }
  location = signed;
  for (source of [file.downloadUrl + '&Authorization=' + signature, file.downloadUrl + '&extra=civitai%2Dfixture']) {
    assert.equal((await request('install', 'POST', install)).status, 409);
  }
  assert.equal(downloads.length, redirects.length);
});

test('download failures and unsafe redirects never pass a signed URL or upstream authorization error to the browser', async () => {
  let reply, source = file.downloadUrl;
  const calls = [];
  const request = fixture(async url => {
    calls.push(String(url));
    if (String(url).endsWith('/loras/check')) return Response.json(report);
    if (String(url).endsWith('/model-versions/42')) return Response.json({ ...version, files: [{ ...file, downloadUrl: source }] });
    return reply;
  }, { KOMA_CONFIG: { get: async () => null } });
  for (const status of [401, 403, 404, 429, 503]) {
    reply = new Response('sensitive upstream detail', { status });
    const result = await request('install', 'POST', install);
    assert.equal(result.status, status === 401 ? 403 : status === 503 ? 502 : status);
    assert.doesNotMatch(JSON.stringify(result.data), /sensitive/);
  }
  for (const host of ['http://files.civitai.com/blob', 'https://civitai.com.other.test/blob', 'https://127.0.0.1/file', 'https://files.civitai.com/blob?token=ignored']) {
    reply = Response.redirect(host, 302);
    assert.equal((await request('install', 'POST', install)).status, 502);
  }
  for (source of ['https://other.test/download', 'https://civitai.com/api/download/models/999', file.downloadUrl + '&token=hidden']) {
    assert.equal((await request('install', 'POST', install)).status, 409);
  }
  assert.ok(!calls.some(url => url.endsWith('/cache/download') || url.includes('token=')));
});
