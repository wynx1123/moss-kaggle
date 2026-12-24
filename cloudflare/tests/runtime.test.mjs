import test from 'node:test';
import assert from 'node:assert/strict';
import { RuntimeController, publicRuntime, signed, bootstrapCode, digest } from '../src/standalone/runtime-core.js';
import { ColabClient, KaggleClient, colabNotebookHash } from '../src/standalone/runtime-providers.js';
import {readFile} from 'node:fs/promises';
import {SCHEMA_SQL} from '../src/standalone/schema.js';

test('schema SQL text matches its module including the final newline', async () => {
  const sql = await readFile(new URL('../src/standalone/schema.sql',import.meta.url),'utf8');
  assert.equal(SCHEMA_SQL,sql.replaceAll('\r\n','\n'));
});

class MemoryStorage {
  map = new Map(); alarm = null; queue = Promise.resolve();
  async get(key) { return structuredClone(this.map.get(key)); }
  async put(key, value) { this.map.set(key, structuredClone(value)); }
  async list({ prefix }) { return new Map([...this.map].filter(([key]) => key.startsWith(prefix)).map(([key, value]) => [key, structuredClone(value)])); }
  async getAlarm() { return this.alarm; }
  async setAlarm(value) { this.alarm = value; }
  async transaction(fn) { const promise = this.queue.then(() => fn(this)); this.queue = promise.catch(() => {}); return promise; }
}
const configuration = {
  KOMA_COLAB_OAUTH: JSON.stringify({ type: 'authorized_user', client_id: 'fake-client', client_secret: 'fake-secret', refresh_token: 'fake-refresh' }),
  KOMA_KAGGLE_CREDENTIALS: JSON.stringify({ username: 'owner', key: 'fake-key' }),
  KOMA_KAGGLE_KERNEL: 'owner/koma-edge', KOMA_RUNTIME_SOURCE_URL: 'https://panel.example/api/runtime-source', KOMA_RUNTIME_SOURCE_SHA256: 'a'.repeat(64),
};
function fixture(provider = 'colab', options = {}) {
  let now = 1800000000000;
  const storage = new MemoryStorage(), calls = [];
  const fetcher = options.fetch || (async (url, init) => {
    const parsed = new URL(url); calls.push({ url: parsed.pathname, method: init.method || 'GET', headers: init.headers, body: init.body });
    if (parsed.hostname === 'oauth2.googleapis.com') return Response.json({ access_token: 'fake-access', expires_in: 3600 });
    throw new Error('Unexpected provider request: ' + parsed.pathname);
  });
  const controller = new RuntimeController({ storage, id: { name: provider } }, configuration, {
    fetch: fetcher, now: () => now, loadCredentials: options.loadCredentials || (async () => ({})),
    loadWorkflow: options.loadWorkflow || (async () => null),
    syncWorkflow: options.syncWorkflow || (async () => {}), persistResult: options.persistResult || (async (_context, result) => result),
  });
  return { controller, storage, calls, setNow: value => { now = value; }, now: () => now };
}

for (const status of [502, 503, 504, 0]) test(`P0-1 auto queue preserves allocation UUID after POST ${status || 'disconnect'}`, async () => {
  const uuids = [], posts = [];
  const f = fixture('colab', { loadCredentials: async () => ({ KOMA_COLAB_AUTO_QUEUE: '1' }), fetch: async (url, init) => {
    const parsed = new URL(url);
    if (parsed.hostname === 'oauth2.googleapis.com') return Response.json({ access_token: 'fake-access', expires_in: 3600 });
    assert.ok(parsed.pathname.endsWith('/assign'));
    uuids.push(parsed.searchParams.get('nbh'));
    if (init.method === 'POST') { posts.push(uuids.at(-1)); if (!status) throw new Error('connection lost'); return new Response('upstream unavailable', { status }); }
    return Response.json({ token: 'handshake' });
  } });
  await f.controller.power('colab', 'on', 'https://panel.example', '/koma-colab');
  await f.controller.advance();
  const uuid = (await f.controller.read()).pending_allocation;
  await f.controller.advance();
  assert.equal((await f.controller.read()).pending_allocation, uuid);
  assert.equal((await f.controller.read()).allocation_started, true);
  f.setNow(f.now() + 61000);
  await f.controller.advance(); await f.controller.advance();
  assert.deepEqual(posts, [uuids[0]]);
  assert.equal(new Set(uuids).size, 1);
});

test('Colab UUID format matches official CLI, refresh token never enters gateway state', async () => {
  assert.equal(colabNotebookHash('bf2abe95-560c-4a7f-beaa-466b4dfdfe75'), 'bf2abe95_560c_4a7f_beaa_466b4dfdfe75........');
  const f = fixture(); await f.controller.power('colab', 'on', 'https://panel.example', '/koma-colab');
  const result = await f.controller.snapshot();
  assert.ok(result.gateway_key); assert.equal(result.start_config, undefined);
  assert.equal(JSON.stringify(result).includes('fake-refresh'), false);
  const state = await f.controller.read();
  const config = await f.controller.bootstrap({ provider: 'colab', request_id: state.request_id, ticket: state.bootstrap_ticket });
  assert.equal(config.setup_mode, 'huggingface');
  assert.equal(config.kaggle_credentials, undefined);
  assert.equal(JSON.stringify(config).includes('fake-refresh'), false);
  await assert.rejects(f.controller.bootstrap({ provider: 'colab', request_id: state.request_id, ticket: state.bootstrap_ticket }), /expired or used/);
});

test('concurrent on requests preserve a single durable request and frozen credentials', async () => {
  const f = fixture();
  const [first, second] = await Promise.all([f.controller.power('colab', 'on', 'https://panel.example', '/koma-colab'), f.controller.power('colab', 'on', 'https://panel.example', '/koma-colab')]);
  assert.equal(first.request_id, second.request_id);
  const original = await f.controller.read();
  f.controller.configLoader = async () => ({ KOMA_KAGGLE_KERNEL: 'different/new-kernel' });
  await f.controller.power('colab', 'on', 'https://panel.example', '/koma-colab');
  assert.deepEqual((await f.controller.read()).start_config, original.start_config);
});

test('power policy signatures match Python canonical HMAC with sorted nested fields', async () => {
  const payload = { challenge: 'b'.repeat(32), kernel: 'owner/koma-edge', desired: 'off', policy: { idle_minutes: 30, auto_start: true, startup_minutes: 30, max_runtime_minutes: 120 } };
  assert.equal(await signed('test-key', 'koma-power-v1', payload), '5721047ff068e1d1c606f17e5b06023a42aa3c27a097f409be5e16bf2a3e4e16');
});

test('source ticket is limited to the current active request and expires', async () => {
  const f = fixture(); await f.controller.power('colab', 'on', 'https://panel.example', '/koma-colab');
  const before = await f.controller.read();
  const config = await f.controller.bootstrap({ provider: 'colab', request_id: before.request_id, ticket: before.bootstrap_ticket });
  const token = new URL(config.source_url).searchParams.get('source_token');
  assert.equal(await f.controller.checkSourceTicket(token, before.request_id), true);
  assert.equal(await f.controller.checkSourceTicket('bad-ticket', before.request_id), false);
  assert.equal(await f.controller.checkSourceTicket(token, 'wrong-request'), false);
  f.setNow(f.now() + 21 * 60 * 1000);
  assert.equal(await f.controller.checkSourceTicket(token, before.request_id), false);
});

test('concurrent bootstrap claims only one ticket and failed dependency validation preserves it', async () => {
  const f = fixture('colab', { loadCredentials: async () => ({ KOMA_MODEL_DATASET: '' }) });
  const workflow = { name: 'custom', workflow_hash: 'c'.repeat(64), bundle: { workflow: {} } };
  f.controller.workflowLoader = async () => workflow;
  f.controller.workflowByName = async () => ({ ...workflow, workflow_hash: 'd'.repeat(64) });
  await f.controller.power('colab', 'on', 'https://panel.example', '/koma-colab');
  const state = await f.controller.read(), body = { provider: 'colab', request_id: state.request_id, ticket: state.bootstrap_ticket };
  await assert.rejects(f.controller.bootstrap(body), /启动工作流已改变/);
  assert.equal((await f.controller.read()).bootstrap_hash, state.bootstrap_hash);
  f.controller.workflowByName = async () => workflow;
  f.controller.dependencyLoader = async () => ({});
  const claimed = await Promise.allSettled([f.controller.bootstrap(body), f.controller.bootstrap(body)]);
  assert.equal(claimed.filter(value => value.status === 'fulfilled').length, 1);
  assert.equal(claimed.find(value => value.status === 'rejected').reason.status, 403);
});

test('Colab defaults to public models without Kaggle and rejects an unconfigured private dataset before allocation', async () => {
  const f = fixture('colab', { loadCredentials: async () => ({ KOMA_KAGGLE_CREDENTIALS: null }) });
  await f.controller.power('colab', 'on', 'https://panel.example', '/koma-colab');
  const state = await f.controller.read();
  const config = await f.controller.bootstrap({ provider: 'colab', request_id: state.request_id, ticket: state.bootstrap_ticket });
  assert.equal(config.setup_mode, 'huggingface');
  assert.equal(config.model_dataset, 'huggingface');
  assert.equal(config.kaggle_credentials, undefined);
  const privateBoot = fixture('colab', { loadCredentials: async () => ({ KOMA_KAGGLE_CREDENTIALS: null, KOMA_MODEL_DATASET: 'owner/models' }) });
  await assert.rejects(privateBoot.controller.power('colab', 'on', 'https://panel.example', '/koma-colab'), /Kaggle/);
  assert.equal((await privateBoot.controller.read()).desired, 'off');
  assert.deepEqual(privateBoot.calls, []);
});

test('Kaggle derives the notebook name from the configured account and downloads public models directly', async () => {
  let request;
  const client = new KaggleClient({ ...configuration, KOMA_KAGGLE_KERNEL: '' }, async (_url, init) => {
    request = JSON.parse(init.body);
    return Response.json({ ref: 'owner/koma-cloudflare', versionNumber: 1 });
  });
  await client.submit({ cells: [] }, 300);
  assert.equal(request.slug, 'owner/koma-cloudflare');
  assert.deepEqual(request.datasetDataSources, []);
});

test('managed node profile preflight prevents starting the wrong runtime', async () => {
  for (const [profile, error] of [['llm-only', /不支持纯 LLM/], ['video', /请先导入并选择工作流/]]) {
    const f = fixture('colab', { loadCredentials: async () => ({ KOMA_MODEL_DATASET: 'owner/private' }) });
    f.controller.env = { ...configuration, KOMA_CONFIG: { get: async () => null }, KOMA_DB: { prepare: sql => ({ bind: (kind, id) => ({ first: async () => {
      assert.match(sql, /studio_records/);
      return kind === 'nodes' && id === 'node-a' ? { value: JSON.stringify({ managed: true, provider: 'colab', account_id: 'default', deploy_profile: profile }), updated_at: 0 } : null;
    } }) }) } };
    await f.controller.bindManagedNode('node-a');
    await assert.rejects(f.controller.power('colab', 'on', 'https://panel.example', '/koma-colab'), error);
    assert.equal((await f.controller.read()).desired, 'off');
    assert.equal(f.storage.alarm, null);
    assert.deepEqual(f.calls, []);
  }
});

test('workflow-only Colab boot does not require Kaggle credentials or disclose OAuth to GPU', async () => {
  const f = fixture('colab', { loadCredentials: async () => ({ KOMA_MODEL_DATASET: '', KOMA_KAGGLE_CREDENTIALS: null }) });
  const selected = { name: 'custom', workflow_hash: 'b'.repeat(64), bundle: { workflow: { '1': { class_type: 'LoadImage', inputs: { image: 'test.png' } } }, sources: {} } };
  f.controller.workflowLoader = async () => selected;
  f.controller.workflowByName = async () => selected;
  f.controller.dependencyLoader = async () => ({ huggingface: 'fake-hf-token' });
  await f.controller.power('colab', 'on', 'https://panel.example', '/koma-colab');
  const state = await f.controller.read();
  const config = await f.controller.bootstrap({ provider: 'colab', request_id: state.request_id, ticket: state.bootstrap_ticket });
  assert.equal(config.setup_mode, 'workflow'); assert.equal(config.model_dataset, '');
  assert.equal(config.kaggle_credentials, undefined); assert.deepEqual(config.workflow_bundle, selected.bundle);
  assert.equal(config.download_credentials.huggingface, 'fake-hf-token'); assert.equal(JSON.stringify(config).includes('fake-refresh'), false);
});

test('workflow-only Kaggle submission attaches no default private dataset', async () => {
  let request;
  const client = new KaggleClient({ ...configuration, KOMA_MODEL_DATASET: '' }, async (_url, init) => { request = JSON.parse(init.body); return Response.json({ ref: 'owner/koma-edge', versionNumber: 1 }); });
  await client.submit({ cells: [] }, 300);
  assert.deepEqual(request.datasetDataSources, []);
});

test('dataset bootstrap also freezes and installs the active workflow dependencies', async () => {
  const selected = { name: 'six-lora', workflow_hash: 'e'.repeat(64), bundle: { workflow: { '1': { class_type: 'easy cleanGpuUsed', inputs: {} } }, sources: {} } };
  const f = fixture('colab', { loadWorkflow: async () => selected, loadCredentials: async () => ({ KOMA_MODEL_DATASET: 'owner/models' }) });
  f.controller.workflowByName = async () => selected;
  f.controller.dependencyLoader = async () => ({ github: 'fake-install-token' });
  await f.controller.power('colab', 'on', 'https://panel.example', '/koma-colab');
  const state = await f.controller.read();
  const config = await f.controller.bootstrap({ provider: 'colab', request_id: state.request_id, ticket: state.bootstrap_ticket });
  assert.equal(config.setup_mode, 'dataset'); assert.deepEqual(config.workflow_bundle, selected.bundle);
  assert.equal(config.download_credentials.github, 'fake-install-token'); assert.ok(config.kaggle_credentials.key);
  assert.deepEqual(state.boot_workflow, { name: selected.name, workflow_hash: selected.workflow_hash });
});

test('off wins while an on request is still loading configuration', async () => {
  let finishLoad;
  const f = fixture('colab', { loadCredentials: () => new Promise(resolve => { finishLoad = resolve; }) });
  const starting = f.controller.power('colab', 'on', 'https://panel.example', '/koma-colab');
  while (!finishLoad) await new Promise(resolve => setTimeout(resolve, 0));
  await f.controller.power('colab', 'off', 'https://panel.example', '/koma-colab');
  finishLoad({}); await starting;
  assert.equal((await f.controller.read()).desired, 'off'); assert.equal((await f.controller.read()).phase, 'off');
});

test('public status never contains gateway or deployment credentials', async () => {
  const f = fixture(); await f.controller.power('colab', 'on', 'https://panel.example', '/koma-colab');
  const state = await f.controller.read(), serialized = JSON.stringify(publicRuntime(state));
  for (const value of [state.gateway_key, state.bootstrap_ticket, 'fake-refresh', 'fake-key']) assert.equal(serialized.includes(value), false);
});

test('lost Colab allocation response reconciles original UUID and never issues another POST', async () => {
  let posts = 0, reconciles = [], assigned = false;
  const f = fixture('colab', { fetch: async (url, init) => {
    const parsed = new URL(url);
    if (parsed.hostname === 'oauth2.googleapis.com') return Response.json({ access_token: 'fake-access', expires_in: 3600 });
    if (parsed.pathname.endsWith('/assign')) {
      reconciles.push(parsed.searchParams.get('nbh'));
      if (init.method === 'POST') { posts++; assigned = true; throw new Error('HTTP connection lost'); }
      return Response.json(assigned ? { endpoint: 'owned-gpu', runtimeProxyInfo: { url: 'https://proxy.example', token: 'runtime-token' } } : { token: 'xsrf' });
    }
    throw new Error('Unexpected request');
  } });
  await f.controller.power('colab', 'on', 'https://panel.example', '/koma-colab');
  await f.controller.advance(); await f.controller.advance();
  assert.equal(posts, 1); assert.ok((await f.controller.read()).pending_allocation);
  await f.controller.advance();
  assert.equal(posts, 1); assert.equal((await f.controller.read()).endpoint, 'owned-gpu');
  assert.equal(new Set(reconciles).size, 1);
});

test('Colab off releases only owned endpoint and requires official absence', async () => {
  let released = false, calls = [];
  const f = fixture('colab', { fetch: async (url, init) => {
    const parsed = new URL(url); calls.push({ path: parsed.pathname, method: init.method });
    if (parsed.hostname === 'oauth2.googleapis.com') return Response.json({ access_token: 'fake-access', expires_in: 3600 });
    if (parsed.pathname.endsWith('/assignments')) return Response.json({ assignments: [{ endpoint: 'unrelated-gpu' }, ...(!released ? [{ endpoint: 'owned-gpu' }] : [])] });
    if (parsed.pathname.endsWith('/unassign/owned-gpu')) {
      if (init.method === 'POST') { assert.equal(init.headers['X-Goog-Colab-Token'], 'release-xsrf'); released = true; return Response.json({}); }
      return Response.json({ token: 'release-xsrf' });
    }
    throw new Error('Unrelated endpoint must not be touched');
  } });
  await f.controller.initialize('colab'); await f.controller.update({ endpoint: 'owned-gpu', phase: 'ready', desired: 'on', start_config: configuration });
  await f.controller.power('colab', 'off', 'https://panel.example', '/koma-colab');
  await f.controller.advance(); assert.equal((await f.controller.read()).phase, 'stopping');
  await f.controller.advance(); assert.equal((await f.controller.read()).phase, 'off'); assert.ok((await f.controller.read()).confirmed_at);
  assert.equal(calls.some(call => call.path.includes('unassign/unrelated-gpu')), false);
});

test('pending Colab POST cannot be falsely confirmed off while HTTP is still in flight', async () => {
  const f = fixture('colab', { fetch: async (url) => {
    if (url.startsWith('https://oauth2.googleapis.com')) return Response.json({ access_token: 'fake-access', expires_in: 3600 });
    if (new URL(url).pathname.endsWith('/assign')) return Response.json({ token: 'handshake' });
    throw new Error('No absence query until the pending HTTP deadline');
  } });
  await f.controller.initialize('colab');
  await f.controller.update({ desired: 'off', phase: 'stopping', start_config: configuration, pending_allocation: crypto.randomUUID(), allocation_inflight_until: f.now() + 60000 });
  await f.controller.advance();
  const state = await f.controller.read(); assert.equal(state.phase, 'stopping'); assert.ok(state.pending_allocation); assert.equal(state.confirmed_at, 0);
});

test('Kaggle uses official JSON SDK endpoints, Basic auth, private notebook and bounded quota', async () => {
  const calls = [];
  const client = new KaggleClient(configuration, async (url, init) => {
    calls.push({ url, ...init });
    if (url.endsWith('GetAcceleratorQuotaStatistics')) return Response.json({ gpuQuota: { timeUsed: '300s', timeReserved: '100s', totalTimeAllowed: '7200s' } });
    if (url.endsWith('SaveKernel')) return Response.json({ ref: 'owner/koma-edge', kernelId: 123, versionNumber: 4 });
    return Response.json({ status: 'CANCEL_ACKNOWLEDGED' });
  });
  assert.equal((await client.quota()).available_seconds, 6800);
  await client.submit({ cells: [] }, 1200);
  assert.equal(await client.status(4), 'CANCEL_ACKNOWLEDGED');
  const submitted = JSON.parse(calls[1].body); assert.equal(submitted.isPrivate, true); assert.equal(submitted.enableGpu, true); assert.equal(submitted.sessionTimeoutSeconds, 1200);
  assert.equal(calls[1].headers.Authorization, 'Basic ' + btoa('owner:fake-key'));
  assert.equal(JSON.parse(calls[2].body).versionLabel, '4');
});

test('uncertain Kaggle submit recovers exact owned version from request marker', async () => {
  const f = fixture('kaggle'); await f.controller.power('kaggle', 'on', 'https://panel.example', '/koma');
  const state = await f.controller.read();
  f.controller.fetch = async (url) => {
    assert.ok(url.endsWith('GetKernel'));
    return Response.json({ metadata: { currentVersionNumber: 7 }, blob: { source: '_koma_request_id=' + state.request_id } });
  };
  await f.controller.update({ submit_uncertain: true }); await f.controller.advance();
  assert.equal((await f.controller.read()).kaggle_version, 7); assert.equal((await f.controller.read()).submit_uncertain, false);
});

test('generation survives lost submit response, persists result once, and never resubmits Comfy', async () => {
  let accepted = false, postCount = 0, syncs = 0, persisted = 0;
  const f = fixture('colab', { syncWorkflow: async () => { syncs++; }, persistResult: async (context, result) => {
    persisted++; assert.ok(context.job_id); assert.ok(context.created_at);
    return { ...result, data: [{ ...result.data[0], name: 'koma_1800000000_12345678.png', url: 'https://panel.example/koma-colab/files/koma_1800000000_12345678.png', b64_json: 'large-payload', r2_key: 'image' }] };
  }, fetch: async (url, init) => {
    if (url.endsWith('/koma-jobs')) { postCount++; accepted = true; throw new Error('Lost HTTP response'); }
    if (url.includes('/koma-jobs/')) return accepted ? Response.json({ phase: 'complete', result: { data: [{ url: 'https://gpu.example/files/koma_1800000000_12345678.png' }] } }) : Response.json({}, { status: 404 });
    throw new Error('Unexpected request');
  } });
  await f.controller.initialize('colab'); await f.controller.update({ desired: 'on', phase: 'ready', url: 'https://gpu.example', origin: 'https://panel.example', base: '/koma-colab', control_url: 'https://panel.example/koma-colab', instance: 'fake-instance' });
  const id = 'b'.repeat(32), input = { id, protocol: 'openai', body: { prompt: 'test', response_format: 'b64_json' } };
  await f.controller.submitGeneration(input); await f.controller.submitGeneration(input);
  await assert.rejects(f.controller.drainJobs(await f.controller.read()), /Lost HTTP/);
  const reloaded = new RuntimeController(f.controller.ctx, f.controller.env, { fetch: f.controller.fetch, now: f.controller.now,
    loadCredentials: f.controller.configLoader, syncWorkflow: f.controller.syncWorkflow, persistResult: f.controller.persistResult });
  await reloaded.drainJobs(await reloaded.read());
  const job = await reloaded.getGeneration(id);
  assert.equal(job.phase, 'complete'); assert.equal(postCount, 1); assert.equal(syncs, 1); assert.equal(persisted, 1);
  assert.equal(job.result.data[0].b64_json, undefined); assert.ok(job.result.data[0].r2_key);
});

test('missing workflow dependencies never create a GPU job receipt', async () => {
  let fetches = 0;
  const f = fixture('colab', { fetch: async () => { fetches++; throw new Error(); }, syncWorkflow: async () => { throw new Error('missing LoRA'); } });
  await f.controller.initialize('colab'); await f.controller.update({ desired: 'on', phase: 'ready', url: 'https://gpu.example', origin: 'https://panel.example', base: '/koma-colab', control_url: 'https://panel.example/koma-colab', instance: 'test-instance' });
  const job = await f.controller.submitGeneration({ protocol: 'openai', body: { prompt: 'test' } });
  await f.controller.drainJobs(await f.controller.read());
  assert.equal((await f.controller.getGeneration(job.id)).phase, 'error'); assert.equal(fetches, 0);
});

test('concurrent generation deduplication and queue limit are atomic', async () => {
  const f = fixture(); await f.controller.initialize('colab');
  await f.controller.update({ desired: 'on', phase: 'ready', instance: 'test-instance' });
  const input = { id: 'a'.repeat(32), protocol: 'openai', body: { prompt: 'one' } };
  const duplicates = await Promise.all([f.controller.submitGeneration(input), f.controller.submitGeneration(input)]);
  assert.deepEqual(duplicates[0], duplicates[1]);
  const conflicting = await Promise.allSettled([
    f.controller.submitGeneration({ ...input, id: 'b'.repeat(32) }),
    f.controller.submitGeneration({ ...input, id: 'b'.repeat(32), body: { prompt: 'two' } }),
  ]);
  assert.equal(conflicting.filter(result => result.status === 'fulfilled').length, 1);
  assert.equal(conflicting.find(result => result.status === 'rejected').reason.status, 409);
  const queue = await Promise.allSettled(Array.from({ length: 20 }, () => f.controller.submitGeneration({ protocol: 'openai', body: { prompt: 'queue' } })));
  assert.equal(queue.filter(result => result.status === 'fulfilled').length, 14);
  assert.equal(queue.filter(result => result.status === 'rejected').every(result => result.reason.status === 429), true);
  assert.equal((await f.storage.list({ prefix: 'job:' })).size, 16);
});

test('off while workflow sync awaits prevents any new GPU submission', async () => {
  let finishSync, fetches = 0;
  const f = fixture('colab', { syncWorkflow: () => new Promise(resolve => { finishSync = resolve; }),
    fetch: async () => { fetches++; throw new Error('Must not submit after off'); } });
  await f.controller.initialize('colab');
  await f.controller.update({ desired: 'on', phase: 'ready', instance: 'test-instance', origin: 'https://panel.example', control_url: 'https://panel.example/koma-colab' });
  const receipt = await f.controller.submitGeneration({ protocol: 'openai', body: { prompt: 'test' } });
  const draining = f.controller.drainJobs(await f.controller.read());
  while (!finishSync) await new Promise(resolve => setTimeout(resolve, 0));
  await f.controller.power('colab', 'off', 'https://panel.example', '/koma-colab');
  finishSync(); await draining;
  assert.equal(fetches, 0); assert.equal((await f.storage.get('job:' + receipt.id)).submitted, false);
});

test('bootstrap contains a one-use ticket and archive integrity check, never OAuth', async () => {
  const code = bootstrapCode({ provider: 'colab', controlUrl: 'https://panel.example/koma-colab', requestId: 'r'.repeat(32), ticket: 't'.repeat(64), background: true, marker: 'ACCEPTED' });
  assert.ok(code.includes("extractall(_koma_root,filter='data')")); assert.ok(code.includes("hashlib.sha256(_koma_archive.read_bytes())"));
  assert.ok(code.includes("subprocess.Popen")); assert.equal(code.includes('fake-refresh'), false);
});

test('Colab WebSocket fetch is called without the provider receiver', async () => {
  let calls = 0;
  const fetcher = async function () {
    calls++; assert.equal(this, undefined, 'Workers native fetch rejects a ColabClient receiver');
    return { status: 403 };
  };
  const client = new ColabClient(configuration, new MemoryStorage(), fetcher);
  await assert.rejects(client.execute({ runtimeProxyInfo: { url: 'https://proxy.example', token: 'test-token' } }, 'kernel', '', 'marker'), /colab channels.*403/);
  assert.equal(calls, 1);
});

async function readyGateway(gateway) {
  const calls = [];
  const f = fixture('colab', { fetch: async (url, init = {}) => {
    const path = new URL(url).pathname; calls.push({ path, method: init.method || 'GET' });
    return gateway(path);
  } });
  await f.controller.initialize('colab');
  await f.controller.update({ desired: 'on', phase: 'ready', url: 'https://gpu.example', endpoint: 'owned-gpu', instance: 'test-instance',
    start_config: configuration, boot_at: f.now() / 1000, ready_at: f.now() / 1000, provider_checked_at: f.now() / 1000,
    policy: { idle_minutes: 30, auto_start: true, startup_minutes: 30, max_runtime_minutes: 120 } });
  return { ...f, calls };
}
const idleActivity = { ready: true, pending: 0, accepting: true, idle_seconds: 31 * 60 };

test('gateway that stopped accepting jobs moves the runtime into the stop flow instead of staying ready', async () => {
  const f = await readyGateway(path => path === '/activity' ? Response.json({ ...idleActivity, accepting: false, idle_seconds: 5 }) : Response.json({}, { status: 404 }));
  await f.controller.advance();
  const state = await f.controller.read();
  assert.equal(state.phase, 'stopping'); assert.equal(state.desired, 'off');
  assert.equal(f.calls.some(call => call.path === '/shutdown-if-idle'), false);
});

test('failed idle shutdown request (HTTP 500) stops instead of looping in ready', async () => {
  const f = await readyGateway(path => path === '/activity' ? Response.json(idleActivity)
    : path === '/shutdown-if-idle' ? new Response('Internal Server Error', { status: 500 }) : Response.json({}, { status: 404 }));
  await f.controller.advance();
  const state = await f.controller.read();
  assert.equal(state.phase, 'stopping'); assert.equal(state.desired, 'off');
  assert.deepEqual(state.last_error, { type: 'RuntimeApiError', status: 500 });
});

test('idle shutdown refused with 409 (job arrived) keeps the runtime ready', async () => {
  const f = await readyGateway(path => path === '/activity' ? Response.json(idleActivity)
    : path === '/shutdown-if-idle' ? Response.json({ stopping: false }, { status: 409 }) : Response.json({}, { status: 404 }));
  await f.controller.advance();
  const state = await f.controller.read();
  assert.equal(state.phase, 'ready'); assert.equal(state.desired, 'on');
});
