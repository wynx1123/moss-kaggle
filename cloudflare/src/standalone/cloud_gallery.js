const encoder = new TextEncoder();
const decoder = new TextDecoder();

export const CLOUD_GALLERY_KV_KEY = 'cloud-gallery:v1';
const DOMAIN = 'koma-cloud-gallery:v1';
const PROVIDERS = new Set(['jsimages', 'custom']);
const LINK_FORMATS = new Set(['url', 'markdown', 'bbcode']);
const WRITABLE_KEYS = new Set([
  'enabled',
  'provider',
  'endpoint',
  'username',
  'password',
  'clear_password',
  'auto_sync',
  'delete_remote_on_delete',
  'link_format',
]);
const IGNORED_READONLY_KEYS = new Set(['configured', 'has_password']);

const DEFAULT_CONFIG = Object.freeze({
  enabled: false,
  provider: 'jsimages',
  endpoint: '',
  username: '',
  password: '',
  auto_sync: false,
  delete_remote_on_delete: false,
  link_format: 'url',
});

export class CloudGalleryError extends Error {
  constructor(message, status = 400) {
    super(message);
    this.name = 'CloudGalleryError';
    this.status = status;
  }
}

function toBase64(bytes) {
  let text = '';
  for (let offset = 0; offset < bytes.length; offset += 32768) {
    text += String.fromCharCode(...bytes.subarray(offset, offset + 32768));
  }
  return btoa(text);
}

function fromBase64(text) {
  return Uint8Array.from(atob(text), c => c.charCodeAt(0));
}

async function encryptionKey(env) {
  if (!env?.KOMA_SECRET) throw new CloudGalleryError('配置加密密钥尚未设置', 503);
  const bytes = await crypto.subtle.digest('SHA-256', encoder.encode(env.KOMA_SECRET + '\0' + DOMAIN));
  return crypto.subtle.importKey('raw', bytes, 'AES-GCM', false, ['encrypt', 'decrypt']);
}

export function validateEndpoint(raw) {
  if (typeof raw !== 'string') throw new CloudGalleryError('云端图床地址必须是字符串', 400);
  const trimmed = raw.trim();
  if (!trimmed || trimmed.length > 512 || /[\s\x00-\x1f\x7f]/.test(trimmed)) {
    throw new CloudGalleryError('云端图床地址无效（最长 512 字符且不能包含空白或控制字符）', 400);
  }
  let parsed;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new CloudGalleryError('云端图床地址格式无效', 400);
  }
  if (parsed.username || parsed.password) {
    throw new CloudGalleryError('云端图床地址不能包含用户名或密码', 400);
  }
  if (parsed.search || parsed.hash) {
    throw new CloudGalleryError('云端图床地址不能包含查询参数或锚点', 400);
  }
  const host = parsed.hostname.toLowerCase();
  if (!host) throw new CloudGalleryError('云端图床地址缺少主机名', 400);
  if (
    host === '169.254.169.254' ||
    host.startsWith('169.254.') ||
    host === '0.0.0.0' ||
    host === 'metadata.google.internal' ||
    host === 'metadata' ||
    /^\[?fe[89ab][0-9a-f]:/i.test(host) ||
    /^\[?::ffff:169\.254\./i.test(host) ||
    /^\[?::ffff:a9fe:/i.test(host)
  ) {
    throw new CloudGalleryError('不允许使用链路本地或元数据地址', 400);
  }
  const isLoopback = host === '127.0.0.1' || host === 'localhost';
  if (parsed.protocol === 'https:') {
    // Allowed (link-local and metadata addresses rejected above)
  } else if (parsed.protocol === 'http:' && isLoopback) {
    // Allowed loopback endpoint for local testing
  } else {
    throw new CloudGalleryError('云端图床地址仅支持 https:// 或回环 http://127.0.0.1 / http://localhost', 400);
  }
  const normalized = (parsed.origin + parsed.pathname).replace(/\/+$/, '');
  if (!normalized || normalized.length > 512) {
    throw new CloudGalleryError('云端图床地址不能超过 512 字符', 400);
  }
  return normalized;
}

function validateReturnedUrl(raw, base) {
  if (typeof raw !== 'string') throw new CloudGalleryError('云端图床未返回有效的图片链接', 502);
  let candidate = raw.trim();
  if (!candidate) throw new CloudGalleryError('云端图床返回了空链接', 502);
  if (candidate.startsWith('/') && !candidate.startsWith('//')) {
    candidate = new URL(candidate, base + '/').toString();
  }
  if (candidate.length > 2048 || /[\s\x00-\x1f\x7f]/.test(candidate)) {
    throw new CloudGalleryError('云端图床返回的图片链接无效', 502);
  }
  let parsed;
  try {
    parsed = new URL(candidate);
  } catch {
    throw new CloudGalleryError('云端图床返回的图片链接格式无效', 502);
  }
  if (!['http:', 'https:'].includes(parsed.protocol) || !parsed.hostname || parsed.username || parsed.password) {
    throw new CloudGalleryError('云端图床返回的图片链接协议或凭据无效', 502);
  }
  return parsed.toString();
}

function cleanConfig(raw, base = DEFAULT_CONFIG, { allowEmptyWhenEnabled = false } = {}) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    throw new CloudGalleryError('云端图库配置应为 JSON 对象', 400);
  }
  for (const key of Object.keys(raw)) {
    if (!WRITABLE_KEYS.has(key) && !IGNORED_READONLY_KEYS.has(key)) {
      throw new CloudGalleryError(`不支持的云端图库配置项: ${key}`, 400);
    }
  }
  const next = { ...DEFAULT_CONFIG, ...base };
  for (const field of ['enabled', 'auto_sync', 'delete_remote_on_delete']) {
    if (raw[field] !== undefined) {
      if (typeof raw[field] !== 'boolean') {
        throw new CloudGalleryError(`${field} 应为布尔值`, 400);
      }
      next[field] = raw[field];
    }
  }
  if (raw.provider !== undefined) {
    if (typeof raw.provider !== 'string' || !PROVIDERS.has(raw.provider)) {
      throw new CloudGalleryError('provider 仅支持 jsimages 或 custom', 400);
    }
    next.provider = raw.provider;
  }
  if (raw.link_format !== undefined) {
    if (typeof raw.link_format !== 'string' || !LINK_FORMATS.has(raw.link_format)) {
      throw new CloudGalleryError('link_format 仅支持 url、markdown 或 bbcode', 400);
    }
    next.link_format = raw.link_format;
  }
  if (raw.endpoint !== undefined) {
    if (raw.endpoint === null || (typeof raw.endpoint === 'string' && raw.endpoint.trim() === '')) {
      next.endpoint = '';
    } else {
      next.endpoint = validateEndpoint(raw.endpoint);
    }
  }
  if (raw.username !== undefined) {
    if (raw.username === null) {
      next.username = '';
    } else if (typeof raw.username !== 'string' || raw.username.length > 256 || /[\r\n\0]/.test(raw.username)) {
      throw new CloudGalleryError('username 必须是不超过 256 字符的单行字符串', 400);
    } else {
      next.username = raw.username.trim();
    }
  }
  if (raw.clear_password !== undefined && typeof raw.clear_password !== 'boolean') {
    throw new CloudGalleryError('clear_password 应为布尔值', 400);
  }
  if (raw.clear_password === true || raw.password === null) {
    next.password = '';
  } else if (raw.password !== undefined) {
    if (typeof raw.password !== 'string' || raw.password.length > 1024 || /[\r\n\0]/.test(raw.password)) {
      throw new CloudGalleryError('password 必须是不超过 1024 字符的单行字符串', 400);
    }
    if (raw.password !== '') {
      next.password = raw.password;
    }
  }
  if (!allowEmptyWhenEnabled && next.enabled && !next.endpoint) {
    throw new CloudGalleryError('启用云端图库时必须配置有效的图床地址', 400);
  }
  return next;
}

export function publicConfig(cfg = {}) {
  const merged = { ...DEFAULT_CONFIG, ...cfg };
  return {
    configured: Boolean(merged.endpoint),
    enabled: Boolean(merged.enabled),
    provider: PROVIDERS.has(merged.provider) ? merged.provider : 'jsimages',
    endpoint: merged.endpoint || '',
    username: merged.username || '',
    has_password: Boolean(merged.password),
    auto_sync: Boolean(merged.auto_sync),
    delete_remote_on_delete: Boolean(merged.delete_remote_on_delete),
    link_format: LINK_FORMATS.has(merged.link_format) ? merged.link_format : 'url',
  };
}

export async function loadCloudGalleryConfig(env) {
  const raw = await env.KOMA_CONFIG.get(CLOUD_GALLERY_KV_KEY);
  if (!raw) return { ...DEFAULT_CONFIG };
  try {
    const packet = JSON.parse(raw);
    if (packet.version !== 1 || typeof packet.iv !== 'string' || typeof packet.ciphertext !== 'string') {
      throw new Error('invalid packet');
    }
    const plain = await crypto.subtle.decrypt(
      { name: 'AES-GCM', iv: fromBase64(packet.iv), additionalData: encoder.encode(DOMAIN) },
      await encryptionKey(env),
      fromBase64(packet.ciphertext),
    );
    return cleanConfig(JSON.parse(decoder.decode(plain)), DEFAULT_CONFIG, { allowEmptyWhenEnabled: true });
  } catch (error) {
    if (error instanceof CloudGalleryError) throw error;
    throw new CloudGalleryError('云端图库配置无法解密，请重新保存配置', 503);
  }
}

export async function saveCloudGalleryConfig(env, update) {
  const existing = await loadCloudGalleryConfig(env).catch(() => ({ ...DEFAULT_CONFIG }));
  const next = cleanConfig(update, existing);
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const encrypted = await crypto.subtle.encrypt(
    { name: 'AES-GCM', iv, additionalData: encoder.encode(DOMAIN) },
    await encryptionKey(env),
    encoder.encode(JSON.stringify(next)),
  );
  await env.KOMA_CONFIG.put(
    CLOUD_GALLERY_KV_KEY,
    JSON.stringify({ version: 1, iv: toBase64(iv), ciphertext: toBase64(new Uint8Array(encrypted)) }),
  );
  return next;
}

export function mergeCloudGalleryTestConfig(existing, update = {}) {
  const merged = cleanConfig(update, existing, { allowEmptyWhenEnabled: true });
  if (!merged.endpoint) throw new CloudGalleryError('请先填写云端图床地址', 400);
  return merged;
}

function basicAuthHeader(cfg) {
  if (!cfg.username && !cfg.password) return null;
  const raw = `${cfg.username || ''}:${cfg.password || ''}`;
  return 'Basic ' + toBase64(encoder.encode(raw));
}

async function fetchWithTimeout(url, options = {}, timeoutMs = 20000) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

export async function pushToCloud(cfg, bytes, filename) {
  const base = validateEndpoint(cfg.endpoint);
  const data = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  if (!data.byteLength) throw new CloudGalleryError('图片内容为空', 400);
  const safeFilename = (typeof filename === 'string' && filename.trim() ? filename.trim() : 'image.png')
    .replace(/[\/\\\r\n\0"]/g, '_');

  const form = new FormData();
  form.append('file', new Blob([data], { type: 'image/png' }), safeFilename);
  const headers = {};
  const auth = basicAuthHeader(cfg);
  if (auth) {
    form.append('_u', cfg.username || '');
    form.append('_p', cfg.password || '');
    headers['Authorization'] = auth;
  }

  let response;
  try {
    response = await fetchWithTimeout(`${base}/upload`, {
      method: 'POST',
      headers,
      body: form,
      redirect: 'manual',
    });
  } catch (error) {
    throw new CloudGalleryError(error?.name === 'AbortError' ? '上传云端图床超时' : '无法连接到云端图床', 502);
  }

  if (!response.ok) {
    if (response.status === 401 || response.status === 403) {
      throw new CloudGalleryError(`云端图床认证失败 (HTTP ${response.status})`, 502);
    }
    throw new CloudGalleryError(`云端图床上传失败 (HTTP ${response.status})`, 502);
  }

  let payload;
  try {
    payload = await response.json();
  } catch {
    throw new CloudGalleryError('云端图床返回了无效 JSON', 502);
  }

  let candidate = null;
  if (payload && typeof payload === 'object' && !Array.isArray(payload)) {
    if (typeof payload.data === 'string') candidate = payload.data;
    else if (payload.data && typeof payload.data === 'object') {
      if (typeof payload.data.url === 'string') candidate = payload.data.url;
      else if (typeof payload.data.src === 'string') candidate = payload.data.src;
    }
    if (!candidate && typeof payload.url === 'string') candidate = payload.url;
    if (!candidate && typeof payload.src === 'string') candidate = payload.src;
  } else if (Array.isArray(payload) && payload[0] && typeof payload[0] === 'object') {
    if (typeof payload[0].src === 'string') candidate = payload[0].src;
    else if (typeof payload[0].url === 'string') candidate = payload[0].url;
    else if (typeof payload[0].data === 'string') candidate = payload[0].data;
  }

  const url = validateReturnedUrl(candidate, base);
  return { url, provider: PROVIDERS.has(cfg.provider) ? cfg.provider : 'jsimages' };
}

export async function deleteFromCloud(cfg, urls) {
  const base = validateEndpoint(cfg.endpoint);
  const baseOrigin = new URL(base).origin;
  const prefix = base + '/';

  if (!Array.isArray(urls) || urls.length === 0 || urls.length > 200) {
    throw new CloudGalleryError('删除列表应包含 1–200 个有效图片 URL', 400);
  }

  const cleaned = [];
  const seen = new Set();
  for (const raw of urls) {
    if (typeof raw !== 'string') throw new CloudGalleryError('远端图片 URL 必须是字符串', 400);
    const trimmed = raw.trim();
    if (!trimmed || trimmed.length > 2048 || /[\s\x00-\x1f\x7f]/.test(trimmed)) {
      throw new CloudGalleryError('远端图片 URL 无效', 400);
    }
    let parsed;
    try {
      parsed = new URL(trimmed);
    } catch {
      throw new CloudGalleryError('远端图片 URL 格式无效', 400);
    }
    if (!['http:', 'https:'].includes(parsed.protocol) || parsed.username || parsed.password) {
      throw new CloudGalleryError('远端图片 URL 协议或凭据无效', 400);
    }
    if (!trimmed.startsWith(prefix) || parsed.origin !== baseOrigin) {
      throw new CloudGalleryError('仅允许删除当前已配置图床域名下的图片 URL', 400);
    }
    if (!seen.has(trimmed)) {
      seen.add(trimmed);
      cleaned.push(trimmed);
    }
  }

  const headers = { 'Content-Type': 'application/json' };
  const auth = basicAuthHeader(cfg);
  if (auth) headers['Authorization'] = auth;

  let response;
  try {
    response = await fetchWithTimeout(`${base}/delete-images`, {
      method: 'POST',
      headers,
      body: JSON.stringify(cleaned),
      redirect: 'manual',
    });
  } catch (error) {
    throw new CloudGalleryError(error?.name === 'AbortError' ? '删除云端图片超时' : '无法连接到云端图床', 502);
  }

  if (!response.ok) {
    if (response.status === 401 || response.status === 403) {
      throw new CloudGalleryError(`云端图床认证失败 (HTTP ${response.status})`, 502);
    }
    throw new CloudGalleryError(`云端图床删除失败 (HTTP ${response.status})`, 502);
  }

  let body = null;
  try {
    body = await response.json();
  } catch {}
  return { ok: true, deleted: cleaned, response: body };
}

export async function testCloudConnection(cfg) {
  const base = validateEndpoint(cfg.endpoint);
  const headers = {};
  const auth = basicAuthHeader(cfg);
  if (auth) headers['Authorization'] = auth;

  try {
    const response = await fetchWithTimeout(`${base}/`, {
      method: 'GET',
      headers,
      redirect: 'manual',
    }, 15000);
    if (response.status >= 200 && response.status < 400) {
      return { ok: true, status: response.status, message: '连接成功' };
    }
    if (response.status === 401 || response.status === 403) {
      return { ok: false, status: response.status, message: '认证失败，请检查用户名和密码' };
    }
    return { ok: false, status: response.status, message: `图床响应异常 (HTTP ${response.status})` };
  } catch (error) {
    return {
      ok: false,
      status: 0,
      message: error?.name === 'AbortError' ? '连接超时' : '无法连接到云端图床服务器',
    };
  }
}
