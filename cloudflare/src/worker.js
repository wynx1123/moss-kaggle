const SESSION = 'moss_session';
const PAGES = new Map([
  ['/', '/index.html'], ['/index.html', '/index.html'],
  ['/admin', '/admin.html'], ['/admin/', '/admin.html'], ['/admin.html', '/admin.html'],
  ['/cloudflare', '/cloudflare.html'], ['/cloudflare/', '/cloudflare.html'], ['/cloudflare.html', '/cloudflare.html'],
  ['/login', '/login.html'], ['/login/', '/login.html'], ['/login.html', '/login.html'],
]);
const PUBLIC_ASSETS = new Set(['/studio.css', '/studio.js', '/cloudflare.css', '/cloudflare.js', '/cloudflare-routes.js', '/favicon.ico']);
const METHODS = new Set(['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS']);

function json(data, status = 200, extraHeaders = {}) {
  return new Response(JSON.stringify(data), { status, headers: {
    'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store',
    'x-content-type-options': 'nosniff', ...extraHeaders,
  } });
}

export function basePath(value = '') {
  const result = String(value).trim().replace(/\/+$/, '');
  if (!result) return '';
  if (!/^\/[a-zA-Z0-9_/-]+$/.test(result) || result.includes('//')) throw new Error('Invalid public base path');
  return result;
}

export function backendUrl(value, publicOrigin) {
  const url = new URL(value);
  if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) {
    throw new Error('Invalid MOSS_BACKEND_URL');
  }
  if (url.protocol === 'http:' && !['localhost', '127.0.0.1', '[::1]'].includes(url.hostname)) {
    throw new Error('Backend must use HTTPS (except localhost)');
  }
  if (url.origin === publicOrigin) throw new Error('Backend points to this Worker');
  url.pathname = url.pathname.replace(/\/+$/, '');
  return url;
}

function routes(env, origin) {
  const sharedSession = String(env.MOSS_SHARED_SESSION ?? 'false').toLowerCase() === 'true';
  const main = { key: 'kaggle', base: basePath(env.MOSS_PUBLIC_BASE_PATH ?? '/moss'), backend: backendUrl(env.MOSS_BACKEND_URL, origin), sharedSession };
  const result = [main];
  if (env.MOSS_COLAB_BACKEND_URL) {
    const colab = { key: 'colab', base: basePath(env.MOSS_COLAB_PUBLIC_BASE_PATH ?? '/moss-colab'), backend: backendUrl(env.MOSS_COLAB_BACKEND_URL, origin), sharedSession };
    // Independent providers need unambiguous routes, regardless of cookie mode.
    if (!main.base || !colab.base || main.base === colab.base || main.base.startsWith(colab.base + '/') || colab.base.startsWith(main.base + '/')) {
      throw new Error('Panel base paths must not overlap');
    }
    result.push(colab);
  }
  return result;
}

function sessionCookie(header) {
  const values = (header ?? '').split(';').map(value => value.trim());
  return values.find(value => value.startsWith(SESSION + '=')) ?? '';
}

function upstreamHeaders(request, env, sessionOnly = false) {
  const headers = new Headers();
  for (const name of ['accept', 'content-type', 'range', 'if-range']) {
    if (request.headers.has(name)) headers.set(name, request.headers.get(name));
  }
  if (!sessionOnly && request.headers.has('authorization')) headers.set('authorization', request.headers.get('authorization'));
  const cookie = sessionCookie(request.headers.get('cookie'));
  if (cookie) headers.set('cookie', cookie);
  // Ignore caller-supplied forwarding and Access headers; construct only trusted values.
  const url = new URL(request.url);
  headers.set('x-forwarded-host', url.host);
  headers.set('x-forwarded-proto', url.protocol.slice(0, -1));
  // The Python gateway derives image URLs from Origin. Also set it for SDK
  // clients which omit Origin, so no response points browsers at the VPS.
  headers.set('origin', url.origin);
  headers.set('accept-encoding', 'identity');
  const ip = request.headers.get('cf-connecting-ip');
  if (ip) headers.set('x-real-ip', ip);
  if (env.MOSS_BACKEND_ACCESS_CLIENT_ID && env.MOSS_BACKEND_ACCESS_CLIENT_SECRET) {
    headers.set('cf-access-client-id', env.MOSS_BACKEND_ACCESS_CLIENT_ID);
    headers.set('cf-access-client-secret', env.MOSS_BACKEND_ACCESS_CLIENT_SECRET);
  }
  headers.set('cache-control', 'no-store');
  return headers;
}

function targetUrl(route, localPath, search = '') {
  const url = new URL(route.backend.href);
  url.pathname = route.backend.pathname.replace(/\/$/, '') + localPath;
  url.search = search;
  return url;
}

export function rewriteLocation(location, route, publicUrl, localPath) {
  const url = new URL(location, targetUrl(route, localPath));
  if (url.origin !== route.backend.origin) return null;
  const prefix = route.backend.pathname.replace(/\/$/, '');
  if (prefix && url.pathname !== prefix && !url.pathname.startsWith(prefix + '/')) return null;
  const suffix = url.pathname.slice(prefix.length) || '/';
  return route.base + suffix + url.search + url.hash;
}

export function rewriteCookie(cookie, route, secure) {
  const parts = cookie.split(';').map(value => value.trim());
  if (!parts[0].startsWith(SESSION + '=')) return null;
  const preserved = parts.slice(1).filter(value => !/^(domain|path|secure|httponly|samesite|partitioned)(=|$)/i.test(value));
  const path = route.sharedSession ? '/' : `${route.base || ''}/`;
  return [parts[0], ...preserved, `Path=${path}`, 'HttpOnly', 'SameSite=Lax', ...(secure ? ['Secure'] : [])].join('; ');
}

function responseHeaders(upstream, route, request, localPath) {
  const headers = new Headers(upstream.headers);
  for (const name of ['set-cookie', 'content-length', 'connection', 'transfer-encoding', 'keep-alive', 'access-control-allow-origin', 'access-control-allow-credentials', 'content-security-policy', 'clear-site-data']) {
    headers.delete(name);
  }
  headers.set('cache-control', 'no-store');
  headers.set('cdn-cache-control', 'no-store');
  headers.set('cloudflare-cdn-cache-control', 'no-store');
  headers.set('x-content-type-options', 'nosniff');
  const publicUrl = new URL(request.url);
  const cookies = upstream.headers.getSetCookie?.() ?? (upstream.headers.get('set-cookie') ? [upstream.headers.get('set-cookie')] : []);
  for (const cookie of cookies) {
    const rewritten = rewriteCookie(cookie, route, publicUrl.protocol === 'https:');
    if (rewritten) headers.append('set-cookie', rewritten);
  }
  if (headers.has('location')) {
    const location = rewriteLocation(headers.get('location'), route, publicUrl, localPath);
    if (!location) throw new Error('Unexpected backend redirect');
    headers.set('location', location);
  }
  if ((headers.get('content-type') ?? '').startsWith('text/event-stream')) {
    headers.set('x-accel-buffering', 'no');
    headers.set('cache-control', 'no-store, no-transform');
  }
  return headers;
}

function providerLinks(configured) {
  return Object.fromEntries(configured.map(route => [route.key, `${route.base}/`]));
}

function imageUrl(value, current, configured, publicUrl, provider) {
  if (typeof value !== 'string' || value.startsWith('data:')) return value;
  let source;
  try { source = new URL(value, publicUrl); } catch { return value; }
  const match = source.pathname.match(/\/files\/(moss_[0-9]{1,13}_[0-9a-f]{8}\.png)$/);
  if (!match) return value;
  const name = match[1];
  const explicit = configured.find(route => route.key === provider);
  const byPath = configured.find(route => [route.base, route.backend.pathname.replace(/\/$/, '')]
    .some(prefix => prefix && source.pathname === `${prefix}/files/${name}`));
  const target = explicit ?? byPath ?? current;
  // Only the validated filename crosses the boundary. Never preserve a
  // signed upstream query, credentials, or an external runtime host.
  return `${publicUrl.origin}${target.base}/files/${name}`;
}

export function rewriteData(value, current, configured, publicUrl, provider) {
  if (Array.isArray(value)) return value.map(item => rewriteData(item, current, configured, publicUrl, provider));
  if (!value || typeof value !== 'object') return value;
  const owner = configured.some(route => route.key === value.provider) ? value.provider : provider;
  return Object.fromEntries(Object.entries(value).map(([key, item]) => {
    if (key === 'provider_links') return [key, providerLinks(configured)];
    if (key === 'url' || key === 'src') return [key, imageUrl(item, current, configured, publicUrl, owner)];
    return [key, rewriteData(item, current, configured, publicUrl, owner)];
  }));
}

function rewriteEvents(body, route, configured, publicUrl) {
  const decoder = new TextDecoder();
  const encoder = new TextEncoder();
  let pending = '';
  function line(value) {
    if (!value.startsWith('data:') || !/"(?:url|src|provider_links)"\s*:/.test(value)) return value;
    try {
      const original = JSON.parse(value.slice(5));
      return 'data: ' + JSON.stringify(rewriteData(original, route, configured, publicUrl));
    } catch { return value; }
  }
  // Transform one SSE line at a time. Progress is emitted before the next
  // event arrives, and downstream cancellation cancels the upstream stream.
  return body.pipeThrough(new TransformStream({
    transform(chunk, controller) {
      pending += decoder.decode(chunk, { stream: true });
      let end, output = '';
      while ((end = pending.indexOf('\n')) !== -1) {
        output += line(pending.slice(0, end)) + '\n';
        pending = pending.slice(end + 1);
      }
      if (output) controller.enqueue(encoder.encode(output));
    },
    flush(controller) {
      pending += decoder.decode();
      if (pending) controller.enqueue(encoder.encode(line(pending)));
    },
  }));
}

function decorateHtml(html, route, configured) {
  // All HTML is our own panel template; preserve backend-generated login error messages.
  const base = route.base;
  let result = html.replace(/<base\s+href="[^"]*"\s*>/i, `<base href="${base}/">`).replaceAll('__BASE__', base).replaceAll('{{ERROR}}', '');
  const boot = JSON.stringify({ providerBases: Object.fromEntries(configured.map(item => [item.key, item.base])),
    currentProvider: route.key, base }).replaceAll('<', '\\u003c');
  result = result.replace('</head>', `<script id="moss-edge-config" type="application/json">${boot}</script>\n</head>`);
  if (!result.includes('src="cloudflare.js')) {
    result = result.replace('</head>', '<link rel="stylesheet" href="cloudflare.css">\n<script defer src="cloudflare.js"></script>\n</head>');
  }
  return result;
}

async function checkSession(request, env, route, fetchBackend) {
  if (!sessionCookie(request.headers.get('cookie'))) return null;
  const response = await fetchBackend(targetUrl(route, '/api/status'), {
    method: 'GET', headers: upstreamHeaders(request, env, true), redirect: 'manual',
    signal: AbortSignal.timeout(15000), cf: { cacheTtl: 0, cacheEverything: false },
  });
  if ([401, 403].includes(response.status)) { await response.body?.cancel(); return null; }
  if (!response.ok || !(response.headers.get('content-type') ?? '').includes('application/json')) {
    await response.body?.cancel();
    throw new Error('Backend authentication unavailable');
  }
  return response;
}

async function serveAsset(request, env, path, route, isPublic = false) {
  const assetUrl = new URL(request.url);
  assetUrl.pathname = path;
  const asset = await env.ASSETS.fetch(new Request(assetUrl, { method: 'GET' }));
  if (!asset.ok) return json({ error: '前端资源缺失，请重新构建并部署。' }, 503);
  const headers = new Headers(asset.headers);
  headers.delete('content-length');
  headers.delete('content-encoding');
  headers.set('x-content-type-options', 'nosniff');
  headers.set('referrer-policy', 'same-origin');
  const html = path.endsWith('.html');
  headers.set('cache-control', isPublic && !html ? 'public, max-age=300, must-revalidate' : 'no-store');
  if (html) {
    headers.delete('etag');
    headers.set('content-type', 'text/html; charset=utf-8');
    const body = decorateHtml(await asset.text(), route, routes(env, new URL(request.url).origin));
    return new Response(request.method === 'HEAD' ? null : body, { status: 200, headers });
  }
  return new Response(request.method === 'HEAD' ? null : asset.body, { status: asset.status, headers });
}

async function edgeInfo(request, env, route, allRoutes, fetchBackend) {
  const start = performance.now();
  const authenticated = await checkSession(request, env, route, fetchBackend);
  if (!authenticated) return json({ error: '请先登录。' }, 401);
  const status = await authenticated.json();
  const latency = Math.round(performance.now() - start);
  const manifestUrl = new URL('/build-manifest.json', request.url);
  const manifestResponse = await env.ASSETS.fetch(new Request(manifestUrl));
  if (!manifestResponse.ok) throw new Error('Build manifest unavailable');
  const manifest = await manifestResponse.json();
  // Wrangler supplies example cf metadata locally; don't present it as a real edge measurement.
  const isLocal = ['localhost', '127.0.0.1', '[::1]'].includes(new URL(request.url).hostname);
  return json({
    edge: { colo: isLocal ? 'LOCAL' : request.cf?.colo ?? 'UNKNOWN', country: isLocal ? null : request.cf?.country ?? null },
    backend: { url: route.backend.href.replace(/\/$/, ''), latency_ms: latency, connected: true },
    frontend: { revision: manifest.revision, built_at: manifest.built_at, files: manifest.files },
    status: { ...rewriteData(status, route, allRoutes, new URL(request.url)), provider_links: providerLinks(allRoutes) },
    links: { studio: `${route.base}/`, admin: `${route.base}/admin`,
      panels: allRoutes.map(item => ({ key: item.key, href: `${item.base}/` })) },
  });
}

async function proxy(request, env, route, localPath, fetchBackend) {
  const url = new URL(request.url);
  const configured = routes(env, url.origin);
  let rewriteJson = ['/api/status', '/api/gallery', '/api/generate'].includes(localPath);
  if (request.method === 'POST' && ['/v1/images/generations', '/images/generations'].includes(localPath)) {
    try { rewriteJson = (await request.clone().json()).response_format === 'url'; } catch { /* Backend validates invalid JSON. */ }
  }
  const init = { method: request.method, headers: upstreamHeaders(request, env), redirect: 'manual', signal: request.signal, cf: { cacheTtl: 0, cacheEverything: false } };
  if (!['GET', 'HEAD'].includes(request.method)) { init.body = request.body; init.duplex = 'half'; }
  const upstream = await fetchBackend(targetUrl(route, localPath, url.search), init);
  const headers = responseHeaders(upstream, route, request, localPath);
  // Backend login errors retain their message while adopting the public route.
  if ((headers.get('content-type') ?? '').includes('text/html')) {
    if (localPath !== '/login') { await upstream.body?.cancel(); throw new Error('Backend returned unexpected HTML'); }
    headers.delete('etag');
    headers.delete('content-encoding');
    return new Response(request.method === 'HEAD' ? null : decorateHtml(await upstream.text(), route, configured), { status: upstream.status, headers });
  }
  // Base64 OpenAI/NovelAI JSON, ZIP and arbitrary backend responses keep their
  // original stream. Only small URL results and gallery metadata are decoded.
  if (rewriteJson && (headers.get('content-type') ?? '').includes('application/json') && request.method !== 'HEAD') {
    const data = rewriteData(await upstream.json(), route, configured, url);
    if (localPath === '/api/status' && upstream.ok) data.provider_links = providerLinks(configured);
    headers.delete('content-encoding');
    headers.delete('etag');
    return new Response(JSON.stringify(data), { status: upstream.status, headers });
  }
  if (localPath === '/api/generate-stream' && upstream.body && (headers.get('content-type') ?? '').startsWith('text/event-stream')) {
    headers.delete('content-encoding');
    return new Response(rewriteEvents(upstream.body, route, configured, url), { status: upstream.status, headers });
  }
  return new Response(request.method === 'HEAD' ? null : upstream.body, { status: upstream.status, headers });
}

export async function handleRequest(request, env, fetchBackend = fetch) {
  const url = new URL(request.url);
  let configured;
  try { configured = routes(env, url.origin); } catch {
    return json({ error: 'Cloudflare 后端配置无效，请检查 MOSS_BACKEND_URL 和面板路径。' }, 503);
  }
  if (url.pathname === '/favicon.ico' && ['GET', 'HEAD'].includes(request.method)) return new Response(null, { status: 204 });
  if (!METHODS.has(request.method)) return json({ error: 'Method not allowed' }, 405, { allow: [...METHODS].join(', ') });
  if (url.pathname === '/' && configured[0].base) {
    return new Response(null, { status: 302, headers: { location: configured[0].base + '/', 'cache-control': 'no-store' } });
  }
  const route = configured.find(item => !item.base || url.pathname === item.base || url.pathname.startsWith(item.base + '/'));
  if (!route) return json({ error: 'Not found' }, 404);
  if (url.pathname === route.base) {
    return new Response(null, { status: 308, headers: { location: route.base + '/' + url.search, 'cache-control': 'no-store' } });
  }
  const localPath = url.pathname.slice(route.base.length) || '/';
  if (/%2f|%5c|%00/i.test(localPath) || localPath.includes('\\')) return json({ error: 'Invalid path' }, 400);
  const origin = request.headers.get('origin');
  if (!['GET', 'HEAD', 'OPTIONS'].includes(request.method) && origin && origin !== url.origin) {
    return json({ error: '跨站请求已拒绝。' }, 403);
  }
  try {
    if (localPath === '/api/edge/info' && request.method === 'GET') return await edgeInfo(request, env, route, configured, fetchBackend);
    if (PAGES.has(localPath) && ['GET', 'HEAD'].includes(request.method)) {
      const page = PAGES.get(localPath);
      if (page !== '/login.html') {
        const authenticated = await checkSession(request, env, route, fetchBackend);
        if (!authenticated) return new Response(null, { status: 302, headers: { location: route.base + '/login', 'cache-control': 'no-store' } });
        await authenticated.body?.cancel();
      }
      return await serveAsset(request, env, page, route, page === '/login.html');
    }
    if (['GET', 'HEAD'].includes(request.method)) {
      const wallpaper = /^\/wallpapers\/[a-zA-Z0-9_-]+\.(svg|webp|png|jpe?g|avif)$/.test(localPath);
      if (PUBLIC_ASSETS.has(localPath) || wallpaper) {
        if (localPath === '/favicon.ico') return new Response(null, { status: 204 });
        return await serveAsset(request, env, localPath, route, true);
      }
      if (/^\/[a-zA-Z0-9_-]+\.(css|js)$/.test(localPath)) {
        const authenticated = await checkSession(request, env, route, fetchBackend);
        if (!authenticated) return json({ error: '请先登录。' }, 401);
        await authenticated.body?.cancel();
        return await serveAsset(request, env, localPath, route);
      }
    }
    if (/^\/(api|v1|ai|files)\//.test(localPath) || ['/models', '/images/generations', '/healthz', '/logout', '/login'].includes(localPath)) {
      return await proxy(request, env, route, localPath, fetchBackend);
    }
    return json({ error: 'Not found' }, 404);
  } catch {
    // Never expose upstream bodies, stack traces or Access credentials in a gateway error.
    return json({ error: '控制台暂时不可达，请稍后重试；操作结果尚未确认。', retryable: true }, 502);
  }
}

export default { fetch(request, env) { return handleRequest(request, env); } };
