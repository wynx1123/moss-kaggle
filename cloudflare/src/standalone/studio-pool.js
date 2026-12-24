import { StudioError, object, listRecords, getRecord, saveRecord, deleteRecord, loadSecrets, safeEndpoint, newId, settingsFor, budgetBlocked } from './studio-store.js';
import { uploadMediaInputs } from './media-jobs.js';
import { persistGatewayResult } from './gateway.js';
import { imageKey } from './storage.js';
import { isDirectProvider, NOTEBOOK_PROVIDERS } from './notebook-channels.js';

async function notificationImage(context, thumbnail) {
  if(typeof thumbnail!=='string'||!context.env.KOMA_IMAGES)return null;
  const url=new URL(thumbnail,context.origin);if(url.origin!==context.origin||url.search||url.hash)return null;
  const match=/\/api\/gallery\/(kaggle|colab)\/(koma_\d{1,13}_[a-f0-9]{8}\.(?:png|mp4|webm))\/thumbnail$/.exec(url.pathname);if(!match)return null;
  const provider=match[1];let name=match[2];
  if(!name.endsWith('.png')){const row=await context.env.KOMA_DB.prepare('SELECT metadata FROM gallery_images WHERE provider=? AND name=?').bind(provider,name).first();try{name=JSON.parse(row?.metadata||'{}').poster_name;}catch{return null;}}
  if(!/^koma_\d{1,13}_[a-f0-9]{8}\.png$/.test(name||'')||await context.env.KOMA_DB.prepare('SELECT 1 FROM gallery_deleted WHERE provider=? AND name=?').bind(provider,name).first())return null;
  const key=imageKey(provider,name),head=await context.env.KOMA_IMAGES.head(key);if(!head||head.size>8*1024*1024)return null;
  const asset=await context.env.KOMA_IMAGES.get(key);return asset?{name,bytes:await asset.arrayBuffer(),mime:'image/png'}:null;
}

export async function runtimeForNode(context, node) {
  if (!context.env.KOMA_RUNTIMES) throw new StudioError('GPU 运行时未配置', 503);
  const stub = context.env.KOMA_RUNTIMES.getByName(node.managed ? 'node:' + node.id : node.provider);
  if (node.managed) await stub.bindManagedNode(node.id);
  await stub.snapshot(node.provider); return stub;
}

export function routeRequirements(value = {}) {
  if (!object(value) || Object.keys(value).some(key => !['min_vram','needs_video','needs_llm','mode','node_id','preferred_models'].includes(key))) throw new StudioError('节点路由条件无效');
  const result = { min_vram: value.min_vram ?? 0, needs_video: value.needs_video ?? false, needs_llm: value.needs_llm ?? false, mode: value.mode || 'image' };
  if (typeof result.min_vram !== 'number' || !Number.isFinite(result.min_vram) || result.min_vram < 0 || result.min_vram > 2048 || typeof result.needs_video !== 'boolean' || typeof result.needs_llm !== 'boolean' || !['image','video','llm','idle','cheapest','balanced'].includes(result.mode)) throw new StudioError('节点路由条件无效');
  if (value.node_id !== undefined) result.node_id = value.node_id;
  if (value.preferred_models !== undefined) {
    if (!Array.isArray(value.preferred_models) || value.preferred_models.length > 20 || value.preferred_models.some(m => typeof m !== 'string' || m.length > 240)) throw new StudioError('preferred_models 格式无效');
    result.preferred_models = value.preferred_models.map(m => m.trim()).filter(Boolean);
  }
  return result;
}
export async function nodeTarget(context, node) {
  if (!isDirectProvider(node.provider)) {
    const runtime = await (await runtimeForNode(context, node)).snapshot(node.provider);
    if (runtime.phase !== 'ready' || !runtime.url) throw new StudioError('节点尚未就绪', 503);
    return runtime;
  }
  const secret = await loadSecrets(context.env, 'nodes', node.id);
  if (!secret.api_key) throw new StudioError('节点访问令牌未配置', 409);
  return { phase: 'ready', url: safeEndpoint(node.url), gateway_key: secret.api_key };
}
export async function nodeFetch(context, node, path, { method = 'GET', body } = {}) {
  const runtime = await nodeTarget(context, node);
  const url = new URL(runtime.url.replace(/\/$/, '') + path);
  const response = await (context.fetcher || fetch)(url, { method, headers: { authorization: 'Bearer ' + runtime.gateway_key, 'content-type': 'application/json', accept: 'application/json' }, ...(body === undefined ? {} : { body: JSON.stringify(body) }), redirect: 'manual', signal: AbortSignal.timeout(path === '/v1/chat/completions' ? 3700000 : 30000) });
  if (response.status >= 300 && response.status < 400) { await response.body?.cancel(); throw new StudioError('节点返回非预期跳转', 502); }
  return response;
}

function modelName(value) {
  if (typeof value !== 'string' || value.length > 240 || /[\\\u0000-\u001f:]/.test(value)
      || value.split('/').some(part => !part || part.startsWith('.'))
      || !/\.(gguf|safetensors|pt|pth|bin|onnx)$/i.test(value)) {
    throw new StudioError('模型文件名无效', 400);
  }
  return value;
}

function modelDigest(value) {
  if (typeof value !== 'string' || !/^[a-fA-F0-9]{64}$/.test(value)) throw new StudioError('模型 SHA256 无效', 400);
  return value.toLowerCase();
}

function encodeHeaderText(value) {
  const bytes = new TextEncoder().encode(value);
  let binary = '';
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/, '');
}

async function modelFetch(context, node, path, { method = 'GET', headers = {}, body } = {}) {
  const runtime = await nodeTarget(context, node);
  const url = new URL(runtime.url.replace(/\/$/, '') + path);
  return (context.fetcher || fetch)(url, {
    method,
    headers: { authorization: 'Bearer ' + runtime.gateway_key, accept: 'application/octet-stream', ...headers },
    ...(body === undefined ? {} : { body }),
    redirect: 'manual',
    signal: AbortSignal.timeout(60 * 60 * 1000),
  });
}

function r2ModelKey(name, sha256) {
  return 'models/' + sha256 + '/' + name;
}

export async function persistModelToR2(context, node, name) {
  if (!context.env.KOMA_IMAGES) throw new StudioError('R2 存储未配置', 503);
  name = modelName(name);
  const response = await modelFetch(context, node, '/cache/export?name=' + encodeURIComponent(name));
  if (!response.ok) { await response.body?.cancel(); throw new StudioError('GPU 缓存模型不可导出', response.status >= 500 ? 502 : response.status); }
  const sha256 = modelDigest(response.headers.get('x-koma-sha256'));
  const size = Number(response.headers.get('content-length'));
  if (!Number.isSafeInteger(size) || size < 1 || size > 500 * 1024 ** 3) { await response.body?.cancel(); throw new StudioError('模型大小无效', 502); }
  const encodedName = response.headers.get('x-koma-model-name-b64');
  if (encodedName !== encodeHeaderText(name)) { await response.body?.cancel(); throw new StudioError('GPU 返回的模型名称无效', 502); }
  const key = r2ModelKey(name, sha256);
  const previous = await context.env.KOMA_IMAGES.head(key);
  if (!previous) {
    await context.env.KOMA_IMAGES.put(key, response.body, {
      httpMetadata: { contentType: 'application/octet-stream' },
      customMetadata: { name, sha256, bytes: String(size) },
    });
  } else await response.body?.cancel();
  return { ok: true, persisted: true, cached: Boolean(previous), name, sha256, bytes: size, key };
}

export async function restoreModelFromR2(context, node, { name, sha256, bytes, target = '' }) {
  if (!context.env.KOMA_IMAGES) throw new StudioError('R2 存储未配置', 503);
  name = modelName(name); sha256 = modelDigest(sha256);
  if (!Number.isSafeInteger(bytes) || bytes < 1 || bytes > 500 * 1024 ** 3) throw new StudioError('模型大小无效', 400);
  const key = r2ModelKey(name, sha256);
  const object = await context.env.KOMA_IMAGES.get(key);
  if (!object?.body || object.size !== bytes || object.customMetadata?.sha256 !== sha256) throw new StudioError('R2 模型不存在或元数据不匹配', 404);
  const headers = { 'content-type': 'application/octet-stream', 'content-length': String(object.size),
    'x-koma-model-name-b64': encodeHeaderText(name), 'x-koma-sha256': sha256,
    ...(target ? { 'x-koma-model-target-b64': encodeHeaderText(target) } : {}) };
  const response = await modelFetch(context, node, '/cache/import', { method: 'POST', headers, body: object.body });
  if (!response.ok) { await response.body?.cancel(); throw new StudioError('GPU 缓存模型恢复失败', response.status >= 500 ? 502 : response.status); }
  return JSON.parse(await response.text());
}

export async function listR2Models(context) {
  if (!context.env.KOMA_IMAGES) throw new StudioError('R2 存储未配置', 503);
  const result = await context.env.KOMA_IMAGES.list({ prefix: 'models/', limit: 500, include: ['customMetadata'] });
  return (result.objects || []).map(item => ({ key: item.key, bytes: item.size, uploaded: item.uploaded,
    name: item.customMetadata?.name || item.key.split('/').slice(2).join('/'),
    sha256: item.customMetadata?.sha256 || item.key.split('/')[1] || '' }));
}
function extractProbeMetrics(raw) {
  const keys = ['vram_used_gb','vram_total_gb','cpu_percent','ram_used_gb','ram_total_gb','disk_free_gb','disk_total_gb','queue_running','queue_pending'];
  const out = {};
  for (const key of keys) {
    const val = raw?.[key];
    if (val !== null && val !== undefined && val !== '' && typeof val !== 'boolean' && Number.isFinite(Number(val))) {
      out[key] = Number(val);
    }
  }
  return out;
}

export async function probePrimary(context, { refresh = true } = {}) {
  const provider = context.provider || 'kaggle';
  const checkedAt = Date.now();
  let state = { phase: 'off', detail: '' };
  let runtime = null;
  if (context.env.KOMA_RUNTIMES) {
    try {
      const stub = context.env.KOMA_RUNTIMES.getByName(provider);
      state = await stub.publicSnapshot(provider);
      if (refresh && state?.phase === 'ready') {
        runtime = await stub.snapshot(provider);
      }
    } catch {}
  }
  let health = {
    online: state?.phase === 'ready',
    checked_at: checkedAt,
    vram_gb: Number(state?.gpu_vram_gb || 0),
    load: 0,
    capabilities: state?.phase === 'ready' ? ['image', 'video'] : [],
    gpu_name: typeof state?.gpu_accelerator === 'string' ? state.gpu_accelerator : '',
  };
  if (refresh && runtime?.phase === 'ready' && runtime?.url && runtime?.gateway_key) {
    const started = Date.now();
    try {
      const url = new URL(runtime.url.replace(/\/$/, '') + '/health');
      const response = await (context.fetcher || fetch)(url, {
        method: 'GET',
        headers: { authorization: 'Bearer ' + runtime.gateway_key, accept: 'application/json' },
        redirect: 'manual',
        signal: AbortSignal.timeout(8000),
      });
      const raw = response.ok ? await response.json() : {};
      const latencyMs = Math.round((Date.now() - started) * 10) / 10;
      const capabilities = Array.isArray(raw.capabilities) ? raw.capabilities.filter(c => typeof c === 'string') : [];
      health = {
        online: response.ok && raw.ok !== false && raw.status !== 'degraded',
        checked_at: Date.now(),
        latency_ms: latencyMs,
        capabilities,
        vram_gb: Number(raw.vram_total_gb ?? raw.vram_gb ?? raw.gpu_vram_gb ?? state?.gpu_vram_gb ?? 0),
        load: Number(raw.load ?? 0),
        ...extractProbeMetrics(raw),
        gpu_name: typeof raw.gpu_name === 'string' && raw.gpu_name ? raw.gpu_name.slice(0, 120) : (state?.gpu_accelerator || ''),
        cached_models: Array.isArray(raw.cached_models) ? raw.cached_models.slice(0, 100).map(String) : [],
        loaded_llm: typeof raw.loaded_llm === 'string' ? raw.loaded_llm : null,
      };
    } catch {
      health = { ...health, online: false, checked_at: Date.now(), latency_ms: Math.round((Date.now() - started) * 10) / 10 };
    }
  }
  return {
    id: 'primary',
    is_primary: true,
    name: provider === 'colab' ? '主引擎 · Colab' : '主引擎 · Kaggle',
    provider,
    phase: state?.phase || 'off',
    detail: state?.detail || '',
    enabled: true,
    managed: true,
    capabilities: health.capabilities,
    vram_gb: health.vram_gb || 0,
    health,
  };
}

export async function probeAllNodes(context, { refresh = true } = {}) {
  const nodes = await listRecords(context.env, 'nodes');
  const [primary, probedNodes] = await Promise.all([
    probePrimary(context, { refresh }),
    Promise.all(nodes.map(async node => {
      if (!refresh || node.enabled === false) return node;
      try {
        const res = await healthNode(context, node);
        return res.item || node;
      } catch {
        return node;
      }
    })),
  ]);
  return { ok: true, probed_at: Date.now(), primary, nodes: probedNodes };
}

export async function healthNode(context, node) {
  let health;
  const probeStarted = Date.now();
  const notebook = NOTEBOOK_PROVIDERS.includes(node.provider);
  let authStatus = 'unverified';
  try {
    const response = await nodeFetch(context, node, '/health');
    if (!response.ok) {
      if ([401, 403].includes(response.status)) authStatus = 'rejected';
      await response.body?.cancel();
      throw new Error();
    }
    const raw = await response.json();
    if (notebook) {
      // Koma's public health endpoint cannot verify a Notebook connection code.
      const models = await nodeFetch(context, node, '/v1/models');
      if (!models.ok) {
        if ([401, 403].includes(models.status)) authStatus = 'rejected';
        await models.body?.cancel();
        throw new Error();
      }
      if (!Array.isArray((await models.json())?.data)) throw new Error();
      authStatus = 'verified';
      if (!object(raw) || (raw.status !== undefined ? raw.status !== 'ok' : raw.ok !== true)) throw new Error();
    }
    const declared=Array.isArray(raw.capabilities)?raw.capabilities:node.capabilities||[];
    const capabilities=(node.capabilities||[]).filter(capability=>declared.includes(capability) && (capability==='llm'?raw.llm_ready!==false:raw.comfy_ready!==false));
    health = { online: response.ok && raw.ok !== false && raw.status!=='degraded' && capabilities.length>0, capabilities, checked_at: Date.now(), latency_ms: Math.round((Date.now() - probeStarted) * 10) / 10, vram_gb: Number(raw.vram_total_gb ?? raw.vram_gb ?? raw.gpu_vram_gb ?? node.vram_gb ?? 0), load: Number(raw.load ?? node.load ?? 0), ...extractProbeMetrics(raw), gpu_name: typeof raw.gpu_name === 'string' ? raw.gpu_name.slice(0, 120) : '', cached_models: Array.isArray(raw.cached_models) ? raw.cached_models.slice(0, 100).map(String) : [], loaded_llm: typeof raw.loaded_llm === 'string' ? raw.loaded_llm : null };
    if (!Number.isFinite(health.vram_gb) || !Number.isFinite(health.load)) throw new Error();
  } catch { health = { online: false, capabilities: [], checked_at: Date.now(), latency_ms: Math.round((Date.now() - probeStarted) * 10) / 10, vram_gb: node.vram_gb || 0, load: node.load || 0 }; }
  if (notebook) health.auth_status = authStatus;
  // Preserve concurrent management edits and never resurrect a deleted record.
  await context.env.KOMA_DB.prepare("UPDATE studio_records SET value=json_set(value,'$.health',json(?)),updated_at=? WHERE kind='nodes' AND id=? AND updated_at=?").bind(JSON.stringify(health),Date.now(),node.id,node.updated_at).run();
  const item=await getRecord(context.env,'nodes',node.id);if(!item)throw new StudioError('节点已删除',404);return { item, health:item.health||{online:false} };
}
export async function selectNode(context, raw = {}, { health = true } = {}) {
  if (await budgetBlocked(context.env)) throw new StudioError('CU 预算保护已暂停派发，请调整预算后重试', 409);
  const requirements = routeRequirements(raw);
  const nodes = (await listRecords(context.env, 'nodes')).filter(node => node.enabled !== false && (!requirements.node_id || node.id === requirements.node_id));
  const candidates = [];
  for (let node of nodes) {
    if (['image','video','llm'].includes(requirements.mode) && !node.capabilities?.includes(requirements.mode)) continue;
    if (requirements.needs_video && !node.capabilities?.includes('video') || requirements.needs_llm && !node.capabilities?.includes('llm')) continue;
    if (health && (!node.health?.checked_at || Date.now() - node.health.checked_at > 30000)) node = (await healthNode(context, node)).item;
    if(node.enabled===false)continue;
    if (!node.health?.online || Number(node.health.vram_gb ?? node.vram_gb ?? 0) < requirements.min_vram) continue;
    const available=node.health.capabilities||node.capabilities||[];
    if(['image','video','llm'].includes(requirements.mode)&&!available.includes(requirements.mode)||requirements.needs_video&&!available.includes('video')||requirements.needs_llm&&!available.includes('llm'))continue;
    const active = Number((await context.env.KOMA_DB.prepare("SELECT COUNT(*) AS n FROM generation_queue WHERE status IN ('queued','running') AND json_extract(snapshot_json,'$.assigned_node_id')=?").bind(node.id).first())?.n || 0);
    const load = Math.max(0, Number(node.health.load ?? node.load ?? 0)) + active;
    const isLlm = requirements.mode === 'llm' || Boolean(requirements.needs_llm);
    const maxConc = isLlm ? Math.max(Number(node.max_concurrency || 1), 8) : Number(node.max_concurrency || 1);
    if (load >= maxConc) continue;
    const preferred = new Set(requirements.preferred_models || []);
    const cached = new Set([...(node.health.cached_models || []), ...(node.health.loaded_llm ? [node.health.loaded_llm] : [])]);
    const affinity = preferred.size === 0 || [...preferred].some(m => cached.has(m)) ? 0 : 1000000;
    candidates.push({ ...node, route_score: affinity + (requirements.mode === 'cheapest' ? Number(node.cost_per_hour || 0) * 1000 + load : load * 1000 + Number(node.cost_per_hour || 0)), routed_load: load });
  }
  candidates.sort((left, right) => left.route_score - right.route_score || left.id.localeCompare(right.id));
  if (!candidates.length) throw new StudioError('没有满足显存、能力和负载条件的在线节点', 409);
  return candidates[0];
}
export async function externalQueueRuntime(context, node, snapshot) {
  if (!isDirectProvider(node.provider)) return runtimeForNode(context, node);
  const call = async (path, method = 'GET', body) => {
    const response = await nodeFetch(context, node, path, { method, body });
    if (!response.ok) {
      await response.body?.cancel();
      throw new StudioError('节点任务请求失败', response.status);
    }
    return response.json();
  };
  return {
    publicSnapshot: async () => ({ phase: node.health?.online ? 'ready' : 'off', max_concurrency: node.max_concurrency || 1, policy: {} }),
    submitGeneration: async input => {
      if (input.protocol === 'media') await uploadMediaInputs(context, input.body, await nodeTarget(context, node));
      return call('/koma-jobs', 'POST', { id: input.id, body: input.body, protocol: input.protocol });
    },
    getGeneration: async id => { const receipt = await call('/koma-jobs/' + id); if (receipt.phase === 'complete' && receipt.result) receipt.result = await persistGatewayResult({ ...context, runtime: await nodeTarget(context, node) }, receipt.result, snapshot); return receipt; },
    cancelGeneration: id => call('/koma-jobs/' + id + '/cancel', 'POST', {}),
  };
}
export async function emitStudioEvent(context, event, detail = {}, eventId = '', onlyId = '') {
  if (!context.env.KOMA_DB || !context.env.KOMA_CONFIG) return [];
  if (eventId) {
    const inserted = await context.env.KOMA_DB.prepare('INSERT OR IGNORE INTO studio_records(kind,id,value,updated_at) VALUES (?,?,?,?)').bind('event', eventId, JSON.stringify({ event }), Date.now()).run();
    if (!inserted.meta?.changes) return [];
  }
  const results = [];const publicDetail={...detail};delete publicDetail.thumbnail;
  let attachment=null;if(event==='queue_complete')try{attachment=await notificationImage(context,detail.thumbnail);}catch{}
  for (const channel of await listRecords(context.env, 'notifications')) {
    if (onlyId && channel.id !== onlyId || channel.enabled === false || !channel.events?.includes(event) && !channel.events?.includes('*') && event !== 'test') continue;
    const secret = await loadSecrets(context.env, 'notifications', channel.id);
    const text = 'Koma Studio · ' + event + (detail.message ? '\n' + String(detail.message).slice(0, 1000) : '');
    let url = secret.url, body = { event, text, detail:publicDetail }, headers = { 'content-type': 'application/json' };
    if (channel.type === 'telegram') { url = 'https://api.telegram.org/bot' + secret.token + '/sendMessage'; body = { chat_id: secret.chat_id || channel.chat_id, text }; }
    if (channel.type === 'discord') body = { content: text };
    if (channel.type === 'bark') body = { title: 'Koma Studio', body: text };
    if (channel.type === 'ntfy') { headers = { 'content-type': 'text/plain; charset=utf-8', ...(secret.token ? { authorization: 'Bearer ' + secret.token } : {}) }; body = text; }
    if (channel.type === 'feishu') body = { msg_type: 'text', content: { text } };
    if (channel.type === 'dingtalk') body = { msgtype: 'text', text: { content: text } };
    if (channel.type === 'webhook' && secret.token) headers.authorization = 'Bearer ' + secret.token;
    if(attachment&&['telegram','discord'].includes(channel.type)){
      const form=new FormData();
      if(channel.type==='telegram'){url='https://api.telegram.org/bot'+secret.token+'/sendPhoto';form.set('chat_id',secret.chat_id||channel.chat_id);form.set('caption',text);form.set('photo',new Blob([attachment.bytes],{type:attachment.mime}),attachment.name);}
      else{form.set('payload_json',JSON.stringify({content:text,attachments:[{id:0,filename:attachment.name}]}));form.set('files[0]',new Blob([attachment.bytes],{type:attachment.mime}),attachment.name);}
      body=form;headers={};
    }
    if(attachment&&channel.type==='ntfy'){const endpoint=new URL(url);endpoint.searchParams.set('message',text);url=endpoint.href;body=attachment.bytes;headers={...headers,'content-type':attachment.mime,Filename:attachment.name};}
    let ok = false;
    try {
      if (!url || channel.type === 'telegram' && !/^[0-9]+:[A-Za-z0-9_-]+$/.test(secret.token || '')) throw new Error();
      if (channel.type !== 'telegram') { const target = new URL(url); safeEndpoint(target.origin); if (target.username || target.password || target.protocol !== 'https:') throw new Error(); }
      const response = await (context.fetcher || fetch)(url, { method: 'POST', headers, body: body instanceof FormData||body instanceof ArrayBuffer||typeof body === 'string' ? body : JSON.stringify(body), redirect: 'manual', signal: AbortSignal.timeout(15000) });
      ok = response.ok;
      if (ok && response.headers.get('content-type')?.includes('application/json')) { const raw = JSON.parse(new TextDecoder().decode(await (await import('./storage.js')).readBytes(response, 65536))); if (raw.ok === false || raw.errcode && raw.errcode !== 0 || raw.code && raw.code !== 0) ok = false; }
      else await response.body?.cancel();
    } catch {}
    await saveRecord(context.env, 'notifications', channel.id, { ...channel, last_delivery: { event, ok, timestamp: Date.now() } });
    results.push({ id: channel.id, ok });
  }
  return results;
}
export async function usageSummary(env, period = 'day') {
  if (!['day','week','month'].includes(period)) throw new StudioError('用量周期无效');
  const since = Date.now() - ({ day: 1, week: 7, month: 30 }[period]) * 86400000;
  const items = (await env.KOMA_DB.prepare('SELECT * FROM usage_ledger WHERE timestamp>=? ORDER BY timestamp DESC LIMIT 10000').bind(since).all()).results || [];
  const summary = { consumed: 0, remaining: null, burn_rate: 0, by_mode: {}, by_account: {} };
  for (const item of items) { const amount = Number(item.consumed || 0); summary.consumed += amount; summary.by_mode[item.mode] = (summary.by_mode[item.mode] || 0) + amount; summary.by_account[item.account_id] = (summary.by_account[item.account_id] || 0) + amount; }
  const latest = new Map(); for (const item of items) if (!latest.has(item.account_id)) latest.set(item.account_id, item);
  for (const item of latest.values()) { if (item.remaining !== null) summary.remaining = (summary.remaining || 0) + Number(item.remaining); summary.burn_rate += Number(item.burn_rate || 0); }
  return { items, summary };
}
export async function reconcileBudgetGuard(env, budget) {
  const guard = await getRecord(env, 'guards', 'budget');
  if (!guard?.blocked) return false;
  if (!budget.enabled) { await deleteRecord(env, 'guards', 'budget'); return false; }
  const dayStart = Date.now() - Date.now() % 86400000;
  const daily = Number((await env.KOMA_DB.prepare('SELECT COALESCE(SUM(consumed),0) AS consumed FROM usage_ledger WHERE timestamp>=?').bind(dayStart).first())?.consumed || 0);
  const account = guard.account_id;
  if (typeof account !== 'string' || !account) return true;
  const sessionStart = Number(guard.session_started || 0);
  const session = sessionStart > 0
    ? Number((await env.KOMA_DB.prepare('SELECT COALESCE(SUM(consumed),0) AS consumed FROM usage_ledger WHERE timestamp>=? AND account_id=?').bind(sessionStart, account).first())?.consumed || 0)
    : Number(guard.session_consumed || 0);
  const latest = await env.KOMA_DB.prepare('SELECT remaining FROM usage_ledger WHERE account_id=? ORDER BY timestamp DESC,id DESC LIMIT 1').bind(account).first();
  const remaining = latest?.remaining ?? guard.remaining ?? null;
  const exceeded = Boolean(budget.daily_cu > 0 && daily >= budget.daily_cu ||
    budget.session_cu > 0 && session >= budget.session_cu ||
    budget.low_remaining_cu > 0 && remaining !== null && remaining <= budget.low_remaining_cu);
  if (!exceeded) await deleteRecord(env, 'guards', 'budget');
  return exceeded;
}
export async function recordUsage(context, value) {
  if (!object(value) || typeof value.account_id !== 'string' || !/^[A-Za-z0-9_.:@-]{1,100}$/.test(value.account_id) || !['image','video','llm','idle'].includes(value.mode)) throw new StudioError('账户或用量模式无效');
  const timestamp = value.timestamp ?? Date.now();
  if (!Number.isSafeInteger(timestamp) || timestamp < 0 || timestamp > Date.now() + 60000) throw new StudioError('用量时间无效');
  for (const key of ['remaining','burn_rate','consumed']) if (value[key] !== undefined && value[key] !== null && (typeof value[key] !== 'number' || !Number.isFinite(value[key]) || value[key] < 0 || value[key] > 1e9)) throw new StudioError('用量数值无效');
  const id=newId('usage');
  // D1 batch is transactional: concurrent runtimes sharing an account must
  // derive the balance delta and advance its mode marker in one transaction.
  const recorded=await context.env.KOMA_DB.batch([
    context.env.KOMA_DB.prepare("WITH incoming AS (SELECT ? AS id,? AS account_id,? AS mode,? AS timestamp,? AS remaining,? AS burn_rate,? AS explicit_consumed), previous AS (SELECT * FROM usage_ledger WHERE account_id=? ORDER BY timestamp DESC,id DESC LIMIT 1), measured AS (SELECT incoming.*,COALESCE(explicit_consumed,MAX(0,COALESCE((SELECT remaining FROM previous)-incoming.remaining,0))) AS consumed FROM incoming) INSERT INTO usage_ledger(id,account_id,mode,timestamp,remaining,burn_rate,consumed) SELECT id,account_id,CASE WHEN consumed>0 THEN COALESCE((SELECT json_extract(value,'$.mode') FROM studio_records WHERE kind='usage-mode' AND id=measured.account_id),(SELECT mode FROM previous),mode) ELSE mode END,timestamp,remaining,burn_rate,consumed FROM measured WHERE NOT EXISTS(SELECT 1 FROM previous WHERE timestamp>=measured.timestamp) RETURNING *").bind(id,value.account_id,value.mode,timestamp,value.remaining??null,value.burn_rate??0,value.consumed??null,value.account_id),
    context.env.KOMA_DB.prepare("INSERT INTO studio_records(kind,id,value,updated_at) SELECT 'usage-mode',?,?,? WHERE EXISTS(SELECT 1 FROM usage_ledger WHERE id=?) ON CONFLICT(kind,id) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at").bind(value.account_id,JSON.stringify({mode:value.mode}),timestamp,id),
  ]);
  const item=recorded[0].results?.[0];
  if(!item)return {item:await context.env.KOMA_DB.prepare('SELECT * FROM usage_ledger WHERE account_id=? ORDER BY timestamp DESC,id DESC LIMIT 1').bind(value.account_id).first(),ignored:true,budget_tripped:await budgetBlocked(context.env),summary:(await usageSummary(context.env,'day')).summary};
  const budget = (await settingsFor(context.env)).budgets; const day = await usageSummary(context.env, 'day');
  const dayStart = Date.now() - Date.now() % 86400000;
  // The display history is bounded; budget enforcement must include every row.
  const dailyConsumed=Number((await context.env.KOMA_DB.prepare('SELECT COALESCE(SUM(consumed),0) AS consumed FROM usage_ledger WHERE timestamp>=?').bind(dayStart).first())?.consumed||0);
  const session = context.runtimeState || (context.env.KOMA_RUNTIMES ? await context.env.KOMA_RUNTIMES.getByName(context.provider).publicSnapshot(context.provider).catch(() => null) : null);
  const sharedSession=await context.env.KOMA_DB.prepare("SELECT MIN(json_extract(value,'$.boot_at')) AS boot_at FROM studio_records WHERE kind='usage-node-mode' AND json_extract(value,'$.account_id')=? AND json_extract(value,'$.timestamp')>=? AND json_extract(value,'$.boot_at')>0").bind(item.account_id,Date.now()-150000).first();
  const sessionStart=sharedSession?.boot_at||session?.boot_at;
  const sessionConsumed = sessionStart ? Number((await context.env.KOMA_DB.prepare('SELECT COALESCE(SUM(consumed),0) AS consumed FROM usage_ledger WHERE timestamp>=? AND account_id=?').bind(sessionStart*1000,item.account_id).first())?.consumed || 0) : 0;
  const tripped = budget.enabled && (budget.daily_cu > 0 && dailyConsumed >= budget.daily_cu || budget.session_cu > 0 && sessionConsumed >= budget.session_cu || budget.low_remaining_cu > 0 && item.remaining !== null && item.remaining <= budget.low_remaining_cu);
  if (budget.low_remaining_cu > 0 && item.remaining !== null && item.remaining <= budget.low_remaining_cu) await emitStudioEvent(context, 'quota_low', { message: 'Colab CU 余额低于设置阈值' }, 'quota_' + item.account_id + '_' + Math.floor(Date.now() / 3600000));
  if (tripped) {
    await saveRecord(context.env, 'guards', 'budget', { blocked: true, account_id: item.account_id, timestamp, day: new Date(timestamp).toISOString().slice(0,10), daily_consumed: dailyConsumed, session_consumed: sessionConsumed, session_started: sessionStart ? sessionStart * 1000 : timestamp, remaining: item.remaining });
    try { if (context.requestPowerOff) await context.requestPowerOff(); } catch {}
    if(context.env.KOMA_RUNTIMES)for(const provider of ['kaggle','colab']) {
      if(context.requestPowerOff&&!session?.node_id&&provider===context.provider)continue;
      try { await context.env.KOMA_RUNTIMES.getByName(provider).power(provider,'off',context.origin,provider==='colab'?'/koma-colab':'/koma'); } catch {}
    }
    // Persist the guard before requesting any stop. Every managed node keeps its
    // normal ownership/release checks; a failed request cannot reopen dispatch.
    for (const node of await listRecords(context.env, 'nodes')) if (node.managed) {
      if(context.requestPowerOff&&session?.node_id===node.id)continue;
      try { await (await runtimeForNode(context,node)).power(node.provider,'off',context.origin,context.base); } catch {}
    }
    await emitStudioEvent(context, 'budget_exceeded', { message: 'CU 预算或余额阈值已触发，已提交关机保护' }, 'budget_' + new Date().toISOString().slice(0, 10));
  }
  return { item, budget_tripped: Boolean(tripped), summary: day.summary };
}
