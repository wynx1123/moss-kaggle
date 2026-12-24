// Protocols follow google-colab-cli (Google LLC) and Kaggle's current SDK.
// Never include upstream response bodies or credentials in an Error message.
export class RuntimeApiError extends Error {
  constructor(service, status = 0) {
    super(`${service} request failed (${status})`);
    this.name = 'RuntimeApiError'; this.service = service; this.status = status;
  }
}

export function safeRuntimeError(error, config = {}) {
  let message = String(error?.message || error?.name || 'Error');
  const redact = value => {
    if (typeof value === 'string') {
      if (value.length >= 8) message = message.replaceAll(value, '<redacted>');
      try { redact(JSON.parse(value)); } catch {}
    } else if (value && typeof value === 'object') Object.values(value).forEach(redact);
  };
  redact(config);
  return message.replace(/Bearer\s+\S+/gi, 'Bearer <redacted>').replace(/https?:\/\/[^\s]+/g, '<URL>')
    .replace(/[A-Za-z0-9_-]{48,}/g, '<redacted>').slice(0, 500);
}

export async function jsonFetch(fetcher, url, init = {}, timeout = 20000) {
  const response = await fetcher(url, { ...init, redirect: 'manual', signal: AbortSignal.timeout(timeout) });
  if (!response.ok) throw new RuntimeApiError(new URL(url).hostname, response.status);
  const text = await response.text();
  if (!text) return {};
  let value;
  try { value = JSON.parse(text.replace(/^\)\]\}'\n/, '')); }
  catch { throw new RuntimeApiError(new URL(url).hostname, 502); }
  if (typeof value?.code === 'number' && value.code >= 400) throw new RuntimeApiError(new URL(url).hostname, value.code);
  return value;
}

export function kaggleCredentials(env) {
  let value;
  try { value = JSON.parse(env.KOMA_KAGGLE_CREDENTIALS || '{}'); }
  catch { throw new RuntimeApiError('kaggle credentials', 401); }
  const key = value.key || env.KOMA_KAGGLE_KEY;
  const rawToken = value.token || value.api_token || env.KOMA_KAGGLE_API_TOKEN;
  const token = rawToken || (typeof key === 'string' && key.trim().startsWith('KGAT_') ? key.trim() : undefined);
  return { username: value.username || env.KOMA_KAGGLE_USERNAME, key, token };
}

export const PUBLIC_MODELS = 'huggingface';

export class KaggleClient {
  constructor(env, fetcher = fetch) { this.env = env; this.fetch = fetcher; }
  async call(method, body = {}) {
    const config = kaggleCredentials(this.env);
    const authorization = config.token ? `Bearer ${config.token}` :
      config.username && config.key ? `Basic ${btoa(`${config.username}:${config.key}`)}` : '';
    if (!authorization) throw new RuntimeApiError('kaggle credentials', 401);
    return jsonFetch(this.fetch, `https://api.kaggle.com/v1/kernels.KernelsApiService/${method}`, {
      method: 'POST', headers: { Authorization: authorization, 'Content-Type': 'application/json', 'User-Agent': 'kaggle-api/v1.7.0' },
      body: JSON.stringify(body),
    }, method === 'SaveKernel' ? 120000 : 20000);
  }
  ref() {
    const value = this.env.KOMA_KAGGLE_KERNEL || (kaggleCredentials(this.env).username || '') + '/koma-cloudflare';
    if (!/^[a-zA-Z0-9_-]+\/[a-zA-Z0-9_-]+$/.test(value)) throw new RuntimeApiError('kaggle kernel configuration', 400);
    return value;
  }
  identity(version) {
    const [userName, kernelSlug] = this.ref().split('/');
    return { userName, kernelSlug, ...(version ? { versionLabel: String(version) } : {}) };
  }
  async status(version) {
    const result = await this.call('GetKernelSessionStatus', this.identity(version));
    const names = ['QUEUED', 'RUNNING', 'COMPLETE', 'ERROR', 'CANCEL_REQUESTED', 'CANCEL_ACKNOWLEDGED', 'NEW_SCRIPT'];
    const status = typeof result.status === 'number' ? names[result.status] : result.status;
    if (!names.includes(status)) throw new RuntimeApiError('kaggle status schema', 502);
    return status;
  }
  async quota() {
    const result = await this.call('GetAcceleratorQuotaStatistics');
    const seconds = value => typeof value === 'number' ? value : typeof value === 'string' && /^\d+(?:\.\d+)?s$/.test(value) ? parseFloat(value) : NaN;
    const quota = result.gpuQuota || {};
    const output = { time_used: seconds(quota.timeUsed), time_reserved: seconds(quota.timeReserved), total_time_allowed: seconds(quota.totalTimeAllowed) };
    if (!Object.values(output).every(value => Number.isFinite(value) && value >= 0)) throw new RuntimeApiError('kaggle quota schema', 502);
    return { ...output, available_seconds: output.total_time_allowed - output.time_used - output.time_reserved };
  }
  async submit(notebook, seconds) {
    const dataset = this.env.KOMA_MODEL_DATASET ?? PUBLIC_MODELS;
    const result = await this.call('SaveKernel', {
      slug: this.ref(), newTitle: this.ref().split('/')[1], text: JSON.stringify(notebook),
      language: 'python', kernelType: 'notebook', isPrivate: true, enableGpu: true,
      enableTpu: false, enableInternet: true, sessionTimeoutSeconds: seconds,
      datasetDataSources: dataset && dataset !== PUBLIC_MODELS ? [dataset] : [],
      kernelDataSources: [], competitionDataSources: [], modelDataSources: [], categoryIds: [],
      kernelExecutionType: 1,
    });
    if (result.error || !Number.isInteger(result.versionNumber) || result.versionNumber < 1)
      throw new RuntimeApiError('kaggle submit schema', 502);
    return { ref: result.ref || this.ref(), version: result.versionNumber, kernel_id: result.kernelId };
  }
  async currentMetadata() { return this.call('GetKernel', this.identity()); }
  async cancel(sessionId) {
    if (!Number.isInteger(sessionId) || sessionId <= 0) throw new RuntimeApiError('kaggle ownership', 409);
    const response = await this.call('CancelKernelSession', { kernelSessionId: sessionId });
    if (response.errorMessage) throw new RuntimeApiError('kaggle cancel', 409);
  }
}

export const ACCELERATOR_VRAM_GB = {
  T4: 15,
  V100: 16,
  L4: 22.5,
  G4: 24,
  A100: 40,
  H100: 80,
};

export const HIGH_MEM_ONLY_ACCELERATORS = new Set(['L4', 'V5E1', 'V6E1']);

export function colabNotebookHash(uuid) {
  if (!/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(uuid)) throw new RuntimeApiError('allocation UUID', 400);
  return uuid.replaceAll('-', '_') + '........';
}

export class ColabClient {
  constructor(env, storage, fetcher = fetch) { this.env = env; this.storage = storage; this.fetch = fetcher; }
  async accessToken() {
    const existing = await this.storage.get('oauth_access');
    let credentials;
    try { credentials = JSON.parse(this.env.KOMA_COLAB_OAUTH || '{}'); }
    catch { throw new RuntimeApiError('colab OAuth credentials', 401); }
    if (!credentials.client_id || !credentials.client_secret || !credentials.refresh_token)
      throw new RuntimeApiError('colab OAuth credentials', 401);
    // Scope cached token to refresh_token fingerprint so switching accounts invalidates cache immediately.
    const credFp = credentials.refresh_token.slice(-12);
    if (existing?.expires_at > Date.now() + 60000 && (!existing.fp || existing.fp === credFp)) return existing.token;
    const token = await jsonFetch(this.fetch, 'https://oauth2.googleapis.com/token', {
      method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({ client_id: credentials.client_id, client_secret: credentials.client_secret,
        refresh_token: credentials.refresh_token, grant_type: 'refresh_token' }).toString(),
    });
    if (!token.access_token || !token.expires_in) throw new RuntimeApiError('colab OAuth response', 401);
    await this.storage.put('oauth_access', { token: token.access_token, expires_at: Date.now() + token.expires_in * 1000, fp: credFp });
    return token.access_token;
  }
  async call(path, { method = 'GET', token, params = {}, timeout = 20000 } = {}) {
    const url = new URL('https://colab.research.google.com/tun/m/' + path);
    url.search = new URLSearchParams({ ...params, authuser: '0' }).toString();
    return jsonFetch(this.fetch, url.href, { method, headers: {
      Authorization: `Bearer ${await this.accessToken()}`, Accept: 'application/json',
      'X-Colab-Client-Agent': 'colab-cli', ...(token ? { 'X-Goog-Colab-Token': token } : {}),
    } }, timeout);
  }
  assignmentParams(uuid) {
    const accelerator = String(this.env.KOMA_COLAB_ACCELERATOR || 'T4').trim().toUpperCase() || 'T4';
    const highRam = ['1', 'true', 'yes'].includes(String(this.env.KOMA_COLAB_HIGH_RAM || '').trim().toLowerCase());
    const params = { nbh: colabNotebookHash(uuid), variant: 'GPU', accelerator };
    if (highRam && !HIGH_MEM_ONLY_ACCELERATORS.has(accelerator)) params.shape = 'hm';
    return params;
  }
  async reconcile(uuid) { return this.call('assign', { params: this.assignmentParams(uuid) }); }
  async allocate(uuid, token) { return this.call('assign', { method: 'POST', token, params: this.assignmentParams(uuid), timeout: 15 * 60 * 1000 }); }
  async list() {
    const response = await this.call('assignments');
    if (!Array.isArray(response.assignments)) throw new RuntimeApiError('colab assignments schema', 502);
    return response.assignments;
  }
  async release(endpoint) {
    if (!/^[-a-zA-Z0-9]+$/.test(endpoint)) throw new RuntimeApiError('colab ownership', 409);
    const path = `unassign/${endpoint}`;
    const handshake = await this.call(path);
    if (!handshake.token) throw new RuntimeApiError('colab release handshake', 502);
    await this.call(path, { method: 'POST', token: handshake.token });
  }
  async runtimeRequest(assignment, path, method = 'GET', body) {
    const info = assignment.runtimeProxyInfo;
    if (!info?.url?.startsWith('https://') || !info.token) throw new RuntimeApiError('colab runtime proxy', 502);
    const url = new URL(info.url.replace(/\/$/, '') + '/' + path.replace(/^\//, ''));
    url.searchParams.set('colab-runtime-proxy-token', info.token);
    return jsonFetch(this.fetch, url.href, { method, headers: {
      'X-Colab-Client-Agent': 'colab-cli', 'X-Colab-Runtime-Proxy-Token': info.token,
      'Content-Type': 'application/json',
    }, ...(body !== undefined ? { body: JSON.stringify(body) } : {}) });
  }
  async kernel(assignment, existing) {
    const kernels = await this.runtimeRequest(assignment, 'api/kernels');
    if (!Array.isArray(kernels)) throw new RuntimeApiError('colab kernels schema', 502);
    // An assignment belongs to us; keep one persisted Python kernel and never close it on client detach.
    const kernel = kernels.find(item => item.id === existing) || kernels.find(item => item.name === 'python3');
    return kernel || this.runtimeRequest(assignment, 'api/kernels', 'POST', { name: 'python3' });
  }
  async execute(assignment, kernelId, code, marker) {
    const atStage = async (stage, operation) => {
      try { return await operation(); }
      catch (error) { error.koma_stage ||= stage; throw error; }
    };
    const info = assignment.runtimeProxyInfo;
    const url = new URL(info.url.replace(/\/$/, '') + `/api/kernels/${encodeURIComponent(kernelId)}/channels`);
    url.searchParams.set('colab-runtime-proxy-token', info.token);
    url.searchParams.set('session_id', crypto.randomUUID());
    // Workers connects to upstream WebSockets with fetch; no long-lived browser or VPS is involved.
    // Workers' native fetch requires a global/unbound receiver. Calling it as
    // this.fetch would bind ColabClient and throws an Illegal invocation error.
    const fetcher = this.fetch;
    const response = await atStage('colab-websocket-fetch', () => fetcher(url.href, { headers: { Upgrade: 'websocket',
      'X-Colab-Client-Agent': 'colab-cli', 'X-Colab-Runtime-Proxy-Token': info.token }, signal: AbortSignal.timeout(20000) }));
    if (response.status !== 101 || !response.webSocket) throw new RuntimeApiError('colab channels', response.status);
    const socket = response.webSocket;
    // Jupyter may send binary frames. Workers otherwise delivers Blob objects,
    // while the notebook protocol decoder below needs the frame's ArrayBuffer.
    socket.binaryType = 'arraybuffer';
    await atStage('colab-websocket-accept', () => socket.accept());
    const messageId = crypto.randomUUID();
    return atStage('colab-websocket-ack', () => new Promise((resolve, reject) => {
      const timer = setTimeout(() => finish(new RuntimeApiError('colab execution acknowledgement', 504)), 60000);
      let output = '', completed = false;
      const finish = error => {
        if (completed) return; completed = true; clearTimeout(timer);
        try { socket.close(1000, 'bootstrap acknowledgement complete'); } catch {}
        error ? reject(error) : resolve({ acknowledged: true });
      };
      socket.addEventListener('message', event => {
        let message;
        try {
          let raw = event.data;
          if (raw instanceof ArrayBuffer) {
            const data = new DataView(raw); const offset = data.getUint32(4, false);
            raw = new TextDecoder().decode(new Uint8Array(raw, offset));
          }
          message = JSON.parse(raw);
        } catch { return; }
        if (message.parent_header?.msg_id !== messageId) return;
        const kind = message.msg_type || message.header?.msg_type;
        if (kind === 'stream') { output = (output + (message.content?.text || '')).slice(-8192); if (output.split(/\r?\n/).includes(marker)) finish(); }
        if (kind === 'error' || (kind === 'execute_reply' && message.content?.status === 'error')) finish(new RuntimeApiError('colab remote bootstrap', 500));
      });
      socket.addEventListener('error', () => finish(new RuntimeApiError('colab channels', 502)));
      socket.addEventListener('close', () => { if (!completed) finish(new RuntimeApiError('colab channels closed before acknowledgement', 502)); });
      try {
        socket.send(JSON.stringify({ header: { msg_id: messageId, username: 'koma-cloudflare', session: crypto.randomUUID(),
          date: new Date().toISOString(), msg_type: 'execute_request', version: '5.3' }, parent_header: {}, metadata: {},
          channel: 'shell', buffers: [], content: { code, silent: false, store_history: false, user_expressions: {}, allow_stdin: false, stop_on_error: true } }));
      } catch (error) { error.koma_stage = 'colab-websocket-send'; finish(error); }
    }));
  }
}
