import { authenticate, handleLogin, handlePasswordApi, json, sameOrigin } from './auth.js';
import { ensureSchema, handleStorageApi } from './storage.js';
import { handleRuntimeApi, getRuntime } from './runtime.js';
import { handleGeneration } from './gateway.js';
import { deploymentInfo, handleSetupApi } from './setup.js';
import { handleQueueApi } from './queue.js';
import { handleVideoApi } from './video.js';
import { handleStudioApi, handleChatProtocol } from './studio.js';

const PAGES = new Map([['/', 'index.html'], ['/index.html', 'index.html'], ['/admin', 'admin.html'], ['/admin/', 'admin.html'], ['/admin.html', 'admin.html'], ['/cloudflare', 'cloudflare.html'], ['/cloudflare/', 'cloudflare.html'], ['/cloudflare.html', 'cloudflare.html'], ['/setup', 'setup.html'], ['/setup/', 'setup.html'], ['/setup.html', 'setup.html'], ['/login', 'login.html'], ['/login/', 'login.html'], ['/login.html', 'login.html']]);
const METHODS = ['GET', 'HEAD', 'POST', 'PUT', 'DELETE', 'PATCH', 'OPTIONS'];
const PUBLIC = new Set(['/studio.css', '/studio.js', '/cloudflare.css', '/cloudflare.js', '/cloudflare-routes.js']);

export function providerRoutes(env) {
  const base = value => { const result = String(value).replace(/\/+$/, ''); if (!/^\/[a-zA-Z0-9_/-]+$/.test(result) || result.includes('//')) throw new Error('Invalid base path'); return result; };
  const kaggle = base(env.KOMA_PUBLIC_BASE_PATH || '/koma'), colab = base(env.KOMA_COLAB_PUBLIC_BASE_PATH || '/koma-colab');
  if (kaggle === colab || kaggle.startsWith(colab + '/') || colab.startsWith(kaggle + '/')) throw new Error('Overlapping provider routes');
  return [{ provider: 'kaggle', base: kaggle }, { provider: 'colab', base: colab }];
}

export function decorateHtml(html, context) {
  const config = JSON.stringify({ deployment: 'cloudflare', base: context.base, currentProvider: context.provider, providerBases: Object.fromEntries(context.routes.map(x => [x.provider, x.base])) }).replaceAll('<', '\\u003c');
  return html.replaceAll('__BASE__', context.base).replaceAll('{{ERROR}}', '').replace('</head>', `<script id="koma-edge-config" type="application/json">${config}</script>\n</head>`);
}

async function asset(context, path, isPublic = false) {
  const url = new URL(context.request.url); url.pathname = '/' + path;
  const response = await context.env.ASSETS.fetch(new Request(url, { method: 'GET' }));
  if (!response.ok) return json({ error: '界面资源缺失，请重新部署' }, 503);
  const headers = new Headers(response.headers);
  headers.delete('content-length'); headers.delete('content-encoding');
  headers.set('x-content-type-options', 'nosniff'); headers.set('referrer-policy', 'same-origin');
  headers.set('cache-control', isPublic && !path.endsWith('.html') ? 'public, max-age=300, must-revalidate' : 'no-store');
  const body = path.endsWith('.html') ? decorateHtml(await response.text(), context) : response.body;
  return new Response(context.request.method === 'HEAD' ? null : body, { status: response.status, headers });
}

async function edgeInfo(context) {
  const started = performance.now();
    const statusResponse = await handleRuntimeApi({ ...context, request: new Request(context.request.url, { headers: context.request.headers }) }, '/api/status');
  const status = statusResponse ? await statusResponse.json() : { phase: 'off', runtime_provider: context.provider };
  const manifest = await context.env.ASSETS.fetch(new Request(new URL('/build-manifest.json', context.origin))).then(r => r.json());
  return json({ deployment: 'cloudflare', edge: { colo: context.request.cf?.colo || 'LOCAL', country: context.request.cf?.country || null }, backend: { connected: true, url: 'Cloudflare 独立控制台', latency_ms: Math.round(performance.now() - started) }, frontend: manifest, storage: (await deploymentInfo(context.env)).storage, status: { ...status, provider_links: Object.fromEntries(context.routes.map(x => [x.provider, x.base + '/'])) }, links: { studio: context.base + '/', admin: context.base + '/admin', panels: context.routes.map(x => ({ key: x.provider, href: x.base + '/' })) } });
}

async function adminInfo(context) {
  const runtime = await getRuntime(context.env, context.provider);
  const state = typeof runtime.snapshot === 'function' ? await runtime.snapshot() : runtime;
  const startup = { request_id: state.request_id || null, pending_allocation: state.pending_allocation || null,
    allocation_inflight_until: state.allocation_inflight_until || 0, kernel_id: state.kernel_id || null,
    deploy_dispatched: !!state.deploy_dispatched, bootstrap_claimed: !!state.bootstrap_claimed,
    deployment_uncertain: !!state.deployment_uncertain };
  return json({ version: '3.0.0-cf', deployment: 'cloudflare', started_at_text: 'Cloudflare 按需运行', uptime: 0, python: 'Cloudflare Workers', kernel: state.kernel || context.provider, phase: state.phase, startup, upstream_health: { ok: state.phase === 'ready' }, api_key_enabled: !!context.env.KOMA_API_KEY, session_ttl: 2592000, logs: state.logs || [] });
}

const COMFY_HOP_HEADERS = new Set([
  'host', 'authorization', 'cookie', 'connection', 'keep-alive', 'proxy-authenticate',
  'proxy-authorization', 'te', 'trailers', 'transfer-encoding', 'content-length',
]);

async function handleComfyProxy(context, path) {
  if (path !== '/comfy' && !path.startsWith('/comfy/')) return null;
  if (!context.auth?.session) return json({ error: '请先登录控制台后再访问 ComfyUI' }, 401);
  if (path === '/comfy') {
    return new Response(null, { status: 302, headers: { location: context.base + '/comfy/', 'cache-control': 'no-store' } });
  }
  const { request, env, provider } = context;
  const isWs = (request.headers.get('upgrade') || '').toLowerCase() === 'websocket';
  if (isWs) {
    const reqOrigin = request.headers.get('origin');
    if (reqOrigin && reqOrigin !== new URL(request.url).origin) return json({ error: '跨站 WebSocket 请求已拒绝' }, 403);
  }
  const subpath = path.slice('/comfy/'.length);
  if (subpath.includes('\\') || subpath.split('/').some(seg => seg === '..')) return json({ error: '无效的 ComfyUI 代理路径' }, 400);
  const stub = await getRuntime(env, provider);
  const targetInfo = await stub.comfyProxyTarget(provider);
  if (!targetInfo?.ready || !targetInfo.url) return json({ error: 'GPU 引擎尚未就绪，请先开机后再打开 ComfyUI 控制台' }, 503);
  const reqUrl = new URL(request.url);
  const upstreamUrl = new URL(targetInfo.url.replace(/\/$/, '') + '/comfy/' + subpath + reqUrl.search);
  const headers = new Headers();
  for (const [k, v] of request.headers.entries()) {
    const lk = k.toLowerCase();
    if (!COMFY_HOP_HEADERS.has(lk) && (isWs || lk !== 'upgrade')) headers.set(k, v);
  }
  headers.set('authorization', 'Bearer ' + targetInfo.gateway_key);
  const fetcher = context.fetcher || fetch;
  try {
    const upstream = await fetcher(upstreamUrl.href, {
      method: request.method,
      headers,
      body: ['GET', 'HEAD'].includes(request.method) ? undefined : request.body,
      redirect: 'manual',
    });
    if (isWs && upstream.status === 101 && upstream.webSocket) {
      return new Response(null, { status: 101, webSocket: upstream.webSocket });
    }
    const respHeaders = new Headers();
    for (const [k, v] of upstream.headers.entries()) {
      const lk = k.toLowerCase();
      if (!COMFY_HOP_HEADERS.has(lk) && lk !== 'content-encoding' && lk !== 'set-cookie') respHeaders.set(k, v);
    }
    respHeaders.set('cache-control', 'no-store');
    respHeaders.set('x-content-type-options', 'nosniff');
    respHeaders.set('content-security-policy', "frame-ancestors 'self'");
    return new Response(request.method === 'HEAD' ? null : upstream.body, { status: upstream.status, headers: respHeaders });
  } catch {
    return json({ error: '无法连接上游 ComfyUI 代理，请确认 GPU 仍在运行' }, 502);
  }
}

export async function handleRequest(request, env, ctx = {}) {
  const url = new URL(request.url);
  if (url.pathname === '/favicon.ico') return new Response(null, { status: 204 });
  if (url.pathname === '/healthz') return json({ ok: true, deployment: 'cloudflare', storage_bound: !!(env.KOMA_DB && env.KOMA_CONFIG && env.KOMA_IMAGES), runtimes_bound: !!env.KOMA_RUNTIMES });
  if (!METHODS.includes(request.method)) return json({ error: 'Method not allowed' }, 405);
  let routes;
  try { routes = providerRoutes(env); } catch { return json({ error: 'GPU 平台路径配置无效' }, 503); }
  if (url.pathname === '/') return new Response(null, { status: 302, headers: { location: routes[0].base + '/', 'cache-control': 'no-store' } });
  const route = routes.find(item => url.pathname === item.base || url.pathname.startsWith(item.base + '/'));
  // GPU callbacks deliberately live outside either provider's browser route.
  const context = { request, env, ctx, origin: url.origin, routes, ...(route || { provider: url.searchParams.get('provider') || 'colab', base: '' }) };
  let path = route ? url.pathname.slice(route.base.length) || '/' : url.pathname;
  const nodeCallback = /^\/__node\/([A-Za-z0-9_.-]{1,100})(\/api\/(?:runtime-(?:bootstrap|report|source)|power-(?:state|policy)))$/.exec(path);
  if (nodeCallback) { context.node_id = nodeCallback[1]; path = nodeCallback[2]; }
  if (/%2f|%5c|%00/i.test(path) || path.includes('\\')) return json({ error: 'Invalid path' }, 400);
  if (!route && !/^\/api\/(runtime-|power-state|power-policy)/.test(path)) return json({ error: 'Not found' }, 404);
  if (route && url.pathname === route.base) return new Response(null, { status: 308, headers: { location: route.base + '/' + url.search } });
  const videoResponse = await handleVideoApi(context, path);
  if (videoResponse) return videoResponse;
  if (!env.KOMA_DB || !env.KOMA_CONFIG || !env.KOMA_IMAGES) return json({ error: '存储未绑定，请运行 npm run setup 自动准备 D1、KV 和 R2' }, 503);
  try {
    await ensureSchema(env);
    const login = await handleLogin(context, path); if (login) return login;
    if (/^\/api\/(runtime-|power-state|power-policy)/.test(path)) { const response = await handleRuntimeApi(context, path); if (response) return response; }
    if (PUBLIC.has(path) && ['GET', 'HEAD'].includes(request.method)) return asset(context, path.slice(1), true);
    const auth = await authenticate(request, env); context.auth = auth;
    if (PAGES.has(path) && ['GET', 'HEAD'].includes(request.method)) {
      if (PAGES.get(path) !== 'login.html' && !auth.session) return new Response(null, { status: 302, headers: { location: context.base + '/login', 'cache-control': 'no-store' } });
      return asset(context, PAGES.get(path), PAGES.get(path) === 'login.html');
    }
    const isProtocol = /^\/(v1|ai)\//.test(path) || ['/models', '/chat/completions', '/images/generations', '/images/edits'].includes(path);
    const isImage = path.startsWith('/files/') && ['GET', 'HEAD'].includes(request.method);
    if (!auth.session && !((isProtocol || isImage) && auth.bearer)) return json({ error: '请先登录' }, 401);
    if (!['GET', 'HEAD', 'OPTIONS'].includes(request.method) && (!isProtocol && !sameOrigin(request) || request.headers.get('origin') && request.headers.get('origin') !== url.origin)) return json({ error: '跨站请求已拒绝' }, 403);
    if (request.method === 'OPTIONS') return new Response(null, { status: 204, headers: { allow: METHODS.join(', ') } });
    if (/^\/[a-zA-Z0-9_-]+\.(css|js)$/.test(path) || path === '/manifest.webmanifest' || /^\/wallpapers\/[a-zA-Z0-9_-]+\.(svg|webp|png|jpe?g|avif)$/.test(path)) return asset(context, path.slice(1));
    if (path === '/api/prompt-library' && request.method === 'GET') return asset(context, 'prompt_catalog.json');
    if (path === '/api/edge/info' && request.method === 'GET') return edgeInfo(context);
    if (path === '/api/admin/info' && request.method === 'GET') return adminInfo(context);
    const passwordResp = await handlePasswordApi(context, path);
    if (passwordResp) return passwordResp;
    const comfyResp = await handleComfyProxy(context, path);
    if (comfyResp) return comfyResp;
    for (const handler of [handleStudioApi, handleChatProtocol, handleSetupApi, handleQueueApi, handleStorageApi, handleRuntimeApi, handleGeneration]) {
      const response = await handler(context, path);
      if (!response) continue;
      if (handler === handleRuntimeApi && path === '/api/status' && response.ok) return json({ ...await response.json(), provider_links: Object.fromEntries(routes.map(item => [item.provider, item.base + '/'])) });
      return response;
    }
    if (path === '/healthz') return json({ ok: true, deployment: 'cloudflare' });
    return json({ error: 'Not found' }, 404);
  } catch (error) {
    console.error('KOMA_STANDALONE_FAILURE', error?.name || 'Error');
    return json({ error: '操作暂未完成，请刷新状态后重试', retryable: true }, 503);
  }
}

export default { fetch: handleRequest };
