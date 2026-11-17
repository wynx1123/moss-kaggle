import { authenticate, json, sameOrigin } from './auth.js';
import { loadDeploymentCredentials, saveDeploymentCredentials } from './storage.js';
class SetupError extends Error {}

export function validateDeployment(values) {
  if (!values || typeof values !== 'object' || Array.isArray(values)) throw new Error('配置应为 JSON 对象');
  const allowed = ['MOSS_COLAB_OAUTH', 'MOSS_KAGGLE_CREDENTIALS', 'MOSS_KAGGLE_KERNEL', 'MOSS_MODEL_DATASET'];
  if (Object.keys(values).some(key => !allowed.includes(key))) throw new Error('包含未知配置项');
  const result = {};
  for (const [key, raw] of Object.entries(values)) {
    if (raw === null) { result[key] = null; continue; }
    if (key === 'MOSS_COLAB_OAUTH') {
      let value;
      try { value = typeof raw === 'string' ? JSON.parse(raw) : raw; } catch { throw new Error('Colab 凭据不是有效 JSON'); }
      if (value?.type !== 'authorized_user' || !['client_id', 'client_secret', 'refresh_token'].every(name => typeof value[name] === 'string' && value[name].trim())) throw new Error('请导入 Google authorized_user 凭据，需含 refresh_token');
      result[key] = JSON.stringify(Object.fromEntries(['type', 'client_id', 'client_secret', 'refresh_token'].map(name => [name, value[name]])));
    } else if (key === 'MOSS_KAGGLE_CREDENTIALS') {
      let value;
      try { value = typeof raw === 'string' ? JSON.parse(raw) : raw; } catch { throw new Error('Kaggle 凭据不是有效 JSON'); }
      if (!value || typeof value.username !== 'string' || !/^[a-zA-Z0-9_-]{1,80}$/.test(value.username) || typeof value.key !== 'string' || !value.key.trim()) throw new Error('请导入含 username 和 key 的 kaggle.json');
      result[key] = JSON.stringify({ username: value.username, key: value.key });
    } else {
      if (key === 'MOSS_MODEL_DATASET' && raw === '') { result[key] = ''; continue; }
      if (typeof raw !== 'string' || !/^[a-zA-Z0-9_-]{1,80}\/[a-zA-Z0-9_-]{1,100}$/.test(raw)) throw new Error(key === 'MOSS_MODEL_DATASET' ? '模型数据集格式应为 用户名/数据集名' : 'Kaggle 项目格式应为 用户名/项目名');
      result[key] = raw;
    }
  }
  return result;
}

export async function deploymentInfo(env) {
  const values = { ...env, ...await loadDeploymentCredentials(env) };
  return {
    deployment: 'cloudflare',
    providers: { colab: { configured: !!values.MOSS_COLAB_OAUTH }, kaggle: { configured: !!values.MOSS_KAGGLE_CREDENTIALS, kernel: values.MOSS_KAGGLE_KERNEL || '' } },
    model_dataset: values.MOSS_MODEL_DATASET ?? 'parklijie/moss-image-6lora-8step-dmd-models',
    storage: { images: !!env.MOSS_IMAGES, records: !!env.MOSS_DB, settings: !!env.MOSS_CONFIG },
    runtime_source: !!env.MOSS_RUNTIME_SOURCE_SHA256,
    api_key_enabled: !!env.MOSS_API_KEY,
  };
}

export async function handleSetupApi(context, path) {
  if (path !== '/api/setup') return null;
  if (!(await authenticate(context.request, context.env)).session) return json({ error: '请先登录' }, 401);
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
