import assert from 'node:assert/strict';
import test from 'node:test';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { Miniflare, convertV4MiniflareOptions } from 'miniflare';
import { build } from 'esbuild';
import { makeSessionToken } from '../src/standalone/auth.js';
import { extractEmailFromIdToken } from '../src/standalone/colab-oauth.js';
import { ColabClient } from '../src/standalone/runtime-providers.js';
import { RuntimeController } from '../src/standalone/runtime-core.js';
import { handleSetupApi } from '../src/standalone/setup.js';
import { handleQueueApi } from '../src/standalone/queue.js';

const ROOT = fileURLToPath(new URL('../', import.meta.url));

function createMemoryStorage() {
  const map = new Map();
  let alarm = null;
  const storage = {
    async get(k) { return map.get(k); },
    async put(k, v) { map.set(k, structuredClone(v)); },
    async delete(k) { map.delete(k); },
    async list({ prefix = '' } = {}) {
      const out = new Map();
      for (const [k, v] of map.entries()) if (k.startsWith(prefix)) out.set(k, structuredClone(v));
      return out;
    },
    async transaction(fn) { return fn(storage); },
    async getAlarm() { return alarm; },
    async setAlarm(ts) { alarm = ts; },
  };
  return storage;
}

function createMockEnv() {
  const kv = new Map();
  const queueRows = new Map();
  const queueMeta = new Map([['concurrency', '1']]);
  const attempts = new Map();
  return {
    KOMA_SECRET: 'cf-phase4-secret-0123456789abcdef',
    KOMA_PANEL_PASSWORD: 'cf-phase4-password',
    KOMA_CONFIG: {
      async get(k) { return kv.get(k) ?? null; },
      async put(k, v) { kv.set(k, String(v)); },
      async delete(k) { kv.delete(k); },
    },
    KOMA_DB: {
      prepare(sql) {
        return {
          bind(...args) {
            return {
              async first() {
                if (sql.includes('SELECT locked_until FROM auth_attempts')) return attempts.get(args[0]) || null;
                if (sql.includes("SELECT value FROM queue_meta WHERE key='concurrency'")) return { value: queueMeta.get('concurrency') || '1' };
                if (sql.includes('SELECT * FROM generation_queue WHERE id=? AND provider=?')) {
                  const row = queueRows.get(args[0]);
                  return row && row.provider === args[1] ? { ...row } : null;
                }
                if (sql.includes('SELECT * FROM generation_queue WHERE id=?')) {
                  const row = queueRows.get(args[0]);
                  return row ? { ...row } : null;
                }
                if (sql.includes('SELECT status FROM generation_queue WHERE id=? AND provider=?')) {
                  const row = queueRows.get(args[0]);
                  return row && row.provider === args[1] ? { status: row.status } : null;
                }
                if (sql.includes("SELECT COUNT(*) AS cnt FROM generation_queue WHERE status='running'")) {
                  let cnt = 0;
                  for (const r of queueRows.values()) if (r.status === 'running' && r.provider === args[0]) cnt++;
                  return { cnt };
                }
                return null;
              },
              async all() {
                if (sql.includes('SELECT * FROM generation_queue WHERE provider=? ORDER BY created_at DESC')) {
                  const rows = [...queueRows.values()].filter(r => r.provider === args[0]).sort((a, b) => b.created_at - a.created_at).slice(0, Number(args[1] || 100));
                  return { results: rows.map(r => ({ ...r })) };
                }
                if (sql.includes('SELECT status, COUNT(*) AS cnt FROM generation_queue WHERE provider=?')) {
                  const counts = new Map();
                  for (const r of queueRows.values()) if (r.provider === args[0]) counts.set(r.status, (counts.get(r.status) || 0) + 1);
                  return { results: [...counts.entries()].map(([status, cnt]) => ({ status, cnt })) };
                }
                return { results: [] };
              },
              async run() {
                if (sql.includes('DELETE FROM auth_attempts')) { attempts.delete(args[0]); return { success: true }; }
                if (sql.includes('INSERT INTO generation_queue')) {
                  const [id, provider, title, snapshot_json, created_at, updated_at] = args;
                  queueRows.set(id, { id, provider, title, status: 'queued', snapshot_json, progress_json: null, result_json: null, error: '', do_job_id: '', created_at, started_at: 0, completed_at: 0, updated_at });
                  return { success: true };
                }
                if (sql.includes('INSERT INTO queue_meta')) {
                  queueMeta.set('concurrency', String(args[0]));
                  return { success: true };
                }
                if (sql.includes("UPDATE generation_queue SET status='cancelled'")) {
                  const [progress_json, completed_at, updated_at, id] = args;
                  const row = queueRows.get(id);
                  if (row) Object.assign(row, { status: 'cancelled', error: '', progress_json, completed_at, updated_at });
                  return { success: true };
                }
                if (sql.includes("DELETE FROM generation_queue WHERE provider=? AND status IN ('done','failed','cancelled')")) {
                  let changes = 0;
                  for (const [k, r] of [...queueRows.entries()]) {
                    if (r.provider === args[0] && ['done', 'failed', 'cancelled'].includes(r.status)) { queueRows.delete(k); changes++; }
                  }
                  return { success: true, meta: { changes } };
                }
                if (sql.includes('DELETE FROM generation_queue WHERE id=? AND provider=?')) {
                  const row = queueRows.get(args[0]);
                  if (row && row.provider === args[1]) queueRows.delete(args[0]);
                  return { success: true };
                }
                return { success: true };
              },
            };
          },
          async first() {
            if (sql.includes("SELECT value FROM queue_meta WHERE key='concurrency'")) return { value: queueMeta.get('concurrency') || '1' };
            return null;
          },
        };
      },
    },
  };
}

test('Cloudflare ColabClient High-RAM shape=hm respects HIGH_MEM_ONLY_ACCELERATORS and id_token email extraction works', () => {
  const uuid = '11111111-2222-3333-4444-555555555555';
  const t4Hm = new ColabClient({ KOMA_COLAB_ACCELERATOR: 'T4', KOMA_COLAB_HIGH_RAM: '1' }, createMemoryStorage()).assignmentParams(uuid);
  assert.equal(t4Hm.accelerator, 'T4');
  assert.equal(t4Hm.shape, 'hm');

  const a100Hm = new ColabClient({ KOMA_COLAB_ACCELERATOR: 'A100', KOMA_COLAB_HIGH_RAM: '1' }, createMemoryStorage()).assignmentParams(uuid);
  assert.equal(a100Hm.accelerator, 'A100');
  assert.equal(a100Hm.shape, 'hm');

  // L4 is high-memory-only in Google Colab; omit shape=hm to match google-colab-cli
  const l4Hm = new ColabClient({ KOMA_COLAB_ACCELERATOR: 'L4', KOMA_COLAB_HIGH_RAM: '1' }, createMemoryStorage()).assignmentParams(uuid);
  assert.equal(l4Hm.accelerator, 'L4');
  assert.equal('shape' in l4Hm, false);

  const pay = btoa(JSON.stringify({ email: 'cf-user@example.com' })).replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/, '');
  assert.equal(extractEmailFromIdToken(`hdr.${pay}.sig`), 'cf-user@example.com');
});

test('Cloudflare RuntimeController enforces min VRAM downgrade release and auto-queue retry on 429', async () => {
  let nowMs = 1_700_000_000_000;
  const released = [];
  let mode = 'downgrade';
  const fetcher = async (url, init = {}) => {
    const href = String(url);
    if (href.includes('oauth2.googleapis.com/token')) {
      return new Response(JSON.stringify({ access_token: 'tok-123', expires_in: 3600 }), { status: 200 });
    }
    if (href.includes('/tun/m/assign')) {
      if (init.method === 'POST') {
        if (mode === '429') return new Response('quota exhausted', { status: 429 });
        return new Response(")]}'\n" + JSON.stringify({
          endpoint: 'ep-t4-downgraded',
          accelerator: 'T4',
          runtimeProxyInfo: { token: 'pt', url: 'https://proxy.colab.test', tokenExpiresInSeconds: 3600 },
        }), { status: 200 });
      }
      return new Response(")]}'\n" + JSON.stringify({ token: 'xsrf-123', acc: 'L4', nbh: 'x', variant: 'GPU' }), { status: 200 });
    }
    if (href.includes('/tun/m/unassign/')) {
      if (init.method === 'POST') {
        released.push(href.split('/unassign/')[1].split('?')[0]);
        return new Response(")]}'\n{}", { status: 200 });
      }
      return new Response(")]}'\n" + JSON.stringify({ token: 'unassign-xsrf' }), { status: 200 });
    }
    return new Response(")]}'\n" + JSON.stringify({ assignments: [] }), { status: 200 });
  };

  const storage = createMemoryStorage();
  const env = {
    KOMA_COLAB_OAUTH: JSON.stringify({ type: 'authorized_user', client_id: 'c', client_secret: 's', refresh_token: 'r-123456789012' }),
    KOMA_COLAB_ACCELERATOR: 'L4',
    KOMA_COLAB_HIGH_RAM: '1',
    KOMA_COLAB_AUTO_QUEUE: '1',
    KOMA_COLAB_MIN_VRAM_GB: '20',
    KOMA_MODEL_DATASET: '',
    KOMA_RUNTIME_SOURCE_URL: 'https://koma.example/api/runtime-source',
    KOMA_RUNTIME_SOURCE_SHA256: 'a'.repeat(64),
  };
  const controller = new RuntimeController({ storage, id: { name: 'colab' } }, env, {
    fetch: fetcher,
    now: () => nowMs,
    loadCredentials: async () => env,
    loadWorkflow: async () => ({ name: 'wf1', workflow_hash: 'h1' }),
  });

  await controller.power('colab', 'on', 'https://koma.example', '/koma-colab');
  await controller.advance(); // sets pending_allocation
  await controller.advance(); // allocates T4 (15GB < 20GB) -> releases & schedules auto-queue retry!
  assert.deepEqual(released, ['ep-t4-downgraded']);
  const snap1 = await controller.publicSnapshot('colab');
  assert.equal(snap1.phase, 'booting');
  assert.equal(snap1.queue_attempt, 1);
  assert.match(snap1.detail, /降级分配了 T4/);

  // Advance clock past backoff and simulate HTTP 429 -> stays booting with queue_attempt=2!
  nowMs += 30_000;
  mode = '429';
  await controller.advance(); // sets new pending_allocation
  await controller.advance(); // POST returns 429 -> auto-queue increments attempt instead of stopping!
  const snap2 = await controller.publicSnapshot('colab');
  assert.equal(snap2.phase, 'booting');
  assert.equal(snap2.queue_attempt, 2);
  assert.match(snap2.detail, /自动排队抢卡中/);
});

test('Cloudflare multi-account Colab vault and D1 persistent queue enforce auth, CSRF, and parity', async () => {
  const env = createMockEnv();
  const session = await makeSessionToken(env);
  const origin = 'https://koma.example.com';

  const reqCtx = (method, path, body = null, { withSession = true, reqOrigin = origin } = {}) => {
    const headers = new Headers();
    if (withSession) headers.set('cookie', `koma_session=${session}`);
    if (reqOrigin) headers.set('origin', reqOrigin);
    if (body !== null) headers.set('content-type', 'application/json');
    return {
      request: new Request(origin + '/koma-colab' + path, { method, headers, body: body !== null ? JSON.stringify(body) : undefined }),
      env,
      origin,
      base: '/koma-colab',
      provider: 'colab',
    };
  };

  // Multi-account add, switch, rename, per-account export, delete
  const c1 = { type: 'authorized_user', client_id: 'cid-1', client_secret: 'sec-1-hidden', refresh_token: 'rt-1-hidden' };
  const c2 = { type: 'authorized_user', client_id: 'cid-2', client_secret: 'sec-2-hidden', refresh_token: 'rt-2-hidden' };
  const r1 = await handleSetupApi(reqCtx('POST', '/api/colab-accounts', { label: '账号一', email: 'one@example.com', credentials: c1 }), '/api/colab-accounts');
  assert.equal(r1.status, 200);
  const id1 = (await r1.json()).account.id;
  const r2 = await handleSetupApi(reqCtx('POST', '/api/colab-accounts', { label: '账号二', email: 'two@example.com', credentials: c2 }), '/api/colab-accounts');
  assert.equal(r2.status, 200);
  const b2 = await r2.json();
  assert.equal(b2.accounts.length, 2);
  assert.ok(!JSON.stringify(b2).includes('hidden'));

  // Export account 1 explicitly with panel password
  const exp = await handleSetupApi(reqCtx('POST', '/api/colab-oauth/export', { password: 'cf-phase4-password', account_id: id1 }), '/api/colab-oauth/export');
  assert.equal(exp.status, 200);
  assert.equal((await exp.json()).refresh_token, 'rt-1-hidden');

  // Switch back to account 1 & rename
  const sw = await handleSetupApi(reqCtx('POST', `/api/colab-accounts/${id1}/activate`, {}), `/api/colab-accounts/${id1}/activate`);
  assert.equal(sw.status, 200);
  assert.equal((await sw.json()).active_id, id1);
  const rn = await handleSetupApi(reqCtx('PATCH', `/api/colab-accounts/${id1}`, { label: '主号Pro' }), `/api/colab-accounts/${id1}`);
  assert.equal(rn.status, 200);
  assert.equal((await rn.json()).account.label, '主号Pro');

  // Setup persists High-RAM, Auto-Queue, Min-VRAM, Dual-Port
  const setupSave = await handleSetupApi(reqCtx('POST', '/api/setup', {
    KOMA_COLAB_ACCELERATOR: 'H100',
    KOMA_COLAB_HIGH_RAM: true,
    KOMA_COLAB_AUTO_QUEUE: true,
    KOMA_COLAB_MIN_VRAM_GB: 70,
    KOMA_DUAL_PORT: true,
  }), '/api/setup');
  assert.equal(setupSave.status, 200);
  const colabSetup = (await setupSave.json()).providers.colab;
  assert.equal(colabSetup.accelerator, 'H100');
  assert.equal(colabSetup.high_ram, true);
  assert.equal(colabSetup.auto_queue, true);
  assert.equal(colabSetup.min_vram_gb, 70);
  assert.equal(colabSetup.dual_port, true);

  // D1 persistent queue CRUD + CSRF + auth
  assert.equal((await handleQueueApi(reqCtx('GET', '/api/queue', null, { withSession: false }), '/api/queue')).status, 401);
  assert.equal((await handleQueueApi(reqCtx('POST', '/api/queue', { prompt: 'x' }, { reqOrigin: 'https://evil.example' }), '/api/queue')).status, 403);

  const enq = await handleQueueApi(reqCtx('POST', '/api/queue', {
    items: [{ title: 'CF Shot', snapshot: { prompt: '1girl, starry sky', width: 1024, height: 1024, steps: 8 } }],
  }), '/api/queue');
  assert.equal(enq.status, 200);
  const jobId = (await enq.json()).items[0].id;

  const setConc = await handleQueueApi(reqCtx('PUT', '/api/queue/settings', { concurrency: 2 }), '/api/queue/settings');
  assert.equal(setConc.status, 200);
  assert.equal((await setConc.json()).concurrency, 2);

  const cancel = await handleQueueApi(reqCtx('POST', `/api/queue/${jobId}/cancel`, {}), `/api/queue/${jobId}/cancel`);
  assert.equal(cancel.status, 200);
  assert.equal((await cancel.json()).item.status, 'cancelled');

  const clear = await handleQueueApi(reqCtx('POST', '/api/queue/clear', {}), '/api/queue/clear');
  assert.equal(clear.status, 200);
  assert.equal((await clear.json()).removed, 1);
});

test('Cloudflare /comfy/ proxy and D1 /api/queue work end-to-end inside real Miniflare Worker', { timeout: 60000 }, async (t) => {
  const workspace = await mkdtemp(path.join(tmpdir(), 'koma-phase4-'));
  let worker;
  t.after(async () => {
    await worker?.dispose();
    await rm(workspace, { recursive: true, force: true });
  });
  const bundled = (await build({
    entryPoints: [path.join(ROOT, 'src/index.js')],
    bundle: true,
    write: false,
    format: 'esm',
    platform: 'browser',
    target: 'es2022',
    external: ['cloudflare:workers'],
  })).outputFiles[0].text;
  const password = 'phase4-mf-password';
  const apiKey = 'phase4-mf-bearer-key';
  worker = new Miniflare(convertV4MiniflareOptions({
    name: 'koma-phase4-test',
    modules: true,
    script: bundled,
    compatibilityDate: '2026-11-17',
    bindings: {
      KOMA_PUBLIC_BASE_PATH: '/koma',
      KOMA_COLAB_PUBLIC_BASE_PATH: '/koma-colab',
      KOMA_PANEL_PASSWORD: password,
      KOMA_SECRET: 'phase4-mf-secret-0123456789',
      KOMA_API_KEY: apiKey,
    },
    durableObjects: { KOMA_RUNTIMES: { className: 'KomaRuntime', useSQLite: true } },
    d1Databases: ['KOMA_DB'],
    r2Buckets: ['KOMA_IMAGES'],
    kvNamespaces: ['KOMA_CONFIG'],
    resourcePersistencePath: path.join(workspace, 'state'),
    outboundService: () => new Response('blocked in offline test', { status: 503 }),
  }));

  const origin = 'https://phase4.test';
  const req = (u, opts = {}) => worker.dispatchFetch(origin + u, { redirect: 'manual', ...opts });

  // Anonymous & Bearer-only rejected on /comfy/ and /api/queue
  assert.equal((await req('/koma-colab/comfy/system_stats')).status, 401);
  assert.equal((await req('/koma-colab/comfy/system_stats', { headers: { authorization: 'Bearer ' + apiKey } })).status, 401);
  assert.equal((await req('/koma-colab/api/queue', { headers: { authorization: 'Bearer ' + apiKey } })).status, 401);

  // Login for cookie session
  const login = await req('/koma-colab/login', {
    method: 'POST',
    headers: { origin, 'content-type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({ password }),
  });
  assert.equal(login.status, 302);
  const cookie = login.headers.get('set-cookie').split(';')[0];

  // /comfy redirects to /comfy/, offline GPU returns 503
  const redir = await req('/koma-colab/comfy', { headers: { cookie } });
  assert.equal(redir.status, 302);
  assert.equal(redir.headers.get('location'), '/koma-colab/comfy/');

  const offline = await req('/koma-colab/comfy/system_stats', { headers: { cookie } });
  assert.equal(offline.status, 503);

  // Real D1 persistent queue enqueue + list + clear inside Miniflare
  const enq = await req('/koma-colab/api/queue', {
    method: 'POST',
    headers: { cookie, origin, 'content-type': 'application/json' },
    body: JSON.stringify({ items: [{ title: 'MF Job', snapshot: { prompt: '1girl, dusk sky', width: 1024, height: 1024, steps: 8 } }] }),
  });
  assert.equal(enq.status, 200);
  const job = (await enq.json()).items[0];
  assert.equal(job.status, 'queued');

  const listed = await (await req('/koma-colab/api/queue', { headers: { cookie } })).json();
  assert.equal(listed.durable, true);
  assert.equal(listed.items.length, 1);
  assert.equal(listed.items[0].id, job.id);
});
