import test from 'node:test';
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { mkdtemp, writeFile, rm } from 'node:fs/promises';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { unstable_dev } from 'wrangler';
import { makeSessionToken } from '../src/standalone/auth.js';

async function port() {
  const server = createServer(); await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const number = server.address().port; await new Promise(resolve => server.close(resolve)); return number;
}
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
async function ready(fn) { const end = Date.now() + 20000; while (Date.now() < end) { try { if (await fn()) return; } catch {} await pause(50); } throw new Error('fixture not ready'); }

test('standalone generation uses real durable jobs, GPU gateway and local R2/D1', { timeout: 90000 }, async t => {
  const workspace = await mkdtemp(join(tmpdir(), 'koma-direct-gpu-'));
  const gpuPort = await port(), comfyPort = await port(), gpu = `http://127.0.0.1:${gpuPort}`;
  let worker, log = '';
  const process = spawn(globalThis.process.env.KOMA_TEST_PYTHON || 'python', ['-X', 'utf8', '-u', fileURLToPath(new URL('./standalone_gateway_fixture.py', import.meta.url)), '--port', String(gpuPort), '--comfy-port', String(comfyPort), '--workspace', workspace], { cwd: workspace, windowsHide: true, env: { ...globalThis.process.env, PYTHONUTF8: '1' }, stdio: ['ignore', 'pipe', 'pipe'] });
  process.stdout.on('data', value => { log += value; }); process.stderr.on('data', value => { log += value; });
  t.after(async () => { await worker?.stop(); if (process.exitCode === null) { const exit = new Promise(resolve => process.once('exit', resolve)); process.kill(); await exit; } await rm(workspace, { recursive: true, force: true }); if (!t.passed) t.diagnostic(log.slice(-4000)); });
  await ready(async () => { if (process.exitCode !== null) throw new Error(log); return (await fetch(gpu + '/health')).ok; });
  const main = fileURLToPath(new URL('./standalone_gateway_worker.js', import.meta.url));
  const config = join(workspace, 'wrangler.jsonc');
  await writeFile(config, JSON.stringify({ name: 'standalone-gateway-test', main, compatibility_date: '2026-11-17', vars: { GPU_URL: gpu, KOMA_SECRET: 'local-storage-test-secret' }, durable_objects: { bindings: [{ name: 'KOMA_RUNTIMES', class_name: 'FixtureRuntime' }] }, migrations: [{ tag: 'v1', new_sqlite_classes: ['FixtureRuntime'] }], d1_databases: [{ binding: 'KOMA_DB', database_name: 'koma-gateway-test', database_id: '00000000-0000-0000-0000-000000000001' }], r2_buckets: [{ binding: 'KOMA_IMAGES', bucket_name: 'koma-gateway-images' }], kv_namespaces: [{ binding: 'KOMA_CONFIG', id: '00000000000000000000000000000001' }] }));
  worker = await unstable_dev(main, { config, local: true, ip: '127.0.0.1', port: 0, inspectorPort: 0, localProtocol: 'http', logLevel: 'error', envFiles: [], experimental: { disableExperimentalWarning: true, disableDevRegistry: true, watch: false } });
  const origin = `http://${worker.address}:${worker.port}`, base = origin + '/koma-colab';
  assert.equal((await fetch(origin + '/__fixture/on')).status, 200);
  const post = (path, body, headers = {}) => fetch(base + path, { method: 'POST', headers: { 'content-type': 'application/json', ...headers }, body: JSON.stringify(body) });
  const control = body => fetch(origin + '/__fixture/workflows', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) }).then(response => response.json());
  const stats = () => fetch(gpu + '/__fixture/stats').then(response => response.json());
  const graph = { '1': { class_type: 'LoraLoaderModelOnly', inputs: { lora_name: 'mock-style.safetensors', strength_model: 1 } }, '2': { class_type: 'CLIPTextEncode', inputs: { text: '%prompt%' } }, '3': { class_type: 'SaveImage', inputs: { filename_prefix: 'fixture' } } };

  await t.test('real DO RPC isolates providers and protects runtime source tickets', async () => {
    const native = await fetch(origin + '/__fixture/native').then(response => response.json());
    assert.equal(native.provider, 'colab'); assert.equal(native.has_gateway_key, true);
    const setting = await fetch(origin + '/__fixture/settings?provider=colab', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ idle_minutes: 7 }) });
    assert.equal((await setting.json()).idle_minutes, 7);
    const colab = await fetch(origin + '/__fixture/snapshot?provider=colab').then(response => response.json());
    const kaggle = await fetch(origin + '/__fixture/snapshot?provider=kaggle').then(response => response.json());
    assert.equal(colab.policy.idle_minutes, 7); assert.equal(kaggle.policy.idle_minutes, 30);
    assert.equal(kaggle.phase, 'off'); assert.equal('gateway_key' in colab, false);
    assert.equal((await fetch(origin + '/api/runtime-source')).status, 403);
    assert.equal((await fetch(origin + '/api/runtime-source?provider=colab&request_id=fake&source_token=fake')).status, 403);
    assert.equal((await fetch(origin + '/api/runtime-bootstrap?provider=colab', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ provider: 'colab', request_id: 'fake', ticket: 'fake' }) })).status, 403);
  });

  await t.test('workflow check, selection and restart restoration use GPU APIs directly', async () => {
    const saved = await control({ action: 'save', name: 'direct', workflow: graph });
    assert.equal(saved.name, 'direct');
    const checked = await control({ action: 'check', workflow: graph }); assert.equal(checked.ok, true);
    const installation = await control({ action: 'install', workflow: graph, credentials: { huggingface: 'test-token-kept-on-gpu', civitai: 'test-private-access' } });
    assert.ok(['queued', 'checking', 'complete'].includes(installation.state));
    assert.equal((await stats()).installations, 1);
    assert.equal((await control({ action: 'use', name: 'direct', workflow: graph })).ok, true);
    assert.equal((await control({ action: 'off' })).ok, true); // Emulate ephemeral GPU selection loss.
    const response = await post('/api/generate', { prompt: 'restored original prompt', seed: '9007199254740993', size: '256x256', steps: 8, upscale: false });
    assert.equal(response.status, 200, await response.clone().text());
    const value = await response.json(); assert.ok(value.data[0].url.startsWith(base + '/files/')); assert.equal(value.data[0].seed, '9007199254740993');
    const running = await fetch(gpu + '/workflow', { headers: { authorization: 'Bearer standalone-fixture-gateway-key' } }).then(response => response.json());
    assert.equal(running.active, 'direct'); assert.equal(running.workflow_hash, checked.workflow_hash);
    assert.equal((await stats()).prompt.prompt['2'].inputs.text, 'restored original prompt');
  });

  await t.test('OpenAI URL and base64 outputs survive GPU release with one submit each', async () => {
    const before = (await stats()).posts;
    const urlResponse = await post('/v1/images/generations', { prompt: 'url', response_format: 'url', size: '256x256', steps: 8 });
    assert.equal(urlResponse.status, 200); const urlResult = await urlResponse.json();
    const b64Response = await post('/v1/images/generations', { prompt: 'base64', size: '256x256', steps: 8 });
    const b64Result = await b64Response.json(); assert.equal(Buffer.from(b64Result.data[0].b64_json, 'base64').subarray(0, 8).toString('hex'), '89504e470d0a1a0a');
    assert.equal((await stats()).posts, before + 2);
    await fetch(origin + '/__fixture/off');
    const png = await fetch(urlResult.data[0].url); assert.equal(png.status, 200); assert.equal(Buffer.from(await png.arrayBuffer()).subarray(0, 8).toString('hex'), '89504e470d0a1a0a');
    await fetch(origin + '/__fixture/on');
  });

  await t.test('online workflow selection refuses missing dependencies and retains the original active workflow', async () => {
    const token = await makeSessionToken({ KOMA_SECRET: 'local-storage-test-secret' });
    const headers = { cookie: 'koma_session=' + token, origin };
    const upload = await post('/api/workflows', { name: 'missing-dependency', workflow: { '1': { class_type: 'MissingNode', inputs: {} } } }, headers); assert.equal(upload.status, 200);
    const rejected = await post('/api/workflows/use', { name: 'missing-dependency' }, headers); assert.equal(rejected.status, 409); assert.equal((await rejected.json()).report.ok, false);
    assert.equal((await control({ action: 'active' })).name, 'direct');
    const actual = await fetch(gpu + '/workflow', { headers: { authorization: 'Bearer standalone-fixture-gateway-key' } }).then(response => response.json()); assert.equal(actual.active, 'direct');
    const verified = await post('/api/workflows/use', { name: 'direct' }, headers); assert.equal(verified.status, 200); assert.equal((await verified.json()).runtime_verified, true);
  });

  await t.test('stream opens before completion and client cancellation never duplicates submission', async () => {
    const before = (await stats()).posts;
    const response = await post('/api/generate-stream', { prompt: 'disconnected', size: '256x256', steps: 8 });
    const id = response.headers.get('x-koma-job-id'); assert.match(id, /^[a-f0-9]{32}$/);
    const reader = response.body.getReader(); assert.match(new TextDecoder().decode((await reader.read()).value), /connected/); await reader.cancel();
    let completed;
    await ready(async () => {
      completed = (await fetch(origin + '/__fixture/jobs').then(response => response.json())).find(job => job.id === id);
      if (completed?.phase === 'error') throw new Error(JSON.stringify(completed.error));
      return completed?.phase === 'complete';
    });
    assert.equal((await stats()).posts, before + 1);
    assert.equal((await fetch(completed.result.data[0].url)).status, 200);
    const final = await post('/api/generate-stream', { prompt: 'streamed', size: '256x256', steps: 8 });
    const text = await final.text(); assert.match(text, /event: progress/); assert.match(text, /event: final/); assert.match(text, /\/koma-colab\/files\//);
  });

  await t.test('NovelAI JSON, ZIP and SSE preserve protocol formats through persistent images', async () => {
    const body = { input: 'nai', model: 'nai-diffusion-4-curated-preview', parameters: { width: 256, height: 256, steps: 8, n_samples: 1, seed: 42 } };
    const jsonResponse = await post('/ai/generate-image', body, { accept: 'application/json' }); assert.equal(jsonResponse.status, 201);
    const jsonResult = await jsonResponse.json(); assert.ok(jsonResult.images[0].image); assert.equal(jsonResult.images[0].seed, 42);
    const zipResponse = await post('/ai/generate-image', body); assert.equal(zipResponse.headers.get('content-type'), 'application/zip');
    const zip = Buffer.from(await zipResponse.arrayBuffer());
    const parsed = spawnSync(globalThis.process.env.KOMA_TEST_PYTHON || 'python', ['-c', 'import io,sys,zipfile; z=zipfile.ZipFile(io.BytesIO(sys.stdin.buffer.read())); assert z.testzip() is None; assert z.read("image_0.png").startswith(b"\\x89PNG"); print(len(z.namelist()))'], { input: zip, encoding: 'utf8', windowsHide: true });
    assert.equal(parsed.status, 0, parsed.stderr); assert.equal(parsed.stdout.trim(), '1');
    const stream = await post('/ai/generate-image-stream', body); const text = await stream.text(); assert.match(text, /event: final/); assert.match(text, /"event_type":"final"/); assert.match(text, /"image":"/);
  });

  await t.test('repeating an idempotency key returns the saved result without more GPU compute', async () => {
    const before = (await stats()).posts, body = { prompt: 'one durable job', size: '256x256', steps: 8 };
    const headers = { 'idempotency-key': 'stable-test-request' };
    const first = await post('/api/generate', body, headers); assert.equal(first.status, 200);
    const second = await post('/api/generate', body, headers); assert.equal(second.status, 200);
    assert.deepEqual(await second.json(), await first.json());
    assert.equal((await stats()).posts, before + 1);
    assert.equal((await post('/api/generate', { ...body, prompt: 'conflicting body' }, headers)).status, 409);
    assert.equal((await stats()).posts, before + 1);
  });

  await t.test('unsupported upscale, invalid graph and malformed input cannot submit compute', async () => {
    const before = (await stats()).posts;
    assert.equal((await post('/ai/upscale', { image: 'bad' })).status, 501);
    assert.equal((await post('/api/generate', { prompt: '' })).status, 400);
    const bad = await control({ action: 'check', workflow: { '1': { class_type: 'MissingNode', inputs: {} } } }); assert.equal(bad.ok, false);
    assert.equal((await stats()).posts, before);
  });
});
