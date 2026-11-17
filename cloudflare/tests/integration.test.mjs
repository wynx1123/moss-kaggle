import test from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { unstable_dev } from 'wrangler';
import { localConfig } from '../local-config.mjs';

const root = fileURLToPath(new URL('../../', import.meta.url));
const fixture = fileURLToPath(new URL('./backend_fixture.py', import.meta.url));
const seedName = 'moss_1234567890_a1b2c3d4.png';
const generatedName = 'moss_1234567891_b1b2c3d4.png';
const apiKey = 'cloudflare-test-api-key';
const graph = {
  '1': { class_type: 'LoraLoaderModelOnly', inputs: { lora_name: 'mock-style.safetensors', strength_model: 1 } },
  '2': { class_type: 'SaveImage', inputs: { filename_prefix: 'fixture' } },
  '3': { class_type: 'CLIPTextEncode', inputs: { text: '%prompt%' } },
};
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

async function port() {
  const server = createServer();
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const value = server.address().port;
  await new Promise(resolve => server.close(resolve));
  return value;
}

async function waitFor(fn, description, timeout = 15000) {
  const end = Date.now() + timeout;
  let last;
  while (Date.now() < end) {
    try { const value = await fn(); if (value) return value; } catch (error) { last = error; }
    await delay(50);
  }
  throw new Error(`${description} did not become ready${last ? ': ' + last.message : ''}`);
}

test('real Wrangler assets and proxy integrate with both real panel processes', { timeout: 120000 }, async t => {
  const workspace = await mkdtemp(join(tmpdir(), 'moss-worker-integration-'));
  const processes = [];
  const logs = [];
  let worker, cookie;
  t.after(async () => {
    await worker?.stop();
    for (const child of processes) {
      if (child.exitCode === null) {
        const exited = new Promise(resolve => child.once('exit', resolve));
        child.kill();
        await exited;
      }
    }
    await rm(workspace, { recursive: true, force: true });
    if (!t.passed) for (const log of logs) if (log.text) t.diagnostic(log.text.slice(-5000));
  });
  const providers = {};
  for (const provider of ['kaggle', 'colab']) {
    const backendPort = await port();
    const child = spawn(process.env.MOSS_TEST_PYTHON || 'python', [
      '-X', 'utf8', '-u', fixture, '--port', String(backendPort), '--provider', provider, '--workspace', workspace,
    ], { cwd: root, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, PYTHONUTF8: '1' } });
    processes.push(child);
    const log = { text: '' }; logs.push(log);
    child.stdout.on('data', chunk => { log.text += chunk; });
    child.stderr.on('data', chunk => { log.text += chunk; });
    child.on('error', error => { log.text += error.message; });
    const base = provider === 'kaggle' ? '/moss' : '/moss-colab';
    providers[provider] = { backend: `http://127.0.0.1:${backendPort}`, base: provider === 'kaggle' ? '/gpu-a' : '/gpu-b' };
    await waitFor(async () => {
      if (child.exitCode !== null) throw new Error(log.text);
      return (await fetch(providers[provider].backend + base + '/healthz')).ok;
    }, `${provider} panel`);
  }
  const testConfig = await localConfig({ build: false, vars: {
      MOSS_BACKEND_URL: providers.kaggle.backend + '/moss', MOSS_PUBLIC_BASE_PATH: '/gpu-a',
      MOSS_COLAB_BACKEND_URL: providers.colab.backend + '/moss-colab', MOSS_COLAB_PUBLIC_BASE_PATH: '/gpu-b',
      MOSS_SHARED_SESSION: 'true',
  } });
  assert.deepEqual(testConfig.routes, []);
  assert.equal(testConfig.dev.host, undefined);
  for (const key of ['MOSS_BACKEND_URL', 'MOSS_COLAB_BACKEND_URL']) assert.equal(new URL(testConfig.vars[key]).hostname, '127.0.0.1');
  const testConfigPath = join(workspace, 'wrangler.local.jsonc');
  await writeFile(testConfigPath, JSON.stringify(testConfig));
  worker = await unstable_dev(testConfig.main, {
    config: testConfigPath,
    local: true, ip: '127.0.0.1', port: 0, inspectorPort: 0, localProtocol: 'http', logLevel: 'error', envFiles: [],
    experimental: { disableExperimentalWarning: true, disableDevRegistry: true, watch: false },
  });
  const origin = `http://${worker.address}:${worker.port}`;
  const call = (provider, path, init = {}, session = true) => fetch(origin + providers[provider].base + path, {
    ...init, redirect: 'manual', headers: { ...(session && cookie ? { cookie } : {}), ...init.headers },
  });
  const json = async (provider, path, method = 'GET', body, expected = 200, session = true, headers = {}) => {
    const response = await call(provider, path, {
      method, headers: { 'content-type': 'application/json', ...headers }, ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    }, session);
    const data = await response.json();
    assert.equal(response.status, expected, `${provider} ${method} ${path}: ${JSON.stringify(data)}`);
    return data;
  };
  const control = async (provider, online) => {
    const response = await fetch(providers[provider].backend + '/__fixture/control', {
      method: 'POST', headers: { 'x-fixture-key': 'local-test-only', 'content-type': 'application/json' }, body: JSON.stringify({ online }),
    });
    assert.equal(response.status, 200);
  };
  const stats = async provider => (await fetch(providers[provider].backend + '/__fixture/stats', { headers: { 'x-fixture-key': 'local-test-only' } })).json();

  await t.test('one real login unlocks both custom-path pages and reports actual local edge state', async () => {
    assert.equal((await call('kaggle', '/')).status, 302);
    assert.equal((await call('colab', '/admin')).status, 302);
    const loginPage = await call('kaggle', '/login');
    assert.equal(loginPage.status, 200); assert.match(await loginPage.text(), /<base href="\/gpu-a\/">/);
    const response = await call('kaggle', '/login', {
      method: 'POST', headers: { 'content-type': 'application/x-www-form-urlencoded', origin }, body: 'password=cloudflare-test-password',
    });
    assert.equal(response.status, 302); assert.equal(response.headers.get('location'), '/gpu-a/');
    assert.match(response.headers.get('set-cookie'), /; Path=\/; HttpOnly; SameSite=Lax/);
    cookie = response.headers.get('set-cookie').split(';')[0];
    for (const provider of ['kaggle', 'colab']) {
      const page = await call(provider, '/');
      assert.equal(page.status, 200);
      const html = await page.text();
      assert.ok(html.includes(`"currentProvider":"${provider}"`));
      assert.ok(html.includes('id="moss-edge-config"'));
      const data = await json(provider, '/api/edge/info');
      assert.equal(data.edge.colo, 'LOCAL');
      assert.equal(data.status.runtime_provider, provider);
      assert.deepEqual(data.status.provider_links, { kaggle: '/gpu-a/', colab: '/gpu-b/' });
      assert.ok(data.frontend.files.some(file => file.path === 'workflow_install.js'));
    }
  });

  await t.test('artist import, edit, conflict and deletion persist across provider processes', async () => {
    const initial = await json('kaggle', '/api/artist-library');
    assert.deepEqual(initial.entries, []);
    const imported = await json('kaggle', '/api/artist-library', 'PUT', {
      revision: initial.revision, entries: [{ id: 'artist-import', name: '导入画师', prompt: 'artist one, artist two' }],
    });
    assert.deepEqual(await json('colab', '/api/artist-library'), imported);
    await json('colab', '/api/artist-library', 'PUT', { revision: initial.revision, entries: [] }, 409);
    const changed = await json('colab', '/api/artist-library', 'PUT', {
      revision: imported.revision, entries: [{ ...imported.entries[0], prompt: 'replacement artist' }],
    });
    assert.equal((await json('kaggle', '/api/artist-library')).entries[0].prompt, 'replacement artist');
    await json('kaggle', '/api/artist-library', 'PUT', { revision: changed.revision, entries: [] });
    assert.deepEqual((await json('colab', '/api/artist-library')).entries, []);
  });

  await t.test('workflow upload/export/check/mapping/source/install/use/off/delete work independently', async () => {
    for (const provider of ['kaggle', 'colab']) {
      const name = `integration-${provider}`;
      const upload = await json(provider, '/api/workflows', 'POST', { name, workflow: graph });
      assert.equal(upload.persistent, true); assert.equal(upload.report.verified, true);
      assert.equal(upload.report.ok, true);
      const other = provider === 'kaggle' ? 'colab' : 'kaggle';
      assert.ok(!(await json(other, '/api/workflows')).names.includes(name));
      const exported = await json(provider, '/api/workflows/export/' + name);
      assert.deepEqual(exported.workflow, graph);
      assert.equal((await json(provider, '/api/workflows/check', 'POST', { name })).ok, true);
      await json(provider, '/api/workflows/map', 'POST', {
        name, mappings: [{ node_id: '1', input: 'lora_name', filename: 'mapped-style.safetensors' }],
      });
      const sources = { models: { 'loras/mapped-style.safetensors': 'https://huggingface.co/example/style/resolve/main/model.safetensors' }, nodes: {} };
      await json(provider, '/api/workflows/sources', 'POST', { name, sources });
      const install = await json(provider, '/api/workflows/install', 'POST', {
        name, credentials: { huggingface: 'fixture-download-token' },
      });
      assert.equal(install.state, 'complete');
      assert.equal((await json(provider, '/api/workflows/install')).state, 'complete');
      assert.deepEqual((await stats(provider)).credentials_received, ['huggingface']);
      const portable = await json(provider, '/api/workflows/export/' + name);
      assert.deepEqual(portable.sources, sources); assert.ok(!JSON.stringify(portable).includes('fixture-download-token'));
      const credentials = JSON.parse(await readFile(join(workspace, provider, 'workflows.credentials.json'), 'utf8'));
      assert.equal(credentials.huggingface, 'fixture-download-token');
      assert.equal((await json(provider, '/api/workflows/use', 'POST', { name })).active, name);
      const listing = await json(provider, '/api/workflows');
      assert.equal(listing.runtime_verified, true); assert.equal(listing.workflow_hash, listing.runtime_hash);
      assert.equal(listing.sync_state, 'active');
      assert.equal((await json(provider, '/api/workflows/off', 'POST', {})).active, null);
      assert.ok(!(await json(provider, '/api/workflows/' + name, 'DELETE')).names.includes(name));
    }
  });

  await t.test('offline shared gallery keeps two same-named provider images and deletes only chosen provider', async () => {
    try {
    for (const provider of ['kaggle', 'colab']) {
      await control(provider, false);
      const item = await json(provider, '/api/gallery', 'POST', { name: seedName, provider, prompt: `${provider} private prompt`, wf: 'six-lora' });
      assert.equal(item.item.url, `${origin}${providers[provider].base}/files/${seedName}`);
    }
    const listing = await json('kaggle', '/api/gallery');
    assert.equal(listing.total, 2);
    const images = [];
    for (const item of listing.items) {
      assert.equal(new URL(item.url).origin, origin, 'fixture downloads must remain on the local Worker');
      const response = await fetch(item.url, { headers: { cookie } });
      assert.equal(response.status, 200);
      images.push(Buffer.from(await response.arrayBuffer()));
      assert.equal(item.size, item.provider === 'kaggle' ? '3x2' : '2x3');
    }
    assert.notDeepEqual(images[0], images[1]);
    await json('kaggle', '/api/gallery/colab/' + seedName, 'DELETE', undefined, 404);
    assert.equal((await json('colab', '/api/gallery/colab/' + seedName, 'DELETE')).deleted, true);
    assert.equal((await json('kaggle', '/api/gallery')).total, 1);
    assert.equal((await call('colab', '/files/' + seedName)).status, 404);
    assert.equal((await call('kaggle', '/files/' + seedName)).status, 200);
    const offlineWorkflow = await json('colab', '/api/workflows', 'POST', { name: 'offline', workflow: graph });
    assert.equal(offlineWorkflow.report.verified, false);
    assert.equal((await json('colab', '/api/workflows')).sync_state, 'offline');
    await json('colab', '/api/workflows/use', 'POST', { name: 'offline' }, 503);
    await json('colab', '/api/workflows/install', 'POST', { name: 'offline' }, 503);
    } finally {
      for (const provider of ['kaggle', 'colab']) await control(provider, true);
    }
  });

  await t.test('Bearer compute protocols retain URL/base64/NovelAI ZIP formats but cannot manage the panel', async () => {
    const auth = { authorization: 'Bearer ' + apiKey };
    for (const provider of ['kaggle', 'colab']) {
      const models = await json(provider, '/v1/models', 'GET', undefined, 200, false, auth);
      assert.equal(models.data[0].id, 'moss-image');
      for (const path of ['/v1/images/generations', '/images/generations']) {
        const data = await json(provider, path, 'POST', { prompt: 'artist string, landscape', response_format: 'url' }, 200, false, auth);
        assert.equal(data.data[0].url, `${origin}${providers[provider].base}/files/${generatedName}`);
        const file = await fetch(data.data[0].url, { headers: auth, redirect: 'manual' });
        assert.equal(file.status, 200); assert.equal(file.headers.get('content-type'), 'image/png');
      }
      const data = await json(provider, '/v1/images/generations', 'POST', { prompt: 'landscape', response_format: 'b64_json' }, 200, false, auth);
      assert.ok(Buffer.from(data.data[0].b64_json, 'base64').subarray(0, 8).equals(Buffer.from([137,80,78,71,13,10,26,10])));
      const zip = await call(provider, '/ai/generate-image', { method: 'POST', headers: auth, body: '{}' }, false);
      assert.equal(zip.status, 201); assert.equal(zip.headers.get('content-type'), 'application/zip');
      assert.equal(Buffer.from(await zip.arrayBuffer()).subarray(0, 2).toString(), 'PK');
      const nai = await json(provider, '/ai/generate-image', 'POST', { response_format: 'json' }, 201, false, auth);
      assert.ok(nai.output);
      for (const path of ['/api/gallery', '/api/artist-library', '/api/workflows']) await json(provider, path, 'GET', undefined, 401, false, auth);
      assert.equal((await call(provider, '/admin', { headers: auth }, false)).status, 302);
      assert.equal((await call(provider, '/files/' + generatedName, { headers: { authorization: 'Bearer cloudflare-offline-test-gateway-key' } }, false)).status, 401);
      assert.equal((await call(provider, '/files/' + generatedName, {}, false)).status, 302);
    }
  });

  await t.test('SSE delivers immediate progress, rewritten final URLs and EOF without resubmission', async () => {
    for (const provider of ['kaggle', 'colab']) {
      const before = await stats(provider);
      const response = await call(provider, '/api/generate-stream', { method: 'POST', headers: { 'content-type': 'application/json' }, body: '{"prompt":"artist, landscape"}' });
      assert.equal(response.status, 200); assert.equal(response.headers.get('x-moss-progress'), '1');
      const reader = response.body.getReader();
      const first = new TextDecoder().decode((await reader.read()).value);
      assert.match(first, /event: progress/); assert.ok(!first.includes('event: result'));
      let output = first;
      for (;;) { const chunk = await reader.read(); if (chunk.done) break; output += new TextDecoder().decode(chunk.value); }
      assert.match(output, /event: result/);
      assert.ok(output.includes(`${origin}${providers[provider].base}/files/${generatedName}`));
      const after = await stats(provider);
      assert.equal(after.generations, before.generations + 1);
      assert.equal(after.stream_complete, before.stream_complete + 1);
      assert.equal(after.prompt, 'artist, landscape');
    }
  });

  await t.test('aborting an SSE client stops its reads and the one accepted upstream request settles', async subtest => {
    const before = await stats('colab');
    const abort = new AbortController();
    const response = await call('colab', '/api/generate-stream', {
      method: 'POST', signal: abort.signal, headers: { 'content-type': 'application/json' }, body: '{"fixture_cancel":true}',
    });
    const reader = response.body.getReader();
    assert.match(new TextDecoder().decode((await reader.read()).value), /event: progress/);
    abort.abort();
    await assert.rejects(reader.read(), { name: 'AbortError' });
    await reader.cancel().catch(() => {});
    // Local Wrangler's HTTP development proxy does not guarantee immediate
    // upstream disconnect propagation. Production GPU work intentionally drains
    // an accepted job after a disconnect rather than interrupting shared ComfyUI.
    const after = await waitFor(async () => {
      const current = await stats('colab');
      return current.stream_cancelled + current.stream_complete > before.stream_cancelled + before.stream_complete ? current : null;
    }, 'accepted upstream SSE request settling', 15000);
    assert.equal(after.generations, before.generations + 1);
    assert.equal(after.stream_cancelled + after.stream_complete, before.stream_cancelled + before.stream_complete + 1);
    if (after.stream_complete > before.stream_complete) subtest.diagnostic('Local Wrangler HTTP proxy retained the accepted upstream stream until it completed; immediate network cancellation is not guaranteed.');
  });

  await t.test('logout from either provider invalidates the shared cookie on both panels', async () => {
    const response = await call('colab', '/logout');
    assert.equal(response.status, 302); assert.equal(response.headers.get('location'), '/gpu-b/login');
    assert.match(response.headers.get('set-cookie'), /Max-Age=0; Path=\//);
    cookie = response.headers.get('set-cookie').split(';')[0];
    for (const provider of ['kaggle', 'colab']) assert.equal((await call(provider, '/')).status, 302);
  });
});
