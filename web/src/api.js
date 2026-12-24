/**
 * Unified API Client for both Python Server (FastAPI) and Standalone Cloudflare Workers.
 * Uses relative paths resolved against <base href="__BASE__/"> and reads #koma-edge-config.
 */
import { inspectVideoFile, isVideoMedia, videoFileMime } from './mediaUtils.js';

export function readEdgeConfig() {
  if (typeof document === 'undefined') return {};
  try {
    return JSON.parse(document.getElementById('koma-edge-config')?.textContent || '{}');
  } catch {
    return {};
  }
}

export function extractErrorMessage(value, fallback = '请求失败') {
  if (typeof window !== 'undefined' && window.KomaRuntimeStatus?.errorMessage) {
    const msg = window.KomaRuntimeStatus.errorMessage(value);
    if (msg) return msg;
  }
  if (!value) return fallback;
  if (typeof value === 'string') return value;
  if (typeof value === 'object') {
    return value.message || value.detail || value.error || fallback;
  }
  return fallback;
}

export async function apiRequest(path, options = {}) {
  const { json, headers, timeoutMs = 30000, ...rest } = options;
  const reqHeaders = new Headers(headers || {});
  let body = rest.body;
  if (json !== undefined) {
    reqHeaders.set('content-type', 'application/json');
    body = JSON.stringify(json);
  }
  const signal = rest.signal || (timeoutMs > 0 ? AbortSignal.timeout(timeoutMs) : undefined);
  const response = await fetch(path, {
    credentials: 'same-origin',
    cache: 'no-store',
    ...rest,
    headers: reqHeaders,
    body,
    signal,
  });
  if (response.status === 401) {
    if (typeof window !== 'undefined') window.location.assign('login');
    throw new Error('登录已失效，请重新登录');
  }
  const contentType = response.headers.get('content-type') || '';
  let data = null;
  if (contentType.includes('application/json')) {
    try {
      data = await response.json();
    } catch {
      data = null;
    }
  } else {
    const text = await response.text();
    try {
      data = JSON.parse(text);
    } catch {
      data = { raw: text };
    }
  }
  if (!response.ok || data?.error) {
    const message = extractErrorMessage(data?.error ?? data?.detail ?? data, `HTTP ${response.status}`);
    const err = new Error(message);
    err.status = response.status;
    err.data = data;
    throw err;
  }
  return data;
}

function resolveProviderBasePrefix(provider, edgeConfig) {
  const bases = edgeConfig?.providerBases;
  if (bases && typeof bases[provider] === 'string' && bases[provider].startsWith('/')) {
    return `${bases[provider].replace(/\/$/, '')}/`;
  }
  return '';
}

export function resolveGalleryImageUrl(item, statusProvider = 'kaggle', edgeConfig = readEdgeConfig()) {
  if (!item) return '';
  if (globalThis.KOMA_DEMO_MODE && globalThis.KOMA_DEMO_IMAGE) return isVideoMedia(item) ? globalThis.KOMA_DEMO_VIDEO || '' : globalThis.KOMA_DEMO_IMAGE(item.name);
  if (item.url && /^(files\/|\/|https?:\/\/)/.test(item.url)) return item.url;
  const provider = item.provider || statusProvider || 'kaggle';
  const name = item.name;
  if (!name) return '';
  const prefix = resolveProviderBasePrefix(provider, edgeConfig);
  return `${prefix}files/${encodeURIComponent(name)}`;
}

export function resolveGalleryThumbUrl(item, statusProvider = 'kaggle', edgeConfig = readEdgeConfig()) {
  if (!item) return '';
  if (globalThis.KOMA_DEMO_MODE && globalThis.KOMA_DEMO_IMAGE) return globalThis.KOMA_DEMO_IMAGE(item.poster_name || item.name);
  if (isVideoMedia(item)) {
    // The gallery knows the mounted provider path and can serve a fallback
    // poster even when the generated clip has no separate PNG record.
    const suffix = '/api/gallery/' + encodeURIComponent(item.provider || statusProvider) + '/' + encodeURIComponent(item.name) + '/thumbnail';
    for (const path of [item.poster_url, item.thumbnail_url]) {
      if (typeof path === 'string' && /^\/(?!\/)[^\\\s?#]*$/.test(path) && path.endsWith(suffix)) return path;
    }
    if (!/^koma_\d{1,13}_[0-9a-f]{8}\.png$/i.test(item.poster_name || '')) return '';
    return resolveGalleryThumbUrl({ ...item, name: item.poster_name, media_type: 'image', mime_type: 'image/png' }, statusProvider, edgeConfig);
  }
  const name = item.name;
  if (!name) return resolveGalleryImageUrl(item, statusProvider, edgeConfig);
  const provider = item.provider || statusProvider || 'kaggle';
  const prefix = resolveProviderBasePrefix(provider, edgeConfig);
  return `${prefix}api/gallery/${encodeURIComponent(provider)}/${encodeURIComponent(name)}/thumbnail`;
}

export function resolveGalleryPreviewUrl(item, statusProvider = 'kaggle', edgeConfig = readEdgeConfig()) {
  if (!item) return '';
  if (globalThis.KOMA_DEMO_MODE && globalThis.KOMA_DEMO_IMAGE) return resolveGalleryImageUrl(item, statusProvider, edgeConfig);
  if (isVideoMedia(item)) return resolveGalleryImageUrl(item, statusProvider, edgeConfig);
  const name = item.name;
  if (!name) return resolveGalleryImageUrl(item, statusProvider, edgeConfig);
  const provider = item.provider || statusProvider || 'kaggle';
  const prefix = resolveProviderBasePrefix(provider, edgeConfig);
  return `${prefix}api/gallery/${encodeURIComponent(provider)}/${encodeURIComponent(name)}/preview`;
}

export function resolveGalleryDeleteUrl(item, statusProvider = 'kaggle', edgeConfig = readEdgeConfig()) {
  const provider = item.provider || statusProvider || 'kaggle';
  const name = item.name;
  if (!name) return null;
  const prefix = resolveProviderBasePrefix(provider, edgeConfig);
  return `${prefix}api/gallery/${encodeURIComponent(provider)}/${encodeURIComponent(name)}`;
}

export function extractFilenameFromUrl(url) {
  if (!url) return null;
  try {
    const parsed = new URL(url, typeof document !== 'undefined' ? document.baseURI : 'http://localhost/');
    const seg = parsed.pathname.split('/').filter(Boolean).pop() || '';
    const decoded = decodeURIComponent(seg);
    return /^koma_\d{1,13}_[0-9a-f]{8}\.(png|mp4|webm)$/i.test(decoded) ? decoded : null;
  } catch {
    return null;
  }
}

export async function generateWithProgress(payload, { signal, onProgress, onHeartbeat } = {}) {
  if (typeof window !== 'undefined' && window.KomaProgress?.generate) {
    const res = await window.KomaProgress.generate(payload, { signal, onProgress, onHeartbeat });
    return res.j;
  }
  const data = await apiRequest('api/generate', {
    method: 'POST',
    json: payload,
    signal,
    timeoutMs: 0,
  });
  return data;
}

export const StudioApi = {
  getPreferences: () => apiRequest('api/settings'),
  savePreferences: settings => apiRequest('api/settings', { method: 'PUT', json: { settings } }),
  applyCacheConfig: payload => apiRequest('api/studio/cache/config', { method: 'PUT', json: payload }),
  getWorkflowCredentials: () => apiRequest('api/workflows/credentials'),
  getStudioSettings: () => apiRequest('api/studio/settings'),
  getExternal: () => apiRequest('api/studio/external'),
  saveExternal: (kind, config) => apiRequest(`api/studio/external/${kind}`, config ? { method: 'PUT', json: config } : { method: 'DELETE' }),
  saveStudioSettings: data => apiRequest('api/studio/settings', { method:'PUT', json:data }),
  listConversations: () => apiRequest('api/studio/conversations'),
  createConversation: data => apiRequest('api/studio/conversations', { method:'POST', json:data }),
  getConversation: id => apiRequest('api/studio/conversations/'+encodeURIComponent(id)),
  saveConversation: (id,data) => apiRequest('api/studio/conversations/'+encodeURIComponent(id), { method:'PUT', json:data }),
  deleteConversation: id => apiRequest('api/studio/conversations/'+encodeURIComponent(id), { method:'DELETE' }),
  getUsage: period => apiRequest('api/studio/usage?period='+encodeURIComponent(period || 'week')),
  sampleUsage: data => apiRequest('api/studio/usage/sample', { method:'POST', json:data || {} }),
  listStudioItems: kind => apiRequest('api/studio/'+kind),
  createStudioItem: (kind,data) => apiRequest('api/studio/'+kind, { method:'POST', json:data }),
  updateStudioItem: (kind,id,data) => apiRequest('api/studio/'+kind+'/'+encodeURIComponent(id), { method:'PUT', json:data }),
  deleteStudioItem: (kind,id) => apiRequest('api/studio/'+kind+'/'+encodeURIComponent(id), { method:'DELETE' }),
  studioAction: (kind,id,action,data={}) => apiRequest('api/studio/'+kind+(id?'/'+encodeURIComponent(id):'')+'/'+action, { method:'POST', json:data, timeoutMs:kind==='cache'&&action==='fetch'?3600000:30000 }),
  getWorkflowForm: wf => apiRequest('api/studio/workflow-form?wf='+encodeURIComponent(wf || '')),
  saveWorkflowForm: data => apiRequest('api/studio/workflow-form', { method:'POST', json:data }),
  getLineage: id => apiRequest('api/studio/lineage?id='+encodeURIComponent(id)),
  exportBackup: () => apiRequest('api/studio/backup', { timeoutMs:60000 }),
  importBackup: data => apiRequest('api/studio/backup', { method:'POST', json:data, timeoutMs:60000 }),
  exportBackupArchive: async () => {
    const response=await fetch('api/studio/backup?format=zip',{credentials:'same-origin',cache:'no-store',signal:AbortSignal.timeout(300000)});
    if(!response.ok){let error;try{error=await response.json();}catch{}throw new Error(extractErrorMessage(error?.error || error?.detail,'整站备份导出失败'));}
    return response.blob();
  },
  importBackupArchive: file => apiRequest('api/studio/backup/archive',{method:'POST',body:file,headers:{'content-type':'application/zip'},timeoutMs:300000}),
  getNodeStatus: id => apiRequest('api/studio/nodes/'+encodeURIComponent(id)+'/status',{timeoutMs:30000}),
  getNodeClientConfig: id => apiRequest('api/studio/nodes/'+encodeURIComponent(id)+'/client-config',{method:'POST',json:{}}),
  getPanelClientApi: () => apiRequest('api/studio/client-api',{method:'POST',json:{}}),
  getAmdManagedStatus: (refresh = false) => apiRequest('api/amd-managed/status' + (refresh ? '?refresh=1' : ''), { timeoutMs: 30000 }),
  getAmdManagedCatalog: (refresh = false) => apiRequest('api/amd-managed/catalog' + (refresh ? '?refresh=1' : ''), { timeoutMs: 35000 }),
  installAmdCli: () => apiRequest('api/amd-managed/install-cli', { method: 'POST', json: {}, timeoutMs: 180000 }),
  startAmdManagedLogin: (site = 'china') => apiRequest('api/amd-managed/login/start', { method: 'POST', json: { site }, timeoutMs: 25000 }),
  logoutAmdManaged: () => apiRequest('api/amd-managed/logout', { method: 'POST', json: {}, timeoutMs: 25000 }),
  registerAmdManagedSshKey: () => apiRequest('api/amd-managed/ssh-key', { method: 'POST', json: {}, timeoutMs: 35000 }),
  importAmdManagedSshKey: (privateKey) => apiRequest('api/amd-managed/ssh-key/import', { method: 'POST', json: { private_key: privateKey }, timeoutMs: 35000 }),
  deployAmdManaged: (options = {}) => apiRequest('api/amd-managed/deploy', { method: 'POST', json: options, timeoutMs: 25000 }),
  cancelAmdManagedDeploy: () => apiRequest('api/amd-managed/cancel', { method: 'POST', json: {} }),
  destroyAmdManaged: () => apiRequest('api/amd-managed/destroy', { method: 'POST', json: {}, timeoutMs: 45000 }),
  probeNodes: (refresh = true) => apiRequest('api/studio/probe', { method: refresh ? 'POST' : 'GET', ...(refresh ? { json: {} } : {}), timeoutMs: 25000 }),
  getVideoProfiles: () => apiRequest('api/video/profiles', { timeoutMs: 15000 }),
  getVideoCapabilities: (nodeId = '') => apiRequest('api/video/capabilities' + (nodeId ? '?node_id=' + encodeURIComponent(nodeId) : ''), { timeoutMs: 20000 }),
  validateVideo: (parameters) => apiRequest('api/video/validate', { method: 'POST', json: parameters }),
  extractVideoFrames: (parameters) => apiRequest('api/video/extract-frames', { method: 'POST', json: parameters, timeoutMs: 120000 }),
  stitchVideos: (parameters) => apiRequest('api/video/stitch', { method: 'POST', json: parameters, timeoutMs: 180000 }),
  importGalleryMedia: async (file, { project = '' } = {}) => {
    if (!videoFileMime(file)) return StudioApi.importGalleryImage(file, { project });
    const inspected = await inspectVideoFile(file);
    const posterResult = await StudioApi.importGalleryImage(new File([inspected.poster], 'video-poster.png', { type: 'image/png' }), { project });
    const poster = posterResult.item || posterResult.items?.[0];
    if (!poster?.name) throw new Error('封面未能保存到图库');
    const metadata = { ...inspected.metadata, poster_name: poster.name, project };
    const encoded = encodeURIComponent(JSON.stringify(metadata));
    if (encoded.length > 16 * 1024) throw new Error('视频元数据超过 16 KiB');
    try {
      return await apiRequest('api/gallery/media', { method: 'POST', body: file, headers: { 'Content-Type': videoFileMime(file), 'X-Koma-Metadata': encoded }, timeoutMs: 180000 });
    } catch (error) {
      try { await StudioApi.deleteGalleryItem(poster); } catch {}
      throw error;
    }
  },
  getStatus: () => apiRequest('api/status', { timeoutMs: 12000 }),
  getRecentResults: async () => {
    const response = await fetch('api/recent-results', {
      credentials: 'same-origin',
      cache: 'no-store',
      signal: AbortSignal.timeout(15000),
    });
    if (response.status === 401) {
      if (typeof window !== 'undefined') window.location.assign('login');
      throw new Error('登录已失效，请重新登录');
    }
    if (!response.ok) {
      return { ok: false, status: response.status, available: false, items: null };
    }
    let data = null;
    try {
      data = await response.json();
    } catch {
      return { ok: false, status: response.status, available: false, items: null };
    }
    if (data?.available === false || !Array.isArray(data?.items)) {
      return { ok: false, status: response.status, available: false, items: null };
    }
    return { ok: true, status: response.status, available: true, items: data.items };
  },
  setPower: (action, options = {}) => apiRequest('api/power', { method: 'POST', json: { action, ...options }, timeoutMs: 40000 }),
  getPowerSettings: () => apiRequest('api/power-settings', { timeoutMs: 12000 }),
  checkOriginal: (provider, name) => apiRequest(
    `api/gallery/${encodeURIComponent(provider)}/${encodeURIComponent(name)}/cached`, { timeoutMs: 12000 }),
  savePowerSettings: (settings) => apiRequest('api/power-settings', { method: 'POST', json: settings, timeoutMs: 15000 }),

  getGallery: (limit = 200, offset = 0, filters = {}) => {
    const params = new URLSearchParams();
    params.set('limit', String(limit));
    params.set('offset', String(offset));
    if (filters?.project && filters.project !== 'all') params.set('project', filters.project);
    if (filters?.tag) params.set('tag', filters.tag);
    if (filters?.provider && filters.provider !== 'all') params.set('provider', filters.provider);
    if (filters?.favorite) params.set('favorite', '1');
    if (filters?.cloud) params.set('cloud', '1');
    if (filters?.q && String(filters.q).trim()) params.set('q', String(filters.q).trim());
    return apiRequest(`api/gallery?${params.toString()}`, { timeoutMs: 20000 });
  },
  saveGalleryRecord: (record) => apiRequest('api/gallery', { method: 'POST', json: record, timeoutMs: 15000 }),
  deleteGalleryItem: async (item, provider, edgeConfig) => {
    const target = resolveGalleryDeleteUrl(item, provider, edgeConfig);
    if (!target) throw new Error('无效的作品标识');
    return apiRequest(target, { method: 'DELETE', timeoutMs: 15000 });
  },

  listProjects: () => apiRequest('api/gallery/projects', { timeoutMs: 15000 }),
  createProject: (name) => apiRequest('api/gallery/projects', { method: 'POST', json: { name }, timeoutMs: 15000 }),
  renameProject: (name, newName) =>
    apiRequest(`api/gallery/projects/${encodeURIComponent(name)}`, {
      method: 'PATCH',
      json: { new_name: newName },
      timeoutMs: 15000,
    }),
  deleteProject: (name) =>
    apiRequest(`api/gallery/projects/${encodeURIComponent(name)}`, {
      method: 'DELETE',
      timeoutMs: 15000,
    }),

  batchGallery: (payload) =>
    apiRequest('api/gallery/batch', {
      method: 'POST',
      json: payload,
      timeoutMs: payload?.action === 'cloud_push' ? 120000 : 45000,
    }),
  batchGalleryZip: async (items) => {
    const response = await fetch('api/gallery/batch', {
      method: 'POST',
      credentials: 'same-origin',
      cache: 'no-store',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ action: 'zip', items }),
      signal: AbortSignal.timeout(120000),
    });
    if (response.status === 401) {
      if (typeof window !== 'undefined') window.location.assign('login');
      throw new Error('登录已失效，请重新登录');
    }
    if (!response.ok) {
      let data = null;
      try {
        data = await response.json();
      } catch {
        data = { raw: await response.text().catch(() => '') };
      }
      const message = extractErrorMessage(data?.error ?? data?.detail ?? data, `HTTP ${response.status}`);
      const err = new Error(message);
      err.status = response.status;
      err.data = data;
      throw err;
    }
    return response.blob();
  },
  importGalleryImage: (file, { project, prompt, tags, external, negative } = {}) => {
    const fd = new FormData();
    fd.append('file', file, file?.name || 'import.png');
    if (project) fd.append('project', project);
    if (prompt) fd.append('prompt', prompt);
    if (negative) fd.append('neg', negative);
    if (tags && (Array.isArray(tags) ? tags.length : String(tags).trim())) {
      fd.append('tags', Array.isArray(tags) ? tags.join(',') : String(tags));
    }
    return apiRequest('api/gallery/import', {
      method: 'POST',
      ...(external ? { headers: { 'X-Koma-Generated': 'external' } } : {}),
      body: fd,
      timeoutMs: 60000,
    });
  },

  getCloudGalleryConfig: () => apiRequest('api/cloud-gallery/config', { timeoutMs: 12000 }),
  saveCloudGalleryConfig: (config) =>
    apiRequest('api/cloud-gallery/config', { method: 'PUT', json: config, timeoutMs: 15000 }),
  testCloudGallery: (config = {}) =>
    apiRequest('api/cloud-gallery/test', { method: 'POST', json: config, timeoutMs: 25000 }),
  pushToCloudGallery: (providerOrItem, maybeName) => {
    const payload =
      typeof providerOrItem === 'object' && providerOrItem !== null
        ? { provider: providerOrItem.provider, name: providerOrItem.name }
        : { provider: providerOrItem, name: maybeName };
    return apiRequest('api/cloud-gallery/push', { method: 'POST', json: payload, timeoutMs: 60000 });
  },
  deleteFromCloudGallery: (urls) =>
    apiRequest('api/cloud-gallery/delete-remote', {
      method: 'POST',
      json: { urls: Array.isArray(urls) ? urls : [urls].filter(Boolean) },
      timeoutMs: 30000,
    }),

  getArtistLibrary: () => apiRequest('api/artist-library', { timeoutMs: 12000 }),
  saveArtistLibrary: (entries, revision) =>
    apiRequest('api/artist-library', { method: 'PUT', json: { entries, revision }, timeoutMs: 15000 }),

  getEngineSetup: () => apiRequest('api/engine-setup', { timeoutMs: 12000 }),
  switchProvider: (provider) =>
    apiRequest('api/engine-setup/provider', { method: 'POST', json: { provider }, timeoutMs: 15000 }),
  saveEngineSetup: (payload) =>
    apiRequest('api/engine-setup', { method: 'PUT', json: payload, timeoutMs: 60000 }),
  callbackTunnel: (action = 'start') =>
    apiRequest('api/engine-setup/callback-tunnel', { method: 'POST', json: { action }, timeoutMs: 60000 }),

  startColabOAuth: (payload = {}) =>
    apiRequest('api/colab-oauth/start', { method: 'POST', json: payload, timeoutMs: 15000 }),
  exchangeColabOAuth: (payload) =>
    apiRequest('api/colab-oauth/exchange', { method: 'POST', json: payload, timeoutMs: 25000 }),
  exportColabCredentials: async (password, accountId = '') => {
    const body = { password };
    if (accountId) body.account_id = accountId;
    const response = await fetch('api/colab-oauth/export', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(15000),
    });
    if (response.status === 401) {
      if (typeof window !== 'undefined') window.location.assign('login');
      throw new Error('登录已失效，请重新登录');
    }
    const text = await response.text();
    if (!response.ok) {
      let data = null;
      try { data = JSON.parse(text); } catch { data = { raw: text }; }
      throw new Error(extractErrorMessage(data?.error ?? data?.detail ?? data, `HTTP ${response.status}`));
    }
    return text;
  },

  listColabAccounts: () => apiRequest('api/colab-accounts', { timeoutMs: 12000 }),
  addColabAccount: (payload) =>
    apiRequest('api/colab-accounts', { method: 'POST', json: payload, timeoutMs: 20000 }),
  activateColabAccount: (accountId) =>
    apiRequest(`api/colab-accounts/${encodeURIComponent(accountId)}/activate`, { method: 'POST', json: {}, timeoutMs: 20000 }),
  renameColabAccount: (accountId, label) =>
    apiRequest(`api/colab-accounts/${encodeURIComponent(accountId)}`, { method: 'PATCH', json: { label }, timeoutMs: 15000 }),
  deleteColabAccount: (accountId) =>
    apiRequest(`api/colab-accounts/${encodeURIComponent(accountId)}`, { method: 'DELETE', timeoutMs: 15000 }),

  listQueue: (limit = 100) => apiRequest(`api/queue?limit=${encodeURIComponent(String(limit))}`, { timeoutMs: 12000 }),
  enqueueQueue: (items) =>
    apiRequest('api/queue', {
      method: 'POST',
      json: { items: Array.isArray(items) ? items : [items] },
      timeoutMs: 20000,
    }),
  cancelQueueJob: (jobId) =>
    apiRequest(`api/queue/${encodeURIComponent(jobId)}/cancel`, { method: 'POST', json: {}, timeoutMs: 15000 }),
  retryQueueJob: (jobId) =>
    apiRequest(`api/queue/${encodeURIComponent(jobId)}/retry`, { method: 'POST', json: {}, timeoutMs: 15000 }),
  deleteQueueJob: (jobId) =>
    apiRequest(`api/queue/${encodeURIComponent(jobId)}`, { method: 'DELETE', timeoutMs: 15000 }),
  clearQueueFinished: () =>
    apiRequest('api/queue/clear', { method: 'POST', json: {}, timeoutMs: 15000 }),
  saveQueueSettings: (concurrency) =>
    apiRequest('api/queue/settings', { method: 'PUT', json: { concurrency }, timeoutMs: 12000 }),

  getPromptCatalog: () => apiRequest('api/prompt-library', { timeoutMs: 20000 }),

  resolveHfRepo: (repo, source = 'huggingface') => apiRequest('api/studio/cache/resolve-hf', { method: 'POST', json: { repo, source }, timeoutMs: 20000 }),
  startNodeDownload: (payload) => apiRequest('api/studio/cache/download', { method: 'POST', json: payload, timeoutMs: 30000 }),
  listNodeDownloads: (nodeId = '') => apiRequest('api/studio/cache/downloads' + (nodeId ? '?node_id=' + encodeURIComponent(nodeId) : ''), { timeoutMs: 15000 }),
  cancelNodeDownload: (taskId, nodeId = '') => apiRequest('api/studio/cache/downloads/' + encodeURIComponent(taskId) + '/cancel', { method: 'POST', json: nodeId ? { node_id: nodeId } : {}, timeoutMs: 15000 }),
  listDriveModels: (params = {}) => {
    const qs = new URLSearchParams();
    if (params.account_id) qs.set('account_id', params.account_id);
    if (params.q) qs.set('q', params.q);
    if (params.category) qs.set('category', params.category);
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return apiRequest('api/studio/drive/models' + suffix, { timeoutMs: 25000 });
  },
  dispatchDriveModel: (payload) => apiRequest('api/studio/drive/dispatch', { method: 'POST', json: payload, timeoutMs: 30000 }),
  persistModelCache: (name, nodeId = '') => apiRequest('api/studio/cache/persist', { method: 'POST', json: { name, ...(nodeId ? { node_id: nodeId } : {}) }, timeoutMs: 120000 }),
  persistModelCacheR2: (name, nodeId = '') => apiRequest('api/studio/cache/persist-r2', { method: 'POST', json: { name, ...(nodeId ? { node_id: nodeId } : {}) }, timeoutMs: 3600000 }),
  listR2ModelCache: () => apiRequest('api/studio/cache/r2', { timeoutMs: 15000 }),
  restoreModelCacheR2: (item, target = '', nodeId = '') => apiRequest('api/studio/cache/restore-r2', { method: 'POST', json: { name: item.name, sha256: item.sha256, bytes: item.bytes, ...(target ? { target } : {}), ...(nodeId ? { node_id: nodeId } : {}) }, timeoutMs: 3600000 }),
  getCacheStatus: (nodeId = '') => apiRequest('api/studio/cache/status' + (nodeId ? '?node_id=' + encodeURIComponent(nodeId) : ''), { timeoutMs: 12000 }),
  getLlmStatus: (nodeId = '') => apiRequest('api/studio/llm/status' + (nodeId ? '?node_id=' + encodeURIComponent(nodeId) : ''), { timeoutMs: 12000 }),
  searchLlm: q => apiRequest('api/studio/llm/search', { method: 'POST', json: { q } }),
  getLlmOptions: (repo, nodeId, source) => apiRequest('api/studio/llm/options', {
    method: 'POST', json: { repo, node_id: nodeId || undefined, source }, timeoutMs: 45000,
  }),
  getLlmDeployment: nodeId => apiRequest('api/studio/llm/deploy?node_id=' + encodeURIComponent(nodeId), { timeoutMs: 20000 }),
  deployLlm: payload => apiRequest('api/studio/llm/deploy', { method: 'POST', json: payload, timeoutMs: 45000 }),
  cancelLlmDeployment: (nodeId, id) => apiRequest('api/studio/llm/deploy/cancel', { method: 'POST', json: { node_id: nodeId, id } }),
  raiseLlmCacheLimit: payload => apiRequest('api/studio/llm/cache-limit', { method: 'POST', json: payload, timeoutMs: 45000 }),
  switchLlm: (payload) => apiRequest('api/studio/llm/switch', { method: 'POST', json: payload, timeoutMs: 180000 }),

  listWorkflows: () => apiRequest('api/workflows', { timeoutMs: 15000 }),
  saveWorkflow: (payload) => apiRequest('api/workflows', { method: 'POST', json: payload, timeoutMs: 25000 }),
  checkWorkflow: (payload) => apiRequest('api/workflows/check', { method: 'POST', json: payload, timeoutMs: 25000 }),
  useWorkflow: (name) => apiRequest('api/workflows/use', { method: 'POST', json: { name }, timeoutMs: 30000 }),
  useBuiltinWorkflow: () => apiRequest('api/workflows/off', { method: 'POST', json: {}, timeoutMs: 20000 }),
  saveWorkflowSources: (name, sources) =>
    apiRequest('api/workflows/sources', { method: 'POST', json: { name, sources }, timeoutMs: 20000 }),
  saveWorkflowMappings: (name, mappings) =>
    apiRequest('api/workflows/map', { method: 'POST', json: { name, mappings }, timeoutMs: 20000 }),
  saveWorkflowCredentials: (credentials) =>
    apiRequest('api/workflows/credentials', { method: 'PUT', json: credentials, timeoutMs: 15000 }),
  installWorkflowDeps: (name, credentials = {}) =>
    apiRequest('api/workflows/install', { method: 'POST', json: { name, credentials }, timeoutMs: 30000 }),
  getWorkflowInstallStatus: () => apiRequest('api/workflows/install', { timeoutMs: 12000 }),
  exportWorkflow: (name) => apiRequest(`api/workflows/export/${encodeURIComponent(name)}`, { timeoutMs: 15000 }),
  deleteWorkflow: (name) => apiRequest(`api/workflows/${encodeURIComponent(name)}`, { method: 'DELETE', timeoutMs: 15000 }),

  getPanelPasswordStatus: () => apiRequest('api/auth/password', { timeoutMs: 10000 }),
  changePanelPassword: (payload) => apiRequest('api/auth/password', { method: 'POST', json: payload, timeoutMs: 15000 }),
};
