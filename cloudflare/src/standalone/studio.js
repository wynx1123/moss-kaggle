import { authenticate, json, sameOrigin } from './auth.js';
import { StudioError, object, parse, newId, validId, publicValue, listRecords, getRecord, saveRecord, deleteRecord, loadSecrets, saveSecrets, DEFAULT_SETTINGS, settingsFor, safeEndpoint, boundedJson, budgetBlocked } from './studio-store.js';
import { healthNode, probeAllNodes, selectNode, nodeFetch, emitStudioEvent, usageSummary, recordUsage, runtimeForNode, reconcileBudgetGuard, persistModelToR2, restoreModelFromR2, listR2Models } from './studio-pool.js';
import { gatewayFetch, normalizeWorkflow, workflowHash } from './workflows.js';
import { validateAsset } from './media-jobs.js';
import { metadata, galleryItem, readBytes, imageKey, artistEntries, validateProjectName } from './storage.js';
import { NOTEBOOK_PROVIDERS, isDirectProvider, notebookChannel } from './notebook-channels.js';
import { handleCivitai } from './civitai.js';
import { externalApi } from './external-api.js';

const COLLECTIONS = new Set(['conversations','cards','nodes','notifications']);
const text = (value, max = 20000) => { if (typeof value !== 'string' || value.length > max || value.includes('\0')) throw new StudioError('文字内容无效或过长'); return value; };
const strings = (value, max = 100) => { if (!Array.isArray(value) || value.length > max || value.some(item => typeof item !== 'string' || item.length > 160)) throw new StudioError('列表格式无效'); return [...new Set(value)]; };
function modelRelative(value){return typeof value==='string'&&value.length<=240&&!/[\\\u0000-\u001f:]/.test(value)&&/\.(gguf|safetensors|pt|pth|bin|onnx)$/i.test(value)&&value.split('/').every(part=>part&&!part.startsWith('.'));}
async function assertNodeUnused(env, id) { if (await env.KOMA_DB.prepare("SELECT 1 FROM generation_queue WHERE status IN ('queued','running') AND json_extract(snapshot_json,'$.assigned_node_id')=? LIMIT 1").bind(id).first()) throw new StudioError('节点仍有已分配任务，请先完成或取消后再操作',409); }
const VALID_IMAGE_DATA_URL = /^data:image\/(?:png|jpe?g|webp|gif);base64,[A-Za-z0-9+/=\r\n]+$/i;
const MAX_CHAT_IMAGE_CHARS = 8 * 1024 * 1024;
const MAX_CHAT_BODY_BYTES = 24 * 1024 * 1024;
function messageText(content) {
  if (typeof content === 'string') return content;
  if (!Array.isArray(content)) return '';
  return content.filter(part => part?.type === 'text' && typeof part.text === 'string').map(part => part.text).join('\n');
}
function llmGatewayPayload(config) {
  if (config?.mmproj_filename) return config;
  const out = { ...config };
  for (const key of ['mmproj_filename','mmproj_sha256','mmproj_trust_on_first_use','mmproj_size','mmproj_url']) delete out[key];
  return out;
}
function cleanContentParts(parts) {
  if (!Array.isArray(parts) || parts.length < 1 || parts.length > 16) throw new StudioError('单条多模态消息分片数无效');
  let textChars = 0, imageCount = 0, totalBytes = 0;
  const cleaned = parts.map(part => {
    if (!object(part)) throw new StudioError('消息分片格式无效');
    if (part.type === 'text') {
      const value = text(part.text, 100000);
      textChars += value.length; totalBytes += value.length;
      return { type: 'text', text: value };
    }
    if (part.type === 'image_url') {
      if (!object(part.image_url) || typeof part.image_url.url !== 'string' || part.image_url.url.length > MAX_CHAT_IMAGE_CHARS || !VALID_IMAGE_DATA_URL.test(part.image_url.url)) {
        throw new StudioError('图片仅支持不超过 8 MB Base64 的 PNG/JPEG/WEBP/GIF Data URL');
      }
      const imageUrl = { url: part.image_url.url };
      if (part.image_url.detail !== undefined && part.image_url.detail !== null) {
        const detail = text(part.image_url.detail, 16);
        if (!['auto', 'low', 'high'].includes(detail)) throw new StudioError('图片 detail 参数无效');
        imageUrl.detail = detail;
      }
      imageCount += 1; totalBytes += imageUrl.url.length;
      return { type: 'image_url', image_url: imageUrl };
    }
    throw new StudioError('不支持的消息分片类型');
  });
  return { cleaned, textChars, imageCount, totalBytes };
}
function messages(value) {
  if (!Array.isArray(value) || value.length > 500) throw new StudioError('会话消息数量无效');
  let totalText = 0, totalImages = 0, totalBytes = 0;
  const result = value.map(item => {
    if (!object(item) || !['system','developer','user','assistant','tool'].includes(item.role)) throw new StudioError('会话消息格式无效');
    let cleaned;
    if (item.content === null && item.role === 'assistant') {
      cleaned = { role: item.role, content: null };
    } else if (Array.isArray(item.content)) {
      const parts = cleanContentParts(item.content);
      totalText += parts.textChars; totalImages += parts.imageCount; totalBytes += parts.totalBytes;
      cleaned = { role: item.role, content: parts.cleaned };
    } else {
      const str = text(item.content, 100000);
      totalText += str.length; totalBytes += str.length;
      cleaned = { role: item.role, content: str };
    }
    if (item.role === 'assistant' && Array.isArray(item.tool_calls)) cleaned.tool_calls = item.tool_calls;
    if (item.role === 'tool' && typeof item.tool_call_id === 'string') cleaned.tool_call_id = item.tool_call_id.slice(0, 200);
    if (typeof item.name === 'string' && item.name) cleaned.name = item.name.slice(0, 200);
    return cleaned;
  });
  if (totalText > 500000 || totalImages > 24 || totalBytes > 20 * 1024 * 1024) throw new StudioError('会话内容或图片体积过长');
  return result;
}
function cleanSettings(value, previous) {
  if (!object(value) || Object.keys(value).some(key => !Object.hasOwn(DEFAULT_SETTINGS, key))) throw new StudioError('设置分组无效');
  const next = structuredClone(previous);
  const allowed = { llm: ['source','repo','filename','url','context_length','gpu_layers','mode','sha256','trust_on_first_use','size','model','mmproj_filename','mmproj_url','mmproj_sha256','mmproj_trust_on_first_use','mmproj_size','speculative_type','draft_tokens'], cache: ['max_gb','low_watermark_gb','drive_root','prefetch','sources'], budgets: ['enabled','daily_cu','session_cu','low_remaining_cu','low_remaining_kaggle_hours'] };
  for (const [section, update] of Object.entries(value)) {
    if (!object(update) || Object.keys(update).some(key => !allowed[section].includes(key))) throw new StudioError('设置字段无效');
    next[section] = { ...next[section], ...update };
  }
  for (const [key, min, max] of [['context_length',512,1048576],['gpu_layers',0,999]]) if (!Number.isInteger(next.llm[key]) || next.llm[key] < min || next.llm[key] > max) throw new StudioError('LLM 上下文或 GPU 层数无效');
  if (!['exclusive','coexist'].includes(next.llm.mode)) throw new StudioError('LLM 运行模式无效');
  if (!['none','draft-mtp'].includes(next.llm.speculative_type ?? 'none')) throw new StudioError('投机解码类型应为 none 或 draft-mtp');
  if (next.llm.draft_tokens !== undefined && (!Number.isInteger(next.llm.draft_tokens) || next.llm.draft_tokens < 1 || next.llm.draft_tokens > 8)) throw new StudioError('草拟 token 数须为 1–8 的整数');
  for (const key of ['source','repo','filename','mmproj_filename','model']) if (next.llm[key] !== undefined) text(next.llm[key], 300);
  if (next.llm.source !== undefined && !['hf','r2','drive','local'].includes(next.llm.source)) throw new StudioError('LLM source 应为 hf、r2、drive 或 local');
  for (const key of ['url','mmproj_url']) if (next.llm[key]) safeEndpoint(next.llm[key]);
  for (const key of ['sha256','mmproj_sha256']) if (next.llm[key] && !/^[a-fA-F0-9]{64}$/.test(next.llm[key])) throw new StudioError('模型 SHA256 应为 64 位十六进制摘要');
  if (typeof next.llm.trust_on_first_use !== 'boolean' || (next.llm.mmproj_trust_on_first_use !== undefined && typeof next.llm.mmproj_trust_on_first_use !== 'boolean')) throw new StudioError('首次下载指纹选项必须为布尔值');
  if (next.llm.size !== undefined && (!Number.isSafeInteger(next.llm.size) || next.llm.size < 1 || next.llm.size > 500 * 1024 ** 3)) throw new StudioError('模型文件大小无效');
  if (next.llm.mmproj_size !== undefined && (!Number.isSafeInteger(next.llm.mmproj_size) || next.llm.mmproj_size < 1 || next.llm.mmproj_size > 20 * 1024 ** 3)) throw new StudioError('mmproj 文件大小无效');
  if (next.llm.model !== undefined && !/^[A-Za-z0-9_.:/-]{1,120}$/.test(next.llm.model)) throw new StudioError('模型别名无效');
  for (const key of ['filename','mmproj_filename']) if (next.llm[key] && (!/\.gguf$/i.test(next.llm[key]) || !modelRelative(next.llm[key]) || next.llm[key].startsWith('/'))) throw new StudioError('请选择安全的 GGUF 文件路径');
  for (const key of ['max_gb','low_watermark_gb']) if (typeof next.cache[key] !== 'number' || !Number.isFinite(next.cache[key]) || next.cache[key] < 0 || next.cache[key] > 10000) throw new StudioError('缓存容量无效');
  if (next.cache.low_watermark_gb > next.cache.max_gb || !Array.isArray(next.cache.sources) || next.cache.sources.length > 100) throw new StudioError('缓存水位或来源无效');
  text(next.cache.drive_root || '', 4096);
  if (typeof next.cache.prefetch !== 'boolean') throw new StudioError('缓存预取开关无效');
  next.cache.sources = next.cache.sources.map(source => {
    if (!object(source) || Object.keys(source).some(key => !['name','source','repo','filename','url','sha256','size','target','trust_on_first_use'].includes(key)) || !['hf','drive','r2','local'].includes(source.source)) throw new StudioError('缓存来源格式无效');
    for (const key of ['name','repo','filename','sha256']) if (source[key] !== undefined) text(source[key], 300);
    if(!modelRelative(source.name??source.filename)||source.filename!==undefined&&!modelRelative(source.filename))throw new StudioError('缓存名称和文件名必须是安全模型相对路径');
    if (source.trust_on_first_use !== undefined && typeof source.trust_on_first_use !== 'boolean') throw new StudioError('首次下载指纹选项必须为布尔值');
    if (source.sha256 !== undefined && source.sha256 !== '' && (typeof source.sha256 !== 'string' || !/^[a-fA-F0-9]{64}$/.test(source.sha256))) throw new StudioError('缓存模型 SHA256 无效');
    if (!source.sha256 && source.trust_on_first_use !== true) throw new StudioError('缓存模型需提供 SHA256，或明确启用首次下载指纹锁定');
    if(source.source==='hf'&&(typeof source.repo!=='string'||!/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(source.repo)))throw new StudioError('HF repo 必须为 owner/repository');
    if(source.source==='r2'&&typeof source.url!=='string')throw new StudioError('R2 来源需要下载地址');
    if (source.target !== undefined) {
      if (!modelRelative(source.target)) throw new StudioError('缓存模型目标路径无效');
      const parts = source.target.split('/');
      if (parts.length < 2 || !['loras','checkpoints','diffusion_models','unet','clip','text_encoders','vae','controlnet','upscale_models','embeddings'].includes(parts[0]) || parts.some(part => !part || part === '.' || part === '..')) throw new StudioError('缓存模型目标路径无效');
    }
    if (source.url !== undefined) safeEndpoint(source.url);
    if (source.size !== undefined && (!Number.isSafeInteger(source.size) || source.size < 1 || source.size > 500 * 1024 ** 3)) throw new StudioError('缓存文件大小无效'); return source;
  });
  if (typeof next.budgets.enabled !== 'boolean') throw new StudioError('预算开关无效');
  if(next.budgets.low_remaining_kaggle_hours>1e6)throw new StudioError('Kaggle 配额阈值无效');
  for (const key of ['daily_cu','session_cu','low_remaining_cu','low_remaining_kaggle_hours']) if (typeof next.budgets[key] !== 'number' || !Number.isFinite(next.budgets[key]) || next.budgets[key] < 0 || next.budgets[key] > 1e9) throw new StudioError('CU 预算无效');
  return next;
}
function cleanCollection(kind, value, previous = {}) {
  if (!object(value)) throw new StudioError('记录格式无效');
  const next = { ...previous }; const secret = {};
  const allowed = { conversations: ['title','messages','model','system_prompt'], cards: ['name','prompt','negative_prompt','reference_images','loras'], nodes: ['name','provider','instance_type','url','enabled','vram_gb','load','cost_per_hour','capabilities','max_concurrency','account_id','api_key','managed','accelerator','high_ram','auto_queue','min_vram_gb','dual_port','model_dataset','deploy_profile'], notifications: ['name','type','enabled','events','url','token','chat_id'] }[kind];
  if (Object.keys(value).some(key => ![...allowed,'id','created_at','updated_at','configured','key_configured','health','last_delivery','route_score','routed_load'].includes(key))) throw new StudioError('记录包含未支持字段');
  for (const key of allowed) if (value[key] !== undefined) next[key] = value[key];
  if (kind === 'conversations') {
    next.title = text(next.title || '新对话', 160); next.messages = messages(next.messages || []); next.model = text(next.model || '', 200); if (next.system_prompt !== undefined) text(next.system_prompt);
  }
  if (kind === 'cards') {
    next.name = text(next.name || '未命名角色', 120); next.prompt = text(next.prompt || ''); next.negative_prompt = text(next.negative_prompt || '');
    if (!Array.isArray(next.reference_images || []) || (next.reference_images || []).length > 6) throw new StudioError('角色参考图无效'); next.reference_images = (next.reference_images || []).map(item => validateAsset(item, { imageOnly: true }));
    if (!Array.isArray(next.loras || []) || (next.loras || []).length > 20) throw new StudioError('角色 LoRA 无效');
    next.loras = (next.loras || []).map(item => { if (!object(item) || typeof item.name !== 'string' || item.name.length > 240 || /(?:^|[\/\\])\.\.(?:[\/\\]|$)/.test(item.name) || typeof (item.strength ?? 1) !== 'number' || !Number.isFinite(item.strength ?? 1) || Math.abs(item.strength ?? 1) > 4) throw new StudioError('角色 LoRA 权重无效'); return { name: item.name, strength: item.strength ?? 1 }; });
  }
  if (kind === 'nodes') {
    next.name = text(next.name || '计算节点', 120); next.provider ||= 'external'; if (!['kaggle','colab','external',...NOTEBOOK_PROVIDERS].includes(next.provider)) throw new StudioError('节点平台无效');
    if (NOTEBOOK_PROVIDERS.includes(next.provider)) next.instance_type = notebookChannel(next.provider, next.instance_type).instance_type;
    else { if (value.instance_type) throw new StudioError('instance_type 仅支持 Notebook 渠道'); delete next.instance_type; }
    next.managed ??= false; if (typeof next.managed !== 'boolean' || next.managed && next.provider !== 'colab') throw new StudioError('托管节点仅支持 Colab');
    if (next.managed) { if (typeof next.account_id !== 'string' || !/^[A-Za-z0-9_-]{1,64}$/.test(next.account_id)) throw new StudioError('请选择托管节点的 Colab 账号'); next.accelerator ||= 'T4'; if (!['T4','V100','L4','G4','A100','H100'].includes(next.accelerator)) throw new StudioError('GPU 型号无效'); for (const key of ['high_ram','auto_queue','dual_port']) { next[key] ??= false; if (typeof next[key] !== 'boolean') throw new StudioError('托管节点开关无效'); } next.min_vram_gb ??= 0; if (typeof next.min_vram_gb !== 'number' || !Number.isFinite(next.min_vram_gb) || next.min_vram_gb < 0 || next.min_vram_gb > 2048) throw new StudioError('托管节点显存下限无效'); if (next.model_dataset !== undefined) { text(next.model_dataset, 160); if (next.model_dataset && next.model_dataset !== 'huggingface' && !/^[A-Za-z0-9_-]+\/[A-Za-z0-9_-]+$/.test(next.model_dataset)) throw new StudioError('模型数据集应为 owner/name'); if (!next.model_dataset) delete next.model_dataset; } }
    else if (next.model_dataset !== undefined) throw new StudioError('model_dataset 仅支持托管 Colab 节点');
    if (isDirectProvider(next.provider)) { if (next.url) next.url = safeEndpoint(next.url); else if (next.enabled !== false) throw new StudioError('请配置 Notebook 网关或外部节点地址'); } else delete next.url;
    if(['provider','instance_type','managed','url','account_id','api_key'].some(key=>next[key]!==previous[key]))delete next.health;
    next.enabled ??= true; next.capabilities = strings(next.capabilities || ['image']);
    if (next.deploy_profile !== undefined && !['hybrid','llm-only','image-lite','video'].includes(next.deploy_profile)) throw new StudioError('节点 deploy_profile 无效');
    if (typeof next.enabled !== 'boolean' || next.capabilities.some(item => !['image','video','llm'].includes(item))) throw new StudioError('节点能力无效');
    for (const key of ['vram_gb','load','cost_per_hour']) { next[key] ??= 0; if (typeof next[key] !== 'number' || !Number.isFinite(next[key]) || next[key] < 0 || next[key] > 10000) throw new StudioError('节点资源数值无效'); }
    next.max_concurrency ??= 1; if (!Number.isInteger(next.max_concurrency) || next.max_concurrency < 1 || next.max_concurrency > 8) throw new StudioError('节点并发数无效');
    if ('api_key' in next) { secret.api_key = text(next.api_key, 4096); delete next.api_key; }
  }
  if (kind === 'notifications') {
    next.name = text(next.name || '通知渠道', 120); next.type ||= 'webhook'; next.enabled ??= true;
    if (!['telegram','discord','bark','ntfy','feishu','dingtalk','webhook'].includes(next.type) || typeof next.enabled !== 'boolean') throw new StudioError('通知渠道类型无效');
    next.events = strings(next.events || ['queue_complete','queue_failed','gpu_ready','idle_shutdown','quota_low','budget_exceeded']);
    for (const key of ['url','token']) if (key in next) { secret[key] = text(next[key], 4096); delete next[key]; }
    if (secret.url) { const url = new URL(secret.url); safeEndpoint(url.origin); if (url.username || url.password || url.protocol !== 'https:') throw new StudioError('通知地址无效'); }
    if (next.chat_id !== undefined) { secret.chat_id = text(String(next.chat_id), 100); delete next.chat_id; }
  }
  return { item: publicValue(next), secret };
}
async function gpu(context, path, method = 'GET', body, nodeId = '') {
  const effectiveId = nodeId === 'primary' ? '' : nodeId;
  const node = effectiveId ? await getRecord(context.env, 'nodes', effectiveId) : null;
  if (effectiveId && !node) throw new StudioError('节点不存在', 404);
  return node ? nodeFetch(context, node, path, { method, body }) : gatewayFetch(context, path, { method, body });
}
async function gpuJson(context, path, method = 'GET', body, nodeId = '') {
  const response = await gpu(context, path, method, body, nodeId);
  if (!response.ok) { await response.body?.cancel(); throw new StudioError('GPU 操作失败，请检查引擎状态和模型配置', response.status >= 500 ? 502 : response.status); }
  try { return JSON.parse(new TextDecoder().decode(await readBytes(response, 2 * 1024 * 1024))); } catch { throw new StudioError('GPU 返回格式无效', 502); }
}
async function workflowForm(context, body, online = true) {
  const wf = text(body.wf || '', 60); const stored = await context.env.KOMA_DB.prepare('SELECT bundle FROM workflows WHERE name=?').bind(wf).first(); if (!stored) throw new StudioError('工作流不存在', 404);
  const bundle = parse(stored.bundle), graph = bundle.workflow || bundle;
  const prefs = await getRecord(context.env, 'workflow-form', wf) || {}; const values = body.values ?? prefs.values ?? {}; const locked = strings(body.locked ?? prefs.locked ?? []); const hidden = strings(body.hidden ?? prefs.hidden ?? []);
  if (!object(values) || Object.keys(values).length > 2000) throw new StudioError('工作流参数无效');
  const fields = [];
  for (const [nodeId, node] of Object.entries(graph)) for (const [input, value] of Object.entries(node.inputs || {})) {
    if (!['string','number','boolean'].includes(typeof value) || typeof value === 'string' && /%[^%]+%/.test(value)) continue; const key = nodeId + '.' + input;
    fields.push({ key, node_id: nodeId, input, label: input, group: node._meta?.title || node.class_type, type: typeof value, value: values[key] ?? value, locked: locked.includes(key), hidden: hidden.includes(key) });
  }
  const byKey = new Map(fields.map(field => [field.key, field]));
  for (const [key, value] of Object.entries(values)) { const field = byKey.get(key); if (!field || typeof value !== field.type || typeof value === 'number' && !Number.isFinite(value) || typeof value === 'string' && (value.length > 20000 || value.includes('\0'))) throw new StudioError('工作流输入类型或节点无效'); if (prefs.locked?.includes(key) && value !== (prefs.values?.[key] ?? graph[field.node_id].inputs[field.input])) throw new StudioError('该工作流输入已锁定', 409); }
  if ([...locked,...hidden].some(key => !byKey.has(key))) throw new StudioError('隐藏或锁定的节点不存在');
  const applied = structuredClone(bundle); const appliedGraph = applied.workflow || applied; for (const [key, value] of Object.entries(values)) { const field = byKey.get(key); appliedGraph[field.node_id].inputs[field.input] = value; }
  const groups = [...new Set(fields.map(field => field.group))].map(label => ({ label, fields: fields.filter(field => field.group === label) }));
  if (online && context.env.KOMA_RUNTIMES) {
    let runtime; try { runtime = await context.env.KOMA_RUNTIMES.getByName(context.provider).snapshot(context.provider); } catch {}
    if (runtime?.phase === 'ready') {
      const result = await gpuJson(context, '/workflow/form', 'POST', { wf, workflow_bundle: applied, values: Object.fromEntries(Object.entries(values).filter(([key]) => !locked.includes(key))), locked, hidden });
      const form = result.form || result; const liveFields = (form.groups || []).flatMap(group => (group.fields || []).map(field => ({ ...field, key: field.id, group: group.title || group.label, locked: locked.includes(field.id), hidden: hidden.includes(field.id) })));
      return { ...form, wf, fields: liveFields, values, locked, hidden, bundle: result.bundle || applied, verified: true };
    }
  }
  return { wf, fields, groups, values, locked, hidden, bundle: applied, verified: false, unverified: true };
}
function backupClean(value) {
  const cleaned = publicValue(value);
  if (Array.isArray(cleaned)) return cleaned.map(backupClean);
  if (!object(cleaned)) return cleaned;
  return Object.fromEntries(Object.entries(cleaned).map(([key, item]) => { if (typeof item === 'string' && /^https?:\/\//.test(item)) { try { const url = new URL(item); url.username = ''; url.password = ''; url.search = ''; url.hash = ''; return [key, url.href]; } catch {} } return [key, backupClean(item)]; }));
}
async function backupExport(context) {
  const records = (await context.env.KOMA_DB.prepare("SELECT kind,id,value,updated_at FROM studio_records WHERE kind IN ('settings','conversations','cards','nodes','notifications','workflow-form') ORDER BY kind,id").all()).results || [];
  const gallery = ((await context.env.KOMA_DB.prepare('SELECT * FROM gallery_images ORDER BY t').all()).results || []).map(row => ({ ...row, metadata: parse(row.metadata) }));
  const workflows = ((await context.env.KOMA_DB.prepare('SELECT * FROM workflows').all()).results || []).map(row => ({ ...row, bundle: parse(row.bundle) }));
  const artists = await context.env.KOMA_DB.prepare('SELECT revision,entries FROM artist_library WHERE id=1').first();
  const usage = (await context.env.KOMA_DB.prepare('SELECT * FROM usage_ledger ORDER BY timestamp DESC LIMIT 10001').all()).results || [];
  if(records.length>5000||gallery.length>10000||workflows.length>10000||usage.length>10000)throw new StudioError('备份记录超过支持上限，请先归档历史数据',413);
  return backupClean({ version: 1, exported_at: Date.now(), records: records.map(row => { const value = parse(row.value); if (row.kind === 'nodes') { delete value.url; value.enabled = false; value.configured = false; value.key_configured = false; delete value.health; } if (row.kind === 'notifications') { value.enabled = false; value.configured = false; } return { ...row, value }; }), gallery, workflows, artists: artists ? { revision: artists.revision, entries: parse(artists.entries, []) } : null, usage, projects: (await context.env.KOMA_DB.prepare('SELECT name,created_at FROM gallery_projects').all()).results || [], media_included: false });
}
async function backupImport(context, raw, { dryRun = false } = {}) {
  const snapshot = raw.snapshot || raw; if (!object(snapshot) || snapshot.version !== 1 || !Array.isArray(snapshot.records) || snapshot.records.length > 5000) throw new StudioError('备份版本或记录无效');
  for (const key of ['gallery','workflows','projects','usage']) if (snapshot[key] !== undefined && (!Array.isArray(snapshot[key]) || snapshot[key].length > 10000)) throw new StudioError('备份列表格式或数量无效');
  const statements = []; const env = context.env; const now = Date.now();
  for (const record of snapshot.records) {
    if (!object(record) || !['settings','conversations','cards','nodes','notifications','workflow-form'].includes(record.kind) || !validId(record.id) || !object(record.value)) throw new StudioError('备份记录无效');
    const clean = backupClean(record.value); delete clean.id; delete clean.updated_at; delete clean.configured;
    if (record.kind === 'nodes') { await assertNodeUnused(env,record.id); const previous = await getRecord(env, 'nodes', record.id); if (previous?.managed && env.KOMA_RUNTIMES) { const state = await (await runtimeForNode(context, previous)).publicSnapshot(previous.provider); if (!['off','error'].includes(state.phase) || state.control_pending || state.endpoint) throw new StudioError('请先停止目标托管节点再恢复备份', 409); } }
    if (['nodes','notifications'].includes(record.kind)) { clean.enabled = false; clean.configured = false; clean.key_configured = false; delete clean.url; delete clean.health; }
    const value = record.kind === 'settings' ? cleanSettings(clean, DEFAULT_SETTINGS) : COLLECTIONS.has(record.kind) ? cleanCollection(record.kind, clean).item : clean;
    if (['nodes','notifications'].includes(record.kind)) { value.enabled = false; value.configured = false; if (record.kind === 'nodes') value.key_configured = false; }
    statements.push(env.KOMA_DB.prepare('INSERT INTO studio_records(kind,id,value,updated_at) VALUES (?,?,?,?) ON CONFLICT(kind,id) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at').bind(record.kind, record.id, JSON.stringify(value), now));
  }
  for (const row of snapshot.workflows || []) { const bundle = normalizeWorkflow(row.bundle); if (typeof row.name !== 'string' || !/^[0-9A-Za-z_.\-\u4e00-\u9fff]{1,60}$/.test(row.name)) throw new StudioError('备份工作流名称无效'); statements.push(env.KOMA_DB.prepare('INSERT INTO workflows(name,bundle,workflow_hash,revision) VALUES (?,?,?,1) ON CONFLICT(name) DO UPDATE SET bundle=excluded.bundle,workflow_hash=excluded.workflow_hash,revision=workflows.revision+1').bind(row.name, JSON.stringify(bundle), await workflowHash(bundle))); }
  for (const row of snapshot.gallery || []) { if (!object(row)) throw new StudioError('备份作品记录无效'); validateAsset({ provider: row.provider, name: row.name }); if (await env.KOMA_DB.prepare('SELECT 1 FROM gallery_deleted WHERE provider=? AND name=?').bind(row.provider,row.name).first()) throw new StudioError('备份包含已删除作品，请使用新的部署恢复',409); const meta = metadata(object(row.metadata) ? row.metadata : parse(row.metadata)); const r2Key = imageKey(row.provider, row.name); statements.push(env.KOMA_DB.prepare('INSERT INTO gallery_images(provider,name,t,metadata,r2_key) SELECT ?,?,?,?,? WHERE NOT EXISTS(SELECT 1 FROM gallery_deleted WHERE provider=? AND name=?) ON CONFLICT(provider,name) DO UPDATE SET metadata=excluded.metadata').bind(row.provider, row.name, Number(row.t) || now, JSON.stringify(meta), r2Key,row.provider,row.name)); }
  for (const project of snapshot.projects || []) { const name = validateProjectName(typeof project === 'string' ? project : project.name); statements.push(env.KOMA_DB.prepare('INSERT OR IGNORE INTO gallery_projects(name,created_at) VALUES (?,?)').bind(name, now)); }
  if (snapshot.artists?.entries) statements.push(env.KOMA_DB.prepare('UPDATE artist_library SET entries=?,revision=revision+1 WHERE id=1').bind(JSON.stringify(artistEntries(snapshot.artists.entries))));
  for (const item of snapshot.usage || []) {
    if (!validId(item.id) || typeof item.account_id !== 'string' || !/^[A-Za-z0-9_.:@-]{1,100}$/.test(item.account_id) || !['image','video','llm','idle'].includes(item.mode) || !Number.isSafeInteger(item.timestamp) || item.timestamp < 0 || item.timestamp > now + 60000) throw new StudioError('备份用量记录无效');
    for (const key of ['remaining','burn_rate','consumed']) if (item[key] !== null && (typeof item[key] !== 'number' || !Number.isFinite(item[key]) || item[key] < 0 || item[key] > 1e9)) throw new StudioError('备份用量数值无效');
    statements.push(env.KOMA_DB.prepare('INSERT OR IGNORE INTO usage_ledger(id,account_id,mode,timestamp,remaining,burn_rate,consumed) VALUES (?,?,?,?,?,?,?)').bind(item.id,item.account_id,item.mode,item.timestamp,item.remaining,item.burn_rate,item.consumed));
  }
  if (statements.length > 10000) throw new StudioError('备份包含过多记录', 413); if (dryRun) return { ok: true, imported: statements.length }; if (statements.length) await env.KOMA_DB.batch(statements);
  for (const record of snapshot.records) if (['nodes','notifications'].includes(record.kind)) await env.KOMA_CONFIG.delete('studio-secret:v1:' + record.kind + ':' + record.id);
  return { ok: true, imported: statements.length, media_included: false, credentials_required: true };
}
async function chat(context, body, management) {
  if (await budgetBlocked(context.env)) throw new StudioError('CU 预算保护已暂停对话，请调整预算后重试',409);
  const input = messages(body.messages); if (!input.length) throw new StudioError('聊天消息不能为空');
  const stream = body.stream === true; if (body.stream !== undefined && typeof body.stream !== 'boolean') throw new StudioError('stream 应为布尔值');
  let conversation = null;
  if (management) {
    if (body.conversation_id) { conversation = await getRecord(context.env, 'conversations', body.conversation_id); if (!conversation) throw new StudioError('对话不存在', 404); }
    else conversation = { id: newId('chat'), title: messageText(input.find(item => item.role === 'user')?.content).slice(0, 60) || '[图片对话]' };
    conversation = await saveRecord(context.env, 'conversations', conversation.id, { ...conversation, messages: input, model: body.model || conversation.model || '' });
  }
  let nodeId = body.node_id || '';
  if (nodeId === 'primary') {
    nodeId = '';
  } else if (!nodeId && (await listRecords(context.env, 'nodes')).some(node => node.enabled !== false && node.capabilities?.includes('llm'))) {
    nodeId = (await selectNode(context, { ...(body.route_requirements || {}), needs_llm: true, mode: 'llm' })).id;
  }
  const upstreamBody = { messages: input, model: body.model || 'local-llm', stream };
  for (const key of ['temperature','top_p','max_tokens','stop','seed','frequency_penalty','presence_penalty','stream_options',
    'tools','tool_choice','parallel_tool_calls','response_format','reasoning_effort','chat_template_kwargs']) {
    if (body[key] !== undefined) upstreamBody[key] = body[key];
  }
  const response = await gpu(context, '/v1/chat/completions', 'POST', upstreamBody, nodeId);
  if (!response.ok) {
    const errText = await response.text().catch(() => '');
    const errDetail = parse(errText, null)?.error;
    const msg = typeof errDetail === 'string' ? errDetail : errDetail?.message || '';
    if (msg && (/mmproj|image input is not supported|视觉权重/i.test(msg))) throw new StudioError('当前加载的模型未挂载视觉权重（--mmproj），请在工作台 LLM 设置中配置 mmproj GGUF 文件后重启大模型', 400);
    throw new StudioError('LLM 尚未就绪或对话请求失败', response.status >= 500 ? 502 : response.status);
  }
  const persist = async content => { if (conversation) await saveRecord(context.env, 'conversations', conversation.id, { ...conversation, messages: [...input, { role: 'assistant', content }] }); };
  if (!stream) { const result = JSON.parse(new TextDecoder().decode(await readBytes(response, 2 * 1024 * 1024))); await persist(result.choices?.[0]?.message?.content || ''); return json(management ? { ...result, conversation_id: conversation.id } : result); }
  if (!response.headers.get('content-type')?.includes('text/event-stream') || !response.body) throw new StudioError('LLM 未返回有效 SSE 数据流', 502);
  const reader = response.body.getReader(); const decoder = new TextDecoder(); let pending = '', content = '', total = 0, cancelled = false;
  const relay = new ReadableStream({
    async pull(controller) {
      try {
        const { value, done } = await reader.read();
        if (done) { await persist(content); controller.close(); reader.releaseLock(); return; }
        total += value.byteLength; if (total > 8 * 1024 * 1024) throw new StudioError('聊天输出过长', 413);
        pending += decoder.decode(value, { stream: true }); const lines = pending.split('\n'); pending = lines.pop(); if (pending.length > 262144) throw new StudioError('SSE 数据无效', 502);
        for (const line of lines) if (line.startsWith('data:')) { const raw = line.slice(5).trim(); if (raw && raw !== '[DONE]') { const event = parse(raw, null); const part = event?.choices?.[0]?.delta?.content; if (typeof part === 'string') content += part; } }
        controller.enqueue(value);
      } catch (error) { if (!cancelled) { await reader.cancel().catch(() => {}); await persist(content).catch(() => {}); controller.error(error); } }
    },
    async cancel() { cancelled = true; await reader.cancel().catch(() => {}); await persist(content); },
  });
  return new Response(relay, { headers: { 'content-type': 'text/event-stream; charset=utf-8', 'cache-control': 'no-store, no-transform', 'x-accel-buffering': 'no', ...(conversation ? { 'x-koma-conversation-id': conversation.id } : {}) } });
}
export async function handleChatProtocol(context, path) {
  if (!['/v1/chat/completions','/chat/completions','/v1/models','/models'].includes(path)) return null;
  if (!context.auth?.session && !context.auth?.bearer) return json({ error: '请先登录' }, 401);
  try {
    if (path.endsWith('/models') && context.request.method === 'GET') {
      let models = []; try { const result = await gpuJson(context, '/v1/models'); models = Array.isArray(result.data) ? result.data : []; } catch {}
      const known = new Map(['moss-image','moss-image-anime'].map(id => [id, { id, object: 'model', created: 0, owned_by: 'openmoss' }]));
      for (const item of models) if (typeof item.id === 'string') known.set(item.id, item);
      const poolNodes = await listRecords(context.env, 'nodes').catch(() => []);
      for (const node of poolNodes) {
        if (node.enabled === false || !node.health?.online || node.health?.auth_status === 'rejected') continue;
        const caps = node.health?.capabilities || node.capabilities || [];
        const loaded = typeof node.health?.loaded_llm === 'string' ? node.health.loaded_llm : '';
        if (loaded && !known.has(loaded)) known.set(loaded, { id: loaded, object: 'model', created: 0, owned_by: 'koma-' + (node.provider || 'node') });
        if (caps.includes('llm') && !known.has('local-llm')) known.set('local-llm', { id: 'local-llm', object: 'model', created: 0, owned_by: 'koma-' + (node.provider || 'node') });
      }
      return json({ object: 'list', data: [...known.values()] });
    }
    if (!['/v1/chat/completions','/chat/completions'].includes(path) || context.request.method !== 'POST') return json({ error: 'Method not allowed' }, 405);
    return await chat(context, await boundedJson(context.request, MAX_CHAT_BODY_BYTES), false);
  } catch (error) { return json({ error: { message: error instanceof StudioError ? error.message : 'LLM 请求暂未完成', type: 'server_error', code: error.status || 502 } }, error.status || 502); }
}
export async function handleStudioApi(context, path) {
  if (path !== '/api/studio' && !path.startsWith('/api/studio/')) return null;
  const { request, env } = context; if (!(context.auth || await authenticate(request, env)).session) return json({ error: '请先登录' }, 401);
  if (!['GET','HEAD'].includes(request.method) && !sameOrigin(request)) return json({ error: '跨站请求已拒绝' }, 403);
  const subpath = path.slice('/api/studio'.length), url = new URL(request.url); const method = request.method;
  try {
    if (subpath === '/backup/archive' && method === 'POST') return json(await (await import('./studio-archive.js')).importArchive(context, (value, options) => backupImport(context, value, options)));
    const jsonLimit = (subpath === '/chat' || subpath === '/external/chat' || subpath === '/conversations' || subpath.startsWith('/conversations/') || subpath === '/backup') ? MAX_CHAT_BODY_BYTES : 2 * 1024 * 1024;
    const body = ['POST','PUT'].includes(method) ? await boundedJson(request, jsonLimit) : {};
    if (subpath === '/external' || subpath.startsWith('/external/')) return await externalApi(context, subpath, body);
    if (subpath.startsWith('/loras/')) return json(await handleCivitai(context, subpath, url.searchParams, body));
    if (subpath === '/settings') {
      if (method === 'GET') return json({ settings: await settingsFor(env) });
      if (method === 'PUT') { const previous=await settingsFor(env);const settings = cleanSettings(body.settings || body, previous); await saveRecord(env, 'settings', 'main', settings); if(JSON.stringify(settings.budgets)!==JSON.stringify(previous.budgets))await reconcileBudgetGuard(env,settings.budgets); return json({ ok: true, settings }); }
    }
    if (subpath === '/chat' && method === 'POST') return await chat(context, body, true);
    const cancelDownload = /^\/cache\/downloads\/([A-Za-z0-9_-]{1,80})\/cancel$/.exec(subpath);
    if (cancelDownload && method === 'POST') {
      const nodeId = body.node_id || url.searchParams.get('node_id') || '';
      return json(await gpuJson(context, `/cache/downloads/${cancelDownload[1]}/cancel`, 'POST', {}, nodeId));
    }
    if (/^\/(llm|cache)\/(status|config|start|stop|switch|fetch|cleanup|persist|persist-r2|restore-r2|r2|resolve-hf|download|downloads)$/.test(subpath)) {
      const [, section, action] = subpath.split('/'); const settings = await settingsFor(env); const nodeId = body.node_id || url.searchParams.get('node_id') || '';
      if (section === 'cache' && action === 'r2' && method === 'GET') return json({ ok: true, items: await listR2Models(context) });
      if ((action === 'status' || (section === 'cache' && action === 'downloads')) && method === 'GET') return json(await gpuJson(context, subpath, 'GET', undefined, nodeId));
      if (section === 'cache' && action === 'download' && method === 'POST') {
        const payload = Object.fromEntries(Object.entries(body).filter(([key]) => key !== 'node_id'));
        return json(await gpuJson(context, '/cache/download', 'POST', payload, nodeId));
      }
      if (section === 'cache' && action === 'resolve-hf' && method === 'POST') {
        const repo = String(body.repo || '').trim();
        if (!/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(repo)) throw new StudioError('HF repo 必须为 owner/repository');
        const host = String(body.source || '').trim().toLowerCase() === 'hf-mirror' ? 'hf-mirror.com' : 'huggingface.co';
        const res = await (context.fetcher || fetch)(`https://${host}/api/models/${repo}?blobs=true`, { headers: { 'user-agent': 'Koma-Studio/1.0' }, signal: AbortSignal.timeout(15000) });
        if (res.status === 404) throw new StudioError('未找到该 Hugging Face 模型仓库', 404);
        if (!res.ok) throw new StudioError('读取 Hugging Face 模型列表失败', 502);
        const data = await res.json();
        const files = (data.siblings || []).filter(item => item && modelRelative(item.rfilename)).map(item => ({ filename: item.rfilename, size: item.lfs?.size || item.size || null, sha256: /^[a-fA-F0-9]{64}$/.test(item.lfs?.sha256 || '') ? item.lfs.sha256 : '' })).sort((a, b) => a.filename.localeCompare(b.filename)).slice(0, 100);
        return json({ ok: true, repo, files });
      }
      if (action === 'config' && method === 'PUT') { const next = cleanSettings({ [section]: body[section] || Object.fromEntries(Object.entries(body).filter(([key]) => key !== 'node_id')) }, settings); await saveRecord(env, 'settings', 'main', next); return json(await gpuJson(context, subpath, 'POST', section === 'llm' ? llmGatewayPayload(next[section]) : next[section], nodeId)); }
      if (section === 'llm' && action === 'switch' && method === 'POST') {
        if (await budgetBlocked(env)) throw new StudioError('CU 预算保护已暂停操作，请调整预算后重试', 409);
        const payload = body.llm || Object.fromEntries(Object.entries(body).filter(([key]) => key !== 'node_id'));
        const next = cleanSettings({ llm: payload }, settings); await saveRecord(env, 'settings', 'main', next);
        const result = await gpuJson(context, '/llm/switch', 'POST', llmGatewayPayload(next.llm), nodeId);
        const resolvedSha = result?.config?.sha256 || result?.sha256;
        const resolvedMmprojSha = result?.config?.mmproj_sha256;
        const llmPatch = {};
        if (!next.llm.sha256 && typeof resolvedSha === 'string' && /^[a-fA-F0-9]{64}$/.test(resolvedSha)) {
          llmPatch.sha256 = resolvedSha.toLowerCase(); llmPatch.trust_on_first_use = false;
        }
        if (next.llm.mmproj_filename && !next.llm.mmproj_sha256 && typeof resolvedMmprojSha === 'string' && /^[a-fA-F0-9]{64}$/.test(resolvedMmprojSha)) {
          llmPatch.mmproj_sha256 = resolvedMmprojSha.toLowerCase(); llmPatch.mmproj_trust_on_first_use = false;
        }
        if (Object.keys(llmPatch).length) {
          await env.KOMA_DB.prepare("UPDATE studio_records SET value=json_patch(value,?),updated_at=? WHERE kind='settings' AND id='main' AND COALESCE(json_extract(value,'$.llm.source'),'hf')=? AND COALESCE(json_extract(value,'$.llm.repo'),'')=? AND COALESCE(json_extract(value,'$.llm.filename'),'')=? AND COALESCE(json_extract(value,'$.llm.url'),'')=?")
            .bind(JSON.stringify({ llm: llmPatch }), Date.now(), next.llm.source || 'hf', next.llm.repo || '', next.llm.filename || '', next.llm.url || '').run();
        }
        return json(result);
      }
      if (section === 'cache' && action === 'persist-r2' && method === 'POST') {
        const node = nodeId ? await getRecord(env, 'nodes', nodeId) : { provider: context.provider, id: '' };
        if (nodeId && !node) throw new StudioError('节点不存在', 404);
        return json(await persistModelToR2(context, node, body.name));
      }
      if (section === 'cache' && action === 'restore-r2' && method === 'POST') {
        const node = nodeId ? await getRecord(env, 'nodes', nodeId) : { provider: context.provider, id: '' };
        if (nodeId && !node) throw new StudioError('节点不存在', 404);
        return json(await restoreModelFromR2(context, node, { name: body.name, sha256: body.sha256, bytes: body.bytes, target: body.target }));
      }
      if (method === 'POST' && ['start','stop','fetch','cleanup','persist'].includes(action)) { if (action === 'start' || action === 'fetch') await gpuJson(context, '/' + section + '/config', 'POST', section === 'llm' ? llmGatewayPayload(settings[section]) : settings[section], nodeId); return json(await gpuJson(context, subpath, 'POST', Object.fromEntries(Object.entries(body).filter(([key]) => key !== 'node_id')), nodeId)); }
    }
    if (subpath === '/usage' && method === 'GET') return json(await usageSummary(env, url.searchParams.get('period') || 'day'));
    if (subpath === '/usage/sample' && method === 'POST') { if (Object.keys(body).some(key => !['mode','node_id'].includes(key))) throw new StudioError('用量必须由官方账户接口采样'); if (!env.KOMA_RUNTIMES) throw new StudioError('官方用量采样暂不可用', 503); const node=body.node_id?await getRecord(env,'nodes',body.node_id):null;if(body.node_id&&!node?.managed)throw new StudioError('请选择托管 Colab 节点');const stub = node?await runtimeForNode(context,node):env.KOMA_RUNTIMES.getByName(context.provider);const selectedProvider=node?.provider||context.provider; const sample = await stub.sampleUsage(selectedProvider, body.mode || 'idle'); return json({ ok: true, ...await recordUsage({...context,runtimeState:await stub.publicSnapshot(selectedProvider),requestPowerOff:()=>stub.power(selectedProvider,'off',context.origin,context.base)}, sample) }); }
    if (subpath === '/drive/models' && method === 'GET') {
      const { ColabOAuthError, getColabAccountCredentials, listColabAccounts, listDriveModels } = await import('./colab-oauth.js');
      const accountId = url.searchParams.get('account_id') || '';
      const vault = await listColabAccounts(env);
      let creds = null;
      try {
        creds = await getColabAccountCredentials(env, accountId);
      } catch (err) {
        if (err instanceof ColabOAuthError) throw new StudioError(err.message, err.status);
        throw err;
      }
      if (!creds) {
        return json({ ok: true, authorized: false, account_id: '', accounts: vault.accounts, items: [], summary: { total: 0, lora: 0, gguf: 0 } });
      }
      try {
        const result = await listDriveModels(creds, {
          query: url.searchParams.get('q') || '',
          category: url.searchParams.get('category') || '',
          fetcher: context.fetcher || fetch,
        });
        return json({ ...result, account_id: accountId || vault.active_id, accounts: vault.accounts });
      } catch (err) {
        if (err instanceof ColabOAuthError) throw new StudioError(err.message, err.status);
        throw err;
      }
    }
    if (subpath === '/drive/dispatch' && method === 'POST') {
      const { ColabOAuthError, classifyDriveModel, getColabAccountCredentials, refreshGoogleAccessToken } = await import('./colab-oauth.js');
      const rawId = text(body.file_id || '', 500).trim();
      const idMatch = /(?:\/file\/d\/|\/d\/|[?&]id=)([A-Za-z0-9_-]{10,160})/.exec(rawId);
      const fileId = idMatch ? idMatch[1] : rawId;
      if (!/^[A-Za-z0-9_-]{4,160}$/.test(fileId)) throw new StudioError('Google Drive 文件 ID 或链接无效', 400);
      const filename = text(body.filename || '', 240).trim();
      const info = classifyDriveModel(filename);
      if (!info) throw new StudioError('仅支持下发 .safetensors（LoRA）或 .gguf（模型）文件', 400);
      const targetDir = text(body.target_dir || info.default_target_dir, 40).trim();
      const nodeId = body.node_id || '';
      const mode = String(body.mode || 'oauth').trim().toLowerCase();
      if (mode === 'public_link') {
        return json(await gpuJson(context, '/cache/download', 'POST', {
          source: 'url',
          url: `https://drive.usercontent.google.com/download?id=${fileId}&export=download&confirm=t`,
          filename,
          target_dir: targetDir,
        }, nodeId));
      }
      let creds = null;
      try {
        creds = await getColabAccountCredentials(env, typeof body.account_id === 'string' ? body.account_id : '');
      } catch (err) {
        if (err instanceof ColabOAuthError) throw new StudioError(err.message, err.status);
        throw err;
      }
      if (!creds) throw new StudioError('请先完成 Google / Colab 网页授权', 409);
      let accessToken;
      try {
        accessToken = await refreshGoogleAccessToken(creds, { fetcher: context.fetcher || fetch });
      } catch (err) {
        if (err instanceof ColabOAuthError) throw new StudioError(err.message, err.status);
        throw err;
      }
      return json(await gpuJson(context, '/cache/download', 'POST', {
        source: 'gdrive',
        url: `https://www.googleapis.com/drive/v3/files/${fileId}?alt=media`,
        filename,
        target_dir: targetDir,
        token: accessToken,
      }, nodeId));
    }
    if (subpath === '/probe') {
      if (method === 'GET') return json(await probeAllNodes(context, { refresh: ['1', 'true', 'yes'].includes(url.searchParams.get('refresh') || '') }));
      if (method === 'POST') return json(await probeAllNodes(context, { refresh: true }));
      return json({ error: 'Method not allowed' }, 405);
    }
    if (subpath === '/nodes/route' && method === 'POST') return json({ item: await selectNode(context, body) });
    const nodeHealth = /^\/nodes\/([A-Za-z0-9_.-]+)\/health$/.exec(subpath); if (nodeHealth && ['POST','GET'].includes(method)) { const node = await getRecord(env, 'nodes', nodeHealth[1]); if (!node) throw new StudioError('节点不存在', 404); return json(await healthNode(context, node)); }
    const nodeLifecycle = /^\/nodes\/([A-Za-z0-9_.-]+)\/(power|status)$/.exec(subpath);
    if (nodeLifecycle) { const node = await getRecord(env, 'nodes', nodeLifecycle[1]); if (!node?.managed || node.provider !== 'colab') throw new StudioError('该节点不支持独立托管生命周期', 400); const runtime = await runtimeForNode(context, node); if (nodeLifecycle[2] === 'status' && method === 'GET') return json({ item: node, status: await runtime.publicSnapshot(node.provider) }); if (nodeLifecycle[2] === 'power' && method === 'POST') { if (!['on','off'].includes(body.action)) throw new StudioError('action 应为 on 或 off'); const result = await runtime.power(node.provider, body.action, context.origin, context.base); return json({ ...result, item: node, status: await runtime.publicSnapshot(node.provider) }); } }
    const testChannel = /^\/notifications\/([A-Za-z0-9_.-]+)\/test$/.exec(subpath); if ((testChannel || subpath === '/notifications/test') && method === 'POST') { const id = testChannel?.[1] || body.id; if (!await getRecord(env, 'notifications', id)) throw new StudioError('通知渠道不存在', 404); const results = await emitStudioEvent(context, 'test', { message: '通知连接测试' }, '', id); return json({ ok: results.some(item => item.ok), items: results }); }
    if (subpath === '/workflow-form' && ['GET','POST'].includes(method)) { const form = await workflowForm(context, method === 'GET' ? { wf: url.searchParams.get('wf') } : body); if (method === 'POST') await saveRecord(env, 'workflow-form', form.wf, { values: form.values, locked: form.locked, hidden: form.hidden }); return json({ ok: true, ...form }); }
    if (subpath === '/lineage' && method === 'GET') { const id = url.searchParams.get('id'); if (!/^(colab|kaggle):koma_\d{1,13}_[0-9a-f]{8}\.(png|mp4|webm)$/.test(id || '')) throw new StudioError('作品标识无效'); const rows = (await env.KOMA_DB.prepare('SELECT * FROM gallery_images ORDER BY t').all()).results || []; const items = rows.map(row => galleryItem(context, row)); const selected = new Set([id]); let changed = true; while (changed) { changed = false; for (const item of items) if (selected.has(item.id) && item.parent_id && !selected.has(item.parent_id) || item.parent_id && selected.has(item.parent_id) && !selected.has(item.id)) { selected.add(item.id); if (item.parent_id) selected.add(item.parent_id); changed = true; } } const related = items.filter(item => selected.has(item.id)); return json({ id, items: related, edges: related.filter(item => item.parent_id).map(item => ({ parent_id: item.parent_id, id: item.id, operation: item.operation || '' })) }); }
    if (subpath === '/backup' && method === 'GET') { const snapshot = await backupExport(context); return url.searchParams.get('format') === 'zip' ? (await import('./studio-archive.js')).exportArchive(context, snapshot) : json(snapshot); }
    if (subpath === '/backup' && method === 'POST') return json(await backupImport(context, body));
    const collection = /^\/(conversations|cards|nodes|notifications)(?:\/([A-Za-z0-9_.-]{1,100}))?$/.exec(subpath);
    if (collection) {
      const [, kind, id] = collection; if (method === 'GET') return id ? json({ item: await getRecord(env, kind, id) || (() => { throw new StudioError('记录不存在', 404); })() }) : json({ items: await listRecords(env, kind) });
      if (method === 'DELETE' && id) { const previous = await getRecord(env, kind, id); if (!previous) throw new StudioError('记录不存在', 404); if (kind === 'nodes') await assertNodeUnused(env,id); if (kind === 'nodes' && previous.managed) { const state = await (await runtimeForNode(context, previous)).publicSnapshot(previous.provider); if (!['off','error'].includes(state.phase) || state.control_pending || !state.confirmed && state.endpoint) throw new StudioError('请先关机并等待平台确认释放后再删除节点', 409); } await deleteRecord(env, kind, id); return json({ ok: true, deleted_id: id }); }
      if (method === 'POST' && !id || method === 'PUT' && id) { const recordId = id || (validId(body.id) ? body.id : newId(kind.slice(0, 4))); const previous = await getRecord(env, kind, recordId); if (id && !previous) throw new StudioError('记录不存在', 404); const cleaned = cleanCollection(kind, body.item || body, previous || {}); if (kind === 'nodes' && previous && ['provider','managed','url','account_id'].some(key => cleaned.item[key] !== previous[key])) await assertNodeUnused(env,recordId); if (kind === 'nodes' && previous?.managed) { const state = await (await runtimeForNode(context, previous)).publicSnapshot(previous.provider); if ((!['off','error'].includes(state.phase) || state.control_pending) && ['provider','managed','account_id','accelerator','high_ram','auto_queue','min_vram_gb','dual_port'].some(key => cleaned.item[key] !== previous[key])) throw new StudioError('节点运行期间不能变更账号或 GPU 绑定', 409); } if (kind === 'nodes' && cleaned.item.managed) await (await import('./colab-oauth.js')).getColabAccountCredentials(env, cleaned.item.account_id); if (Object.keys(cleaned.secret).length) await saveSecrets(env, kind, recordId, cleaned.secret); if (['nodes','notifications'].includes(kind)) { const saved = await loadSecrets(env, kind, recordId); cleaned.item.configured = kind === 'nodes' ? (isDirectProvider(cleaned.item.provider) ? Boolean(saved.api_key && cleaned.item.url) : Boolean(saved.api_key) || !cleaned.item.url) : cleaned.item.type === 'telegram' ? Boolean(saved.token && saved.chat_id) : Boolean(saved.url); if (kind === 'nodes') cleaned.item.key_configured = cleaned.item.configured; } return json({ ok: true, item: await saveRecord(env, kind, recordId, cleaned.item) }); }
    }
    return json({ error: 'Method not allowed' }, 405);
  } catch (error) { return json({ error: error instanceof StudioError || error.status ? error.message : 'Studio 操作暂未完成，请稍后重试' }, error.status || (error instanceof SyntaxError ? 400 : 503)); }
}
