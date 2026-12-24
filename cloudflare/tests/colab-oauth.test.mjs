import assert from 'node:assert/strict';
import test from 'node:test';
import { makeSessionToken } from '../src/standalone/auth.js';
import {
  REMOTE_REDIRECT_URI,
  extractAuthorizationCode,
  generatePkcePair,
  startColabOAuthFlow,
  exchangeColabOAuthFlow,
} from '../src/standalone/colab-oauth.js';
import { handleSetupApi } from '../src/standalone/setup.js';

function createMockEnv() {
  const kv = new Map();
  const attempts = new Map();
  return {
    env: {
      KOMA_SECRET: 'cf-test-secret-0123456789abcdef',
      KOMA_PANEL_PASSWORD: 'cf-panel-pass-2026',
      KOMA_CONFIG: {
        async get(key) {
          const entry = kv.get(key);
          if (!entry) return null;
          if (entry.expiresAt && entry.expiresAt <= Date.now()) {
            kv.delete(key);
            return null;
          }
          return entry.value;
        },
        async put(key, value, opts = {}) {
          const ttl = typeof opts.expirationTtl === 'number' ? opts.expirationTtl * 1000 : 0;
          kv.set(key, { value: String(value), expiresAt: ttl ? Date.now() + ttl : 0 });
        },
        async delete(key) {
          kv.delete(key);
        },
      },
      KOMA_DB: {
        prepare(sql) {
          return {
            bind(...args) {
              return {
                async first() {
                  if (sql.includes('SELECT locked_until FROM auth_attempts')) {
                    const row = attempts.get(args[0]);
                    return row ? { locked_until: row.locked_until } : null;
                  }
                  return null;
                },
                async run() {
                  if (sql.includes('DELETE FROM auth_attempts')) {
                    attempts.delete(args[0]);
                    return { success: true };
                  }
                  if (sql.includes('INSERT INTO auth_attempts')) {
                    const [client, now, cutoff1, cutoff2, lockUntil] = args;
                    const prev = attempts.get(client);
                    if (!prev) {
                      attempts.set(client, { failures: 1, locked_until: 0, updated_at: now });
                    } else {
                      const failures = prev.updated_at < cutoff1 ? 1 : prev.failures + 1;
                      const locked_until = prev.updated_at >= cutoff2 && prev.failures >= 4 ? lockUntil : 0;
                      attempts.set(client, { failures, locked_until, updated_at: now });
                    }
                    return { success: true };
                  }
                  return { success: true };
                },
              };
            },
          };
        },
      },
    },
    async cleanup() {
      kv.clear();
      attempts.clear();
    },
  };
}

const FAKE_CLIENT = {
  installed: {
    client_id: 'cf-client-id.apps.googleusercontent.com',
    client_secret: 'cf-client-secret-val',
    auth_uri: 'https://accounts.google.com/o/oauth2/auth',
    token_uri: 'https://oauth2.googleapis.com/token',
  },
};

test('Cloudflare PKCE S256 math and code extraction handle raw codes and redirect URLs', async () => {
  const { codeVerifier, codeChallenge } = await generatePkcePair();
  assert.ok(codeVerifier.length >= 43);
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(codeVerifier)));
  const expected = btoa(String.fromCharCode(...digest)).replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/, '');
  assert.equal(codeChallenge, expected);

  assert.equal(extractAuthorizationCode(' 4/0A_cf_code '), '4/0A_cf_code');
  assert.equal(
    extractAuthorizationCode('https://sdk.cloud.google.com/applicationdefaultauthcode.html?code=4%2F0A_url_cf&state=abc'),
    '4/0A_url_cf',
  );
});

test('Cloudflare Colab OAuth flow encrypts PKCE verifier in KV, enforces single-use, and supports password-gated export', async () => {
  const { env, cleanup } = createMockEnv();
  try {
    env.KOMA_PANEL_PASSWORD = 'cf-panel-pass-2026';
    const session = await makeSessionToken(env);
    const origin = 'https://koma.example.com';

    const makeCtx = (method, path, body = null, { withSession = true, reqOrigin = origin, fetcher = fetch } = {}) => {
      const headers = new Headers();
      if (withSession) headers.set('cookie', `koma_session=${session}`);
      if (reqOrigin) headers.set('origin', reqOrigin);
      if (body !== null) headers.set('content-type', 'application/json');
      const request = new Request(origin + '/koma-colab' + path, {
        method,
        headers,
        body: body !== null ? JSON.stringify(body) : undefined,
      });
      return { request, env, origin, base: '/koma-colab', provider: 'colab', fetcher };
    };

    // Unauthenticated rejected
    assert.equal((await handleSetupApi(makeCtx('POST', '/api/colab-oauth/start', {}, { withSession: false }), '/api/colab-oauth/start')).status, 401);
    // Cross-origin rejected
    assert.equal((await handleSetupApi(makeCtx('POST', '/api/colab-oauth/start', {}, { reqOrigin: 'https://evil.example' }), '/api/colab-oauth/start')).status, 403);

    // Start flow with custom client + save_client=true
    const startResp = await handleSetupApi(
      makeCtx('POST', '/api/colab-oauth/start', { client_config: FAKE_CLIENT, save_client: true }),
      '/api/colab-oauth/start',
    );
    assert.equal(startResp.status, 200);
    assert.equal(startResp.headers.get('cache-control'), 'no-store');
    const started = await startResp.json();
    assert.ok(started.flow_id);
    const authUrl = new URL(started.auth_url);
    assert.equal(authUrl.searchParams.get('redirect_uri'), REMOTE_REDIRECT_URI);
    assert.equal(authUrl.searchParams.get('code_challenge_method'), 'S256');
    assert.equal(authUrl.searchParams.get('token_usage'), 'remote');

    // Status now shows oauth_client_available=true
    const statusResp = await handleSetupApi(makeCtx('GET', '/api/colab-oauth/status'), '/api/colab-oauth/status');
    assert.equal((await statusResp.json()).oauth_client_available, true);

    // Exchange code via mocked Google token endpoint
    let tokenCalls = 0;
    const mockFetcher = async (url, init) => {
      tokenCalls += 1;
      assert.equal(url, 'https://oauth2.googleapis.com/token');
      const form = new URLSearchParams(init.body);
      assert.equal(form.get('code'), '4/0A_cf_good');
      assert.ok(form.get('code_verifier'));
      return new Response(JSON.stringify({ access_token: 'drop', refresh_token: '1//0g_cf_refresh' }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    };

    const exResp = await handleSetupApi(
      makeCtx('POST', '/api/colab-oauth/exchange', {
        flow_id: started.flow_id,
        code: '4/0A_cf_good',
        save: true,
        return_credentials: true,
      }, { fetcher: mockFetcher }),
      '/api/colab-oauth/exchange',
    );
    assert.equal(exResp.status, 200);
    assert.equal(tokenCalls, 1);
    const exchanged = await exResp.json();
    assert.equal(exchanged.saved, true);
    assert.equal(exchanged.providers.colab.configured, true);
    assert.deepEqual(exchanged.credentials, {
      type: 'authorized_user',
      client_id: 'cf-client-id.apps.googleusercontent.com',
      client_secret: 'cf-client-secret-val',
      refresh_token: '1//0g_cf_refresh',
    });

    // Replay of same flow_id fails immediately without calling Google
    const replayResp = await handleSetupApi(
      makeCtx('POST', '/api/colab-oauth/exchange', { flow_id: started.flow_id, code: '4/0A_cf_good' }, { fetcher: mockFetcher }),
      '/api/colab-oauth/exchange',
    );
    assert.equal(replayResp.status, 400);
    assert.equal(tokenCalls, 1);

    // Password-gated portable export rejects wrong password and succeeds with right password
    const badExport = await handleSetupApi(
      makeCtx('POST', '/api/colab-oauth/export', { password: 'wrong-password' }),
      '/api/colab-oauth/export',
    );
    assert.equal(badExport.status, 403);

    const okExport = await handleSetupApi(
      makeCtx('POST', '/api/colab-oauth/export', { password: 'cf-panel-pass-2026' }),
      '/api/colab-oauth/export',
    );
    assert.equal(okExport.status, 200);
    assert.equal(okExport.headers.get('cache-control'), 'no-store');
    assert.match(okExport.headers.get('content-disposition') || '', /colab-credentials\.json/);
    assert.deepEqual(await okExport.json(), {
      type: 'authorized_user',
      client_id: 'cf-client-id.apps.googleusercontent.com',
      client_secret: 'cf-client-secret-val',
      refresh_token: '1//0g_cf_refresh',
    });

    // Also test direct start/exchange helper roundtrip using KV-saved client
    const directStart = await startColabOAuthFlow(env);
    assert.equal(directStart.client_source, 'kv');
    await assert.rejects(
      exchangeColabOAuthFlow(env, directStart.flow_id, '4/0A_cf_good', {
        fetcher: async () => { throw new TypeError('network unavailable'); },
      }),
      /授权会话仍有效，可直接重试（network unavailable）/,
    );
    // A transient failure reaching Google's token endpoint must not consume the flow.
    const directCreds = await exchangeColabOAuthFlow(env, directStart.flow_id, '4/0A_cf_good', { fetcher: mockFetcher });
    assert.equal(directCreds.refresh_token, '1//0g_cf_refresh');

    env.KOMA_COLAB_OAUTH_CLIENT = JSON.stringify({
      installed: {
        client_id: 'worker-secret.apps.googleusercontent.com',
        client_secret: 'cf-client-secret-val',
      },
    });
    const secretStart = await startColabOAuthFlow(env);
    assert.equal(secretStart.client_source, 'env');
    assert.equal(new URL(secretStart.auth_url).searchParams.get('client_id'), 'worker-secret.apps.googleusercontent.com');
  } finally {
    await cleanup();
  }
});
