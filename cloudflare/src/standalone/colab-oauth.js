import { loadDeploymentCredentials, saveDeploymentCredentials } from './storage.js';

export const MAX_COLAB_ACCOUNTS = 12;
const ACCOUNT_ID_RE = /^[A-Za-z0-9_-]{1,64}$/;

export const PUBLIC_SCOPES = [
  'openid',
  'https://www.googleapis.com/auth/userinfo.profile',
  'https://www.googleapis.com/auth/userinfo.email',
  'https://www.googleapis.com/auth/cloud-platform',
  'https://www.googleapis.com/auth/colaboratory',
  'https://www.googleapis.com/auth/drive.file',
];

export const DRIVE_READONLY_SCOPE = 'https://www.googleapis.com/auth/drive.readonly';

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
  const saved = env.KOMA_COLAB_OAUTH_CLIENT || stored.KOMA_COLAB_OAUTH_CLIENT;
  if (saved) {
    return {
      client: parseOAuthClientConfig(saved),
      source: env.KOMA_COLAB_OAUTH_CLIENT ? 'env' : 'kv',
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

export function buildAuthorizationUrl(client, { codeChallenge, state, redirectUri = REMOTE_REDIRECT_URI, includeDriveReadonly = false }) {
  const scopes = includeDriveReadonly ? [...PUBLIC_SCOPES, DRIVE_READONLY_SCOPE] : PUBLIC_SCOPES;
  const params = new URLSearchParams({
    response_type: 'code',
    client_id: client.client_id,
    redirect_uri: redirectUri,
    scope: scopes.join(' '),
    state,
    code_challenge: codeChallenge,
    code_challenge_method: 'S256',
    access_type: 'offline',
    prompt: 'consent',
    token_usage: 'remote',
  });
  return `${client.auth_uri}?${params.toString()}`;
}

export async function startColabOAuthFlow(env, override = null, { includeDriveReadonly = false } = {}) {
  const { client, source } = await resolveOAuthClient(env, override);
  const { codeVerifier, codeChallenge } = await generatePkcePair();
  const flowId = b64url(crypto.getRandomValues(new Uint8Array(24)));
  const state = b64url(crypto.getRandomValues(new Uint8Array(16)));
  const authUrl = buildAuthorizationUrl(client, { codeChallenge, state, includeDriveReadonly: Boolean(includeDriveReadonly) });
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

export function extractEmailFromIdToken(idToken) {
  if (typeof idToken !== 'string') return '';
  const parts = idToken.split('.');
  if (parts.length < 2) return '';
  try {
    const b64 = parts[1].replaceAll('-', '+').replaceAll('_', '/') + '='.repeat((4 - (parts[1].length % 4)) % 4);
    const claims = JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(b64), c => c.charCodeAt(0))));
    const email = typeof claims?.email === 'string' ? claims.email.trim() : '';
    if (!email || email.length > 160 || /[\x00-\x1f\x7f]/.test(email)) return '';
    return email;
  } catch {
    return '';
  }
}

export async function exchangeColabOAuthFlowWithProfile(env, flowId, rawCode, { fetcher = fetch } = {}) {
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
  } catch (error) {
    // A transport failure means Google may never have received the request. Keep
    // the short-lived flow so a transient network error does not force the user
    // to restart authorization and obtain another code.
    const remainingTtl = Math.ceil((record.expires_at - Date.now()) / 1000);
    if (remainingTtl > 0) {
      await env.KOMA_CONFIG.put(key, rawRecord, { expirationTtl: remainingTtl });
    }
    const detail = error instanceof Error && error.message
      ? `（${error.message.slice(0, 180)}）`
      : '';
    throw new ColabOAuthError(502, `连接 Google OAuth 令牌接口失败；授权会话仍有效，可直接重试${detail}`);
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
    credentials: {
      type: 'authorized_user',
      client_id: client.client_id,
      client_secret: client.client_secret,
      refresh_token: refreshToken,
    },
    email: extractEmailFromIdToken(body.id_token),
  };
}

export async function exchangeColabOAuthFlow(env, flowId, rawCode, options = {}) {
  const { credentials } = await exchangeColabOAuthFlowWithProfile(env, flowId, rawCode, options);
  return credentials;
}

function validateAuthorizedUser(raw) {
  let value;
  try { value = typeof raw === 'string' ? JSON.parse(raw) : raw; } catch {
    throw new ColabOAuthError(400, 'Colab 凭据不是有效 JSON');
  }
  if (!value || typeof value !== 'object' || Array.isArray(value) || value.type !== 'authorized_user') {
    throw new ColabOAuthError(400, '请导入 Google authorized_user 凭据，需含 refresh_token');
  }
  const clean = { type: 'authorized_user' };
  for (const field of ['client_id', 'client_secret', 'refresh_token']) {
    const str = typeof value[field] === 'string' ? value[field].trim() : '';
    if (!str || str.length > 512 || /[\x00-\x1f\x7f]/.test(str)) {
      throw new ColabOAuthError(400, `Colab 凭据缺少或包含无效字段：${field}`);
    }
    clean[field] = str;
  }
  return clean;
}

function cleanLabel(raw, fallback = '') {
  if (raw == null) return fallback;
  if (typeof raw !== 'string') throw new ColabOAuthError(400, '账号备注必须是字符串');
  const trimmed = raw.trim();
  if (trimmed.length > 60 || /[\x00-\x1f\x7f]/.test(trimmed)) throw new ColabOAuthError(400, '账号备注长度应为 1–60 字符且不含控制字符');
  return trimmed || fallback;
}

function publicAccountItem(acc, activeId) {
  return {
    id: acc.id,
    label: acc.label || acc.email || '默认账号',
    email: acc.email || '',
    created_at: acc.created_at || 0,
    updated_at: acc.updated_at || 0,
    active: acc.id === activeId,
  };
}

async function loadVault(env) {
  const stored = await loadDeploymentCredentials(env);
  const rawVault = stored.KOMA_COLAB_ACCOUNTS;
  let parsed = null;
  if (typeof rawVault === 'string') {
    try { parsed = JSON.parse(rawVault); } catch { parsed = null; }
  } else if (rawVault && typeof rawVault === 'object') {
    parsed = rawVault;
  }
  const accounts = [];
  const seen = new Set();
  if (Array.isArray(parsed?.accounts)) {
    for (const item of parsed.accounts) {
      if (!item || typeof item !== 'object') continue;
      const id = String(item.id || '').trim();
      if (!id || seen.has(id) || !ACCOUNT_ID_RE.test(id)) continue;
      try {
        const credentials = validateAuthorizedUser(item.credentials);
        seen.add(id);
        accounts.push({
          id,
          label: String(item.label || '').trim().slice(0, 60) || String(item.email || '').trim().slice(0, 60) || 'Colab 账号',
          email: String(item.email || '').trim().slice(0, 160),
          credentials,
          created_at: Number(item.created_at) || 0,
          updated_at: Number(item.updated_at) || 0,
        });
      } catch { /* skip malformed entry */ }
    }
  }
  // Seamless migration from single KOMA_COLAB_OAUTH secret/KV value
  const legacyOAuth = stored.KOMA_COLAB_OAUTH || env.KOMA_COLAB_OAUTH;
  if (!accounts.length && legacyOAuth) {
    try {
      const credentials = validateAuthorizedUser(legacyOAuth);
      const now = Date.now();
      accounts.push({ id: 'default', label: '默认账号', email: '', credentials, created_at: now, updated_at: now });
    } catch { /* ignore invalid legacy */ }
  }
  let active_id = String(parsed?.active_id || '').trim();
  if (accounts.length && !accounts.some(a => a.id === active_id)) active_id = accounts[0].id;
  if (!accounts.length) active_id = '';
  return { active_id, accounts };
}

async function saveVault(env, vault) {
  const active = vault.accounts.find(a => a.id === vault.active_id) || null;
  await saveDeploymentCredentials(env, {
    KOMA_COLAB_ACCOUNTS: JSON.stringify(vault),
    KOMA_COLAB_OAUTH: active ? JSON.stringify(active.credentials) : null,
  });
}

export async function listColabAccounts(env) {
  const vault = await loadVault(env);
  return {
    active_id: vault.active_id,
    accounts: vault.accounts.map(a => publicAccountItem(a, vault.active_id)),
  };
}

export async function upsertColabAccount(env, rawCredentials, { label = '', email = '', accountId = '', activate = true } = {}) {
  const credentials = validateAuthorizedUser(rawCredentials);
  const cleanEmail = typeof email === 'string' && !/[\x00-\x1f\x7f]/.test(email) ? email.trim().slice(0, 160) : '';
  const safeLabel = cleanLabel(label, '');
  const now = Date.now();
  const vault = await loadVault(env);
  let target = null;
  if (accountId && ACCOUNT_ID_RE.test(accountId)) target = vault.accounts.find(a => a.id === accountId) || null;
  if (!target && cleanEmail) target = vault.accounts.find(a => a.email && a.email.toLowerCase() === cleanEmail.toLowerCase()) || null;
  if (!target) target = vault.accounts.find(a => a.credentials.refresh_token === credentials.refresh_token) || null;

  if (target) {
    target.credentials = credentials;
    if (cleanEmail) target.email = cleanEmail;
    if (safeLabel) target.label = safeLabel;
    else if (!target.label || target.label === '默认账号') target.label = cleanEmail || target.label || '默认账号';
    target.updated_at = now;
  } else {
    if (vault.accounts.length >= MAX_COLAB_ACCOUNTS) {
      throw new ColabOAuthError(400, `最多支持保存 ${MAX_COLAB_ACCOUNTS} 个 Colab 账号，请先删除不需要的账号`);
    }
    const id = 'acc_' + Array.from(crypto.getRandomValues(new Uint8Array(5)), b => b.toString(16).padStart(2, '0')).join('');
    target = {
      id,
      label: safeLabel || cleanEmail || `Colab 账号 ${vault.accounts.length + 1}`,
      email: cleanEmail,
      credentials,
      created_at: now,
      updated_at: now,
    };
    vault.accounts.push(target);
  }
  if (activate || !vault.active_id) vault.active_id = target.id;
  await saveVault(env, vault);
  return {
    account: publicAccountItem(target, vault.active_id),
    active_id: vault.active_id,
    accounts: vault.accounts.map(a => publicAccountItem(a, vault.active_id)),
  };
}

export async function activateColabAccount(env, accountId) {
  const id = String(accountId || '').trim();
  const vault = await loadVault(env);
  const target = vault.accounts.find(a => a.id === id);
  if (!target) throw new ColabOAuthError(404, '未找到指定的 Colab 账号');
  vault.active_id = target.id;
  await saveVault(env, vault);
  return {
    account: publicAccountItem(target, vault.active_id),
    active_id: vault.active_id,
    accounts: vault.accounts.map(a => publicAccountItem(a, vault.active_id)),
  };
}

export async function renameColabAccount(env, accountId, label) {
  const id = String(accountId || '').trim();
  const safeLabel = cleanLabel(label);
  if (!safeLabel) throw new ColabOAuthError(400, '账号备注不能为空');
  const vault = await loadVault(env);
  const target = vault.accounts.find(a => a.id === id);
  if (!target) throw new ColabOAuthError(404, '未找到指定的 Colab 账号');
  target.label = safeLabel;
  target.updated_at = Date.now();
  await saveVault(env, vault);
  return {
    account: publicAccountItem(target, vault.active_id),
    active_id: vault.active_id,
    accounts: vault.accounts.map(a => publicAccountItem(a, vault.active_id)),
  };
}

export async function deleteColabAccount(env, accountId) {
  const id = String(accountId || '').trim();
  if (env.KOMA_DB && env.KOMA_RUNTIMES) {
    for (const node of await (await import('./studio-store.js')).listRecords(env, 'nodes')) if (node.managed && node.account_id === id) {
      const runtime = env.KOMA_RUNTIMES.getByName('node:' + node.id); await runtime.bindManagedNode(node.id); const state = await runtime.publicSnapshot('colab');
      if (!['off','error'].includes(state.phase) || state.control_pending || state.endpoint) throw new ColabOAuthError(409, '该账号仍绑定运行中的计算节点，请先停止并确认释放');
    }
  }
  const vault = await loadVault(env);
  const idx = vault.accounts.findIndex(a => a.id === id);
  if (idx < 0) throw new ColabOAuthError(404, '未找到指定的 Colab 账号');
  vault.accounts.splice(idx, 1);
  if (vault.active_id === id) vault.active_id = vault.accounts[0]?.id || '';
  await saveVault(env, vault);
  return {
    deleted_id: id,
    active_id: vault.active_id,
    accounts: vault.accounts.map(a => publicAccountItem(a, vault.active_id)),
  };
}

export async function findColabAccountId(env, credentials) {
  if (!credentials?.refresh_token || !env.KOMA_CONFIG) return '';
  const vault = await loadVault(env);
  return vault.accounts.find(account => account.credentials.refresh_token === credentials.refresh_token && account.credentials.client_id === credentials.client_id)?.id || '';
}
export async function getColabAccountCredentials(env, accountId = '') {
  const vault = await loadVault(env);
  if (accountId) {
    const found = vault.accounts.find(a => a.id === String(accountId).trim());
    if (!found) throw new ColabOAuthError(404, '未找到指定的 Colab 账号');
    return { ...found.credentials };
  }
  const active = vault.accounts.find(a => a.id === vault.active_id);
  return active ? { ...active.credentials } : null;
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

export async function refreshGoogleAccessToken(credentials, { fetcher = fetch } = {}) {
  if (!credentials || !credentials.client_id || !credentials.refresh_token) {
    throw new ColabOAuthError(400, 'Google OAuth 凭据不完整，请重新授权');
  }
  let response;
  try {
    response = await fetcher(DEFAULT_TOKEN_URI, {
      method: 'POST',
      headers: { 'content-type': 'application/x-www-form-urlencoded', accept: 'application/json' },
      body: new URLSearchParams({
        grant_type: 'refresh_token',
        client_id: credentials.client_id,
        client_secret: credentials.client_secret || '',
        refresh_token: credentials.refresh_token,
      }),
      signal: AbortSignal.timeout(20000),
    });
  } catch {
    throw new ColabOAuthError(502, '无法连接 Google OAuth 令牌接口，请稍后重试');
  }
  let body = {};
  try { body = await response.json(); } catch { body = {}; }
  if (!response.ok || !body?.access_token) {
    if (body?.error === 'invalid_grant') {
      throw new ColabOAuthError(401, 'Google 授权已失效或被撤销，请重新授权 Google 账号');
    }
    throw new ColabOAuthError(502, '刷新 Google 访问令牌失败，请稍后重试');
  }
  return String(body.access_token);
}

export function classifyDriveModel(name) {
  const lower = String(name || '').trim().toLowerCase();
  if (lower.endsWith('.safetensors')) {
    return { category: 'lora', category_label: 'LoRA', default_target_dir: 'loras' };
  }
  if (lower.endsWith('.gguf')) {
    return { category: 'gguf', category_label: '模型（GGUF）', default_target_dir: 'diffusion_models' };
  }
  return null;
}

export async function listDriveModels(credentials, { query = '', category = '', pageSize = 100, fetcher = fetch } = {}) {
  const accessToken = await refreshGoogleAccessToken(credentials, { fetcher });
  const qParts = ["trashed = false", "(name contains '.safetensors' or name contains '.gguf')"];
  const cleanQuery = String(query || '').trim().slice(0, 120);
  if (cleanQuery) {
    const escaped = cleanQuery.replaceAll('\\', '\\\\').replaceAll("'", "\\'");
    qParts.push(`name contains '${escaped}'`);
  }
  const params = new URLSearchParams({
    q: qParts.join(' and '),
    fields: 'files(id,name,size,modifiedTime,mimeType)',
    pageSize: String(Math.max(1, Math.min(200, Number(pageSize) || 100))),
    orderBy: 'modifiedTime desc',
    supportsAllDrives: 'true',
    includeItemsFromAllDrives: 'true',
  });
  let response;
  try {
    response = await fetcher(`https://www.googleapis.com/drive/v3/files?${params.toString()}`, {
      method: 'GET',
      headers: { authorization: `Bearer ${accessToken}`, accept: 'application/json' },
      signal: AbortSignal.timeout(20000),
    });
  } catch {
    throw new ColabOAuthError(502, '无法连接 Google Drive API，请稍后重试');
  }
  let body = {};
  try { body = await response.json(); } catch { body = {}; }
  if (response.status === 401) throw new ColabOAuthError(401, 'Google 访问令牌已过期，请重新授权');
  if (response.status === 403) {
    const text = JSON.stringify(body || {}).toLowerCase();
    if (text.includes('insufficient') || text.includes('scope') || text.includes('permission')) {
      throw new ColabOAuthError(403, '当前 Google 凭据缺少 Drive 只读权限（drive.readonly），请点击「重新授权 Google」以开启云盘模型检索');
    }
    throw new ColabOAuthError(403, 'Google Drive 拒绝访问，请确认已授予只读权限');
  }
  if (!response.ok) throw new ColabOAuthError(502, `读取 Google Drive 模型列表失败（HTTP ${response.status}）`);

  const rawFiles = Array.isArray(body?.files) ? body.files : [];
  const items = [];
  let loraCount = 0;
  let ggufCount = 0;
  const wantCat = String(category || '').trim().toLowerCase();
  for (const entry of rawFiles) {
    if (!entry || typeof entry !== 'object') continue;
    const id = String(entry.id || '').trim();
    const name = String(entry.name || '').trim();
    if (!id || !name) continue;
    const info = classifyDriveModel(name);
    if (!info) continue;
    if (info.category === 'lora') loraCount += 1;
    else if (info.category === 'gguf') ggufCount += 1;
    if ((wantCat === 'lora' || wantCat === 'gguf') && info.category !== wantCat) continue;
    const sizeNum = entry.size != null && /^\d+$/.test(String(entry.size)) ? Number(entry.size) : null;
    items.push({
      id,
      name,
      size: sizeNum,
      modified_time: String(entry.modifiedTime || ''),
      mime_type: String(entry.mimeType || ''),
      ...info,
    });
  }
  return {
    ok: true,
    authorized: true,
    items,
    summary: { total: loraCount + ggufCount, lora: loraCount, gguf: ggufCount },
  };
}
