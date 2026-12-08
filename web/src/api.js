/**
 * Unified API Client for both Python Server (FastAPI) and Standalone Cloudflare Workers.
 * Uses relative paths resolved against <base href="__BASE__/"> and reads #koma-edge-config.
 */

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
  if (item.url && /^(files\/|\/|https?:\/\/)/.test(item.url)) return item.url;
  const provider = item.provider || statusProvider || 'kaggle';
  const name = item.name;
  if (!name) return '';
  const prefix = resolveProviderBasePrefix(provider, edgeConfig);
  return `${prefix}files/${encodeURIComponent(name)}`;
}

export function resolveGalleryThumbUrl(item, statusProvider = 'kaggle', edgeConfig = readEdgeConfig()) {
  if (!item) return '';
  const name = item.name;
  if (!name) return resolveGalleryImageUrl(item, statusProvider, edgeConfig);
  const provider = item.provider || statusProvider || 'kaggle';
  const prefix = resolveProviderBasePrefix(provider, edgeConfig);
  return `${prefix}api/gallery/${encodeURIComponent(provider)}/${encodeURIComponent(name)}/thumbnail`;
}

export function resolveGalleryPreviewUrl(item, statusProvider = 'kaggle', edgeConfig = readEdgeConfig()) {
  if (!item) return '';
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
    return /^koma_\d+_[0-9a-f]{8}\.png$/i.test(decoded) ? decoded : null;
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
  setPower: (action) => apiRequest('api/power', { method: 'POST', json: { action }, timeoutMs: 25000 }),
  getPowerSettings: () => apiRequest('api/power-settings', { timeoutMs: 12000 }),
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
  importGalleryImage: (file, { project, prompt, tags } = {}) => {
    const fd = new FormData();
    fd.append('file', file, file?.name || 'import.png');
    if (project) fd.append('project', project);
    if (prompt) fd.append('prompt', prompt);
    if (tags && (Array.isArray(tags) ? tags.length : String(tags).trim())) {
      fd.append('tags', Array.isArray(tags) ? tags.join(',') : String(tags));
    }
    return apiRequest('api/gallery/import', {
      method: 'POST',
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
};
