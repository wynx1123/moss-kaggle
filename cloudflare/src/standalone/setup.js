import { authenticate, json, sameOrigin } from './auth.js';
import {
  ColabOAuthError,
  exchangeColabOAuthFlow,
  parseOAuthClientConfig,
  startColabOAuthFlow,
  verifyPanelPassword,
} from './colab-oauth.js';
import { loadDeploymentCredentials, saveDeploymentCredentials } from './storage.js';

class SetupError extends Error {}

export function validateDeployment(values) {
  if (!values || typeof values !== 'object' || Array.isArray(values)) throw new Error('配置应为 JSON 对象');
  const allowed = ['KOMA_COLAB_OAUTH', 'KOMA_COLAB_OAUTH_CLIENT', 'KOMA_KAGGLE_CREDENTIALS', 'KOMA_KAGGLE_KERNEL', 'KOMA_MODEL_DATASET'];
  if (Object.keys(values).some(key => !allowed.includes(key))) throw new Error('包含未知配置项');
  const result = {};
  for (const [key, raw] of Object.entries(values)) {
    if (raw === null) { result[key] = null; continue; }
    if (key === 'KOMA_COLAB_OAUTH') {
      let value;
      try { value = typeof raw === 'string' ? JSON.parse(raw) : raw; } catch { throw new Error('Colab 凭据不是有效 JSON'); }
      if (value?.type !== 'authorized_user' || !['client_id', 'client_secret', 'refresh_token'].every(name => typeof value[name] === 'string' && value[name].trim())) throw new Error('请导入 Google authorized_user 凭据，需含 refresh_token');
      result[key] = JSON.stringify(Object.fromEntries(['type', 'client_id', 'client_secret', 'refresh_token'].map(name => [name, value[name]])));
    } else if (key === 'KOMA_COLAB_OAUTH_CLIENT') {
      const parsed = parseOAuthClientConfig(raw);
      result[key] = JSON.stringify({ installed: parsed });
    } else if (key === 'KOMA_KAGGLE_CREDENTIALS') {
      let value;
      try { value = typeof raw === 'string' ? JSON.parse(raw) : raw; } catch { throw new Error('Kaggle 凭据不是有效 JSON'); }
      if (!value || typeof value.username !== 'string' || !/^[a-zA-Z0-9_-]{1,80}$/.test(value.username) || typeof value.key !== 'string' || !value.key.trim()) throw new Error('请导入含 username 和 key 的 kaggle.json');
      result[key] = JSON.stringify({ username: value.username, key: value.key });
    } else {
      if (key === 'KOMA_MODEL_DATASET' && raw === '') { result[key] = ''; continue; }
      if (typeof raw !== 'string' || !/^[a-zA-Z0-9_-]{1,80}\/[a-zA-Z0-9_-]{1,100}$/.test(raw)) throw new Error(key === 'KOMA_MODEL_DATASET' ? '模型数据集格式应为 用户名/数据集名' : 'Kaggle 项目格式应为 用户名/项目名');
      result[key] = raw;
    }
  }
  return result;
}

export async function deploymentInfo(env) {
  const values = { ...env, ...await loadDeploymentCredentials(env) };
  return {
    deployment: 'cloudflare',
    providers: {
      colab: { configured: !!values.KOMA_COLAB_OAUTH, oauth_client_available: !!values.KOMA_COLAB_OAUTH_CLIENT },
      kaggle: { configured: !!values.KOMA_KAGGLE_CREDENTIALS, kernel: values.KOMA_KAGGLE_KERNEL || '' },
    },
    model_dataset: values.KOMA_MODEL_DATASET ?? 'parklijie/moss-image-6lora-8step-dmd-models',
    storage: { images: !!env.KOMA_IMAGES, records: !!env.KOMA_DB, settings: !!env.KOMA_CONFIG },
    runtime_source: !!env.KOMA_RUNTIME_SOURCE_SHA256,
    api_key_enabled: !!env.KOMA_API_KEY,
  };
}

async function readJsonBody(request, maxBytes = 32768) {
  const bytes = await request.arrayBuffer();
  if (bytes.byteLength > maxBytes) throw new SetupError('请求内容过大');
  if (!bytes.byteLength) return {};
  try {
    const parsed = JSON.parse(new TextDecoder().decode(bytes));
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error();
    return parsed;
  } catch {
    throw new SetupError('请提交有效 JSON 对象');
  }
}

export async function handleSetupApi(context, path) {
  const isSetup = path === '/api/setup';
  const isOAuth = path.startsWith('/api/colab-oauth/');
  if (!isSetup && !isOAuth) return null;
  if (!(await authenticate(context.request, context.env)).session) return json({ error: '请先登录' }, 401);

  if (isOAuth) {
    try {
      if (path === '/api/colab-oauth/status') {
        if (context.request.method !== 'GET') return json({ error: 'Method not allowed' }, 405);
        const info = await deploymentInfo(context.env);
        return json({
          oauth_client_available: info.providers.colab.oauth_client_available,
          client_source: info.providers.colab.oauth_client_available ? 'cloudflare' : '',
          configured: info.providers.colab.configured,
          editable: true,
        });
      }
      if (context.request.method !== 'POST') return json({ error: 'Method not allowed' }, 405);
      if (!sameOrigin(context.request)) return json({ error: '跨站请求已拒绝' }, 403);
      const body = await readJsonBody(context.request);

      if (path === '/api/colab-oauth/start') {
        if (body.save_client === true && body.client_config) {
          const validatedClient = validateDeployment({ KOMA_COLAB_OAUTH_CLIENT: body.client_config });
          await saveDeploymentCredentials(context.env, validatedClient);
        }
        const started = await startColabOAuthFlow(context.env, body.client_config || null);
        return json({ ok: true, ...started });
      }

      if (path === '/api/colab-oauth/exchange') {
        const credentials = await exchangeColabOAuthFlow(
          context.env,
          body.flow_id,
          body.code,
          { fetcher: context.fetcher || fetch },
        );
        const saveFlag = body.save !== false;
        let saved = false;
        if (saveFlag) {
          await saveDeploymentCredentials(context.env, { KOMA_COLAB_OAUTH: JSON.stringify(credentials) });
          saved = true;
        }
        const payload = { ok: true, saved, ...(await deploymentInfo(context.env)) };
        if (body.return_credentials === true) payload.credentials = credentials;
        return json(payload);
      }

      if (path === '/api/colab-oauth/export') {
        await verifyPanelPassword(context.request, context.env, body.password);
        const values = { ...context.env, ...await loadDeploymentCredentials(context.env) };
        if (!values.KOMA_COLAB_OAUTH) return json({ error: '当前尚未配置 Colab OAuth 凭据，请先完成授权' }, 404);
        let parsed;
        try { parsed = typeof values.KOMA_COLAB_OAUTH === 'string' ? JSON.parse(values.KOMA_COLAB_OAUTH) : values.KOMA_COLAB_OAUTH; } catch {
          return json({ error: '已保存的 Colab 凭据格式损坏，请重新授权' }, 500);
        }
        const clean = {
          type: 'authorized_user',
          client_id: String(parsed.client_id || ''),
          client_secret: String(parsed.client_secret || ''),
          refresh_token: String(parsed.refresh_token || ''),
        };
        if (!clean.client_id || !clean.client_secret || !clean.refresh_token) {
          return json({ error: '已保存的 Colab 凭据缺少必要字段，请重新授权' }, 500);
        }
        return new Response(JSON.stringify(clean, null, 2), {
          status: 200,
          headers: {
            'content-type': 'application/json; charset=utf-8',
            'content-disposition': 'attachment; filename="colab-credentials.json"',
            'cache-control': 'no-store',
            'x-content-type-options': 'nosniff',
          },
        });
      }

      return json({ error: 'Not found' }, 404);
    } catch (error) {
      if (error instanceof ColabOAuthError) return json({ error: error.message }, error.status);
      if (error instanceof SetupError) return json({ error: error.message }, 400);
      return json({ error: 'Colab OAuth 操作暂未完成，请稍后重试' }, 503);
    }
  }

  try {
    if (context.request.method === 'GET') return json(await deploymentInfo(context.env));
    if (context.request.method !== 'POST') return json({ error: 'Method not allowed' }, 405);
    if (!sameOrigin(context.request)) return json({ error: '跨站请求已拒绝' }, 403);
    const bytes = await context.request.arrayBuffer();
    if (bytes.byteLength > 32768) return json({ error: '配置内容过大' }, 413);
    let values;
    try { values = JSON.parse(new TextDecoder().decode(bytes)); } catch { return json({ error: '请提交有效 JSON' }, 400); }
    let validated;
    try { validated = validateDeployment(values); } catch (error) { throw new SetupError(error.message); }
    await saveDeploymentCredentials(context.env, validated);
    return json({ ok: true, ...await deploymentInfo(context.env) });
  } catch (error) {
    return json({ error: error instanceof SetupError ? error.message : '配置尚未保存，请检查存储绑定后重试' }, error instanceof SetupError ? 400 : 503);
  }
}
