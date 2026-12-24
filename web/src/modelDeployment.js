import { validateServerUrl } from './studioUtils.js';

export const RP_MODEL = 'master-is-six/Qwen4-35B-A3B-RP-Uncensored-GGUF';
export const STAGES = [
  ['downloading', '下载与校验'],
  ['starting', '启动模型'],
  ['testing', '测试回答'],
];
export const deploymentActive = job => STAGES.some(([key]) => key === job?.state);
export const preferredSource = provider => ['amd', 'modelscope'].includes(provider) ? 'hf-mirror' : 'hf';

export function deploymentTarget({ id, provider }, targets) {
  const candidates = targets.filter(item => !provider || item.provider === provider);
  if (id) return candidates.some(item => item.id === id) ? id : '';
  const online = candidates.filter(item => item.online);
  if (online.length === 1) return online[0].id;
  return candidates.length === 1 ? candidates[0].id : '';
}

export function runningModel(job) {
  if (!job?.running || deploymentActive(job)) return '';
  return job.current_model || (job.state === 'ready' ? job.model : '') || '';
}

export function deploymentEndpoint(raw) {
  try {
    const url = validateServerUrl(raw).replace(/\/$/, '');
    return url.endsWith('/v1') ? url : '';
  } catch { return ''; }
}

export function endpointNotice(endpoint) {
  if (!endpoint) return '此节点未提供 API 地址，可直接在工作台对话。';
  const url = new URL(endpoint);
  const host = url.hostname.replace(/\.$/, '');
  if (/^(?:localhost|127\..+|0\.0\.0\.0|\[::1?\])$/.test(host) || host.endsWith('.localhost')) {
    return '这是节点本机地址。跨电脑使用时，请先接入该节点的 HTTPS 公网网关。';
  }
  if (/^(?:10\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.|169\.254\.|\[(?:f[cd]|fe[89ab]))/.test(host) || host.endsWith('.local')) {
    return '这是内网地址。请在可访问该网络的电脑上使用，或接入 HTTPS 公网网关。';
  }
  if (url.protocol !== 'https:') return '此地址使用明文 HTTP，请先配置 HTTPS 再通过公网发送密钥。';
  if (host.endsWith('.trycloudflare.com') || host.endsWith('.radeon.firstdg.ai')) {
    return '这是临时公网隧道地址，节点重启或隧道失效后可能变化。请以本次启动的连接信息为准。';
  }
  return '';
}

export function canRaiseCache(file) {
  return file?.blocked === true && !file.cached && Number.isSafeInteger(file.raise_cache_to_gib) && file.raise_cache_to_gib > 0;
}

export function chooseModelFile(files, previousName) {
  return files.find(item => item.filename === previousName && (!item.blocked || canRaiseCache(item)))
    || files.find(item => !item.blocked && item.recommended)
    || (files.every(item => item.blocked) ? files.find(canRaiseCache) : undefined);
}

export function formatBytes(value) {
  if (!Number.isFinite(value) || value < 0) return '未知';
  if (value < 1024) return value + ' B';
  const unit = Math.min(3, Math.floor(Math.log2(value) / 10));
  return (value / 1024 ** unit).toFixed(1) + ' ' + ['B', 'KiB', 'MiB', 'GiB'][unit];
}

// Only forward the chosen, verified file. Never spread node or catalog metadata into a request.
function filePayload(nodeId, job, options, file) {
  const filename = file?.filename;
  if (!nodeId || !job?.supported || !job.installed || deploymentActive(job)
    || !['idle', 'ready', 'failed', 'cancelled'].includes(job.state)
    || !file || !options.repo || !['hf', 'hf-mirror'].includes(options.source)
    || !/\.gguf$/i.test(filename) || !/^[a-f0-9]{64}$/i.test(file.sha256)
    || !Number.isSafeInteger(file.size) || file.size <= 0) return null;
  return { node_id: nodeId, repo: options.repo, filename, sha256: file.sha256, size: file.size, source: options.source };
}

export function deploymentPayload(nodeId, job, options, filename, engine = 'llama.cpp') {
  const file = options?.files?.find(item => item.filename === filename);
  const payload = file?.blocked ? null : filePayload(nodeId, job, options, file);
  if (!payload || engine === 'llama.cpp') return payload;
  return engine === 'strata' && file.engines?.includes(engine) ? { ...payload, engine } : null;
}

export function cacheLimitPayload(nodeId, job, options, filename) {
  const file = options?.files?.find(item => item.filename === filename);
  const payload = filePayload(nodeId, job, options, file);
  if (!payload || !canRaiseCache(file)) return null;
  return { ...payload, raise_cache_to_gib: file.raise_cache_to_gib };
}

// Remember only which target to check if a refresh intervenes while the dialog is open.
const resumeKey = () => 'koma.deploy:' + window.location.pathname;
export function rememberDeployment(node) {
  try {
    if (!node) sessionStorage.removeItem(resumeKey());
    else sessionStorage.setItem(resumeKey(), JSON.stringify({ id: node.id, provider: node.provider }));
  } catch { /* Status can still be read by opening the same node again. */ }
}
export function resumeDeployment() {
  try {
    const target = JSON.parse(sessionStorage.getItem(resumeKey()));
    return target?.id ? target : null;
  } catch { return null; }
}
