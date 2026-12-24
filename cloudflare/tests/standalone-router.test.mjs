import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { Miniflare, convertV4MiniflareOptions } from 'miniflare';
import { build } from 'esbuild';

const root = fileURLToPath(new URL('../', import.meta.url));
const entry = path.join(root, 'src/index.js');
const password = 'router-fixture-password', apiKey = 'router-fixture-api-key';

test('production standalone entry uses real assets and isolated local DO/D1/R2/KV without GPU startup', { timeout: 60000 }, async t => {
  execFileSync(process.execPath, [path.join(root, 'scripts/build.mjs')], { cwd: root, windowsHide: true, stdio: 'pipe' });
  const workspace = await mkdtemp(path.join(tmpdir(), 'koma-router-'));
  let worker;
  t.after(async () => {
    await worker?.dispose();
    assert.equal(path.dirname(path.resolve(workspace)), path.resolve(tmpdir())); assert.match(path.basename(workspace), /^koma-router-/);
    await rm(workspace, { recursive: true, force: true });
  });
  const bundled = (await build({ entryPoints: [entry], bundle: true, write: false, format: 'esm', platform: 'browser', target: 'es2022', external: ['cloudflare:workers'] })).outputFiles[0].text;
  worker = new Miniflare(convertV4MiniflareOptions({ name: 'koma-router-test', modules: true, script: bundled, compatibilityDate: '2026-11-17',
    assets: { directory: path.join(root, 'dist'), binding: 'ASSETS', run_worker_first: true, routerConfig: { has_user_worker: true }, assetConfig: { html_handling: 'none', not_found_handling: 'none' } },
    bindings: { KOMA_PUBLIC_BASE_PATH: '/gpu-a', KOMA_COLAB_PUBLIC_BASE_PATH: '/gpu-b', KOMA_PANEL_PASSWORD: password, KOMA_SECRET: 'router-fixture-secret', KOMA_API_KEY: apiKey },
    durableObjects: { KOMA_RUNTIMES: { className: 'KomaRuntime', useSQLite: true } },
    d1Databases: ['KOMA_DB'], r2Buckets: ['KOMA_IMAGES'], kvNamespaces: ['KOMA_CONFIG'], resourcePersistencePath: path.join(workspace, 'state'),
    // Even an alarm firing during this fixture cannot reach an official GPU API.
    outboundService: () => new Response('No external requests in the router fixture', { status: 503 }),
  }));
  const origin = 'https://router.test';
  const request = (url, options = {}) => worker.dispatchFetch(origin + url, { redirect: 'manual', ...options });
  const login = await request('/gpu-a/login', { method: 'POST', headers: { origin, 'content-type': 'application/x-www-form-urlencoded' }, body: new URLSearchParams({ password }) });
  assert.equal(login.status, 302, await login.clone().text()); assert.equal(login.headers.get('location'), '/gpu-a/');
  const cookieHeader = login.headers.get('set-cookie'); assert.match(cookieHeader, /Path=\/;/); assert.match(cookieHeader, /HttpOnly/); assert.match(cookieHeader, /SameSite=Lax/);
  const cookie = cookieHeader.split(';')[0];
  const session = (url, options = {}) => request(url, { ...options, headers: { cookie, ...options.headers } });
  const post = (url, value, extra = {}) => session(url, { method: 'POST', headers: { origin, 'content-type': 'application/json', ...extra }, body: JSON.stringify(value) });
  const bearer = (url, options = {}) => request(url, { ...options, headers: { authorization: 'Bearer ' + apiKey, ...options.headers } });

  await t.test('canonical paths, login and built pages work with both providers sharing one session', async () => {
    assert.equal((await request('/')).headers.get('location'), '/gpu-a/');
    const bare = await request('/gpu-b?x=1'); assert.equal(bare.status, 308); assert.equal(bare.headers.get('location'), '/gpu-b/?x=1');
    assert.equal((await request('/gpu-b/')).headers.get('location'), '/gpu-b/login');
    assert.equal((await request('/gpu-a/login')).status, 200);
    assert.equal((await request('/gpu-a/api/status')).status, 401);
    for (const [provider, base] of [['kaggle', '/gpu-a'], ['colab', '/gpu-b']]) {
      for (const page of ['/', '/admin', '/setup', '/cloudflare']) {
        const response = await session(base + page); assert.equal(response.status, 200, base + page);
        const html = await response.text(); assert.match(html, new RegExp(`<base href="${base}/">`));
        const config = JSON.parse(/<script id="koma-edge-config" type="application\/json">([^<]+)<\/script>/.exec(html)?.[1]);
        assert.equal(config.deployment, 'cloudflare'); assert.equal(config.currentProvider, provider);
        assert.deepEqual(config.providerBases, { kaggle: '/gpu-a', colab: '/gpu-b' });
      }
      const status = await (await session(base + '/api/status')).json();
      assert.equal(status.phase, 'off'); assert.equal(status.runtime_provider, provider); assert.equal(status.runtime_managed, true);
      assert.deepEqual(status.provider_links, { kaggle: '/gpu-a/', colab: '/gpu-b/' }); assert.equal('gateway_key' in status, false);
    }
    for (const asset of ['studio.css', 'studio.js', 'progress.js', 'artist_library.js', 'workflow_install.js', 'runtime_switch.js', 'prompt-library.js', 'setup.js', 'wallpapers/mist.svg']) {
      const response = await session('/gpu-b/' + asset); assert.equal(response.status, 200, asset); assert.ok(!(response.headers.get('content-type') || '').includes('text/html'), asset);
    }
  });

  await t.test('power policy responses match shared UI and keep provider policies independent', async () => {
    const initial = await (await session('/gpu-b/api/power-settings')).json();
    assert.equal(initial.runtime_provider, 'colab'); assert.equal(initial.runtime_managed, true); assert.equal(initial.phase, 'off');
    // Shared power badge derives the Kaggle queue state from the same status field as /api/status.
    assert.equal(initial.kaggle, 'COLAB');
    const kaggleInitial = await (await session('/gpu-a/api/power-settings')).json();
    assert.equal(kaggleInitial.runtime_provider, 'kaggle'); assert.equal(typeof kaggleInitial.kaggle, 'string');
    assert.equal(initial.settings.idle_minutes, 30); assert.equal(initial.settings.auto_start, true); assert.equal(typeof initial.elapsed, 'number');
    const policy = { idle_minutes: 7, auto_start: false, startup_minutes: 20, max_runtime_minutes: 60 };
    const saved = await post('/gpu-b/api/power-settings', policy); assert.equal(saved.status, 200); assert.deepEqual((await saved.json()).settings, policy);
    assert.equal((await (await session('/gpu-a/api/power-settings')).json()).settings.idle_minutes, 30);
    assert.equal((await post('/gpu-b/api/power-settings', { idle_minutes: -1 })).status, 400);
    assert.equal((await post('/gpu-b/api/power-settings', policy, { origin: 'https://other.test' })).status, 403);
  });

  await t.test('setup validates credentials and blocks missing Origin, cross-site and non-session access', async () => {
    const before = await (await session('/gpu-a/api/setup')).json(); assert.equal(before.providers.colab.configured, false); assert.equal(before.providers.kaggle.configured, false);
    const credentials = { KOMA_COLAB_OAUTH: { type: 'authorized_user', client_id: 'fixture-client', client_secret: 'fixture-colab-private', refresh_token: 'fixture-refresh-private' },
      KOMA_KAGGLE_CREDENTIALS: { username: 'fixture-user', key: 'fixture-kaggle-private' }, KOMA_KAGGLE_KERNEL: 'fixture-user/fixture-kernel' };
    for (const headers of [{}, { origin: 'https://other.test' }, { origin, 'sec-fetch-site': 'cross-site' }, { origin: 'null' }]) {
      const response = await session('/gpu-b/api/setup', { method: 'POST', headers: { 'content-type': 'application/json', ...headers }, body: JSON.stringify(credentials) });
      assert.equal(response.status, 403);
    }
    assert.equal((await bearer('/gpu-b/api/setup', { method: 'POST', headers: { origin, 'content-type': 'application/json' }, body: JSON.stringify(credentials) })).status, 401);
    assert.equal((await session('/gpu-b/api/setup', { method: 'POST', headers: { origin, 'content-type': 'application/json' }, body: '{invalid' })).status, 400);
    for (const invalid of [{ KOMA_COLAB_OAUTH: { type: 'authorized_user' } }, { KOMA_KAGGLE_CREDENTIALS: { username: 'fixture-user' } }, { KOMA_KAGGLE_KERNEL: 'bad' }, { unknown: 'bad' }]) assert.equal((await post('/gpu-b/api/setup', invalid)).status, 400);
    const saved = await post('/gpu-b/api/setup', credentials); assert.equal(saved.status, 200);
    const body = await saved.text(); for (const privateValue of ['fixture-colab-private', 'fixture-refresh-private', 'fixture-kaggle-private']) assert.ok(!body.includes(privateValue));
    assert.equal(JSON.parse(body).providers.colab.configured, true); assert.equal(JSON.parse(body).providers.kaggle.configured, true);
    assert.equal((await (await session('/gpu-a/api/setup')).json()).providers.colab.configured, true);
    for (const base of ['/gpu-a', '/gpu-b']) assert.equal((await (await session(base + '/api/status')).json()).phase, 'off');
  });

  await t.test('Bearer access is limited to protocols and image reads', async () => {
    const models = await bearer('/gpu-b/v1/models'); assert.equal(models.status, 200); assert.equal((await models.json()).object, 'list');
    assert.equal((await request('/gpu-b/v1/models')).status, 401);
    const name = 'koma_1700000000_aabbccdd.png';
    assert.equal((await bearer('/gpu-b/files/' + name)).status, 404);
    assert.equal((await bearer('/gpu-b/files/' + name, { method: 'HEAD' })).status, 404);
    assert.equal((await bearer('/gpu-b/files/' + name, { method: 'DELETE' })).status, 401);
    for (const endpoint of ['/api/status', '/api/setup', '/api/power-settings', '/api/gallery', '/api/artist-library', '/api/workflows', '/api/prompt-library', '/api/edge/info', '/api/runtime-jobs']) assert.equal((await bearer('/gpu-b' + endpoint)).status, 401, endpoint);
    assert.equal((await bearer('/gpu-b/api/generate', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ prompt: 'must stay off' }) })).status, 401);
    assert.equal((await bearer('/gpu-b/v1/images/generations', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ prompt: '' }) })).status, 400);
    assert.equal((await bearer('/gpu-b/v1/images/generations', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ prompt: 'GPU remains off' }) })).status, 503);
  });

  await t.test('prompt catalog is served from actual ASSETS, source is ticket-protected and health is public', async () => {
    const catalog = await session('/gpu-a/api/prompt-library'); assert.equal(catalog.status, 200);
    assert.deepEqual(await catalog.json(), JSON.parse(await readFile(path.join(root, '../panel/prompt_catalog.json'), 'utf8')));
    assert.equal((await request('/api/runtime-source')).status, 403);
    assert.equal((await request('/api/runtime-source?provider=colab&request_id=fake&source_token=fake')).status, 403);
    const health = await (await request('/healthz')).json(); assert.deepEqual(health, { ok: true, deployment: 'cloudflare', storage_bound: true, runtimes_bound: true });
    const info = await session('/gpu-b/api/edge/info'); assert.equal(info.status, 200); const edge = await info.json();
    assert.equal(edge.deployment, 'cloudflare'); assert.equal(edge.status.phase, 'off'); assert.equal(edge.links.studio, '/gpu-b/');
    assert.ok(edge.frontend.files.some(file => file.path === 'prompt_catalog.json')); assert.ok(edge.frontend.files.some(file => file.path === 'setup.html'));
    assert.equal((await session('/gpu-b/panel.py')).status, 404); assert.equal((await session('/gpu-b/build-manifest.json')).status, 404);
  });

  await t.test('workflow-only Colab can select a workflow offline and record startup with Google credentials alone', async () => {
    const saved = await post('/gpu-b/api/setup', { KOMA_MODEL_DATASET: '', KOMA_KAGGLE_CREDENTIALS: null }); assert.equal(saved.status, 200);
    assert.equal((await (await session('/gpu-b/api/setup')).json()).providers.kaggle.configured, false);
    const graph = { '1': { class_type: 'CLIPTextEncode', inputs: { text: '%prompt%' } }, '2': { class_type: 'SaveImage', inputs: { filename_prefix: 'offline' } } };
    const upload = await post('/gpu-b/api/workflows', { name: 'next-boot', workflow: graph }); assert.equal(upload.status, 200);
    assert.equal((await upload.json()).active, null);
    const use = await post('/gpu-b/api/workflows/use', { name: 'next-boot' }); assert.equal(use.status, 200); const selected = await use.json();
    assert.equal(selected.active, 'next-boot'); assert.equal(selected.persistent, true); assert.equal(selected.runtime_verified, false); assert.equal(selected.sync_state, 'offline'); assert.equal(selected.report.verified, false);
    assert.equal((await (await session('/gpu-a/api/workflows')).json()).active, null);
    const list = await (await session('/gpu-b/api/workflows')).json(); assert.equal(list.active, 'next-boot'); assert.equal(list.runtime_verified, false); assert.equal(list.sync_state, 'offline');
    const bucket = await worker.getR2Bucket('KOMA_IMAGES'); await bucket.put('runtime/source.tar.gz', new Uint8Array([1, 2, 3]), { customMetadata: { sha256: 'a'.repeat(64) } });
    const power = await post('/gpu-b/api/power', { action: 'on' }); assert.equal(power.status, 200, await power.clone().text());
    const runtime = await (await session('/gpu-b/api/status')).json(); assert.equal(runtime.desired, 'on'); assert.equal(runtime.phase, 'booting');
    // Stop the local fixture intent before alarms can allocate any runtime.
    assert.equal((await post('/gpu-b/api/power', { action: 'off' })).status, 200);
  });

  await t.test('panel password update verifies current password, stores PBKDF2 hash in KV, and rotates sessions', async () => {
    assert.equal((await bearer('/gpu-a/api/auth/password')).status, 401);
    const status = await session('/gpu-a/api/auth/password'); assert.equal(status.status, 200);
    assert.equal((await status.json()).overridden, false);
    assert.equal((await post('/gpu-a/api/auth/password', { current_password: 'wrong', new_password: 'new-cf-password-1' })).status, 403);
    assert.equal((await post('/gpu-a/api/auth/password', { current_password: password, new_password: 'short' })).status, 400);
    const changed = await post('/gpu-a/api/auth/password', { current_password: password, new_password: 'new-cf-password-1', confirm_password: 'new-cf-password-1' });
    assert.equal(changed.status, 200, await changed.clone().text());
    assert.equal((await changed.json()).overridden, true);
    const nextCookie = changed.headers.get('set-cookie')?.split(';')[0];
    assert.ok(nextCookie && nextCookie.startsWith('koma_session='));
    // Previous session cookie is invalidated across all routes; fresh cookie works.
    assert.equal((await session('/gpu-a/api/auth/password')).status, 401);
    const check = await request('/gpu-b/api/auth/password', { headers: { cookie: nextCookie } });
    assert.equal(check.status, 200); assert.equal((await check.json()).overridden, true);
    // Old password rejected, new password accepted at /login.
    const oldLogin = await request('/gpu-a/login', { method: 'POST', headers: { origin, 'content-type': 'application/x-www-form-urlencoded' }, body: new URLSearchParams({ password }) });
    assert.equal(oldLogin.status, 200); assert.match(await oldLogin.text(), /密码不正确/);
    const newLogin = await request('/gpu-a/login', { method: 'POST', headers: { origin, 'content-type': 'application/x-www-form-urlencoded' }, body: new URLSearchParams({ password: 'new-cf-password-1' }) });
    assert.equal(newLogin.status, 302);
  });
});
