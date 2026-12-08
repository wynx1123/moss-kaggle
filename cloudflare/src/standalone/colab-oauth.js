import { loadDeploymentCredentials } from './storage.js';

export const PUBLIC_SCOPES = [
  'openid',
  'https://www.googleapis.com/auth/userinfo.profile',
  'https://www.googleapis.com/auth/userinfo.email',
  'https://www.googleapis.com/auth/cloud-platform',
  'https://www.googleapis.com/auth/colaboratory',
  'https://www.googleapis.com/auth/drive.file',
];

export const REMOTE_REDIRECT_URI = 'https://sdk.cloud.google.com/applicationdefaultauthcode.html';
export const DEFAULT_AUTH_URI = 'https://accounts.google.com/o/oauth2/auth';
export const DEFAULT_TOKEN_URI = 'https://oauth2.googleapis.com/token';
export const FLOW_TTL_SECONDS = 600;

const FLOW_PREFIX = 'colab-oauth-flow:v1:';
const FLOW_DOMAIN = 'koma-colab-oauth-flow:v1';
const encoder = new TextEncoder();

export class ColabOAuthError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

function b64url(bytes) {
  return btoa(String.fromCharCode(...bytes)).replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/, '');
}

function encodeB64(bytes) {
  return btoa(String.fromCharCode(...bytes));
}

function decodeB64(text) {
  return Uint8Array.from(atob(text), c => c.charCodeAt(0));
}

async function flowKey(env) {
  if (!env.KOMA_SECRET) throw new ColabOAuthError(503, '配置加密密钥尚未设置');
  const bytes = await crypto.subtle.digest('SHA-256', encoder.encode(env.KOMA_SECRET + '\0' + FLOW_DOMAIN));
  return crypto.subtle.importKey('raw', bytes, 'AES-GCM', false, ['encrypt', 'decrypt']);
}

async function encryptFlow(env, payload) {
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const cipher = await crypto.subtle.encrypt(
    { name: 'AES-GCM', iv, additionalData: encoder.encode(FLOW_DOMAIN) },
    await flowKey(env),
    encoder.encode(JSON.stringify(payload)),
  );
  return JSON.stringify({ version: 1, iv: encodeB64(iv), ciphertext: encodeB64(new Uint8Array(cipher)) });
}

async function decryptFlow(env, raw) {
  const packet = JSON.parse(raw);
  if (packet?.version !== 1) throw new Error('invalid packet');
  const plain = await crypto.subtle.decrypt(
    { name: 'AES-GCM', iv: decodeB64(packet.iv), additionalData: encoder.encode(FLOW_DOMAIN) },
    await flowKey(env),
    decodeB64(packet.ciphertext),
  );
  return JSON.parse(new TextDecoder().decode(plain));
}

export async function generatePkcePair() {
  const verifier = b64url(crypto.getRandomValues(new Uint8Array(48)));
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(verifier)));
  return { codeVerifier: verifier, codeChallenge: b64url(digest) };
}

export function parseOAuthClientConfig(raw) {
  let data;
  if (typeof raw === 'string') {
    const trimmed = raw.trim();
    if (!trimmed) throw new ColabOAuthError(400, 'OAuth Client JSON 不能为空');
    try { data = JSON.parse(trimmed); } catch { throw new ColabOAuthError(400, 'OAuth Client JSON 格式无效'); }
  } else if (raw && typeof raw === 'object' && !Array.isArray(raw)) {
    data = raw;
  } else {
    throw new ColabOAuthError(400, 'OAuth Client 配置必须是 JSON 对象');
  }
  const inner = data.installed || data.web || data;
  if (!inner || typeof inner !== 'object' || Array.isArray(inner)) {
    throw new ColabOAuthError(400, 'OAuth Client 配置缺少 installed/web 字段');
  }
  const client_id = String(inner.client_id || '').trim();
  const client_secret = String(inner.client_secret || '').trim();
  const auth_uri = String(inner.auth_uri || DEFAULT_AUTH_URI).trim();
  const token_uri = String(inner.token_uri || DEFAULT_TOKEN_URI).trim();
  if (!client_id || !client_secret) {
    throw new ColabOAuthError(400, 'OAuth Client 配置缺少 client_id 或 client_secret');
  }
  for (const [uri, label] of [[auth_uri, 'auth_uri'], [token_uri, 'token_uri']]) {
    let parsed;
    try { parsed = new URL(uri); } catch { throw new ColabOAuthError(400, `OAuth ${label} 必须为有效的 https:// 地址`); }
    if (parsed.protocol !== 'https:' || !parsed.host) {
      throw new ColabOAuthError(400, `OAuth ${label} 必须为有效的 https:// 地址`);
    }
  }
  return { client_id, client_secret, auth_uri, token_uri };
}

export async function resolveOAuthClient(env, override = null) {
  if (override != null && (typeof override !== 'string' || override.trim())) {
    return { client: parseOAuthClientConfig(override), source: 'custom' };
  }
  const stored = await loadDeploymentCredentials(env);
  const saved = stored.KOMA_COLAB_OAUTH_CLIENT || env.KOMA_COLAB_OAUTH_CLIENT;
  if (saved) {
    return {
      client: parseOAuthClientConfig(saved),
      source: stored.KOMA_COLAB_OAUTH_CLIENT ? 'kv' : 'env',
    };
  }
  throw new ColabOAuthError(
    400,
    '尚未配置 Google OAuth Client JSON；请粘贴 OAuth Client JSON（或通过 wrangler secret put KOMA_COLAB_OAUTH_CLIENT 配置），也可直接导入 colab-credentials.json',
  );
}

export function extractAuthorizationCode(raw) {
  if (typeof raw !== 'string') throw new ColabOAuthError(400, '请粘贴 Google 页面显示的授权码');
  let text = raw.trim();
  if (!text) throw new ColabOAuthError(400, '请粘贴 Google 页面显示的授权码');
  if (text.length > 2048 || /[\x00-\x1f\x7f]/.test(text)) {
    throw new ColabOAuthError(400, '授权码格式无效');
  }
  if (text.includes('://') || text.includes('code=')) {
    try {
      const url = new URL(text);
      const code = url.searchParams.get('code')?.trim();
      if (code) text = code;
    } catch {
      const code = new URLSearchParams(text.replace(/^\?/, '')).get('code')?.trim();
      if (code) text = code;
    }
  }
  if (!text || /\s/.test(text)) {
    throw new ColabOAuthError(400, '未能从输入中解析出有效授权码，请完整复制 Google 页面展示的 Code');
  }
  return text;
}

export function buildAuthorizationUrl(client, { codeChallenge, state, redirectUri = REMOTE_REDIRECT_URI }) {
  const params = new URLSearchParams({
    response_type: 'code',
    client_id: client.client_id,
    redirect_uri: redirectUri,
    scope: PUBLIC_SCOPES.join(' '),
    state,
    code_challenge: codeChallenge,
    code_challenge_method: 'S256',
    access_type: 'offline',
    prompt: 'consent',
    token_usage: 'remote',
  });
  return `${client.auth_uri}?${params.toString()}`;
}

export async function startColabOAuthFlow(env, override = null) {
  const { client, source } = await resolveOAuthClient(env, override);
  const { codeVerifier, codeChallenge } = await generatePkcePair();
  const flowId = b64url(crypto.getRandomValues(new Uint8Array(24)));
  const state = b64url(crypto.getRandomValues(new Uint8Array(16)));
  const authUrl = buildAuthorizationUrl(client, { codeChallenge, state });
  const record = {
    code_verifier: codeVerifier,
    state,
    client,
    redirect_uri: REMOTE_REDIRECT_URI,
    expires_at: Date.now() + FLOW_TTL_SECONDS * 1000,
  };
  await env.KOMA_CONFIG.put(FLOW_PREFIX + flowId, await encryptFlow(env, record), { expirationTtl: FLOW_TTL_SECONDS });
  return {
    flow_id: flowId,
    auth_url: authUrl,
    redirect_uri: REMOTE_REDIRECT_URI,
    expires_in: FLOW_TTL_SECONDS,
    client_source: source,
  };
}

export async function exchangeColabOAuthFlow(env, flowId, rawCode, { fetcher = fetch } = {}) {
  if (typeof flowId !== 'string' || !flowId.trim() || flowId.length > 128 || !/^[A-Za-z0-9_-]+$/.test(flowId.trim())) {
    throw new ColabOAuthError(400, '缺少或无效的授权会话标识 flow_id，请先生成授权链接');
  }
  const code = extractAuthorizationCode(rawCode);
  const key = FLOW_PREFIX + flowId.trim();
  const rawRecord = await env.KOMA_CONFIG.get(key);
  if (!rawRecord) {
    throw new ColabOAuthError(400, '授权会话不存在、已使用或已过期，请重新生成授权链接');
  }
  // Delete immediately to enforce single-use PKCE verifier consumption.
  await env.KOMA_CONFIG.delete(key);

  let record;
  try { record = await decryptFlow(env, rawRecord); } catch {
    throw new ColabOAuthError(400, '授权会话数据无效，请重新生成授权链接');
  }
  if (!record || typeof record.expires_at !== 'number' || record.expires_at <= Date.now()) {
    throw new ColabOAuthError(400, '授权会话已过期（超过 10 分钟），请重新生成授权链接');
  }

  const { client, code_verifier, redirect_uri } = record;
  let response;
  try {
    response = await fetcher(client.token_uri, {
      method: 'POST',
      headers: { 'content-type': 'application/x-www-form-urlencoded', accept: 'application/json' },
      body: new URLSearchParams({
        grant_type: 'authorization_code',
        code,
        client_id: client.client_id,
        client_secret: client.client_secret,
        redirect_uri,
        code_verifier,
      }),
    });
  } catch {
    throw new ColabOAuthError(502, '无法连接 Google OAuth 令牌接口，请稍后重试');
  }

  let body = {};
  try { body = await response.json(); } catch { body = {}; }
  if (!response.ok || !body || typeof body !== 'object') {
    const err = String(body?.error || '');
    const desc = String(body?.error_description || '');
    if (err === 'invalid_grant') {
      throw new ColabOAuthError(400, '授权码无效、已使用或已过期，请重新生成授权链接后再试');
    }
    const detail = err && desc ? `（${err}: ${desc}）` : (err ? `（${err}）` : `（HTTP ${response.status}）`);
    throw new ColabOAuthError(502, `Google 授权码换取令牌失败${detail}`);
  }

  const refreshToken = String(body.refresh_token || '').trim();
  if (!refreshToken) {
    throw new ColabOAuthError(502, 'Google 未返回可刷新的 refresh_token，请重新授权并确认勾选全部权限');
  }
  return {
    type: 'authorized_user',
    client_id: client.client_id,
    client_secret: client.client_secret,
    refresh_token: refreshToken,
  };
}

export async function verifyPanelPassword(request, env, password) {
  if (!env.KOMA_PANEL_PASSWORD || !env.KOMA_DB) {
    throw new ColabOAuthError(503, '登录密码验证环境未就绪');
  }
  const clientIp = request.headers.get('cf-connecting-ip') || 'local';
  const clientId = b64url(new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(clientIp))));
  const now = Math.floor(Date.now() / 1000);
  const previous = await env.KOMA_DB.prepare('SELECT locked_until FROM auth_attempts WHERE client=?').bind(clientId).first();
  if (previous?.locked_until > now) {
    throw new ColabOAuthError(429, '密码尝试次数过多，请稍后再试');
  }
  const candidate = typeof password === 'string' ? password : '';
  const expected = new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(env.KOMA_PANEL_PASSWORD)));
  const actual = new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(candidate)));
  let diff = 0;
  expected.forEach((v, idx) => { diff |= v ^ actual[idx]; });
  if (candidate && diff === 0) {
    await env.KOMA_DB.prepare('DELETE FROM auth_attempts WHERE client=?').bind(clientId).run();
    return true;
  }
  await env.KOMA_DB.prepare(
    `INSERT INTO auth_attempts(client,failures,locked_until,updated_at) VALUES (?,1,0,?)
     ON CONFLICT(client) DO UPDATE SET
       failures=CASE WHEN updated_at<? THEN 1 ELSE failures+1 END,
       locked_until=CASE WHEN updated_at>=? AND failures>=4 THEN ? ELSE 0 END,
       updated_at=excluded.updated_at`,
  ).bind(clientId, now, now - 900, now - 900, now + 900).run();
  throw new ColabOAuthError(403, '面板密码不正确，拒绝导出凭据');
}
