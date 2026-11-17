import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { handleRequest, basePath, backendUrl } from '../src/worker.js';
import worker from '../src/worker.js';
import * as entry from '../src/index.js';

const origin = 'https://studio.example.com';
const env = {
  MOSS_BACKEND_URL: 'https://backend.example.com/moss', MOSS_PUBLIC_BASE_PATH: '/moss',
  ASSETS: { async fetch(request) {
    const path = new URL(request.url).pathname;
    if (path === '/build-manifest.json') return Response.json({ revision: 'test-revision', built_at: '2026-11-17T00:00:00Z', files: [] });
    const body = '<html><head><base href="__BASE__/"></head><body>{{ERROR}}<a href="admin">管理</a></body></html>';
    return new Response(body, { headers: { 'content-type': path.endsWith('.html') ? 'text/html' : 'text/javascript' } });
  } },
};
const request = (path, init = {}) => new Request(origin + path, init);
const cookie = { cookie: 'moss_session=valid-test-cookie' };
const backend = async () => Response.json({ phase: 'off', runtime_provider: 'kaggle' });

test('production entry has no helper entrypoints and reports uncaught async errors without secrets', async () => {
  assert.deepEqual(Object.keys(entry), ['default']);
  const original = worker.fetch;
  const originalLog = console.error;
  const logged = [];
  try {
    worker.fetch = async () => { throw new Error('synthetic-private-access-secret'); };
    console.error = (...args) => logged.push(args.join(' '));
    const response = await entry.default.fetch(request('/favicon.ico'), env, {});
    assert.equal(response.status, 502);
    assert.deepEqual(await response.json(), { error: 'MOSS_ENTRY_FAILURE' });
    assert.ok(logged[0].includes('MOSS_ENTRY_FAILURE Error'));
    assert.ok(!logged[0].includes('synthetic-private-access-secret'));
  } finally {
    worker.fetch = original;
    console.error = originalLog;
  }
});

test('public path and backend configuration reject unsafe URLs and proxy loops', () => {
  assert.equal(basePath('/moss/'), '/moss');
  assert.equal(basePath('/'), '');
  for (const path of ['//evil', '/moss?a=b', '/moss"', 'moss', '/a/../b']) assert.throws(() => basePath(path));
  for (const url of ['ftp://example.com', 'https://u:p@example.com', 'http://example.com', origin, 'https://example.com/?key=secret']) assert.throws(() => backendUrl(url, origin));
  assert.equal(backendUrl('http://127.0.0.1:25678/', origin).origin, 'http://127.0.0.1:25678');
});

test('root and bare prefix redirect canonically; unrelated paths never reach backend', async () => {
  const unused = () => { throw new Error('must not fetch'); };
  let response = await handleRequest(request('/'), env, unused);
  assert.equal(response.status, 302); assert.equal(response.headers.get('location'), '/moss/');
  response = await handleRequest(request('/moss?x=1'), env, unused);
  assert.equal(response.status, 308); assert.equal(response.headers.get('location'), '/moss/?x=1');
  for (const path of ['/moss-other/api/status', '/moss/panel.py', '/moss/workflow_data/library.json', '/moss/build-manifest.json']) {
    assert.equal((await handleRequest(request(path), env, unused)).status, 404);
  }
});

test('login and its appearance load while backend is unavailable', async () => {
  const unused = () => { throw new Error('must not fetch'); };
  const response = await handleRequest(request('/moss/login'), env, unused);
  assert.equal(response.status, 200);
  const html = await response.text();
  assert.ok(html.includes('<base href="/moss/">')); assert.ok(!html.includes('{{ERROR}}'));
  assert.ok(html.includes('cloudflare.js'));
  assert.equal((await handleRequest(request('/moss/studio.js'), env, unused)).status, 200);
  assert.equal((await handleRequest(request('/moss/cloudflare-routes.js'), env, unused)).status, 200);
});

test('all page aliases and private scripts require a real backend session', async () => {
  for (const path of ['/', '/index.html', '/admin', '/admin/', '/admin.html', '/cloudflare', '/cloudflare/', '/cloudflare.html']) {
    const response = await handleRequest(request('/moss' + path), env, backend);
    assert.equal(response.status, 302); assert.equal(response.headers.get('location'), '/moss/login');
  }
  assert.equal((await handleRequest(request('/moss/progress.js'), env, backend)).status, 401);
  assert.equal((await handleRequest(request('/moss/api/edge/info'), env, backend)).status, 401);
});

test('forged cookies and API bearer tokens do not unlock HTML administration', async () => {
  let checked = false;
  const invalid = async (url, init) => {
    checked = true;
    assert.equal(url.pathname, '/moss/api/status');
    assert.equal(init.headers.get('authorization'), null);
    assert.equal(init.redirect, 'manual');
    return Response.json({ error: 'invalid session' }, { status: 401 });
  };
  const response = await handleRequest(request('/moss/admin', { headers: { cookie: 'moss_session=forged', authorization: 'Bearer client-key' } }), env, invalid);
  assert.ok(checked); assert.equal(response.status, 302);
});

test('authenticated HTML is served by Cloudflare with runtime prefix and no caching', async () => {
  const response = await handleRequest(request('/moss/admin', { headers: cookie }), env, backend);
  assert.equal(response.status, 200);
  assert.equal(response.headers.get('cache-control'), 'no-store');
  assert.ok((await response.text()).includes('<base href="/moss/">'));
  const rooted = { ...env, MOSS_PUBLIC_BASE_PATH: '' };
  const rootPage = await handleRequest(request('/admin', { headers: cookie }), rooted, backend);
  assert.ok((await rootPage.text()).includes('<base href="/">'));
});

test('HEAD responses preserve page headers and never return a body', async () => {
  const response = await handleRequest(request('/moss/admin', { method: 'HEAD', headers: cookie }), env, backend);
  assert.equal(response.status, 200); assert.equal(await response.text(), '');
  assert.ok(response.headers.get('content-type').includes('text/html'));
});

test('login forwards body once and scopes the returned session to the public panel', async () => {
  let calls = 0;
  const login = async (url, init) => {
    calls++;
    assert.equal(url.href, 'https://backend.example.com/moss/login');
    assert.equal(init.method, 'POST');
    assert.equal(await new Response(init.body).text(), 'password=example-password');
    assert.equal(init.headers.get('cookie'), 'moss_session=valid-test-cookie');
    assert.equal(init.headers.get('cf-access-client-secret'), null);
    assert.equal(init.headers.get('x-forwarded-host'), 'studio.example.com');
    return new Response(null, { status: 302, headers: {
      location: 'https://backend.example.com/moss/',
      'set-cookie': 'moss_session=new-cookie; Domain=backend.example.com; Path=/; HttpOnly; Max-Age=2592000; SameSite=None; Partitioned',
    } });
  };
  const response = await handleRequest(request('/moss/login', { method: 'POST', body: 'password=example-password', headers: {
    ...cookie, cookie: cookie.cookie + '; analytics=private', origin, 'content-type': 'application/x-www-form-urlencoded',
    'cf-access-client-secret': 'spoofed', 'x-forwarded-host': 'evil.example.com',
  } }), env, login);
  assert.equal(calls, 1); assert.equal(response.status, 302);
  assert.equal(response.headers.get('location'), '/moss/');
  const returned = response.headers.get('set-cookie');
  for (const value of ['Path=/moss/', 'HttpOnly', 'SameSite=Lax', 'Secure', 'Max-Age=2592000']) assert.ok(returned.includes(value));
  assert.ok(!returned.includes('Domain=')); assert.ok(!returned.includes('Partitioned'));
});

test('login failure and rate limiting retain errors and rewrite the backend base', async () => {
  const login = async () => new Response('<head><base href="/old/"></head><body><div class="err">密码错误，请 60 秒后再试</div></body>', { status: 429, headers: { 'content-type': 'text/html', 'retry-after': '60' } });
  const response = await handleRequest(request('/moss/login', { method: 'POST', body: 'password=wrong', headers: { origin } }), env, login);
  assert.equal(response.status, 429); assert.equal(response.headers.get('retry-after'), '60');
  const text = await response.text();
  assert.ok(text.includes('密码错误')); assert.ok(text.includes('<base href="/moss/">')); assert.ok(text.includes('cloudflare.js'));
});

test('logout deletes the cookie at the same path and preserves redirect', async () => {
  const response = await handleRequest(request('/moss/logout', { headers: cookie }), env, async () => new Response(null, { status: 302, headers: {
    location: '/moss/login', 'set-cookie': 'moss_session=""; Max-Age=0; Path=/; SameSite=Lax',
  } }));
  assert.equal(response.headers.get('location'), '/moss/login');
  assert.ok(response.headers.get('set-cookie').includes('Max-Age=0'));
  assert.ok(response.headers.get('set-cookie').includes('Path=/moss/'));
});

test('cross-origin mutations and encoded path escapes are rejected before proxying', async () => {
  const unused = () => { throw new Error('must not fetch'); };
  for (const path of ['/moss/login', '/moss/api/power', '/moss/api/workflows']) {
    assert.equal((await handleRequest(request(path, { method: 'POST', headers: { origin: 'https://evil.example.com' } }), env, unused)).status, 403);
  }
  assert.equal((await handleRequest(request('/moss/wallpapers/%2e%2e%2fpanel.py'), env, unused)).status, 400);
});

test('API Bearer, query parameters, HTTP errors and PNG/ZIP bytes survive proxying', async () => {
  const bytes = new Uint8Array([0, 1, 137, 80, 255, 30]);
  const call = async (url, init) => {
    assert.equal(url.search, '?seed=42&name=a%2Fb');
    assert.equal(init.headers.get('authorization'), 'Bearer client-key');
    assert.equal(init.headers.get('x-forwarded-for'), null);
    return new Response(bytes, { status: 201, headers: { 'content-type': 'application/zip', 'content-disposition': 'attachment; filename="out.zip"' } });
  };
  const response = await handleRequest(request('/moss/ai/generate-image?seed=42&name=a%2Fb', { method: 'POST', body: '{}', headers: { authorization: 'Bearer client-key', 'x-forwarded-for': 'spoofed' } }), env, call);
  assert.equal(response.status, 201); assert.equal(response.headers.get('content-type'), 'application/zip');
  assert.deepEqual(new Uint8Array(await response.arrayBuffer()), bytes);
  const error = await handleRequest(request('/moss/v1/images/generations', { method: 'POST', body: '{}' }), env, async () => Response.json({ detail: 'Invalid size' }, { status: 422 }));
  assert.equal(error.status, 422); assert.deepEqual(await error.json(), { detail: 'Invalid size' });
});

test('SSE reaches the browser while upstream is still open, without resubmission', async () => {
  let controller, calls = 0;
  const stream = new ReadableStream({ start(value) { controller = value; value.enqueue(new TextEncoder().encode('event: progress\ndata: {"value":3}\n\n')); } });
  const response = await handleRequest(request('/moss/api/generate-stream', { method: 'POST', body: '{}' }), env, async () => {
    calls++; return new Response(stream, { headers: { 'content-type': 'text/event-stream', 'x-moss-progress': '1' } });
  });
  assert.equal(response.headers.get('cache-control'), 'no-store, no-transform');
  const reader = response.body.getReader();
  assert.match(new TextDecoder().decode((await reader.read()).value), /"value":3/);
  controller.enqueue(new TextEncoder().encode('event: result\ndata: {}\n\n'));
  controller.close();
  assert.match(new TextDecoder().decode((await reader.read()).value), /event: result/);
  assert.equal((await reader.read()).done, true); assert.equal(calls, 1);
});

test('configured Access service tokens replace spoofed headers and errors never expose them', async () => {
  const secured = { ...env, MOSS_BACKEND_ACCESS_CLIENT_ID: 'worker-client-id', MOSS_BACKEND_ACCESS_CLIENT_SECRET: 'private-worker-secret' };
  const response = await handleRequest(request('/moss/api/status', { headers: { ...cookie, 'cf-access-client-secret': 'spoofed' } }), secured, async (_, init) => {
    assert.equal(init.headers.get('cf-access-client-secret'), 'private-worker-secret');
    throw new Error('private-worker-secret');
  });
  assert.equal(response.status, 502); assert.ok(!(await response.text()).includes('private-worker-secret'));
});

test('unexpected cross-origin redirects are blocked without leaking session cookies', async () => {
  const response = await handleRequest(request('/moss/login', { method: 'POST' }), env, async () => new Response(null, { status: 302, headers: { location: 'https://evil.example.com/login', 'set-cookie': 'moss_session=secret' } }));
  assert.equal(response.status, 502); assert.equal(response.headers.get('set-cookie'), null);
});

test('backend downtime never unlocks private assets or claims a confirmed result', async () => {
  const response = await handleRequest(request('/moss/admin', { headers: cookie }), env, async () => { throw new Error('offline'); });
  assert.equal(response.status, 502); assert.match((await response.json()).error, /结果尚未确认/);
  const redirected = await handleRequest(request('/moss/admin', { headers: cookie }), env, async () => new Response(null, { status: 302, headers: { location: 'https://access.example.com' } }));
  assert.equal(redirected.status, 502);
});

test('optional Colab panel routes and cookies remain independent of the primary panel', async () => {
  const dual = { ...env, MOSS_COLAB_BACKEND_URL: 'https://backend.example.com/moss-colab' };
  const response = await handleRequest(request('/moss-colab/login', { method: 'POST' }), dual, async url => {
    assert.equal(url.href, 'https://backend.example.com/moss-colab/login');
    return new Response(null, { status: 302, headers: { location: '/moss-colab/', 'set-cookie': 'moss_session=colab-cookie; Path=/' } });
  });
  assert.equal(response.headers.get('location'), '/moss-colab/');
  assert.ok(response.headers.get('set-cookie').includes('Path=/moss-colab/'));
  const status = await handleRequest(request('/moss/api/status', { headers: cookie }), dual, async () => Response.json({ phase: 'off', provider_links: { kaggle: '/old/', colab: '/other/' } }));
  assert.deepEqual((await status.json()).provider_links, { kaggle: '/moss/', colab: '/moss-colab/' });
  const overlap = await handleRequest(request('/moss/'), { ...dual, MOSS_COLAB_PUBLIC_BASE_PATH: '/moss/colab' }, backend);
  assert.equal(overlap.status, 503);
});

test('edge status reports measured data and build manifest only after authentication', async () => {
  const response = await handleRequest(request('/moss/api/edge/info', { headers: cookie }), env, backend);
  assert.equal(response.status, 200);
  const data = await response.json();
  assert.equal(data.frontend.revision, 'test-revision'); assert.equal(data.edge.colo, 'UNKNOWN');
  assert.equal(data.backend.connected, true); assert.equal(data.status.phase, 'off');
  assert.ok(Number.isInteger(data.backend.latency_ms)); assert.equal(data.links.studio, '/moss/');
});

test('local Wrangler metadata is labeled as a local environment', async () => {
  const localRequest = new Request('http://127.0.0.1:8787/moss/api/edge/info', { headers: cookie });
  Object.defineProperty(localRequest, 'cf', { value: { colo: 'LAX', country: 'US' } });
  const response = await handleRequest(localRequest, env, backend);
  const data = await response.json();
  assert.deepEqual(data.edge, { colo: 'LOCAL', country: null });
});

test('built UI includes all current scripts, versioned URLs, and no private artifacts', async () => {
  const manifest = JSON.parse(await readFile(new URL('../dist/build-manifest.json', import.meta.url), 'utf8'));
  const paths = manifest.files.map(file => file.path);
  for (const name of ['index.html', 'admin.html', 'login.html', 'studio.js', 'progress.js', 'prompt-library.js', 'artist_library.js', 'runtime_switch.js', 'workflow_install.js', 'cloudflare.html']) assert.ok(paths.includes(name), name);
  assert.ok(!paths.some(name => /\.py$|\.env|workflow_data|catalog\.json/.test(name)));
  const index = await readFile(new URL('../dist/index.html', import.meta.url), 'utf8');
  assert.ok(index.includes('<base href="__BASE__/">'));
  assert.ok(index.includes(`src="artist_library.js?v=${manifest.revision}"`));
  assert.ok(index.includes(`src="cloudflare.js?v=${manifest.revision}"`));
});

const dualCustom = {
  ...env, MOSS_PUBLIC_BASE_PATH: '/gpu-a',
  MOSS_COLAB_BACKEND_URL: 'https://backend.example.com/moss-colab',
  MOSS_COLAB_PUBLIC_BASE_PATH: '/gpu-b', MOSS_SHARED_SESSION: 'true',
};
const imageName = 'moss_1234567890_a1b2c3d4.png';

test('shared provider sessions set and delete one root cookie with custom route redirects', async () => {
  for (const [base, upstreamBase] of [['/gpu-a', '/moss'], ['/gpu-b', '/moss-colab']]) {
    for (const logout of [false, true]) {
      const response = await handleRequest(request(base + (logout ? '/logout' : '/login'), {
        method: logout ? 'GET' : 'POST', headers: cookie,
      }), dualCustom, async () => new Response(null, { status: 302, headers: {
        location: upstreamBase + (logout ? '/login' : '/'),
        'set-cookie': `moss_session=${logout ? '""' : 'shared'}; Path=${upstreamBase}/; Max-Age=${logout ? '0' : '3600'}`,
      } }));
      assert.equal(response.headers.get('location'), base + (logout ? '/login' : '/'));
      assert.match(response.headers.get('set-cookie'), /; Path=\/; HttpOnly; SameSite=Lax; Secure$/);
      assert.ok(response.headers.get('set-cookie').includes(`Max-Age=${logout ? '0' : '3600'}`));
    }
  }
});

test('HTML bootstrap and status expose both configured public provider bases', async () => {
  const response = await handleRequest(request('/gpu-b/', { headers: cookie }), dualCustom, backend);
  const html = await response.text();
  const bootstrap = JSON.parse(html.match(/id="moss-edge-config" type="application\/json">([^<]+)<\/script>/)[1]);
  assert.deepEqual(bootstrap, { providerBases: { kaggle: '/gpu-a', colab: '/gpu-b' }, currentProvider: 'colab', base: '/gpu-b' });
  const status = await handleRequest(request('/gpu-b/api/status', { headers: cookie }), dualCustom, backend);
  assert.deepEqual((await status.json()).provider_links, { kaggle: '/gpu-a/', colab: '/gpu-b/' });
});

test('shared gallery maps provider files to Worker origin without upstream signatures', async () => {
  const data = { items: [
    { provider: 'colab', url: `https://runtime.example/files/${imageName}?token=private` },
    { provider: 'kaggle', url: `/moss/files/${imageName}` },
    { src: `https://backend.example.com/moss-colab/files/${imageName}#fragment` },
    { url: 'https://huggingface.co/example/model.safetensors?download=true' },
    { url: 'data:image/png;base64,AA==' },
  ] };
  const response = await handleRequest(request('/gpu-a/api/gallery', { headers: cookie }), dualCustom, async () => Response.json(data));
  const result = await response.json();
  assert.equal(result.items[0].url, `${origin}/gpu-b/files/${imageName}`);
  assert.equal(result.items[1].url, `${origin}/gpu-a/files/${imageName}`);
  assert.equal(result.items[2].src, `${origin}/gpu-b/files/${imageName}`);
  assert.equal(result.items[3].url, data.items[3].url);
  assert.equal(result.items[4].url, data.items[4].url);
  assert.ok(!JSON.stringify(result).includes('private'));
});

test('SDK URL requests receive trusted Origin and rewritten file responses', async () => {
  const req = request('/gpu-b/v1/images/generations', {
    method: 'POST', headers: { authorization: 'Bearer sdk-key', 'content-type': 'application/json' },
    body: JSON.stringify({ prompt: 'fixture', response_format: 'url' }),
  });
  const response = await handleRequest(req, dualCustom, async (url, init) => {
    assert.equal(init.headers.get('origin'), origin);
    assert.equal(init.headers.get('accept-encoding'), 'identity');
    assert.equal(init.headers.get('authorization'), 'Bearer sdk-key');
    assert.equal(init.signal, req.signal);
    assert.equal(url.pathname, '/moss-colab/v1/images/generations');
    assert.deepEqual(await new Response(init.body).json(), { prompt: 'fixture', response_format: 'url' });
    return Response.json({ data: [{ url: `https://backend.example.com/moss-colab/files/${imageName}` }] });
  });
  assert.deepEqual(await response.json(), { data: [{ url: `${origin}/gpu-b/files/${imageName}` }] });
});

test('base64 JSON, ZIP and non-panel SSE preserve streaming bodies and compression metadata', async () => {
  for (const [path, type] of [['/v1/images/generations', 'application/json'], ['/ai/generate-image', 'application/zip'], ['/ai/generate-image-stream', 'text/event-stream']]) {
    let controller;
    const stream = new ReadableStream({ start(value) { controller = value; value.enqueue(new Uint8Array([1, 2, 3])); } });
    const response = await handleRequest(request('/gpu-a' + path, {
      method: 'POST', body: '{"response_format":"b64_json"}',
    }), dualCustom, async () => new Response(stream, { headers: { 'content-type': type, 'content-encoding': 'gzip' } }));
    assert.equal(response.headers.get('content-encoding'), 'gzip');
    const reader = response.body.getReader();
    assert.deepEqual((await reader.read()).value, new Uint8Array([1, 2, 3]));
    controller.enqueue(new Uint8Array([4, 5])); controller.close();
    assert.deepEqual((await reader.read()).value, new Uint8Array([4, 5]));
    assert.equal((await reader.read()).done, true);
  }
});

test('panel SSE rewrites result URLs across UTF-8 chunk boundaries without delaying progress', async () => {
  let controller;
  const encoder = new TextEncoder();
  const stream = new ReadableStream({ start(value) {
    controller = value;
    value.enqueue(encoder.encode('event: progress\r\ndata: {"value":2}\r\n\r\n'));
  } });
  const response = await handleRequest(request('/gpu-b/api/generate-stream', { method: 'POST', body: '{}' }), dualCustom,
    async () => new Response(stream, { headers: { 'content-type': 'text/event-stream' } }));
  const reader = response.body.getReader();
  assert.match(new TextDecoder().decode((await reader.read()).value), /"value":2/);
  const result = encoder.encode(`event: result\ndata: {"message":"画师","data":[{"url":"https://runtime.example/files/${imageName}?key=private"}]}\n\n`);
  // Split inside the first Chinese character and the URL to exercise decoder state.
  const chinese = encoder.encode('event: result\ndata: {"message":"').length;
  controller.enqueue(result.slice(0, chinese + 1));
  controller.enqueue(result.slice(chinese + 1, result.length - 12));
  controller.enqueue(result.slice(result.length - 12)); controller.close();
  let output = '';
  for (;;) { const chunk = await reader.read(); if (chunk.done) break; output += new TextDecoder().decode(chunk.value); }
  assert.match(output, /画师/);
  assert.ok(output.includes(`${origin}/gpu-b/files/${imageName}`));
  assert.ok(!output.includes('private'));
});

test('cancelling panel SSE cancels its upstream exactly once and never resubmits generation', async () => {
  let calls = 0, cancelled = 0;
  const stream = new ReadableStream({
    start(controller) { controller.enqueue(new TextEncoder().encode('event: progress\ndata: {"value":1}\n\n')); },
    cancel() { cancelled++; },
  });
  const response = await handleRequest(request('/moss/api/generate-stream', { method: 'POST', body: '{}' }), env, async () => {
    calls++; return new Response(stream, { headers: { 'content-type': 'text/event-stream' } });
  });
  const reader = response.body.getReader();
  await reader.read(); await reader.cancel('browser disconnected');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(cancelled, 1); assert.equal(calls, 1);
});
