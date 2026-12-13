import { json } from './auth.js';
import { StudioError, loadSecrets, saveSecrets, object, safeEndpoint } from './studio-store.js';

const protocols = { chat: ['openai', 'claude', 'gemini'], image: ['openai', 'nai'] };

function summary({ protocol, base_url, model, revision }) {
  return revision ? { protocol, base_url, model, revision } : null;
}

function configFor(kind, body, previous) {
  const { protocol } = body;
  if (!protocols[kind].includes(protocol)) throw new StudioError('该用途不支持此协议');
  const base = typeof body.base_url === 'string' ? body.base_url.trim().replace(/\/+$/, '') : '';
  if (base.length > 1024 || !/^https:\/\/(?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,63}(?::\d{1,5})?(?:\/[\w.~-]+)*$/.test(base) || /\/\.{1,2}(?:\/|$)/.test(base)) {
    throw new StudioError('请填写无凭据、无查询参数的公网 HTTPS Base URL');
  }
  safeEndpoint(base);
  const model = typeof body.model === 'string' ? body.model.trim() : '';
  if (!/^[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,159}$/.test(model) || (protocol === 'gemini' && /[:/]/.test(model))) {
    throw new StudioError('模型 ID 格式无效，Gemini 请只填模型名');
  }
  const reuse = previous.base_url === base && previous.protocol === protocol;
  const key = (typeof body.api_key === 'string' && body.api_key.trim()) || (reuse && previous.api_key);
  if (!key || !/^[!-~]{1,4096}$/.test(key)) throw new StudioError('首次配置或更换协议、地址后请填写 API Key');
  return { protocol, model, base_url: base, api_key: key, revision: crypto.randomUUID() };
}

function externalRequest(kind, config, body) {
  const { protocol, model, base_url, api_key } = config;
  if (!config.revision || config.revision !== body.revision) throw new StudioError('外部 API 设置已变更，请刷新后重新选择', 409);
  const { payload } = body;
  if (!object(payload)) throw new StudioError('缺少请求内容');
  const headers = { 'content-type': 'application/json' };
  let path, data;
  if (protocol === 'gemini') {
    headers['x-goog-api-key'] = api_key;
    path = `/models/${model}:streamGenerateContent?alt=sse`;
    data = { contents: payload.contents, systemInstruction: payload.systemInstruction };
  } else if (protocol === 'claude') {
    headers['x-api-key'] = api_key;
    headers['anthropic-version'] = '2023-06-01';
    path = '/messages';
    data = { model, messages: payload.messages, system: payload.system || '', max_tokens: 4096, stream: true };
  } else {
    headers.authorization = 'Bearer ' + api_key;
    if (kind === 'chat') {
      path = '/chat/completions';
      data = { model, messages: payload.messages, stream: true };
    } else if (protocol === 'nai') {
      if (!object(payload.parameters)) throw new StudioError('缺少 NovelAI 参数');
      headers.accept = 'application/zip';
      path = '/ai/generate-image';
      data = { model, input: payload.input, action: 'generate', parameters: { ...payload.parameters, n_samples: 1 } };
    } else {
      path = '/images/generations';
      data = { model, prompt: payload.prompt, size: payload.size, n: 1 };
    }
  }
  const version = new URL(base_url).pathname !== '/' || protocol === 'nai' ? '' : protocol === 'gemini' ? '/v1beta' : '/v1';
  return { url: base_url + version + path, headers, data };
}

export async function externalApi(context, subpath, body) {
  const { env, request } = context;
  const load = kind => loadSecrets(env, 'external', kind);
  if (subpath === '/external' && request.method === 'GET') {
    const [chat, image] = await Promise.all([load('chat'), load('image')]);
    return json({ chat: summary(chat), image: summary(image) });
  }
  const kind = /^\/external\/(chat|image)$/.exec(subpath)?.[1];
  if (!kind) throw new StudioError('外部 API 用途无效', 404);
  if (request.method === 'DELETE') {
    await env.KOMA_CONFIG.delete('studio-secret:v1:external:' + kind);
    return json({ item: null });
  }
  const config = await load(kind);
  if (request.method === 'PUT') {
    const next = configFor(kind, body, config);
    await saveSecrets(env, 'external', kind, next);
    return json({ item: summary(next) });
  }
  if (request.method !== 'POST') throw new StudioError('请求方法不支持', 405);
  const { url, headers, data } = externalRequest(kind, config, body);
  let upstream;
  try {
    upstream = await (context.fetcher || fetch)(url, {
      method: 'POST', headers, body: JSON.stringify(data), redirect: 'manual', signal: AbortSignal.timeout(300000),
    });
  } catch { throw new StudioError('无法连接外部 API，请检查服务地址和面板出站网络', 502); }
  const mime = upstream.headers.get('content-type')?.split(';')[0].trim().toLowerCase();
  const allowed = kind === 'chat' ? ['application/json', 'text/event-stream'] :
    ['application/json', 'application/zip', 'application/octet-stream', 'image/png', 'image/jpeg', 'image/webp'];
  if (!upstream.ok || !allowed.includes(mime)) {
    await upstream.body?.cancel();
    const reason = [401, 403].includes(upstream.status) ? '请检查密钥与权限' : upstream.status === 429 ? '请检查额度与频率' : '请检查协议、地址、模型和参数';
    throw new StudioError(`外部 API 返回异常（HTTP ${upstream.status}），${reason}`, 502);
  }
  return new Response(upstream.body, { headers: { 'content-type': mime, 'cache-control': 'no-store', 'x-content-type-options': 'nosniff' } });
}
