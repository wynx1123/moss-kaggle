import test from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import { Miniflare, convertV4MiniflareOptions } from 'miniflare';

const root = fileURLToPath(new URL('../', import.meta.url));

test('Colab execution uses native workerd WebSockets and Durable Object RPC without external services', { timeout: 60000 }, async t => {
  // Import the actual provider and RPC wrapper. A separate local Worker handles
  // every outbound request, including WebSocket upgrades; no GPU API is visited.
  const entry = `
    import { ColabClient } from './src/standalone/runtime-providers.js';
    import { KomaRuntime } from './src/standalone/runtime.js';
    export class SocketAudit extends KomaRuntime {
      async execute(mode) {
        const client = new ColabClient({}, this.controller.ctx.storage, this.controller.fetch);
        return client.execute({ runtimeProxyInfo: { url: 'https://proxy.test/' + mode, token: 'fixture-token' } },
          'fixture-kernel', 'print("ACCEPTED")', 'ACCEPTED');
      }
    }
    export default {
      async fetch(request, env) {
        try {
          const url = new URL(request.url);
          const mode = url.searchParams.get('mode');
          let result;
          if (url.pathname === '/actor') result = await env.SOCKET_AUDIT.getByName('local').execute(mode);
          else {
            const client = new ColabClient({}, {});
            result = await client.execute({ runtimeProxyInfo: { url: 'https://proxy.test/' + mode, token: 'fixture-token' } },
              'fixture-kernel', 'print("ACCEPTED")', 'ACCEPTED');
          }
          return Response.json(result);
        } catch (error) {
          return Response.json({ name: error.name, message: error.message }, { status: 500 });
        }
      }
    };
  `;
  const script = (await build({ stdin: { contents: entry, resolveDir: root }, bundle: true, write: false,
    format: 'esm', platform: 'browser', target: 'es2022', external: ['cloudflare:workers'] })).outputFiles[0].text;
  const upstream = `
    export default { fetch(request) {
      const url = new URL(request.url);
      if (request.headers.get('upgrade') !== 'websocket' ||
          request.headers.get('x-colab-runtime-proxy-token') !== 'fixture-token' ||
          url.searchParams.get('colab-runtime-proxy-token') !== 'fixture-token' ||
          !url.pathname.endsWith('/api/kernels/fixture-kernel/channels')) {
        return new Response('Local WebSocket handshake rejected', { status: 400 });
      }
      const [client, server] = Object.values(new WebSocketPair());
      server.accept();
      server.addEventListener('message', event => {
        const request = JSON.parse(event.data);
        if (request.header.msg_type !== 'execute_request' || request.channel !== 'shell') {
          server.close(1000, 'Unexpected request'); return;
        }
        const reply = JSON.stringify({ parent_header: { msg_id: request.header.msg_id },
          msg_type: 'stream', content: { text: 'ACCEPTED\\n' } });
        if (url.pathname.startsWith('/binary/')) {
          // Jupyter's binary format: buffer count, JSON offset, UTF-8 JSON.
          const text = new TextEncoder().encode(reply), raw = new ArrayBuffer(text.length + 8);
          const header = new DataView(raw); header.setUint32(0, 1, false); header.setUint32(4, 8, false);
          new Uint8Array(raw, 8).set(text); server.send(raw);
        } else server.send(reply);
      });
      return new Response(null, { status: 101, webSocket: client });
    } };
  `;
  const worker = new Miniflare(convertV4MiniflareOptions({ workers: [
    { name: 'native-colab-audit', modules: true, script, compatibilityDate: '2026-11-17',
      durableObjects: { SOCKET_AUDIT: { className: 'SocketAudit', useSQLite: true } }, outboundService: 'local-colab-proxy' },
    { name: 'local-colab-proxy', modules: true, script: upstream, compatibilityDate: '2026-11-17' },
  ] }));
  t.after(() => worker.dispose());

  for (const route of ['direct', 'actor']) {
    for (const mode of ['text', 'binary']) {
      await t.test(`${route} execution acknowledges a native ${mode} stream`, async () => {
        const response = await worker.dispatchFetch(`https://native.test/${route}?mode=${mode}`);
        const body = await response.json();
        assert.equal(response.status, 200, JSON.stringify(body));
        assert.deepEqual(body, { acknowledged: true });
      });
    }
  }
});
