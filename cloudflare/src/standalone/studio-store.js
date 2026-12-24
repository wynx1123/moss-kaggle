const encoder = new TextEncoder();
export class StudioError extends Error { constructor(message, status = 400) { super(message); this.status = status; } }
export const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
export const parse = (value, fallback = {}) => { try { return JSON.parse(value); } catch { return fallback; } };
export const newId = prefix => prefix + '_' + crypto.randomUUID().replaceAll('-', '').slice(0, 20);
export const validId = value => typeof value === 'string' && /^[A-Za-z0-9_.\-\u4e00-\u9fff]{1,100}$/.test(value);
export function publicValue(value) {
  if (Array.isArray(value)) return value.map(publicValue);
  if (!object(value)) return value;
  return Object.fromEntries(Object.entries(value).filter(([key]) => !/(?:secret|password|token|api[_-]?key|credential|authorization|cookie|refresh_token|webhook_url)$/i.test(key)).map(([key, item]) => [key, publicValue(item)]));
}
export async function listRecords(env, kind) {
  return ((await env.KOMA_DB.prepare('SELECT id,value,updated_at FROM studio_records WHERE kind=? ORDER BY updated_at DESC LIMIT 1000').bind(kind).all()).results || []).map(row => ({ ...parse(row.value), id: row.id, updated_at: Number(row.updated_at) }));
}
export async function getRecord(env, kind, id) {
  const row = await env.KOMA_DB.prepare('SELECT value,updated_at FROM studio_records WHERE kind=? AND id=?').bind(kind, id).first();
  return row ? { ...parse(row.value), id, updated_at: Number(row.updated_at) } : null;
}
export async function saveRecord(env, kind, id, value) {
  if (!validId(id) || !object(value)) throw new StudioError('记录格式无效');
  const item = { ...value, id, updated_at: Date.now() };
  await env.KOMA_DB.prepare('INSERT INTO studio_records(kind,id,value,updated_at) VALUES (?,?,?,?) ON CONFLICT(kind,id) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at').bind(kind, id, JSON.stringify(item), item.updated_at).run();
  return item;
}
export async function deleteRecord(env, kind, id) {
  await env.KOMA_DB.prepare('DELETE FROM studio_records WHERE kind=? AND id=?').bind(kind, id).run();
  await env.KOMA_CONFIG.delete('studio-secret:v1:' + kind + ':' + id);
}
async function encryptionKey(env) {
  if (!env.KOMA_SECRET) throw new StudioError('加密密钥未配置', 503);
  const digest = await crypto.subtle.digest('SHA-256', encoder.encode(env.KOMA_SECRET + '\0studio-secret:v1'));
  return crypto.subtle.importKey('raw', digest, 'AES-GCM', false, ['encrypt', 'decrypt']);
}
const encode = value => btoa(String.fromCharCode(...value));
const decode = value => Uint8Array.from(atob(value), char => char.charCodeAt(0));
export async function loadSecrets(env, kind, id) {
  const raw = await env.KOMA_CONFIG.get('studio-secret:v1:' + kind + ':' + id);
  if (!raw) return {};
  try {
    const packet = JSON.parse(raw);
    const bytes = await crypto.subtle.decrypt({ name: 'AES-GCM', iv: decode(packet.iv), additionalData: encoder.encode(kind + ':' + id) }, await encryptionKey(env), decode(packet.data));
    return JSON.parse(new TextDecoder().decode(bytes));
  } catch { throw new StudioError('保存的访问凭据无法解密，请重新配置', 503); }
}
export async function saveSecrets(env, kind, id, values) {
  const next = { ...await loadSecrets(env, kind, id), ...values };
  for (const key of Object.keys(next)) if (!next[key]) delete next[key];
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const data = await crypto.subtle.encrypt({ name: 'AES-GCM', iv, additionalData: encoder.encode(kind + ':' + id) }, await encryptionKey(env), encoder.encode(JSON.stringify(next)));
  await env.KOMA_CONFIG.put('studio-secret:v1:' + kind + ':' + id, JSON.stringify({ iv: encode(iv), data: encode(new Uint8Array(data)) }));
  return Object.fromEntries(Object.keys(next).map(key => [key, true]));
}
export const DEFAULT_SETTINGS = { llm: { repo: '', filename: '', sha256: '', trust_on_first_use: false, context_length: 4096, gpu_layers: 99, mode: 'exclusive' }, cache: { max_gb: 30, low_watermark_gb: 5, drive_root: '', prefetch: true, sources: [] }, budgets: { enabled: false, daily_cu: 0, session_cu: 0, low_remaining_cu: 0, low_remaining_kaggle_hours: 0 } };
export async function settingsFor(env) {
  const stored = await getRecord(env, 'settings', 'main');
  return Object.fromEntries(Object.entries(DEFAULT_SETTINGS).map(([key, value]) => [key, { ...value, ...(object(stored?.[key]) ? stored[key] : {}) }]));
}
export async function budgetBlocked(env) {
  if (!env.KOMA_DB) return false;
  return (await settingsFor(env)).budgets.enabled && (await getRecord(env, 'guards', 'budget'))?.blocked === true;
}
export function safeEndpoint(value) {
  let url; try { url = new URL(value); } catch { throw new StudioError('请填写有效的 HTTPS 地址'); }
  const host = url.hostname.toLowerCase();
  if (url.protocol !== 'https:' || url.username || url.password || url.hash || url.search || /^(?:localhost|127\.|0\.|10\.|192\.168\.|169\.254\.|172\.(?:1[6-9]|2[0-9]|3[01])\.|\[)/.test(host) || /(?:\.local|\.internal|\.localhost)$/.test(host) || !host.includes('.')) throw new StudioError('仅允许无凭据的公网 HTTPS 地址');
  return url.href.replace(/\/$/, '');
}
export async function boundedJson(request, max = 2 * 1024 * 1024) {
  if (request.headers.get('content-type')?.split(';')[0].trim().toLowerCase() !== 'application/json') throw new StudioError('请使用 application/json', 415);
  if (Number(request.headers.get('content-length')) > max) throw new StudioError('请求内容过大', 413);
  const reader = request.body?.getReader(); const parts = []; let total = 0;
  if (reader) try { while (true) { const { value, done } = await reader.read(); if (done) break; total += value.byteLength; if (total > max) throw new StudioError('请求内容过大', 413); parts.push(value); } } finally { await reader.cancel().catch(() => {}); reader.releaseLock(); }
  const bytes = new Uint8Array(total); let offset = 0; for (const part of parts) { bytes.set(part, offset); offset += part.byteLength; }
  let value; try { value = JSON.parse(new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(bytes)); } catch { throw new StudioError('请提交有效 JSON 对象'); }
  if (!object(value)) throw new StudioError('请提交有效 JSON 对象'); return value;
}
