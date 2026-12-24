import { spawn } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { access, readFile, writeFile, chmod } from 'node:fs/promises';
import { createInterface } from 'node:readline/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { buildRuntimeBundle } from './runtime-bundle.mjs';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const wrangler = path.join(root, 'node_modules/wrangler/bin/wrangler.js');
const configPath = path.join(root, 'wrangler.deploy.jsonc');
const secretsPath = path.resolve(process.env.KOMA_SECRETS_FILE || path.join(root, '.deploy.secrets.json'));

function run(args, { capture = false } = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [wrangler, ...args], { cwd: root, shell: false, env: process.env, stdio: capture ? ['ignore', 'pipe', 'pipe'] : 'inherit' });
    let output = '', stderr = '';
    if (capture) { child.stdout.on('data', value => { output += value; }); child.stderr.on('data', value => { stderr += value; }); }
    child.on('error', reject); child.on('exit', code => {
      if (code === 0) { resolve(output); return; }
      const error = new Error('Cloudflare 命令失败：' + args[0] + '（请查看上方提示）');
      error.output = output; error.stderr = stderr; error.exitCode = code; reject(error);
    });
  });
}
async function optionalRead(filename) { try { return JSON.parse(await readFile(filename, 'utf8')); } catch (error) { if (error.code === 'ENOENT') return null; throw error; } }
async function hiddenPassword(prompt) {
  if (!process.stdin.isTTY) throw new Error('非交互部署请提供 KOMA_SECRETS_FILE JSON');
  process.stdout.write(prompt); process.stdin.setRawMode(true); process.stdin.resume();
  return new Promise((resolve, reject) => {
    let value = '';
    const cleanup = () => { process.stdin.off('data', read); process.stdin.setRawMode(false); process.stdin.pause(); process.stdout.write('\n'); };
    const read = bytes => { for (const character of bytes.toString()) { if (character === '\u0003') { cleanup(); reject(new Error('已取消')); return; } if (character === '\r' || character === '\n') { cleanup(); resolve(value); return; } if (character === '\u007f' || character === '\b') value = value.slice(0, -1); else if (character >= ' ') value += character; } };
    process.stdin.on('data', read);
  });
}
export function deploymentConfig(template, name, domain = '') {
  if (!/^[a-z0-9][a-z0-9-]{0,62}$/.test(name)) throw new Error('项目名只允许小写字母、数字和连字符');
  if (domain && !/^(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,63}$/i.test(domain)) throw new Error('请填写域名，不包含 https:// 或路径');
  const config = structuredClone(template); config.name = name; config.workers_dev = !domain;
  if (domain) config.routes = [{ pattern: domain, custom_domain: true }]; else delete config.routes;
  return config;
}
export function mergeDeploymentConfig(template, existing) {
  const config = { ...structuredClone(existing), ...structuredClone(template), name: existing.name };
  for (const key of ['account_id', 'routes', 'workers_dev', 'preview_urls']) {
    if (Object.hasOwn(existing, key)) config[key] = structuredClone(existing[key]);
    else if (key === 'routes') delete config[key];
  }
  config.vars = { ...template.vars, ...existing.vars };
  for (const key of ['d1_databases', 'r2_buckets', 'kv_namespaces']) {
    const prior = existing[key] || [];
    config[key] = (template[key] || []).map(binding => ({ ...binding, ...prior.find(item => item.binding === binding.binding) }));
    for (const binding of prior) if (!config[key].some(item => item.binding === binding.binding)) config[key].push(structuredClone(binding));
  }
  const migrations = new Map((existing.migrations || []).map(item => [item.tag, item]));
  for (const item of template.migrations || []) if (!migrations.has(item.tag)) migrations.set(item.tag, item);
  config.migrations = structuredClone([...migrations.values()]);
  return config;
}
export function prepareSecrets(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value) || !['KOMA_PANEL_PASSWORD', 'KOMA_SECRET'].every(key => typeof value[key] === 'string' && value[key].trim())) throw new Error('Secrets JSON 缺少有效 KOMA_PANEL_PASSWORD 或 KOMA_SECRET');
  if (Object.hasOwn(value, 'KOMA_API_KEY') && (typeof value.KOMA_API_KEY !== 'string' || !value.KOMA_API_KEY.trim())) throw new Error('KOMA_API_KEY 必须为非空字符串');
  return { ...value, KOMA_API_KEY: value.KOMA_API_KEY ?? randomBytes(32).toString('base64url') };
}
export function parseWhoami(value) {
  let result;
  try { result = JSON.parse(value); } catch { throw new Error('无法确认 Cloudflare 登录状态，请运行 wrangler whoami --json 检查'); }
  if (typeof result?.loggedIn !== 'boolean') throw new Error('Cloudflare 登录响应缺少 loggedIn 状态');
  return result.loggedIn;
}
export async function ensureWranglerAuth(invoke = run) {
  const check = async () => {
    try { return parseWhoami(await invoke(['whoami', '--json'], { capture: true })); }
    catch (error) {
      if (error.output) { try { if (parseWhoami(error.output) === false) return false; } catch {} }
      throw error;
    }
  };
  if (await check()) return;
  await invoke(['login']);
  if (!await check()) throw new Error('Cloudflare 登录尚未完成');
}
export function restoreResourceBindings(config, bindings) {
  const result = structuredClone(config);
  const types = { d1: ['d1_databases', 'database_id', 'id'], kv_namespace: ['kv_namespaces', 'id', 'namespace_id'], r2_bucket: ['r2_buckets', 'bucket_name', 'bucket_name'] };
  for (const binding of bindings || []) {
    const fields = types[binding.type]; if (!fields) continue;
    const [key, destination, source] = fields, item = result[key]?.find(candidate => candidate.binding === binding.name);
    if (item && !item[destination] && typeof binding[source] === 'string' && binding[source]) item[destination] = binding[source];
  }
  return result;
}
export async function recoverProvisionedConfig(config, filename, invoke = run) {
  const hasIds = value => ['d1_databases', 'r2_buckets', 'kv_namespaces'].every(key => (value[key] || []).every(item => item[key === 'd1_databases' ? 'database_id' : key === 'r2_buckets' ? 'bucket_name' : 'id']));
  if (hasIds(config)) return config;
  // Wrangler intentionally skips writing provisioned IDs in non-TTY/CI runs.
  // Read the active deployment, never infer a bucket name or create a second one.
  const deployments = JSON.parse(await invoke(['deployments', 'list', '--json', '--config', filename], { capture: true }));
  const current = [...deployments].sort((a, b) => a.created_on.localeCompare(b.created_on)).at(-1);
  const active = current?.versions?.find(version => version.percentage === 100);
  if (!active?.version_id) throw new Error('未能确认当前部署版本，资源尚未写回；请运行 wrangler deployments list 检查');
  const version = JSON.parse(await invoke(['versions', 'view', active.version_id, '--json', '--config', filename], { capture: true }));
  const restored = restoreResourceBindings(config, version.resources?.bindings);
  if (!hasIds(restored)) throw new Error('部署资源尚未确认，请检查 Cloudflare 资源权限和 R2 是否启用后重试');
  await writeFile(filename, JSON.stringify(restored, null, 2) + '\n');
  return restored;
}
async function main() {
  const update = process.argv.includes('--update');
  let config = await optionalRead(configPath), secrets = await optionalRead(secretsPath);
  const template = JSON.parse(await readFile(path.join(root, 'wrangler.jsonc'), 'utf8'));
  if (config) config = mergeDeploymentConfig(template, config);
  if (!config) {
    if (update) throw new Error('尚未部署，请先运行 npm run setup');
    if (!process.stdin.isTTY && !process.env.KOMA_WORKER_NAME) throw new Error('非交互部署需设置 KOMA_WORKER_NAME 和 KOMA_SECRETS_FILE');
    const input = createInterface({ input: process.stdin, output: process.stdout });
    try {
      const name = process.env.KOMA_WORKER_NAME || (await input.question('你的 Cloudflare 项目名 [koma-studio]：')).trim() || 'koma-studio';
      const domain = process.env.KOMA_CUSTOM_DOMAIN || (process.stdin.isTTY ? (await input.question('自定义域名 [回车使用免费的 workers.dev 地址]：')).trim() : '');
      config = deploymentConfig(template, name, domain);
    } finally { input.close(); }
  }
  if (!secrets) {
    const value = await hiddenPassword('设置工作台登录密码（输入隐藏）：');
    if (value.length < 8) throw new Error('登录密码至少 8 个字符');
    if (value !== await hiddenPassword('再次输入登录密码：')) throw new Error('两次密码不一致');
    secrets = { KOMA_PANEL_PASSWORD: value, KOMA_SECRET: randomBytes(32).toString('base64url'), KOMA_API_KEY: randomBytes(32).toString('base64url') };
    await writeFile(secretsPath, JSON.stringify(secrets, null, 2) + '\n', { mode: 0o600, flag: 'wx' }); await chmod(secretsPath, 0o600);
  }
  const prepared = prepareSecrets(secrets);
  if (prepared.KOMA_API_KEY !== secrets.KOMA_API_KEY) { await writeFile(secretsPath, JSON.stringify(prepared, null, 2) + '\n', { mode: 0o600 }); await chmod(secretsPath, 0o600); }
  secrets = prepared;
  await writeFile(configPath, JSON.stringify(config, null, 2) + '\n');
  await access(wrangler);
  await ensureWranglerAuth();
  const bundle = await buildRuntimeBundle();
  config.vars.KOMA_RUNTIME_SOURCE_SHA256 = bundle.sha256;
  await writeFile(configPath, JSON.stringify(config, null, 2) + '\n');
  const existingBucket = config.r2_buckets?.find(item => item.binding === 'KOMA_IMAGES')?.bucket_name;
  if (existingBucket) {
    console.log('正在先上传新版 GPU 运行时源码包到 R2…');
    await run(['r2', 'object', 'put', existingBucket + '/runtime/source.tar.gz', '--file', bundle.path, '--content-type', 'application/gzip', '--remote', '--config', configPath]);
  }
  console.log('正在部署独立控制台，并自动准备 D1、KV、R2 和 GPU 管理…');
  await run(['deploy', '--config', configPath, '--secrets-file', secretsPath, '--keep-vars']);
  config = JSON.parse(await readFile(configPath, 'utf8'));
  config = await recoverProvisionedConfig(config, configPath);
  const bucket = config.r2_buckets.find(item => item.binding === 'KOMA_IMAGES')?.bucket_name;
  if (!bucket) throw new Error('R2 尚未创建，按 Cloudflare 提示启用 R2 后再次运行 npm run setup');
  if (bucket !== existingBucket) {
    await run(['r2', 'object', 'put', bucket + '/runtime/source.tar.gz', '--file', bundle.path, '--content-type', 'application/gzip', '--remote', '--config', configPath]);
  }
  console.log('部署完成。打开上方工作台地址并登录，在“配置引擎”页导入 Colab 或 Kaggle 凭据。');
  console.log('客户端 API Key 保存在本机 ' + secretsPath + '；更新请运行 npm run deploy。');
}
if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) main().catch(error => { console.error(error.message); process.exitCode = 1; });
