import { loadCredentials } from './credentials.js';
import archive from '../../../panel/civitai_archive.json' with { type: 'json' };
import { readBytes } from './storage.js';
import { nodeTarget } from './studio-pool.js';
import { StudioError, object, parse, validId, listRecords, getRecord, saveRecord, deleteRecord } from './studio-store.js';
import { gatewayFetch, normalizeWorkflow, runtimeFor } from './workflows.js';

const LIBRARY = 'civitai-loras';
const SORTS = ['Highest Rated', 'Most Downloaded', 'Most Liked', 'Newest'];
const DOWNLOAD_HOSTS = ['civitai.com', 'r2.cloudflarestorage.com', 'redmallow.com'];
const MOSS_VARIANTS = { 3412961: 'Base', 3414043: 'Base', 3429014: 'SFT', 3429070: 'SFT', 3508328: 'Base', 3414383: 'Base' };
const positiveId = value => Number.isSafeInteger(value) && value > 0;
const validSize = value => positiveId(value) && value <= 500 * 1024 ** 3;
const validDigest = value => typeof value === 'string' && /^[a-f0-9]{64}$/i.test(value);
const text = (value, limit = 240) => typeof value === 'string' ? value.trim().slice(0, limit) : '';
const strings = value => Array.isArray(value) ? value.slice(0, 100).map(item => text(item)).filter(Boolean) : [];

function parseId(value) {
  if (typeof value === 'string' && /^[1-9]\d{0,15}$/.test(value)) value = Number(value);
  if (!positiveId(value)) throw new StudioError('Civitai 模型、版本或文件 ID 无效');
  return value;
}

function safeFilename(value) {
  if (typeof value !== 'string' || value !== value.trim() || value.length > 260 || /[:\u0000-\u001f]/.test(value)) return '';
  const name = value.replaceAll('\\', '/');
  return /\.safetensors$/i.test(name) && name.split('/').every(part => part && !part.startsWith('.')) ? name : '';
}

function httpsUrl(value, base) {
  if (typeof value !== 'string' || !value || value.length > 8192 || /[\s\u0000-\u001f\u007f\\]/.test(value)) return null;
  let url;
  try { url = new URL(value, base); } catch { return null; }
  if (url.protocol !== 'https:' || url.username || url.password || url.port || url.hash) return null;
  // Only a download redirect may carry B2's single, opaque file signature.
  let allowB2Signature = base && value.startsWith('https://b2.civitai.com/file/') && url.hostname === 'b2.civitai.com' &&
    url.pathname.startsWith('/file/') && url.pathname.toLowerCase().endsWith('.safetensors');
  for (const [key, field] of url.searchParams) {
    if (allowB2Signature && key === 'Authorization' && /^[A-Za-z0-9._~-]{64,512}$/.test(field)) {
      allowB2Signature = false;
      continue;
    }
    if (/^(?:token|key|api[_-]?key|authorization|access_token)$/i.test(key)) return null;
  }
  return url;
}

function containsCredential(raw, url, token) {
  if (!token) return false;
  try {
    return [raw, url.href].some(value => value.includes(token) || decodeURIComponent(value).includes(token)) ||
      [...url.searchParams.values()].some(value => value.includes(token));
  } catch { return true; }
}

function preview(images) {
  for (const image of Array.isArray(images) ? images : []) {
    if (image?.type !== 'image' || ![0, 1].includes(image.nsfwLevel) || ![undefined, null, false, 'None'].includes(image.nsfw)) continue;
    const url = httpsUrl(image.url);
    if (url?.hostname === 'image.civitai.com') return url.origin + url.pathname;
  }
  return '';
}

function modelFile(file) {
  const name = safeFilename(file?.name);
  const size = typeof file?.sizeKB === 'number' ? Math.round(file.sizeKB * 1024) : 0;
  const sha256 = file?.hashes?.SHA256;
  if (!name || !positiveId(file.id) || !validSize(size) || !validDigest(sha256) || file.type !== 'Model' ||
      file.metadata?.format !== 'SafeTensor' || file.pickleScanResult !== 'Success' || file.virusScanResult !== 'Success') return null;
  return { fileId: file.id, name, size, sha256: sha256.toLowerCase(), primary: file.primary === true };
}

function versionCard(model, version) {
  const modelId = model?.id ?? version?.modelId;
  if (!positiveId(modelId) || !positiveId(version?.id) || (version.modelId != null && version.modelId !== modelId) ||
      model?.type !== 'LORA' || model.nsfw !== false || version.nsfw || ['Archived', 'TakenDown'].includes(model.mode) ||
      (model.status != null && model.status !== 'Published') || (model.availability != null && model.availability !== 'Public') ||
      (version.availability != null && version.availability !== 'Public') || (version.usageControl != null && version.usageControl !== 'Download') ||
      (version.status != null ? version.status !== 'Published' : !(Date.parse(version.publishedAt) <= Date.now()))) return null;
  const files = Array.isArray(version.files) ? version.files.map(modelFile).filter(Boolean) : [];
  if (!files.length) return null;
  const downloads = version.stats?.downloadCount ?? model.stats?.downloadCount;
  return {
    modelId, versionId: version.id, name: text(model.name), version: text(version.name), baseModel: text(version.baseModel),
    creator: text(model.creator?.username), tags: strings(model.tags), trainedWords: strings(version.trainedWords),
    preview: preview(version.images), downloads: positiveId(downloads) ? downloads : 0, files,
  };
}

async function upstream(context, url, token = '') {
  let response;
  try {
    response = await (context.fetcher || fetch)(url, {
      method: 'GET', redirect: 'manual', signal: AbortSignal.timeout(15000),
      headers: { 'user-agent': 'Koma-Studio/1.0', ...(token ? { authorization: 'Bearer ' + token } : {}) },
    });
  } catch { throw new StudioError('Civitai 暂时无法访问，请稍后重试', 502); }
  if (response.status >= 400) {
    await response.body?.cancel();
    if (response.status === 401) throw new StudioError('请在工作流页配置或更新 Civitai API Token', 403);
    if (response.status === 403) throw new StudioError('Civitai 拒绝访问，请核对下载权限', 403);
    if (response.status === 404) throw new StudioError('Civitai 模型或版本已失效', 404);
    if (response.status === 429) throw new StudioError('Civitai 请求过于频繁，请稍后重试', 429);
    throw new StudioError('Civitai 请求失败，请稍后重试', 502);
  }
  return response;
}

async function metadata(context, path) {
  const response = await upstream(context, 'https://civitai.com/api/v1/' + path);
  if (!response.ok) { await response.body?.cancel(); throw new StudioError('Civitai 目录返回意外跳转', 502); }
  try {
    const data = JSON.parse(new TextDecoder().decode(await readBytes(response, 8 * 1024 ** 2)));
    if (object(data)) return data;
  } catch {}
  throw new StudioError('Civitai 返回的目录数据无效', 502);
}

async function getVersion(context, versionId) {
  const version = await metadata(context, 'model-versions/' + versionId);
  const item = version.id === versionId && versionCard(version.model, version);
  if (!item) throw new StudioError('该版本未公开或没有通过扫描的 LoRA 文件', 409);
  return { item, version };
}

async function search(context, params) {
  const modelId = params.get('modelId') ? parseId(params.get('modelId')) : null;
  if (params.get('versionId')) {
    const { item } = await getVersion(context, parseId(params.get('versionId')));
    if (modelId && item.modelId !== modelId) throw new StudioError('模型与版本不匹配', 409);
    return { items: [item], nextCursor: '' };
  }
  const query = new URLSearchParams({ types: 'LORA', nsfw: 'false', limit: '12' });
  for (const key of ['query', 'baseModels', 'tag', 'username', 'sort', 'cursor']) {
    const value = params.get(key)?.trim();
    if (!value) continue;
    if (value.length > (key === 'cursor' ? 1024 : 200) || /[\u0000-\u001f]/.test(value) || (key === 'sort' && !SORTS.includes(value))) throw new StudioError('Civitai 搜索参数无效');
    query.set(key, value);
  }
  const ids = params.get('ids') ? params.get('ids').split(',') : [];
  if (ids.length > 12) throw new StudioError('每次最多查询 12 个模型');
  const requested = ids.map(parseId);
  if (requested.length) query.set('ids', requested.join(','));
  const result = modelId ? { items: [await metadata(context, 'models/' + modelId)] } : await metadata(context, 'models?' + query);
  if (!Array.isArray(result.items)) throw new StudioError('Civitai 返回的模型列表无效', 502);
  const items = [];
  for (const model of result.items) {
    if (!positiveId(model?.id) || (modelId && model.id !== modelId) || (requested.length && !requested.includes(model.id))) continue;
    for (const version of Array.isArray(model.modelVersions) ? model.modelVersions : []) {
      const item = versionCard(model, version);
      if (item && (!query.has('baseModels') || item.baseModel === query.get('baseModels'))) items.push(item);
    }
  }
  const cursor = result.metadata?.nextCursor;
  return { items, nextCursor: typeof cursor === 'string' || Number.isSafeInteger(cursor) ? String(cursor).slice(0, 1024) : '' };
}

async function downloadUrl(context, file, versionId) {
  const source = httpsUrl(file?.downloadUrl);
  if (!source || !['civitai.com', 'www.civitai.com'].includes(source.hostname) || source.pathname.replace(/\/$/, '') !== '/api/download/models/' + versionId) throw new StudioError('Civitai 文件下载地址无效', 409);
  const token = (await loadCredentials(context.env)).civitai;
  if (containsCredential(file.downloadUrl, source, token)) throw new StudioError('Civitai 文件下载地址无效', 409);
  const response = await upstream(context, source.href, token);
  await response.body?.cancel();
  if ([301, 302, 303, 307, 308].includes(response.status)) {
    const location = response.headers.get('location');
    const target = httpsUrl(location, source);
    if (!target || !DOWNLOAD_HOSTS.some(host => target.hostname === host || target.hostname.endsWith('.' + host)) ||
        containsCredential(location, target, token)) throw new StudioError('Civitai 返回的下载跳转无效', 502);
    return target.href;
  }
  if (!token && [200, 206].includes(response.status) && !/text\/|json|xml/i.test(response.headers.get('content-type') || '')) return source.href;
  throw new StudioError('Civitai 未提供可供节点使用的临时下载地址', 409);
}

async function workflowInputs(env, body, expectedHash) {
  const supplied = body.workflow_values === undefined ? {} : body.workflow_values;
  if (!object(supplied) || Object.keys(supplied).length > 2000) throw new StudioError('工作流参数无效');
  if (body.wf == null || body.wf === '') {
    if (expectedHash !== undefined && expectedHash !== '') throw new StudioError('LoRA 所用工作流已切换，请重新核验', 409);
    if (Object.keys(supplied).length) throw new StudioError('内置流程不支持工作流参数');
    return {};
  }
  if (!validId(body.wf) || body.wf.length > 60) throw new StudioError('工作流名称无效');
  const stored = await env.KOMA_DB.prepare('SELECT bundle,workflow_hash FROM workflows WHERE name=?').bind(body.wf).first();
  if (!stored) throw new StudioError('工作流不存在', 404);
  if (expectedHash !== undefined && expectedHash !== stored.workflow_hash) throw new StudioError('LoRA 所用工作流已改变，请重新核验', 409);
  const bundle = parse(stored.bundle);
  const workflow = normalizeWorkflow(bundle.workflow || bundle);
  const saved = await getRecord(env, 'workflow-form', body.wf);
  const locked = saved?.locked || [];
  if (locked.length) {
    workflow.locked_values = Object.fromEntries(locked.map(key => {
      const split = key.lastIndexOf('.');
      const original = workflow.workflow[key.slice(0, split)]?.inputs?.[key.slice(split + 1)];
      const expected = saved.values?.[key] ?? original;
      if (!['string', 'number', 'boolean'].includes(typeof original) || typeof expected !== typeof original) throw new StudioError('锁定的工作流输入已失效', 409);
      if (Object.hasOwn(supplied, key) && supplied[key] !== expected) throw new StudioError('该工作流输入已锁定', 409);
      return [key, expected];
    }));
  }
  const values = { ...saved?.values, ...supplied };
  if (!Object.keys(values).length) return { workflow };
  return { workflow, workflow_values: values };
}

async function loraNode(env, nodeId) {
  if (!validId(nodeId)) throw new StudioError('请指定目标节点');
  if (nodeId === 'primary') return null;
  const node = await getRecord(env, 'nodes', nodeId);
  if (!node) throw new StudioError('节点不存在', 404);
  if (node.enabled === false || !node.capabilities?.includes('image')) throw new StudioError('节点已停用或不支持生图', 409);
  return node;
}

async function targetRuntime(context, nodeId) {
  const node = await loraNode(context.env, nodeId);
  return node ? nodeTarget(context, node) : context.runtime || runtimeFor(context);
}

export async function freezeLoraSnapshot(env, snapshot) {
  if (!object(snapshot.lora_context) || snapshot.route_requirements?.mode !== 'image') throw new StudioError('请提供 LoRA 核验记录及指定生图节点');
  if (Object.hasOwn(snapshot, '_locked_values') || Object.hasOwn(snapshot, 'workflow_bundle')) throw new StudioError('工作流和锁定值由服务端冻结');
  await loraNode(env, snapshot.route_requirements.node_id);
  const { workflow_hash = '' } = snapshot.lora_context;
  const inputs = await workflowInputs(env, snapshot, workflow_hash);
  if (inputs.workflow) snapshot.workflow_bundle = inputs.workflow;
  if (inputs.workflow_values) snapshot.workflow_values = inputs.workflow_values;
}

async function gpu(context, runtime, path, body) {
  const response = await gatewayFetch(context, path, { method: 'POST', runtime, body });
  if (!response.ok) {
    await response.body?.cancel();
    if (response.status === 404 && path === '/loras/check') throw new StudioError('请更新目标节点的 GPU 网关以支持 LoRA 核验', 409);
    throw new StudioError('目标节点操作失败，请检查网关和工作流配置', [400, 409, 422].includes(response.status) ? response.status : 502);
  }
  try { return JSON.parse(new TextDecoder().decode(await readBytes(response, 256 * 1024))); }
  catch { throw new StudioError('目标节点返回格式无效', 502); }
}

function checkFiles(files) {
  if (!Array.isArray(files) || files.length > 16) throw new StudioError('每次最多核验 16 个 LoRA 文件');
  return files.map(file => {
    const filename = safeFilename(file?.filename);
    if (!filename || !validSize(file.size) || !validDigest(file.sha256) || Object.keys(file).length !== 3) throw new StudioError('请提供有效的 LoRA 文件名、字节数和 SHA256');
    return { filename, size: file.size, sha256: file.sha256.toLowerCase() };
  });
}

async function check(context, runtime, body, files) {
  const { steps } = body;
  if (steps !== undefined && (!Number.isInteger(steps) || steps < 1 || steps > 50)) throw new StudioError('步数须为 1 到 50 的整数');
  const report = await gpu(context, runtime, '/loras/check', { files, steps, ...await workflowInputs(context.env, body) });
  if (report?.ok !== true || !text(report.instance) || typeof report.base_name !== 'string' || !Array.isArray(report.items) ||
      typeof report.can_append !== 'boolean' || !Number.isSafeInteger(report.free_bytes) || report.free_bytes < 0 ||
      (report.workflow_hash !== undefined && typeof report.workflow_hash !== 'string')) throw new StudioError('节点未提供完整 LoRA 核验结果', 502);
  const items = files.map(({ sha256 }) => {
    const item = report.items.find(entry => entry?.sha256 === sha256);
    const name = safeFilename(item?.lora_name);
    if (typeof item?.available !== 'boolean' || (item.available && !name)) throw new StudioError('节点文件核验结果无效', 502);
    return { sha256, available: item.available, lora_name: item.available ? name : '' };
  });
  return {
    ok: true, instance: report.instance, base_name: report.base_name,
    active_loras: Array.isArray(report.active_loras) ? report.active_loras.filter(name => typeof name === 'string') : [],
    workflow_hash: report.workflow_hash || '', can_append: report.can_append, can_clip: report.can_clip === true,
    workflow_ready: report.workflow_ready === true, workflow_reason: text(report.workflow_reason),
    reason: text(report.reason), free_bytes: report.free_bytes, items,
  };
}

function checkMossCompatibility(baseName, item) {
  const filename = baseName.split(/[/\\]/).pop();
  if (!/moss/i.test(filename)) return;
  if (item.baseModel && !/^(other|moss image)$/i.test(item.baseModel)) throw new StudioError('该 LoRA 与 MOSS Image 底模不兼容', 409);
  const current = /sft|pornmastermoss/i.test(filename) ? 'SFT' : /base/i.test(filename) ? 'Base' : '';
  const base = /(?:^|[^a-z0-9]|moss)base(?=$|[^a-z0-9])/i.test(item.version);
  const sft = /(?:^|[^a-z0-9]|moss)sft(?=$|[^a-z0-9])/i.test(item.version);
  const expected = MOSS_VARIANTS[item.versionId] || (/^moss image$/i.test(item.baseModel) && base !== sft ? (base ? 'Base' : 'SFT') : '');
  if (current && expected && current !== expected) throw new StudioError(`该 LoRA 适用于 MOSS ${expected}，当前底模为 ${current}`, 409);
}

async function install(context, body) {
  if (body.source !== undefined && !['civitai', 'hf-mirror'].includes(body.source)) throw new StudioError('不支持的 LoRA 下载来源');
  const versionId = parseId(body.versionId), fileId = parseId(body.fileId);
  if (!validId(body.node_id) || !text(body.instance) || !text(body.base_name) || !validDigest(body.sha256)) throw new StudioError('请先在目标节点核验底模与 LoRA');
  const { item, version } = await getVersion(context, versionId);
  const file = item.files.find(entry => entry.fileId === fileId);
  if (!file || file.sha256 !== body.sha256.toLowerCase()) throw new StudioError('文件版本或 SHA256 已变更，请刷新后重试', 409);
  const filename = `civ_${versionId}_${fileId}_${file.sha256.slice(0, 12)}.safetensors`;
  const runtime = await targetRuntime(context, body.node_id);
  const report = await check(context, runtime, body, [{ filename, size: file.size, sha256: file.sha256 }]);
  if (report.instance !== body.instance || report.base_name !== body.base_name || (Object.hasOwn(body, 'workflow_hash') && body.workflow_hash !== report.workflow_hash)) throw new StudioError('目标节点或工作流已切换，请重新核验', 409);
  if (!report.can_append) throw new StudioError(report.reason || '工作流无法追加 LoRA', 409);
  if (!report.workflow_ready) throw new StudioError(report.workflow_reason || '工作流依赖尚未核实，请更新 GPU 网关', 409);
  checkMossCompatibility(report.base_name, item);
  if (report.items[0].available) return { lora_name: report.items[0].lora_name };
  if (report.free_bytes < file.size) throw new StudioError('目标节点剩余空间不足', 409);
  let url;
  if (body.source === 'hf-mirror') {
    const mirror = archive[versionId];
    if (!safeFilename(mirror?.path) || ['fileId', 'size', 'sha256'].some(key => mirror[key] !== file[key])) throw new StudioError('该文件没有与官方摘要一致的公开归档', 409);
    url = 'https://hf-mirror.com/mossloras/moss-image-lora-archive/resolve/main/' + mirror.path;
  } else {
    const source = version.files.find(entry => entry?.id === fileId && modelFile(entry)?.sha256 === file.sha256);
    url = await downloadUrl(context, source, versionId);
  }
  const result = await gpu(context, runtime, '/cache/download', { source: 'url', url, target_dir: 'loras', filename, sha256: file.sha256 });
  const id = result?.task?.id;
  if (typeof id !== 'string' || !/^[A-Za-z0-9_-]{1,80}$/.test(id)) throw new StudioError('节点未返回有效下载任务', 502);
  return { task: { id, filename } };
}

export async function handleCivitai(context, path, params, body) {
  const { env, request: { method } } = context;
  if (method === 'GET' && path === '/loras/search') return search(context, params);
  if (method === 'GET' && path === '/loras/library') {
    const [records, credentials] = await Promise.all([listRecords(env, LIBRARY), loadCredentials(env)]);
    return { items: records.map(({ id, updated_at, ...item }) => item), configured: Boolean(credentials.civitai) };
  }
  const favorite = /^\/loras\/library\/(\d+)$/.exec(path);
  if (method === 'PUT' && favorite) {
    const id = parseId(favorite[1]);
    if (typeof body.saved !== 'boolean' || Object.keys(body).length !== 1) throw new StudioError('请指定收藏状态');
    if (!body.saved) { await deleteRecord(env, LIBRARY, String(id)); return { ok: true }; }
    const { item } = await getVersion(context, id);
    await saveRecord(env, LIBRARY, String(id), item);
    return { item };
  }
  if (method === 'POST' && ['/loras/check', '/loras/install'].includes(path)) {
    const fields = path === '/loras/check' ? ['files'] : ['versionId', 'fileId', 'sha256', 'instance', 'base_name', 'workflow_hash', 'source'];
    const allowed = ['node_id', 'wf', 'workflow_values', 'steps', ...fields];
    if (Object.keys(body).some(key => !allowed.includes(key))) throw new StudioError('LoRA 请求包含不支持的字段');
    if (path === '/loras/install') return install(context, body);
    const files = checkFiles(body.files);
    return check(context, await targetRuntime(context, body.node_id), body, files);
  }
  throw new StudioError('请求方式或 LoRA 路径无效', 405);
}
