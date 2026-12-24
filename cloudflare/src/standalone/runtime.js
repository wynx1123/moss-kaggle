import { DurableObject } from 'cloudflare:workers';
import { RuntimeController } from './runtime-core.js';
import { RuntimeApiError } from './runtime-providers.js';

// Lifecycle and generation receipts share one durable actor per platform.
export class KomaRuntime extends DurableObject {
  constructor(ctx, env) { super(ctx, env); this.controller = new RuntimeController(ctx, env); }
  async snapshot(provider) { return this.controller.snapshot(provider); }
  async publicSnapshot(provider) { return this.controller.publicSnapshot(provider); }
  async sampleUsage(provider, mode) { return this.controller.sampleUsage(provider, mode); }
  async bindManagedNode(nodeId) { return this.controller.bindManagedNode(nodeId); }
  async settings(provider, changes) { return this.controller.settings(provider, changes); }
  async power(provider, action, origin, base) { return this.controller.power(provider, action, origin, base); }
  async bootstrap(body) { return this.controller.bootstrap(body); }
  async checkSourceTicket(token, requestId) { return this.controller.checkSourceTicket(token, requestId); }
  async runtimeReport(body, key) { return this.controller.runtimeReport(body, key); }
  async policyProof(challenge, kernel, kind) { return this.controller.policyProof(challenge, kernel, kind); }
  async submitGeneration(input) { return this.controller.submitGeneration(input); }
  async getGeneration(id) { return this.controller.getGeneration(id); }
  async listGenerations() { return this.controller.listGenerations(); }
  async cancelGeneration(id) { return this.controller.cancelGeneration(id); }
  async comfyProxyTarget(provider) {
    const state = await this.controller.initialize(provider);
    return { ready: state.phase === 'ready' && Boolean(state.url), url: state.url || '', gateway_key: state.gateway_key || '' };
  }
  async alarm() { await this.controller.advance(); }
}

export async function getRuntime(env, provider, nodeId = '') {
  if (!['kaggle', 'colab'].includes(provider) || !env.KOMA_RUNTIMES) throw new RuntimeApiError('runtime binding', 503);
  if (nodeId && !/^[A-Za-z0-9_.-]{1,100}$/.test(nodeId)) throw new RuntimeApiError('managed node id', 400);
  const stub = env.KOMA_RUNTIMES.getByName(nodeId ? 'node:' + nodeId : provider);
  if (nodeId) await stub.bindManagedNode(nodeId);
  await stub.snapshot(provider);
  return stub;
}

function json(body, status = 200) { return Response.json(body, { status, headers: { 'cache-control': 'no-store', 'x-content-type-options': 'nosniff' } }); }
async function readBody(request) {
  const raw = await request.text();
  if (raw.length > 65536) throw new RuntimeApiError('runtime request too large', 413);
  try { const body = JSON.parse(raw); if (!body || typeof body !== 'object' || Array.isArray(body)) throw new Error(); return body; }
  catch { throw new RuntimeApiError('runtime JSON request', 400); }
}

export async function handleRuntimeApi(context, path) {
  const { env, request } = context;
  const recognized = ['/api/runtime-source', '/api/runtime-bootstrap', '/api/runtime-report', '/api/power-policy', '/api/power-state',
    '/api/status', '/api/power', '/api/admin/force-power', '/api/power-settings', '/api/runtime-jobs'];
  if (!recognized.includes(path) && !path.startsWith('/api/runtime-jobs/')) return null;
  try {
    if (path === '/api/runtime-source' && ['GET', 'HEAD'].includes(request.method)) {
      const url = new URL(request.url), provider = url.searchParams.get('provider');
      if (!['kaggle', 'colab'].includes(provider)) return json({ error: '源码访问票据无效' }, 403);
      const stub = await getRuntime(env, provider, context.node_id || url.searchParams.get('node_id') || '');
      if (!await stub.checkSourceTicket(url.searchParams.get('source_token'), url.searchParams.get('request_id')))
        return json({ error: '源码访问票据无效或已过期' }, 403);
      const source = await env.KOMA_IMAGES.get('runtime/source.tar.gz');
      if (!source) return json({ error: 'GPU 源码包尚未发布' }, 503);
      return new Response(request.method === 'HEAD' ? null : source.body, { headers: { 'content-type': 'application/gzip',
        'content-length': String(source.size), etag: source.httpEtag, 'cache-control': 'no-store', 'x-content-type-options': 'nosniff' } });
    }
    const url = new URL(request.url);
    const body = request.method === 'POST' || request.method === 'PUT' ? await readBody(request) : {};
    const provider = body.provider || context.provider || url.searchParams.get('provider') || 'colab';
    const stub = await getRuntime(env, provider, context.node_id || url.searchParams.get('node_id') || '');
    if (path === '/api/runtime-bootstrap' && request.method === 'POST') return json(await stub.bootstrap(body));
    if (path === '/api/runtime-report' && request.method === 'POST') return json(await stub.runtimeReport(body, /^Bearer\s+(.+)$/i.exec(request.headers.get('authorization') || '')?.[1] || ''));
    if (['/api/power-policy', '/api/power-state'].includes(path) && request.method === 'GET') return json(await stub.policyProof(url.searchParams.get('challenge'), url.searchParams.get('kernel'), path.endsWith('policy') ? 'policy' : 'state'));
    // The root router handles browser authentication; runtime-* endpoints are
    // visited early, so explicitly authenticate the job receipt APIs here.
    if (path.startsWith('/api/runtime-jobs')) {
      const auth = context.auth || await (await import('./auth.js')).authenticate(request, env);
      if (!auth.session) return json({ error: '请先登录' }, 401);
      if (request.method !== 'GET') return json({ error: 'Method not allowed' }, 405);
      return json(path === '/api/runtime-jobs' ? { jobs: await stub.listGenerations() } : await stub.getGeneration(path.slice('/api/runtime-jobs/'.length)));
    }
    if (!context.auth?.session) return null;
    if (path === '/api/status' && request.method === 'GET') return json(await stub.publicSnapshot(provider));
    if (path === '/api/power-settings') {
      if (['GET', 'POST', 'PUT'].includes(request.method)) {
        const flat = await stub.settings(provider, request.method === 'GET' ? undefined : body);
        const state = await stub.publicSnapshot(provider);
        const settings = Object.fromEntries(['idle_minutes', 'auto_start', 'startup_minutes', 'max_runtime_minutes'].map(key => [key, flat[key]]));
        return json({ ok: true, settings, runtime_provider: provider, runtime_managed: true, activity: flat.activity,
          phase: state.phase, kaggle: state.kaggle, elapsed: state.elapsed, stop_requested: state.stop_requested, stop_reason: state.detail, confirmed_at: state.confirmed_at,
          startup: { elapsed: state.elapsed, limit_seconds: settings.startup_minutes * 60 } });
      }
    }
    if (['/api/power', '/api/admin/force-power'].includes(path) && request.method === 'POST') {
      const base = context.base || context.routes?.find(route => route.provider === provider)?.base || (provider === 'colab' ? '/koma-colab' : '/koma');
      return json(await stub.power(provider, body.action, context.origin || url.origin, base));
    }
    return json({ error: 'Method not allowed' }, 405);
  } catch (error) {
    // RPC recreates thrown errors across the isolate boundary, so instanceof
    // cannot identify the original class. Read only a validated numeric status.
    const status = Number.isInteger(error?.status) && error.status >= 400 && error.status <= 599 ? error.status : 503;
    return json({ error: error instanceof RuntimeApiError ? error.message : 'GPU 管理操作未完成，请刷新状态后重试' }, status);
  }
}
