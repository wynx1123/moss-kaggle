import { ACCELERATOR_VRAM_GB, ColabClient, KaggleClient, PUBLIC_MODELS, RuntimeApiError, jsonFetch, kaggleCredentials, safeRuntimeError } from './runtime-providers.js';
import { WorkflowError } from './workflows.js';

const utf8 = new TextEncoder();
const DEFAULT_POLICY = { idle_minutes: 30, auto_start: true, startup_minutes: 30, max_runtime_minutes: 120 };
const TERMINAL_KAGGLE = new Set(['COMPLETE', 'ERROR', 'CANCEL_ACKNOWLEDGED']);
const hex = bytes => Array.from(new Uint8Array(bytes), value => value.toString(16).padStart(2, '0')).join('');
const randomId = () => crypto.randomUUID().replaceAll('-', '');
export const digest = async value => hex(await crypto.subtle.digest('SHA-256', utf8.encode(value)));
function sorted(value) {
  if (Array.isArray(value)) return value.map(sorted);
  if (value && typeof value === 'object') return Object.fromEntries(Object.keys(value).sort().map(key => [key, sorted(value[key])]));
  return value;
}
export async function signed(key, purpose, payload) {
  const imported = await crypto.subtle.importKey('raw', utf8.encode(key), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const raw = JSON.stringify(sorted(payload)).replace(/[\u007f-\uffff]/g, c => '\\u' + c.charCodeAt(0).toString(16).padStart(4, '0'));
  return hex(await crypto.subtle.sign('HMAC', imported, utf8.encode(purpose + '\n' + raw)));
}
export async function equalSecret(left, right) { return typeof left === 'string' && typeof right === 'string' && await digest(left) === await digest(right); }

export function validatePolicy(values) {
  if (!values || typeof values !== 'object' || Array.isArray(values)) throw new RuntimeApiError('power policy', 400);
  for (const [name, value] of Object.entries(values)) {
    if (!(name in DEFAULT_POLICY)) throw new RuntimeApiError('power policy field', 400);
    if (name === 'auto_start' ? typeof value !== 'boolean' : !Number.isInteger(value) || value < (name === 'idle_minutes' ? 0 : 1) || value > (name === 'idle_minutes' ? 1440 : 720))
      throw new RuntimeApiError('power policy value', 400);
  }
  return values;
}

export function publicRuntime(state) {
  const { provider, phase, detail, endpoint, desired, policy, boot_at, since, confirmed_at, activity, quota,
    request_id, instance, last_error, runtime_url, queue_attempt, next_retry_at, gpu_accelerator, gpu_vram_gb, max_concurrency } = state;
  return { runtime_provider: provider, runtime_managed: true, provider, phase, detail, endpoint,
    ...(state.node_id ? { node_id: state.node_id, account_id: state.account_id } : {}),
    desired, policy, power_policy: { ...policy, desired }, boot_at, since, confirmed_at, activity, quota, request_id, instance, last_error,
    runtime_url, stop_requested: desired === 'off' && phase !== 'off',
    queue_attempt: Number(queue_attempt || 0), next_retry_at: Number(next_retry_at || 0),
    gpu_accelerator: gpu_accelerator || null, gpu_vram_gb: gpu_vram_gb ?? null,
    max_concurrency: Number(max_concurrency || 1),
    comfy_proxy_available: phase === 'ready' && Boolean(state.url),
    elapsed: boot_at ? Math.max(0, Date.now() / 1000 - boot_at) : 0,
    kaggle: state.kaggle_status || (provider === 'colab' ? 'COLAB' : 'UNKNOWN'),
    url: state.url || '', confirmed: phase === 'off' && Boolean(confirmed_at),
    control_pending: Boolean(state.pending_allocation || state.submit_uncertain) };
}

export function bootstrapCode({ provider, controlUrl, requestId, ticket, background = false, marker = '' }) {
  // The notebook stores a single-use ticket, never the long-lived OAuth/API key.
  const code = `import json,pathlib,urllib.request,hashlib,tarfile,subprocess,sys,runpy,os
_koma_request_id=${JSON.stringify(requestId)}
_koma_control=${JSON.stringify(controlUrl)}
_koma_body=json.dumps({'ticket':${JSON.stringify(ticket)},'request_id':_koma_request_id,'provider':${JSON.stringify(provider)}}).encode()
_koma_req=urllib.request.Request(_koma_control+'/api/runtime-bootstrap',data=_koma_body,headers={'Content-Type':'application/json','User-Agent':'Mozilla/5.0'})
with urllib.request.urlopen(_koma_req,timeout=30) as _koma_response: _koma_config=json.loads(_koma_response.read())
_koma_work=pathlib.Path('/content/koma-edge' if ${JSON.stringify(provider)}=='colab' else '/kaggle/working/koma-edge')
_koma_work.mkdir(parents=True,exist_ok=True)
_koma_archive=_koma_work/'source.tar.gz'
_koma_source_req=urllib.request.Request(_koma_config['source_url'],headers={'User-Agent':'Mozilla/5.0'})
with urllib.request.urlopen(_koma_source_req,timeout=120) as _koma_source_response, _koma_archive.open('wb') as _koma_source_file:
 import shutil as _koma_shutil; _koma_shutil.copyfileobj(_koma_source_response,_koma_source_file)
if hashlib.sha256(_koma_archive.read_bytes()).hexdigest()!=_koma_config['source_sha256']: raise RuntimeError('MOSS source checksum mismatch')
_koma_root=_koma_work/'source'; _koma_root.mkdir(exist_ok=True)
with tarfile.open(_koma_archive) as _koma_tar: _koma_tar.extractall(_koma_root,filter='data')
_koma_config_path=_koma_work/'runtime.json'; _koma_config_path.write_text(json.dumps(_koma_config)); _koma_config_path.chmod(0o600)
`;
  if (background) return code + `with (_koma_work/'runtime.log').open('ab') as _koma_log:
 _koma_process=subprocess.Popen([sys.executable,'-u',str(_koma_root/'cloudflare/runtime-bootstrap/main.py'),str(_koma_config_path)],stdout=_koma_log,stderr=subprocess.STDOUT,start_new_session=True)
print(${JSON.stringify(marker)})
`;
  return code + `sys.argv=[str(_koma_root/'cloudflare/runtime-bootstrap/main.py'),str(_koma_config_path)]
runpy.run_path(sys.argv[0],run_name='__main__')
`;
}

export function kaggleNotebook(code) {
  return { cells: [{ cell_type: 'code', metadata: {}, execution_count: null, outputs: [], source: code }],
    metadata: { kernelspec: { display_name: 'Python 3', language: 'python', name: 'python3' }, language_info: { name: 'python' } }, nbformat: 4, nbformat_minor: 5 };
}

export class RuntimeController {
  constructor(ctx, env, dependencies = {}) {
    this.ctx = ctx; this.env = env; this.fetch = dependencies.fetch || fetch;
    this.now = dependencies.now || Date.now;
    this.configLoader = dependencies.loadCredentials || (async () => (await import('./storage.js')).loadDeploymentCredentials(env));
    this.workflowLoader = dependencies.loadWorkflow || (async provider => (await import('./storage.js')).getActiveWorkflow(env, provider));
    this.workflowByName = dependencies.workflowByName || (async name => (await import('./storage.js')).getWorkflow(env, name));
    this.dependencyLoader = dependencies.loadDependencyCredentials || (async () => (await import('./storage.js')).loadCredentials(env));
    this.syncWorkflow = dependencies.syncWorkflow || (async context => (await import('./workflows.js')).ensureWorkflowSync(context));
    this.persistResult = dependencies.persistResult || (async (context, result, body) => (await import('./gateway.js')).persistGatewayResult(context, result, body));
    this.active = false;
  }
  async initialize(provider) {
    const name = provider || this.ctx.id?.name;
    return this.ctx.storage.transaction(async storage => {
      const existing = await storage.get('runtime');
      if (existing) {
        if (name && existing.provider !== name) throw new RuntimeApiError('provider ownership', 409);
        return existing;
      }
      if (!['kaggle', 'colab'].includes(name)) throw new RuntimeApiError('runtime provider', 400);
      const state = { provider: name, phase: 'off', desired: 'off', confirmed_at: 0, since: this.now() / 1000,
        detail: 'GPU 尚未启动', policy: { ...DEFAULT_POLICY }, endpoint: '', pending_allocation: '', url: '', gateway_key: randomId() + randomId() };
      await storage.put('runtime', state); return state;
    });
  }
  async read() { const state = await this.ctx.storage.get('runtime'); if (!state) throw new RuntimeApiError('runtime not initialized', 409); return state; }
  async update(values) {
    return this.ctx.storage.transaction(async storage => {
      const old = await storage.get('runtime');
      const next = { ...old, ...values, updated_at: this.now() / 1000 };
      if (values.phase && values.phase !== old.phase) next.since = this.now() / 1000;
      await storage.put('runtime', next); return next;
    });
  }
  async schedule(delay = 1000) {
    const next = this.now() + delay, existing = await this.ctx.storage.getAlarm();
    if (!existing || next < existing) await this.ctx.storage.setAlarm(next);
  }
  async snapshot(provider) {
    const state = await this.initialize(provider);
    const { start_config, bootstrap_ticket, bootstrap_hash, allocation_token, assignment, ...snapshot } = state;
    return snapshot;
  }
  async publicSnapshot(provider) { return publicRuntime(await this.initialize(provider)); }
  async bindManagedNode(nodeId) {
    if (typeof nodeId !== 'string' || !/^[A-Za-z0-9_.-]{1,100}$/.test(nodeId)) throw new RuntimeApiError('managed node id', 400);
    const node = await (await import('./studio-store.js')).getRecord(this.env, 'nodes', nodeId);
    if (!node?.managed || node.provider !== 'colab') throw new RuntimeApiError('managed Colab node unavailable', 404);
    const state = await this.initialize('colab');
    if (state.node_id && state.node_id !== nodeId || state.node_id && state.account_id !== node.account_id && (!['off','error'].includes(state.phase) || state.endpoint || state.pending_allocation)) throw new RuntimeApiError('managed node binding in use', 409);
    await this.update({ node_id: nodeId, account_id: node.account_id,
      ...(state.account_id !== node.account_id ? { start_config: {}, boot_at: 0 } : {}) }); return { ok: true };
  }
  async sampleUsage(provider, mode = 'idle') {
    const state = await this.initialize(provider);
    if (provider !== 'colab' || !['image','video','llm','idle'].includes(mode)) throw new RuntimeApiError('Colab consumption sampling unavailable', 400);
    const config = state.node_id
      ? { ...this.env, KOMA_COLAB_OAUTH: JSON.stringify(await (await import('./colab-oauth.js')).getColabAccountCredentials(this.env, state.account_id)) }
      : { ...this.env, ...await this.configLoader(), ...state.start_config };
    const client = new ColabClient(config, this.ctx.storage, this.fetch);
    const raw = await client.call('ccu-info');
    const remaining = raw.currentBalance ?? raw.current_balance ?? raw.remainingBalance ?? raw.remaining_balance ?? raw.balance ?? raw.ccu_balance ?? raw.remaining ?? raw.computeUnits ?? raw.compute_units;
    const burn_rate = raw.consumptionRateHourly ?? raw.burnRate ?? raw.burn_rate ?? raw.consumptionRate ?? raw.consumption_rate ?? raw.currentConsumptionRate ?? 0;
    if (typeof remaining !== 'number' || !Number.isFinite(remaining) || remaining < 0 || typeof burn_rate !== 'number' || !Number.isFinite(burn_rate) || burn_rate < 0) throw new RuntimeApiError('Colab consumption schema', 502);
    let credentials; try { credentials = typeof config.KOMA_COLAB_OAUTH === 'string' ? JSON.parse(config.KOMA_COLAB_OAUTH) : config.KOMA_COLAB_OAUTH; } catch {}
    const account_id = state.account_id || await (await import('./colab-oauth.js')).findColabAccountId(this.env, credentials) || 'colab_' + (await digest(credentials?.refresh_token || 'unconfigured')).slice(0, 16);
    if(this.env.KOMA_DB){
      const {saveRecord}=await import('./studio-store.js');
      await saveRecord(this.env,'usage-node-mode',state.node_id||'primary-colab',{account_id,mode,timestamp:this.now(),boot_at:state.boot_at||0});
      const active=(await this.env.KOMA_DB.prepare("SELECT json_extract(value,'$.mode') AS mode FROM studio_records WHERE kind='usage-node-mode' AND json_extract(value,'$.account_id')=? AND json_extract(value,'$.timestamp')>=?").bind(account_id,this.now()-150000).all()).results||[];
      mode=['video','image','llm','idle'].find(candidate=>active.some(item=>item.mode===candidate))||mode;
    }
    return { account_id, mode, timestamp: this.now(), remaining, burn_rate };
  }
  async settings(provider, changes) {
    const state = await this.initialize(provider);
    if (changes) await this.update({ policy: { ...state.policy, ...validatePolicy(changes) } });
    const fresh = await this.read();
    return { ...fresh.policy, desired: fresh.desired, activity: fresh.activity || null,
      elapsed: fresh.boot_at ? this.now() / 1000 - fresh.boot_at : 0, stop_requested: fresh.desired === 'off' && fresh.phase !== 'off' };
  }
  async power(provider, action, origin, base) {
    const state = await this.initialize(provider);
    if (!['on', 'off'].includes(action)) throw new RuntimeApiError('power action', 400);
    if (action === 'off') {
      await this.ctx.storage.transaction(async storage => {
        const current = await storage.get('runtime');
        await storage.put('runtime', { ...current, desired: 'off', phase: current.phase === 'off' ? 'off' : 'stopping',
          intent_revision: (current.intent_revision || 0) + 1, updated_at: this.now() / 1000, detail: '正在核实并释放本控制台拥有的 GPU' });
      });
      await this.schedule(); return { ok: true, confirmed: state.phase === 'off' && Boolean(state.confirmed_at), action };
    }
    if (await (await import('./studio-store.js')).budgetBlocked(this.env)) throw new RuntimeApiError('CU 预算保护已暂停开机，请调整预算后重试',409);
    if (state.phase !== 'off' && state.phase !== 'error') return { ok: true, confirmed: state.phase === 'ready', action, message: '当前开机请求已记录' };
    if (state.endpoint || state.pending_allocation || state.submit_uncertain) throw new RuntimeApiError('previous ownership unresolved', 409);
    const configured = { ...this.env, ...await this.configLoader() };
    if (state.node_id) {
      const node = await (await import('./studio-store.js')).getRecord(this.env, 'nodes', state.node_id);
      if (!node?.managed || node.provider !== 'colab' || node.account_id !== state.account_id) throw new RuntimeApiError('managed node binding changed', 409);
      if (node.deploy_profile === 'llm-only') throw new RuntimeApiError('Cloudflare 托管节点暂不支持纯 LLM 部署，请使用本地控制台托管 Colab 或连接外部 LLM 网关', 409);
      const credentials = await (await import('./colab-oauth.js')).getColabAccountCredentials(this.env, node.account_id);
      Object.assign(configured, { KOMA_COLAB_OAUTH: JSON.stringify(credentials), KOMA_COLAB_ACCELERATOR: node.accelerator || 'T4', KOMA_COLAB_HIGH_RAM: node.high_ram ? '1' : '0', KOMA_COLAB_AUTO_QUEUE: node.auto_queue ? '1' : '0', KOMA_COLAB_MIN_VRAM_GB: String(node.min_vram_gb || 0), KOMA_DUAL_PORT: node.dual_port ? '1' : '0', ...(node.model_dataset ? { KOMA_MODEL_DATASET: node.model_dataset } : {}) });
      if (node.deploy_profile === 'video') configured.KOMA_MODEL_DATASET = '';
    }
    const keys = ['KOMA_COLAB_OAUTH', 'KOMA_KAGGLE_CREDENTIALS', 'KOMA_KAGGLE_USERNAME', 'KOMA_KAGGLE_KEY', 'KOMA_KAGGLE_API_TOKEN',
      'KOMA_KAGGLE_KERNEL', 'KOMA_MODEL_DATASET', 'KOMA_COLAB_ACCELERATOR', 'KOMA_COLAB_HIGH_RAM', 'KOMA_COLAB_AUTO_QUEUE',
      'KOMA_COLAB_MIN_VRAM_GB', 'KOMA_DUAL_PORT', 'KOMA_RUNTIME_SOURCE_URL', 'KOMA_RUNTIME_SOURCE_SHA256'];
    const config = Object.fromEntries(keys.filter(key => configured[key] !== undefined).map(key => [key, configured[key]]));
    let accountId = state.node_id ? state.account_id : '';
    if (provider === 'colab' && !accountId) { let oauth; try { oauth = typeof config.KOMA_COLAB_OAUTH === 'string' ? JSON.parse(config.KOMA_COLAB_OAUTH) : config.KOMA_COLAB_OAUTH; } catch {} accountId = await (await import('./colab-oauth.js')).findColabAccountId(this.env, oauth); }
    // Validate source and essential credentials before applying any GPU request.
    config.KOMA_RUNTIME_SOURCE_URL ||= new URL('/api/runtime-source', origin).href;
    if (!config.KOMA_RUNTIME_SOURCE_SHA256 && this.env.KOMA_IMAGES) {
      const source = await this.env.KOMA_IMAGES.head('runtime/source.tar.gz');
      config.KOMA_RUNTIME_SOURCE_SHA256 = source?.customMetadata?.sha256;
    }
    if (!/^https:\/\//.test(config.KOMA_RUNTIME_SOURCE_URL || '') || !/^[a-f0-9]{64}$/.test(config.KOMA_RUNTIME_SOURCE_SHA256 || ''))
      throw new RuntimeApiError('runtime source is not published', 503);
    config.KOMA_MODEL_DATASET ??= PUBLIC_MODELS;
    const workflowMode = config.KOMA_MODEL_DATASET === '';
    const publicModels = config.KOMA_MODEL_DATASET === PUBLIC_MODELS;
    // Dataset models do not include every custom node/model in the selected
    // workflow. Freeze that selection in both modes so bootstrap installs it.
    const active = await this.workflowLoader(provider);
    if (workflowMode && !active) throw new RuntimeApiError('请先导入并选择工作流，或在配置页指定模型数据集', 409);
    if (provider === 'kaggle' || (!workflowMode && !publicModels)) {
      const credentials = kaggleCredentials(config);
      if (!credentials.username || !credentials.key) throw new RuntimeApiError(provider === 'kaggle' ? '请先配置 Kaggle 凭据' : '私有模型数据集需要 Kaggle 凭据，可切换为公开模型', 401);
      if (provider === 'kaggle') config.KOMA_KAGGLE_KERNEL = new KaggleClient(config).ref();
    }
    if (provider === 'colab' && !config.KOMA_COLAB_OAUTH) throw new RuntimeApiError('Colab OAuth configuration required', 401);
    const source = new URL(origin);
    if (source.protocol !== 'https:' && !['localhost', '127.0.0.1'].includes(source.hostname)) throw new RuntimeApiError('HTTPS controller required', 400);
    const requestId = randomId(), ticket = randomId() + randomId();
    const next = { desired: 'on', phase: 'booting', detail: '正在申请 GPU 并部署独立网关', request_id: requestId, account_id: accountId,
      instance: randomId(), gateway_key: randomId() + randomId(), bootstrap_ticket: ticket, bootstrap_hash: await digest(ticket),
      bootstrap_expires: this.now() / 1000 + state.policy.startup_minutes * 60,
      start_config: config, origin: source.origin, base, control_url: source.origin + (base || '') + (state.node_id ? '/__node/' + state.node_id : ''),
      boot_at: this.now() / 1000, confirmed_at: 0, ready_at: 0, last_error: null, bootstrap_claimed: false,
      deploy_dispatched: false, deployment_uncertain: false, allocation_started: false, allocation_inflight_until: 0,
      submit_uncertain: false, kaggle_version: null, kaggle_session_id: null, kaggle_owned_latest: false,
      kernel_id: '', assignment: null, activity: null, provider_checked_at: 0,
      queue_attempt: 0, next_retry_at: 0, gpu_accelerator: null, gpu_vram_gb: null, max_concurrency: config.KOMA_DUAL_PORT === '1' ? 2 : 1,
      setup_mode: workflowMode ? 'workflow' : publicModels ? 'huggingface' : 'dataset', boot_workflow: active ? { name: active.name, workflow_hash: active.workflow_hash } : null };
    const applied = await this.ctx.storage.transaction(async storage => {
      const current = await storage.get('runtime');
      if ((current.intent_revision || 0) !== (state.intent_revision || 0) || !['off', 'error'].includes(current.phase) || current.endpoint || current.pending_allocation || current.submit_uncertain) return false;
      await storage.put('runtime', { ...current, ...next, since: this.now() / 1000, updated_at: this.now() / 1000 }); return true;
    });
    await this.schedule(); return { ok: true, confirmed: false, action, request_id: applied ? requestId : (await this.read()).request_id, message: 'GPU 开机请求已保存' };
  }
  clients(state) {
    const config = { ...this.env, ...state.start_config };
    return { colab: new ColabClient(config, this.ctx.storage, this.fetch), kaggle: new KaggleClient(config, this.fetch) };
  }
  async bootstrap(body) {
    const state = await this.read();
    if (state.desired !== 'on' || body.request_id !== state.request_id || body.provider !== state.provider ||
        !state.bootstrap_hash || this.now() / 1000 >= state.bootstrap_expires || await digest(String(body.ticket || '')) !== state.bootstrap_hash)
      throw new RuntimeApiError('startup ticket expired or used', 403);
    const sourceTicket = randomId() + randomId();
    const config = state.start_config;
    const workflow = state.boot_workflow ? await this.workflowByName(state.boot_workflow.name) : null;
    if (state.boot_workflow && workflow?.workflow_hash !== state.boot_workflow.workflow_hash)
      throw new RuntimeApiError('启动工作流已改变，请停止并重新开机', 409);
    const downloadCredentials = workflow ? await this.dependencyLoader() : undefined;
    const sourceHash = await digest(sourceTicket);
    // Validate dependencies before consuming the ticket; one transaction claims
    // it and rechecks ownership if another bootstrap or a stop happened meanwhile.
    await this.ctx.storage.transaction(async storage => {
      const current = await storage.get('runtime');
      if (current.desired !== 'on' || current.request_id !== state.request_id || current.bootstrap_hash !== state.bootstrap_hash ||
          this.now() / 1000 >= current.bootstrap_expires) throw new RuntimeApiError('startup ticket expired or used', 403);
      await storage.put('runtime', { ...current, bootstrap_hash: '', bootstrap_ticket: '', bootstrap_claimed: true,
        deployment_uncertain: false, source_ticket_hash: sourceHash, source_ticket_expires: this.now() / 1000 + 20 * 60,
        updated_at: this.now() / 1000 });
    });
    const sourceUrl = new URL(config.KOMA_RUNTIME_SOURCE_URL);
    sourceUrl.searchParams.set('provider', state.provider);
    if (state.node_id) sourceUrl.searchParams.set('node_id', state.node_id);
    sourceUrl.searchParams.set('request_id', state.request_id);
    sourceUrl.searchParams.set('source_token', sourceTicket);
    return { provider: state.provider, request_id: state.request_id, instance: state.instance, kernel: state.provider === 'colab' ? 'colab:koma-cloudflare' : new KaggleClient(config).ref(),
      control_url: state.control_url, gateway_key: state.gateway_key, policy: state.policy,
      source_url: sourceUrl.href, source_sha256: config.KOMA_RUNTIME_SOURCE_SHA256,
      model_dataset: config.KOMA_MODEL_DATASET ?? PUBLIC_MODELS,
      setup_mode: state.setup_mode || 'dataset', workflow_bundle: workflow?.bundle,
      download_credentials: downloadCredentials,
      kaggle_credentials: state.provider === 'colab' && state.setup_mode === 'dataset' ? kaggleCredentials(config) : undefined };
  }
  async checkSourceTicket(token, requestId) {
    const state = await this.read();
    return state.desired === 'on' && requestId === state.request_id && this.now() / 1000 < state.source_ticket_expires &&
      typeof token === 'string' && await digest(token) === state.source_ticket_hash;
  }
  async policyProof(challenge, kernel, kind = 'policy') {
    const state = await this.read();
    const expected = state.provider === 'colab' ? 'colab:koma-cloudflare' : this.clients(state).kaggle.ref();
    if (kernel !== expected || !/^[a-f0-9]{32}$/.test(challenge)) throw new RuntimeApiError('power challenge', 404);
    const payload = { challenge, kernel, desired: state.desired, ...(kind === 'policy' ? { policy: state.policy } : {}) };
    return { ...payload, proof: await signed(state.gateway_key, 'koma-power-v1', payload) };
  }
  async runtimeReport(body, authorization) {
    const state = await this.read();
    if (!await equalSecret(authorization, state.gateway_key) || body.request_id !== state.request_id || state.desired !== 'on')
      throw new RuntimeApiError('runtime report authentication', 403);
    const details = { installing_environment: '正在安装 ComfyUI 环境', verifying_models: '正在校验 GPU 模型文件', installing_workflow: '正在安装当前工作流的模型和节点', workflow_needs_input: '工作流文件缺少下载来源，请提供模型链接或访问令牌', starting_engine: '正在启动 ComfyUI 引擎', gateway_ready: '独立 GPU 网关已启动', runtime_setup_failed: 'GPU 部署失败，正在释放运行时' };
    if (!(body.detail in details) || !['deploying', 'ready', 'error'].includes(body.phase)) throw new RuntimeApiError('runtime report schema', 400);
    if (body.phase === 'ready') {
      if (body.instance !== state.instance || !/^https:\/\/[a-z0-9-]+\.trycloudflare\.com$/.test(body.url || '')) throw new RuntimeApiError('runtime gateway URL', 400);
      const health = await this.checkIdentity({ ...state, url: body.url });
      await this.update({ phase: 'ready', detail: '独立 Cloudflare 网关就绪', url: body.url, ready_at: this.now() / 1000,
        ...(health?.gpu_name ? { gpu_accelerator: health.gpu_name } : {}),
        ...(typeof health?.vram_total_gb === 'number' ? { gpu_vram_gb: health.vram_total_gb } : {}),
        ...(typeof health?.max_concurrency === 'number' ? { max_concurrency: health.max_concurrency } : {}),
        runtime_url: state.provider === 'kaggle' ? 'https://www.kaggle.com/code/' + this.clients(state).kaggle.ref() : 'https://colab.research.google.com/' });
      if (this.env.KOMA_DB && state.phase !== 'ready') await (await import('./studio-pool.js')).emitStudioEvent({ env: this.env, provider: state.provider, origin: state.origin, base: state.base, fetcher: this.fetch }, 'gpu_ready', { message: 'GPU 已就绪' }, 'ready_' + state.request_id);
    } else if (body.phase === 'error') await this.update({ phase: 'stopping', desired: 'off', detail: body.error_type === 'ModelDatasetAccessError' ? '模型数据集不可访问，请授权或在配置页更换；正在释放 GPU' : details[body.detail], last_error: { type: /^[A-Za-z0-9_]+$/.test(body.error_type || '') ? body.error_type : 'RuntimeError' } });
    else await this.update({ phase: 'deploying', detail: details[body.detail], model_progress: body.verified_models ? { verified: body.verified_models, total: body.model_count } : null });
    await this.schedule(); return { ok: true };
  }
  async gateway(state, path, method = 'GET', body, timeout = 20000) {
    if (!state.url) throw new RuntimeApiError('GPU gateway not ready', 503);
    return jsonFetch(this.fetch, state.url + path, { method, headers: { Authorization: 'Bearer ' + state.gateway_key,
      'Content-Type': 'application/json', Accept: 'application/json' }, ...(body !== undefined ? { body: JSON.stringify(body) } : {}) }, timeout);
  }
  async checkIdentity(state) {
    const challenge = randomId(), kernel = state.provider === 'colab' ? 'colab:koma-cloudflare' : this.clients(state).kaggle.ref();
    const identity = await this.gateway(state, '/identity?challenge=' + challenge);
    const payload = { challenge, instance: state.instance, kernel };
    if (identity.challenge !== challenge || identity.instance !== state.instance || identity.kernel !== kernel ||
        !await equalSecret(identity.proof, await signed(state.gateway_key, 'koma-identity-v1', payload))) throw new RuntimeApiError('gateway ownership proof', 403);
    const health = await this.gateway(state, '/health');
    if (!health.comfy_ready) throw new RuntimeApiError('ComfyUI not ready', 503);
    return health;
  }
  async stop(state) {
    const { colab, kaggle } = this.clients(state);
    if (state.provider === 'colab') {
      let endpoint = state.endpoint;
      if (state.pending_allocation) {
        const assignment = await colab.reconcile(state.pending_allocation);
        if (assignment.endpoint) { endpoint = assignment.endpoint; await this.update({ endpoint, pending_allocation: '', assignment }); }
        else {
          // A POST may still complete. Do not erase its UUID during the HTTP wait.
          if (state.allocation_inflight_until > this.now()) return;
          await this.update({ pending_allocation: '' });
        }
      }
      const assignments = await colab.list();
      if (endpoint && assignments.some(item => item.endpoint === endpoint)) { await colab.release(endpoint); return; }
      await this.finishOff();
    } else {
      if (!state.kaggle_version && !state.kaggle_owned_latest) {
        if (state.submit_uncertain) { await this.reconcileKaggle(state); return; }
        await this.finishOff(); return;
      }
      const status = await kaggle.status(state.kaggle_version);
      await this.update({ kaggle_status: status });
      if (TERMINAL_KAGGLE.has(status)) { await this.finishOff(); return; }
      if (state.kaggle_session_id) await kaggle.cancel(state.kaggle_session_id);
      if (state.url) {
        const activity = await this.gateway(state, '/activity');
        if (activity.pending === 0) await this.gateway(state, '/shutdown', 'POST', {});
      }
      // A signed notebook watchdog receives desired=off while queued/deploying.
      // Only terminal status of this owned version confirms release.
    }
  }
  async finishOff() {
    await this.update({ desired: 'off', phase: 'off', detail: '官方平台已确认本控制台 GPU 运行结束',
      endpoint: '', pending_allocation: '', url: '', assignment: null, confirmed_at: this.now() / 1000,
      start_config: {}, boot_at: 0, allocation_started: false,
      bootstrap_hash: '', bootstrap_ticket: '', submit_uncertain: false, allocation_inflight_until: 0 });
    const jobs = await this.ctx.storage.list({ prefix: 'job:' });
    for (const [key, job] of jobs) if (!['complete', 'error'].includes(job.phase)) await this.ctx.storage.put(key, { ...job, phase: 'error', error: { message: 'GPU 已停止，任务未完成；未重复提交' } });
  }
  async reconcileKaggle(state) {
    const metadata = await this.clients(state).kaggle.currentMetadata();
    const source = metadata.blob?.source || '';
    if (!source.includes(state.request_id)) return false;
    await this.update({ kaggle_owned_latest: true, submit_uncertain: false,
      kaggle_version: metadata.versionNumber || metadata.metadata?.currentVersionNumber || metadata.metadata?.versionNumber || null });
    return true;
  }
  async bootColab(state) {
    let stage = 'colab-client';
    try {
    const { colab } = this.clients(state);
    const config = { ...this.env, ...state.start_config };
    const autoQueue = ['1', 'true', 'yes'].includes(String(config.KOMA_COLAB_AUTO_QUEUE || '').trim().toLowerCase());
    const minVramGb = Math.max(0, Number(config.KOMA_COLAB_MIN_VRAM_GB || 0) || 0);
    if (!state.endpoint) {
      if (autoQueue && Number(state.next_retry_at || 0) > this.now() / 1000) return;
      if (!state.pending_allocation) { await this.update({ pending_allocation: crypto.randomUUID(), next_retry_at: 0 }); return; }
      const result = await colab.reconcile(state.pending_allocation);
      if (result.endpoint) {
        const checked = await this.guardAssignedColabVram(colab, state, result, { minVramGb, autoQueue });
        if (!checked) return;
        await this.update({ endpoint: result.endpoint, assignment: result, pending_allocation: '', allocation_inflight_until: 0,
          gpu_accelerator: checked.accelerator, gpu_vram_gb: checked.vramGb, queue_attempt: 0, next_retry_at: 0, phase: 'deploying' });
        return;
      }
      if (state.allocation_started) return; // Uncertain allocation only reconciles; never blindly repeats POST.
      if (!result.token) throw new RuntimeApiError('colab allocation handshake', 502);
      await this.update({ allocation_started: true, allocation_inflight_until: this.now() + 15 * 60 * 1000 });
      let assignment;
      try { assignment = await colab.allocate(state.pending_allocation, result.token); }
      catch (error) {
        // A definite refusal still requires an official query before dropping ownership.
        if (error instanceof RuntimeApiError && [402,403,412,429].includes(error.status)) {
          const reconciled = await colab.reconcile(state.pending_allocation);
          if (reconciled.endpoint) assignment = reconciled;
          else { error.allocation_rejected = Boolean(reconciled.token); throw error; }
        } else throw error;
      }
      const checked = await this.guardAssignedColabVram(colab, state, assignment, { minVramGb, autoQueue });
      if (!checked) return;
      await this.update({ endpoint: assignment.endpoint, assignment, pending_allocation: '', allocation_inflight_until: 0,
        gpu_accelerator: checked.accelerator, gpu_vram_gb: checked.vramGb, queue_attempt: 0, next_retry_at: 0, phase: 'deploying' });
      return;
    }
    if (state.deploy_dispatched || state.bootstrap_claimed) return;
    stage = 'colab-assignment-check';
    const assignment = (await colab.list()).find(item => item.endpoint === state.endpoint);
    if (!assignment) { await this.update({ phase: 'error', desired: 'off', endpoint: '', detail: 'Colab 运行时已结束，点击开机可重新部署' }); return; }
    stage = 'colab-kernel';
    const kernel = await colab.kernel(assignment, state.kernel_id);
    stage = 'colab-persist-dispatch';
    await this.update({ kernel_id: kernel.id, deploy_dispatched: true, deployment_uncertain: true, phase: 'deploying', detail: '正在下载源码并启动 Colab 部署' });
    const marker = 'KOMA_BOOTSTRAP_ACCEPTED_' + state.request_id;
    stage = 'colab-bootstrap-prepare';
    const code = bootstrapCode({ provider: 'colab', controlUrl: state.control_url,
      requestId: state.request_id, ticket: state.bootstrap_ticket, background: true, marker });
    stage = 'colab-execute';
    await colab.execute(assignment, kernel.id, code, marker);
    await this.update({ deployment_uncertain: false });
    } catch (error) { error.koma_stage ||= stage; throw error; }
  }
  async guardAssignedColabVram(colab, state, assignment, { minVramGb, autoQueue }) {
    const acc = String(assignment?.accelerator || state.start_config?.KOMA_COLAB_ACCELERATOR || 'T4').trim().toUpperCase();
    const vramGb = ACCELERATOR_VRAM_GB[acc] ?? null;
    if (minVramGb > 0 && vramGb !== null && vramGb < minVramGb) {
      try { await colab.release(assignment.endpoint); } catch {}
      const reason = `Colab 降级分配了 ${acc}（约 ${vramGb} GB < 显存下限 ${minVramGb} GB）`;
      if (autoQueue) {
        const attempt = Number(state.queue_attempt || 0) + 1;
        const delaySec = Math.min(60, 20 + 10 * (attempt - 1));
        await this.update({
          endpoint: '', assignment: null, pending_allocation: '', allocation_started: false, allocation_inflight_until: 0,
          phase: 'booting', queue_attempt: attempt, next_retry_at: this.now() / 1000 + delaySec,
          detail: `${reason}，已自动释放并继续排队抢卡（第 ${attempt} 次，约 ${delaySec}s 后重试）`,
        });
      } else {
        await this.update({
          endpoint: '', assignment: null, pending_allocation: '', allocation_started: false, allocation_inflight_until: 0,
          desired: 'off', phase: 'stopping', detail: `${reason}，已自动释放 GPU`,
          last_error: { type: 'VramGuardError', status: 409 },
        });
      }
      return null;
    }
    return { accelerator: acc, vramGb };
  }
  async bootKaggle(state) {
    const { kaggle } = this.clients(state);
    if (state.submit_uncertain) { await this.reconcileKaggle(state); return; }
    if (state.kaggle_version || state.kaggle_owned_latest) {
      const status = await kaggle.status(state.kaggle_version); await this.update({ kaggle_status: status });
      if (TERMINAL_KAGGLE.has(status)) await this.update({ phase: 'error', desired: 'off', detail: 'Kaggle 已结束本次运行，请检查模型和启动配置' });
      return;
    }
    const quota = await kaggle.quota();
    if (quota.available_seconds < 180) throw new RuntimeApiError('Kaggle GPU quota below 3 minutes', 429);
    const seconds = Math.min(state.policy.max_runtime_minutes * 60, Math.floor(quota.available_seconds - 60));
    await this.update({ submit_uncertain: true, quota: { ...quota, session_limit_seconds: seconds }, phase: 'booting', detail: '正在提交私有 Kaggle GPU notebook' });
    const result = await kaggle.submit(kaggleNotebook(bootstrapCode({ provider: 'kaggle', controlUrl: state.control_url,
      requestId: state.request_id, ticket: state.bootstrap_ticket })), seconds);
    await this.update({ submit_uncertain: false, kaggle_version: result.version, endpoint: `${result.ref}/${result.version}`,
      kaggle_kernel_id: result.kernel_id, phase: 'deploying', detail: 'Kaggle notebook 已提交，正在启动网关' });
  }
  async advance() {
    if (this.active) return;
    this.active = true;
    try {
      let state = await this.read();
      if (state.phase === 'off' && !state.endpoint && !state.pending_allocation && !state.submit_uncertain) return;
      if(state.desired!=='off'&&await (await import('./studio-store.js')).budgetBlocked(this.env)){
        await this.power(state.provider,'off',state.origin,state.base);state=await this.read();
      }
      if (state.desired === 'off') await this.stop(state);
      else {
        if (!state.ready_at && this.now() / 1000 - state.boot_at >= state.policy.startup_minutes * 60 ||
            this.now() / 1000 - state.boot_at >= state.policy.max_runtime_minutes * 60) {
          await this.update({ desired: 'off', phase: 'stopping', detail: '运行保护到期，正在确认释放 GPU' });
        } else if (state.phase === 'ready') {
          // Job progress is polled frequently, while official ownership checks
          // stay bounded to avoid turning every progress tick into an API query.
          if (this.now() / 1000 - (state.provider_checked_at || 0) >= 15) {
            if (state.provider === 'colab') {
              const alive = (await this.clients(state).colab.list()).some(item => item.endpoint === state.endpoint);
              if (!alive) { await this.finishOff(); return; }
            } else {
              const status = await this.clients(state).kaggle.status(state.kaggle_version);
              if (TERMINAL_KAGGLE.has(status)) { await this.finishOff(); return; }
            }
            await this.update({ provider_checked_at: this.now() / 1000 });
          }
          const activity = await this.gateway(state, '/activity');
          await this.update({ activity: { ...activity, checked_at: this.now() / 1000 }, last_error: null });
          if (activity.accepting === false) {
            // 网关已关闭任务入口（空闲关机、手动关机或引擎无响应）：它不会再接任务，
            // 保持 ready 只会让每次生成都被拒绝，同时继续占用 GPU。转入停止流程。
            await this.update({ desired: 'off', phase: 'stopping', detail: 'GPU 网关已停止接收任务，正在确认 GPU 释放' });
            return;
          }
          const hasJobs = [...(await this.ctx.storage.list({ prefix: 'job:' })).values()].some(job => !['complete', 'error'].includes(job.phase));
          if (state.provider === 'kaggle' && this.env.KOMA_DB && this.now() / 1000 - (state.quota_sampled_at || 0) >= 60) {
            await this.update({ quota_sampled_at: this.now() / 1000 });
            try {
              const quota = await this.clients(state).kaggle.quota(); await this.update({quota});
              const budget=(await (await import('./studio-store.js')).settingsFor(this.env)).budgets;
              if(budget.enabled && budget.low_remaining_kaggle_hours>0 && quota.available_seconds/3600<=budget.low_remaining_kaggle_hours) await (await import('./studio-pool.js')).emitStudioEvent(this.context(state),'quota_low',{message:'Kaggle 剩余 GPU 配额低于设置阈值'},'kaggle_quota_'+Math.floor(this.now()/3600000));
            } catch {}
          }
          if (state.provider === 'colab' && this.env.KOMA_DB && this.now() / 1000 - (state.usage_sampled_at || 0) >= 60) {
            await this.update({ usage_sampled_at: this.now() / 1000 });
            try {
              const jobs = [...(await this.ctx.storage.list({ prefix: 'job:' })).values()].filter(job => !['complete','error'].includes(job.phase));
              const mode = jobs.some(job => ['video','seedvr2'].includes(job.body?.job_type)) ? 'video' : jobs.length ? 'image' : Number(activity.llm?.active_chats)>0 ? 'llm' : 'idle';
              const sample = await this.sampleUsage(state.provider, mode);
              await (await import('./studio-pool.js')).recordUsage({ env: this.env, provider: state.provider, origin: state.origin, base: state.base, fetcher: this.fetch, runtimeState: state, requestPowerOff: () => this.power(state.provider, 'off', state.origin, state.base) }, sample);
              if ((await this.read()).desired === 'off') return;
            } catch {}
          }
          if (!hasJobs && state.policy.idle_minutes && activity.ready && !activity.pending && activity.idle_seconds >= state.policy.idle_minutes * 60) {
            if (this.env.KOMA_DB) await (await import('./studio-pool.js')).emitStudioEvent({ env: this.env, provider: state.provider, origin: state.origin, base: state.base, fetcher: this.fetch }, 'idle_shutdown', { message: 'GPU 空闲阈值已到，即将关机' }, 'idle_' + state.request_id);
            let stopped;
            try { stopped = await this.gateway(state, '/shutdown-if-idle', 'POST', { idle_seconds: state.policy.idle_minutes * 60 }); }
            catch (error) {
              // 409 = 网关复核后仍有任务或未到空闲时间，属正常拒绝。其他失败时网关
              // 可能已关闭任务入口却没写成停止文件；空闲时限已到，直接转入停止流程。
              if (!(error instanceof RuntimeApiError) || error.status !== 409) {
                await this.update({ desired: 'off', phase: 'stopping', detail: '空闲自动关机请求失败，正在停止并确认 GPU 释放',
                  last_error: { type: error.name || 'Error', status: error.status || 0 } });
                return;
              }
              stopped = { stopping: false };
            }
            if (stopped.stopping) await this.update({ desired: 'off', phase: 'stopping', detail: '空闲自动关机，正在确认 GPU 释放' });
          } else await this.drainJobs(state);
        } else if (state.provider === 'colab') await this.bootColab(state);
        else await this.bootKaggle(state);
      }
    } catch (error) {
      const state = await this.read();
      console.error('KOMA_COLAB_DIAGNOSTIC', JSON.stringify({ provider: state.provider,
        stage: error.koma_stage || 'runtime-advance', type: error.name || 'Error', status: error.status || 0,
        message: safeRuntimeError(error, state.start_config) }));
      const permanent = error instanceof RuntimeApiError && [400, 401, 403, 412, 429].includes(error.status);
      const autoQueue = state.provider === 'colab' && ['1', 'true', 'yes'].includes(String(state.start_config?.KOMA_COLAB_AUTO_QUEUE || this.env.KOMA_COLAB_AUTO_QUEUE || '').trim().toLowerCase());
      const queueRetryable = autoQueue && state.desired === 'on' && state.phase !== 'ready' && !state.endpoint &&
        (!state.allocation_started || error.allocation_rejected === true) &&
        error instanceof RuntimeApiError && [402, 403, 412, 429, 502, 503, 504].includes(error.status);
      if (queueRetryable) {
        const attempt = Number(state.queue_attempt || 0) + 1;
        const delaySec = Math.min(60, 20 + 10 * (attempt - 1));
        await this.update({
          pending_allocation: '', allocation_started: false, allocation_inflight_until: 0,
          phase: 'booting', queue_attempt: attempt, next_retry_at: this.now() / 1000 + delaySec,
          last_error: { type: error.name || 'Error', status: error.status || 0 },
          detail: `Colab 暂无可用 GPU，自动排队抢卡中（第 ${attempt} 次，约 ${delaySec}s 后重试）`,
        });
      } else {
        // Publish only controlled service/status/class fields, never response text.
        await this.update({ last_error: { type: error.name || 'Error', status: error.status || 0 },
          ...(permanent && state.desired === 'on' && state.phase !== 'ready' ? { desired: 'off', phase: 'stopping', detail: 'GPU 申请或部署失败，正在核实释放' } :
            { detail: state.desired === 'off' ? 'GPU 释放尚未确认，正在继续核实' : '平台连接暂不可达，保留原请求并重试查询' }) });
      }
    } finally {
      this.active = false;
      const state = await this.read();
      if (state.phase !== 'off') {
        const hasJobs = [...(await this.ctx.storage.list({ prefix: 'job:' })).values()].some(job => !['complete', 'error'].includes(job.phase));
        const retryDelayMs = state.next_retry_at ? Math.max(1000, Math.round(state.next_retry_at * 1000 - this.now())) : 0;
        await this.schedule(retryDelayMs > 0 ? retryDelayMs : (state.phase === 'ready' ? hasJobs ? 2000 : 15000 : 5000));
      }
    }
  }
  context(state) { return { env: this.env, provider: state.provider, origin: state.origin, base: state.base, runtime: state, fetcher: this.fetch,
    request: new Request(state.control_url + '/', { headers: { Authorization: 'Bearer ' + this.env.KOMA_API_KEY } }) }; }
  async submitGeneration(input) {
    if (!input || !['openai', 'nai','media'].includes(input.protocol) || !input.body || typeof input.body !== 'object') throw new RuntimeApiError('generation request', 400);
    if (await (await import('./studio-store.js')).budgetBlocked(this.env)) throw new RuntimeApiError('CU 预算保护已暂停生成，请调整预算后重试',409);
    const id = input.id || randomId();
    if (!/^[a-f0-9]{32}$/.test(id)) throw new RuntimeApiError('generation id', 400);
    const hash = await digest(JSON.stringify(sorted({ body: input.body, protocol: input.protocol })));
    const receipt = await this.ctx.storage.transaction(async storage => {
      const previous = await storage.get('job:' + id);
      if (previous) { if (previous.request_hash !== hash) throw new RuntimeApiError('generation idempotency conflict', 409); return { id, phase: previous.phase }; }
      const state = await storage.get('runtime');
      if (state?.phase !== 'ready' || state.desired !== 'on') throw new RuntimeApiError('GPU not ready', 503);
      const jobs = await storage.list({ prefix: 'job:' });
      if ([...jobs.values()].filter(job => !['complete', 'error'].includes(job.phase)).length >= 16) throw new RuntimeApiError('generation queue full', 429);
      await storage.put('job:' + id, { id, request_hash: hash, body: input.body, protocol: input.protocol,
        metadata: input.metadata || {}, origin: input.origin || state.origin, base: input.base || state.base,
        instance: state.instance, phase: 'queued', created_at: this.now() / 1000, submitted: false,
        gateway_body: input.protocol === 'openai' ? { ...input.body, response_format: 'url' } : input.body });
      return { id, phase: 'queued' };
    });
    await this.schedule(); return receipt;
  }
  async getGeneration(id) {
    if (!/^[a-f0-9]{32}$/.test(id)) throw new RuntimeApiError('generation id', 400);
    const job = await this.ctx.storage.get('job:' + id);
    if (!job) throw new RuntimeApiError('generation not found', 404);
    const { body, gateway_body, request_hash, instance, submitted, ...result } = job;
    return result;
  }
  async listGenerations() {
    const jobs = await this.ctx.storage.list({ prefix: 'job:' });
    return [...jobs.values()].map(job => ({ id: job.id, phase: job.phase, created_at: job.created_at, completed_at: job.completed_at, progress: job.progress })).sort((a, b) => b.created_at - a.created_at).slice(0, 100);
  }
  async cancelGeneration(id){
    if(!/^[a-f0-9]{32}$/.test(id))throw new RuntimeApiError('generation id',400);
    const job=await this.ctx.storage.get('job:'+id);if(!job)throw new RuntimeApiError('generation not found',404);
    if(['complete','error'].includes(job.phase))return {id,phase:job.phase};
    await this.ctx.storage.put('job:'+id,{...job,phase:'error',cancelled:true,error:{message:'任务已取消',status:409}});
    if(job.submitted){try{await this.gateway(await this.read(),'/koma-jobs/'+id+'/cancel','POST',{});}catch{}}
    return {id,phase:'error',cancelled:true};
  }
  async drainJobs(state) {
    const jobs = await this.ctx.storage.list({ prefix: 'job:' });
    const pending = [...jobs.values()].filter(job => !['complete', 'error'].includes(job.phase));
    // Keep a single gateway task active, so workflow switching cannot mutate an
    // already accepted job. The receipt remains durable while the browser leaves.
    const job = pending.find(job => job.submitted) || pending[0];
    if (!job) return;
    if (job.instance !== state.instance) { await this.ctx.storage.put('job:' + job.id, { ...job, phase: 'error', error: { message: '原 GPU 运行时已结束，未重复提交' } }); return; }
    const context = { ...this.context(state), origin: job.origin, base: job.base, job_id: job.id, created_at: job.created_at * 1000 };
    if (!job.submitted) {
      try { if(job.protocol==='media'){const {uploadMediaInputs}=await import('./media-jobs.js');await uploadMediaInputs(context,job.body,{...state,phase:'ready'});}else if(!job.body.workflow_bundle) await this.syncWorkflow(context); }
      catch (error) { await this.ctx.storage.put('job:' + job.id, { ...job, phase: 'error', error: { message: error instanceof RuntimeApiError || error instanceof WorkflowError ? error.message : '工作流依赖未就绪，尚未提交生成', status: error.status || 409,
        ...(error instanceof WorkflowError && error.report ? { report: error.report } : {}) } }); return; }
      // Persist the id before HTTP submission. Gateway POST is itself idempotent;
      // retrying the identical ID can recover a lost response without new compute.
      const claimed = await this.ctx.storage.transaction(async storage => {
        const current = await storage.get('runtime');
        if (current.desired !== 'on' || current.phase !== 'ready' || current.instance !== job.instance) return false;
        job.submitted = true; job.phase = 'running';
        await storage.put('job:' + job.id, job); return true;
      });
      if (!claimed) return;
    }
    let result;
    try { result = await this.gateway(state, '/koma-jobs/' + job.id); }
    catch (error) {
      if (!(error instanceof RuntimeApiError) || error.status !== 404) throw error;
      result = await this.gateway(state, '/koma-jobs', 'POST', { id: job.id, body: job.gateway_body, protocol: job.protocol });
    }
    if (result.phase === 'complete') {
      const current=await this.ctx.storage.get('job:'+job.id);if(current?.cancelled)return;
      const saved = await this.persistResult(context, result.result, job.body);
      const afterSave=await this.ctx.storage.get('job:'+job.id);if(afterSave?.cancelled)return;
      // Image payloads live in R2. Keep DO receipts small; protocol responses
      // reconstruct base64/ZIP from the verified R2 object when requested.
      const compact = value => {
        if (Array.isArray(value)) return value.map(compact);
        if (!value || typeof value !== 'object') return value;
        return Object.fromEntries(Object.entries(value).filter(([key]) => !(['b64_json', 'image'].includes(key) && value.url && value.name)).map(([key, child]) => [key, compact(child)]));
      };
      await this.ctx.storage.transaction(async storage=>{if((await storage.get('job:'+job.id))?.cancelled)return;await storage.put('job:' + job.id, { ...job, phase: 'complete', result: compact(saved), completed_at: this.now() / 1000, progress: result.progress || job.progress });});
    } else await this.ctx.storage.transaction(async storage=>{
      if((await storage.get('job:'+job.id))?.cancelled)return;
      if(result.phase==='error')await storage.put('job:'+job.id,{...job,phase:'error',error:{message:'GPU 生成失败，请检查媒体工作流与运行时状态',status:502}});
      else await storage.put('job:'+job.id,{...job,phase:'running',progress:result.progress||null});
    });
  }
}
