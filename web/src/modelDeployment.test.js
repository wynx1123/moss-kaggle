import test from 'node:test';
import assert from 'node:assert/strict';
import { StudioApi } from './api.js';
import { chatRoute, qwenChatOptions, streamChat } from './studioUtils.js';
import {
  cacheLimitPayload, canRaiseCache, chooseModelFile, deploymentActive, deploymentEndpoint, deploymentPayload, deploymentTarget,
  endpointNotice, formatBytes,
  preferredSource, rememberDeployment, resumeDeployment, RP_MODEL, runningModel,
} from './modelDeployment.js';

const job = { state: 'idle', installed: true, supported: true };
const file = { filename: 'main.Q5_K_M.gguf', size: 41005500288, sha256: 'a'.repeat(64) };
const options = { repo: RP_MODEL, source: 'hf-mirror', files: [file] };

test('Strata can only be selected for a prepared model on this node', () => {
  const prepared = { ...options, files: [{ ...file, engines: ['llama.cpp', 'strata'] }] };
  assert.equal(deploymentPayload('gpu', job, options, file.filename, 'strata'), null);
  assert.equal(deploymentPayload('gpu', job, prepared, file.filename, 'strata').engine, 'strata');
  assert.equal(deploymentPayload('gpu', job, prepared, file.filename, 'other'), null);
});

test('the RP shortcut and download source match the selected platform', () => {
  assert.equal(RP_MODEL, 'master-is-six/Qwen4-35B-A3B-RP-Uncensored-GGUF');
  assert.equal(preferredSource('amd'), 'hf-mirror');
  assert.equal(preferredSource('modelscope'), 'hf-mirror');
  assert.equal(preferredSource('local'), 'hf');
});

test('deployment never redirects a missing or ambiguous target to a different node', () => {
  const targets = [{ id: 'primary', provider: 'local', online: true }, { id: 'gpu1', provider: 'amd', online: true }];
  assert.equal(deploymentTarget({}, targets), '');
  assert.equal(deploymentTarget({ id: 'primary' }, targets), 'primary');
  assert.equal(deploymentTarget({ provider: 'amd' }, targets), 'gpu1');
  assert.equal(deploymentTarget({ id: 'removed' }, targets), '');
  assert.equal(deploymentTarget({ id: 'primary', provider: 'amd' }, targets), '');
  assert.equal(deploymentTarget({ provider: 'amd' }, targets.slice(0, 1)), '');
  targets.push({ id: 'gpu2', provider: 'amd', online: false });
  assert.equal(deploymentTarget({ provider: 'amd' }, targets), 'gpu1');
  targets[2].online = true;
  assert.equal(deploymentTarget({ provider: 'amd' }, targets), '');
});

test('only the selected and verified file metadata reaches the deploy route', () => {
  const catalog = { ...options, api_key: 'private', files: [{ ...file, url: 'private', blocked: false }] };
  assert.deepEqual(deploymentPayload('gpu1', job, catalog, file.filename), {
    node_id: 'gpu1', repo: RP_MODEL, source: 'hf-mirror', ...file,
  });
  for (const override of [{ blocked: true }, { size: 0 }, { size: 1.4 }, { size: '5' }, { sha256: 'g'.repeat(64) },
    { sha256: '' }, { filename: 'not-a-model.txt' }]) {
    const invalid = { ...file, ...override };
    assert.equal(deploymentPayload('gpu1', job, { ...options, files: [invalid] }, invalid.filename), null);
  }
  assert.equal(deploymentPayload('gpu1', job, options, 'missing.gguf'), null);
  assert.equal(deploymentPayload('gpu1', job, { ...options, source: 'url' }, file.filename), null);
  assert.equal(deploymentPayload('', job, options, file.filename), null);
  for (const override of [{ supported: false }, { installed: false }, { installed: undefined }, { state: 'unknown' }]) {
    assert.equal(deploymentPayload('gpu1', { ...job, ...override }, options, file.filename), null);
  }
});

test('the trial uses the running model even after a failed cutover and stays hidden during deployment', () => {
  const state = { ...job, running: true, current_model: 'previous', model: 'new' };
  for (const phase of ['downloading', 'starting', 'testing']) {
    const busy = { ...state, state: phase };
    assert.equal(deploymentActive(busy), true);
    assert.equal(runningModel(busy), '');
    assert.equal(deploymentPayload('primary', busy, options, file.filename), null);
  }
  for (const phase of ['idle', 'failed', 'cancelled']) {
    assert.equal(runningModel({ ...state, state: phase }), 'previous');
    assert.equal(runningModel({ ...state, state: phase, running: false }), '');
  }
  assert.equal(runningModel({ ...state, state: 'ready', current_model: '' }), 'new');
});

test('endpoint excludes credentials, signed queries, fragments and non-API routes', () => {
  assert.equal(deploymentEndpoint('https://example.org/v1/'), 'https://example.org/v1');
  for (const value of [null, undefined, '', 'https://a:b@example.org/v1', 'https://example.org/v1?key=private',
    'https://example.org/v1#private', 'file:///v1', 'https://example.org/health']) {
    assert.equal(deploymentEndpoint(value), '');
  }
});

test('API copy preserves a gateway prefix and identifies private and temporary endpoints', () => {
  const base = 'https://demo.trycloudflare.com/custom/v1';
  assert.equal(deploymentEndpoint(base + '/'), base);
  assert.match(endpointNotice(base), /临时公网/);
  assert.match(endpointNotice('https://model.radeon.firstdg.ai/v1'), /临时公网/);
  assert.equal(endpointNotice('https://model.radeon.firstdg.ai.example.org/v1'), '');
  for (const host of ['127.0.0.1:10001', 'localhost', '[::1]', '0.0.0.0']) {
    assert.match(endpointNotice('http://' + host + '/v1'), /本机/);
  }
  for (const host of ['10.3.4.5', '192.168.0.8', '172.25.0.1', '[fd11::1]']) {
    assert.match(endpointNotice('http://' + host + '/v1'), /内网/);
  }
  assert.match(endpointNotice('http://compute.example.org/v1'), /明文/);
  assert.equal(endpointNotice('https://compute.example.org/v1'), '');
});

test('retry keeps the previous file across download sources only when still available', () => {
  const recommended = { ...file, recommended: true };
  const previous = { ...file, cached: true, filename: 'retry.gguf' };
  const blocked = { ...previous, blocked: true };
  assert.equal(chooseModelFile([recommended, previous]), recommended);
  assert.equal(chooseModelFile([recommended, previous], previous.filename), previous);
  assert.equal(chooseModelFile([recommended, blocked], previous.filename), recommended);
  assert.equal(chooseModelFile([blocked], blocked.filename), undefined);
});

test('a blocked model can be inspected and its cache limit raised separately from deployment', async t => {
  const fixed = { ...file, blocked: true, filename: 'large.gguf' };
  const adjustable = { ...file, blocked: true, raise_cache_to_gib: 68, url: 'private' };
  const catalog = { ...options, files: [fixed, adjustable] };
  assert.equal(chooseModelFile(catalog.files), adjustable);
  assert.equal(chooseModelFile([{ ...fixed, blocked: false, recommended: true }, adjustable], file.filename), adjustable);
  assert.equal(deploymentPayload('gpu1', job, catalog, file.filename), null);
  const payload = cacheLimitPayload('gpu1', job, catalog, file.filename);
  assert.deepEqual(payload, { node_id: 'gpu1', repo: RP_MODEL, source: 'hf-mirror', ...file, raise_cache_to_gib: 68 });
  const request = t.mock.method(globalThis, 'fetch', async (path, init) => {
    assert.equal(path, 'api/studio/llm/cache-limit');
    assert.equal(init.method, 'POST');
    assert.deepEqual(JSON.parse(init.body), payload);
    return Response.json({ ok: true, max_gib: 68 });
  });
  assert.deepEqual(await StudioApi.raiseLlmCacheLimit(payload), { ok: true, max_gib: 68 });
  assert.equal(request.mock.callCount(), 1);
  const refreshed = { ...options, files: [{ ...fixed, blocked: false, recommended: true }, file] };
  assert.equal(chooseModelFile(refreshed.files, file.filename), file);
  assert.equal(cacheLimitPayload('gpu1', job, refreshed, file.filename), null);
  assert.ok(deploymentPayload('gpu1', job, refreshed, file.filename));
});

test('a cache limit change requires a valid recommendation and the same verified file and target', () => {
  const adjustable = { ...file, blocked: true, raise_cache_to_gib: 68 };
  const catalog = { ...options, files: [adjustable] };
  assert.equal(cacheLimitPayload('', job, catalog, file.filename), null);
  assert.equal(cacheLimitPayload('primary', job, catalog, 'other.gguf'), null);
  assert.equal(cacheLimitPayload('primary', { ...job, state: 'starting' }, catalog, file.filename), null);
  for (const raise of [0, -1, undefined, '68', 1.5, 2 ** 53]) {
    const invalid = { ...adjustable, raise_cache_to_gib: raise };
    assert.equal(canRaiseCache(invalid), false);
    assert.equal(cacheLimitPayload('primary', job, { ...options, files: [invalid] }, file.filename), null);
  }
  for (const changes of [{ sha256: 'invalid' }, { size: 0 }, { cached: true }, { blocked: false }]) {
    const invalid = { ...adjustable, ...changes };
    assert.equal(cacheLimitPayload('primary', job, { ...options, files: [invalid] }, file.filename), null);
  }
});

test('trial and normal chat pin the running RP model and target with fast answers by default', async () => {
  const model = 'qwen4-35b-a3b-rp-uncensored-q5';
  const current = runningModel({ state: 'ready', running: true, model, current_model: model });
  const status = { phase: 'ready', loaded_llm: model, llm_ready: true };
  const nodes = [{ id: 'amd1', health: { online: true, loaded_llm: model } }];
  for (const nodeId of ['primary', 'amd1']) {
    const ctx = { model: current, nodes, status, nodeId };
    const options = qwenChatOptions(ctx);
    await streamChat({ ...chatRoute(nodeId, current), messages: [], chat_template_kwargs: options }, {
      fetcher: async (url, init) => {
        assert.equal(url, 'api/studio/chat');
        assert.deepEqual(JSON.parse(init.body), {
          node_id: nodeId, model, messages: [], stream: true, chat_template_kwargs: { enable_thinking: false },
        });
        return Response.json({ content: 'ok' });
      },
    });
    assert.deepEqual(qwenChatOptions({ ...ctx, thinking: true }), { enable_thinking: true });
    assert.equal(qwenChatOptions({ ...ctx, external: true }), undefined);
    assert.equal(qwenChatOptions({ ...ctx, model: 'typed-name' }), undefined);
  }
  assert.deepEqual(chatRoute('', ''), {});
});

test('capacity and transfer progress use binary units, distinguishing unknown and empty', () => {
  assert.equal(formatBytes(0), '0 B');
  assert.equal(formatBytes(null), '未知');
  assert.equal(formatBytes(-1), '未知');
  assert.equal(formatBytes(1024), '1.0 KiB');
  assert.equal(formatBytes(1024 ** 2), '1.0 MiB');
  assert.equal(formatBytes(file.size), '38.2 GiB');
});

test('refresh stores only the target in the current panel session', t => {
  const memory = new Map();
  const storage = { setItem: (k, v) => memory.set(k, v), getItem: k => memory.get(k), removeItem: k => memory.delete(k) };
  for (const [key, value] of Object.entries({ window: { location: { pathname: '/studio' } }, sessionStorage: storage })) {
    const descriptor = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { configurable: true, value });
    t.after(() => { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key]; });
  }
  rememberDeployment({ id: 'gpu1', provider: 'amd', api_key: 'private', name: 'gpu', url: 'private' });
  assert.deepEqual(resumeDeployment(), { id: 'gpu1', provider: 'amd' });
  window.location.pathname = '/other';
  assert.equal(resumeDeployment(), null);
  window.location.pathname = '/studio';
  rememberDeployment(null);
  assert.equal(memory.size, 0);
  storage.getItem = () => 'bad json';
  assert.equal(resumeDeployment(), null);
});

test('StudioApi uses relative panel routes and preserves explicit deployment and cancel targets', async t => {
  const calls = [];
  t.mock.method(globalThis, 'fetch', async (path, init) => {
    calls.push([path, init.method || 'GET', init.body && JSON.parse(init.body)]);
    assert.equal(init.credentials, 'same-origin');
    assert.equal(init.cache, 'no-store');
    return Response.json({ state: 'failed', failure_message: 'cannot load' });
  });
  const payload = deploymentPayload('primary', job, options, file.filename);
  await StudioApi.searchLlm('千问');
  await StudioApi.getLlmOptions(RP_MODEL, '', 'hf');
  await StudioApi.getLlmOptions(RP_MODEL, 'primary', 'hf-mirror');
  await StudioApi.deployLlm(payload);
  const status = await StudioApi.getLlmDeployment('gpu 1&2');
  assert.equal(status.failure_message, 'cannot load');
  await StudioApi.cancelLlmDeployment('primary', 'job1');
  assert.deepEqual(calls, [
    ['api/studio/llm/search', 'POST', { q: '千问' }],
    ['api/studio/llm/options', 'POST', { repo: RP_MODEL, source: 'hf' }],
    ['api/studio/llm/options', 'POST', { repo: RP_MODEL, node_id: 'primary', source: 'hf-mirror' }],
    ['api/studio/llm/deploy', 'POST', payload],
    ['api/studio/llm/deploy?node_id=gpu%201%262', 'GET', undefined],
    ['api/studio/llm/deploy/cancel', 'POST', { node_id: 'primary', id: 'job1' }],
  ]);
});
