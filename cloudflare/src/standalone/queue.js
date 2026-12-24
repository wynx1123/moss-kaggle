import { authenticate, json, sameOrigin } from './auth.js';
import { freezeLoraSnapshot } from './civitai.js';
import { MediaJobError, validateMediaSnapshot, validateMediaSources } from './media-jobs.js';
import { getRecord, listRecords, budgetBlocked } from './studio-store.js';
import { selectNode, externalQueueRuntime, emitStudioEvent, routeRequirements } from './studio-pool.js';
import { videoNodeJson } from './video.js';
import { MAX_BYTES, normalizeWorkflow } from './workflows.js';

function usesPool(snapshot, nodes) {
  if (snapshot.route_requirements?.node_id === 'primary') return false;
  const capability = ['video','seedvr2'].includes(snapshot.job_type) ? 'video' : 'image';
  return Boolean(snapshot.route_requirements) || nodes.some(node => node.enabled !== false && node.capabilities?.includes(capability));
}

async function selectedRuntime(context, snapshot, choose = false, queueId = '', jobId = '') {
  if (choose) {
    const current = await context.env.KOMA_DB.prepare("UPDATE generation_queue SET do_job_id=? WHERE id=? AND status='queued' RETURNING snapshot_json").bind(jobId, queueId).first();
    if (!current) return null;
    snapshot.assigned_node_id = safeJson(current.snapshot_json, {}).assigned_node_id;
  }
  let node = snapshot.assigned_node_id ? await getRecord(context.env, 'nodes', snapshot.assigned_node_id) : null;
  if (snapshot.assigned_node_id && !node) throw new QueueError(409, '分配的节点已被删除');
  if (!node && choose && usesPool(snapshot, await listRecords(context.env, 'nodes'))) {
    node = await selectNode(context, { mode: snapshot.job_type === 'video' ? 'video' : 'image', needs_video: snapshot.job_type === 'video' || snapshot.job_type === 'seedvr2', ...snapshot.route_requirements });
    // The D1 reservation is authoritative across concurrent polling requests.
    // Count queued reservations too, so distinct jobs cannot exceed a node's capacity.
    await context.env.KOMA_DB.prepare(
      "UPDATE generation_queue SET snapshot_json=json_set(snapshot_json,'$.assigned_node_id',?),do_job_id=? WHERE id=? AND status='queued' AND json_extract(snapshot_json,'$.assigned_node_id') IS NULL AND (SELECT COUNT(*) FROM generation_queue WHERE status IN ('queued','running') AND json_extract(snapshot_json,'$.assigned_node_id')=?) < ?",
    ).bind(node.id, jobId, queueId, node.id, Math.max(0, Number(node.max_concurrency || 1) - Math.max(0, Number(node.health?.load || 0)))).run();
    const current = await context.env.KOMA_DB.prepare('SELECT status,snapshot_json FROM generation_queue WHERE id=?').bind(queueId).first();
    const assigned = current && safeJson(current.snapshot_json, {}).assigned_node_id;
    if (!current || current.status !== 'queued' || !assigned) return null;
    snapshot.assigned_node_id = assigned;
    if (node.id !== assigned) node = await getRecord(context.env, 'nodes', assigned);
    if (!node) throw new QueueError(409, '分配的节点已被删除');
  }
  return node ? externalQueueRuntime(context, node, snapshot) : getRuntimeStub(context.env, context.provider);
}

async function getRuntimeStub(env, provider) {
  if (!['kaggle', 'colab'].includes(provider) || !env.KOMA_RUNTIMES) return null;
  const stub = env.KOMA_RUNTIMES.getByName(provider);
  await stub.snapshot(provider);
  return stub;
}

const MAX_QUEUE_BATCH = 40;
const MAX_QUEUE_HISTORY = 200;
const VALID_STATUSES = ['queued', 'running', 'done', 'failed', 'cancelled'];
const TERMINAL_STATUSES = new Set(['done', 'failed', 'cancelled']);

class QueueError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

function safeJson(raw, fallback) {
  if (!raw) return fallback;
  try { return JSON.parse(raw); } catch { return fallback; }
}

function randomHex(bytes) {
  return Array.from(crypto.getRandomValues(new Uint8Array(bytes)), b => b.toString(16).padStart(2, '0')).join('');
}

export function validateSnapshot(raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new QueueError(400, '任务参数快照必须是 JSON 对象');
  if (['video','seedvr2'].includes(raw.job_type)) return validateMediaSnapshot(raw);
  if (raw.job_type !== undefined && raw.job_type !== 'image') throw new QueueError(400, '任务类型无效');
  const prompt = String(raw.prompt || '').trim();
  if (!prompt) throw new QueueError(400, '任务正向提示词不能为空');
  if (prompt.length > 20000) throw new QueueError(400, '提示词过长（上限 20000 字符）');
  const mode = String(raw.mode || 'txt2img').trim().toLowerCase();
  if (!['txt2img', 'img2img', 'inpaint'].includes(mode)) throw new QueueError(400, '不支持的生成模式，仅支持 txt2img / img2img / inpaint');
  const width = Number(raw.width ?? 1024);
  const height = Number(raw.height ?? 1024);
  const steps = Number(raw.steps ?? 8);
  const cfg_scale = Number(raw.cfg_scale ?? 1.0);
  const lora_strength = Number(raw.lora_strength ?? 1.0);
  if (!Number.isInteger(width) || !Number.isInteger(height) || width < 256 || width > 2048 || height < 256 || height > 2048) {
    throw new QueueError(400, '图片宽高必须在 256–2048 之间');
  }
  if (!Number.isInteger(steps) || steps < 1 || steps > 50) throw new QueueError(400, '采样步数必须在 1–50 之间');
  if (!Number.isFinite(cfg_scale) || cfg_scale < 0 || cfg_scale > 12) throw new QueueError(400, 'CFG 必须在 0–12 之间');
  if (!Number.isFinite(lora_strength) || lora_strength < -4 || lora_strength > 4) throw new QueueError(400, 'LoRA 权重必须在 -4 到 4 之间');
  return {
    ...raw,
    mode,
    prompt,
    negative_prompt: String(raw.negative_prompt || '').trim().slice(0, 20000),
    width,
    height,
    steps,
    cfg_scale,
    lora_strength,
    upscale: Boolean(raw.upscale),
  };
}

function snapshotToGatewayBody(snap) {
  if(['video','seedvr2'].includes(snap.job_type))return {...snap};
  const body = {
    mode: snap.mode || 'txt2img',
    prompt: snap.prompt,
    negative_prompt: snap.negative_prompt || '',
    width: snap.width,
    height: snap.height,
    steps: snap.steps,
    cfg_scale: snap.cfg_scale,
    lora_strength: snap.lora_strength,
    upscale: Boolean(snap.upscale),
    n: 1,
    response_format: 'url',
  };
  if (snap.init_image) body.init_image = snap.init_image;
  if (snap.mask_image) body.mask_image = snap.mask_image;
  if (body.mode !== 'txt2img') {
    body.denoise = Number(snap.denoise ?? 0.72);
    body.grow_mask_by = Number(snap.grow_mask_by ?? 6);
  }
  if (Array.isArray(snap.loras) && snap.loras.length) body.loras = snap.loras;
  if (snap.lora_context) body.lora_context = snap.lora_context;
  for(const key of ['wf','workflow_bundle','workflow_values','parent_id','operation'])if(snap[key]!==undefined)body[key]=snap[key];
  if (snap.seed !== undefined && snap.seed !== null && snap.seed !== '') {
    const n = Number(snap.seed);
    if (Number.isFinite(n)) body.seed = Math.floor(n);
  }
  return body;
}

function rowToItem(row) {
  return {
    id: row.id,
    provider: row.provider,
    title: row.title,
    status: row.status,
    snapshot: safeJson(row.snapshot_json, {}),
    progress: safeJson(row.progress_json, null),
    result: safeJson(row.result_json, null),
    error: row.error || '',
    created_at: Number(row.created_at || 0),
    started_at: Number(row.started_at || 0),
    completed_at: Number(row.completed_at || 0),
    updated_at: Number(row.updated_at || 0),
  };
}

async function readJsonBody(request, maxBytes = 512 * 1024) {
  const bytes = await request.arrayBuffer();
  if (bytes.byteLength > maxBytes) throw new QueueError(413, '请求内容过大');
  if (!bytes.byteLength) return {};
  try {
    const parsed = JSON.parse(new TextDecoder().decode(bytes));
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error();
    return parsed;
  } catch {
    throw new QueueError(400, '请提交有效 JSON 对象');
  }
}

async function getConcurrency(env) {
  const row = await env.KOMA_DB.prepare("SELECT value FROM queue_meta WHERE key='concurrency'").first();
  return row && String(row.value) === '2' ? 2 : 1;
}

async function pruneHistory(env) {
  await env.KOMA_DB.prepare(
    `DELETE FROM generation_queue
     WHERE status IN ('done','failed','cancelled')
       AND id NOT IN (
         SELECT id FROM generation_queue
         WHERE status IN ('done','failed','cancelled')
         ORDER BY created_at DESC LIMIT ?
       )`,
  ).bind(MAX_QUEUE_HISTORY).run();
}

async function syncAndDispatchQueue(context) {
  const { env, provider, origin, base } = context;
  if (!env.KOMA_RUNTIMES && !(await listRecords(env, 'nodes')).length) return;
  let runtime;
  try {
    runtime = await getRuntimeStub(env, provider);
    if (!runtime && !(await listRecords(env, 'nodes')).length) return;
  } catch {
    if (!(await listRecords(env, 'nodes')).length) return;
  }

  // 1. Reconcile running jobs with Durable Object receipts
  const runningRows = (await env.KOMA_DB.prepare(
    "SELECT * FROM generation_queue WHERE status='running' AND provider=? ORDER BY created_at ASC",
  ).bind(provider).all()).results || [];

  const now = Date.now();
  for (const row of runningRows) {
    if (!row.do_job_id) continue;
    try {
      const receipt = await (await selectedRuntime(context, safeJson(row.snapshot_json, {}))).getGeneration(row.do_job_id);
      if (receipt.phase === 'complete') {
        const snap = safeJson(row.snapshot_json, {});
        const first = Array.isArray(receipt.result?.data) ? receipt.result.data[0] : Array.isArray(receipt.result?.images)?receipt.result.images[0]:receipt.result;
        const name = first?.name || '';
        const encoded = encodeURIComponent(name);
        const resultObj = {
          id: `${first?.provider || provider}:${name || row.id}`,
          provider: first?.provider || provider,
          name,
          url: first?.url || (name ? `${base}/files/${encoded}` : ''),
          thumbUrl: name ? `${base}/api/gallery/${first?.provider || provider}/${encoded}/thumbnail` : (first?.url || ''),
          previewUrl: name ? `${base}/api/gallery/${first?.provider || provider}/${encoded}/preview` : (first?.url || ''),
          prompt: snap.prompt || '',
          basePrompt: snap.basePrompt || snap.prompt || '',
          neg: snap.negative_prompt || '',
          size: `${snap.width || 1024}x${snap.height || 1024}`,
          steps: snap.steps || 8,
          seed: first?.seed != null ? String(first.seed) : (snap.seed ? String(snap.seed) : ''),
          wf: snap.wf || null,
          artist: snap.artist || null,
          upscale: Boolean(snap.upscale),
          favorite: false,
          project: '',
          tags: [],
          t: Number(first?.t) || now,
          ...Object.fromEntries(['media_type','mime_type','duration_sec','fps','frame_count','poster_name','parent_id','operation'].filter(key=>first?.[key]!==undefined).map(key=>[key,first[key]])),
        };
        await env.KOMA_DB.prepare(
          "UPDATE generation_queue SET status='done', result_json=?, error='', progress_json=?, completed_at=?, updated_at=? WHERE id=? AND status='running'",
        ).bind(JSON.stringify(resultObj), JSON.stringify({ phase: '已完成', percent: 100 }), now, now, row.id).run();
        const remaining = await env.KOMA_DB.prepare("SELECT COUNT(*) AS n FROM generation_queue WHERE provider=? AND status IN ('queued','running')").bind(provider).first();
        if (!remaining?.n) await emitStudioEvent(context, 'queue_complete', { message: '全部队列任务已完成', thumbnail: resultObj.thumbUrl }, 'queue_' + row.id);
      } else if (receipt.phase === 'error') {
        const errMsg = String(receipt.error?.message || '生成失败').slice(0, 500);
        await env.KOMA_DB.prepare(
          "UPDATE generation_queue SET status='failed', error=?, completed_at=?, updated_at=? WHERE id=?",
        ).bind(errMsg, now, now, row.id).run();
        await emitStudioEvent(context, 'queue_failed', { message: '队列任务生成失败' }, 'failed_' + row.id);
        const latest = (await env.KOMA_DB.prepare("SELECT status FROM generation_queue WHERE provider=? AND status IN ('done','failed','cancelled') ORDER BY completed_at DESC LIMIT 3").bind(provider).all()).results || [];
        if (latest.length === 3 && latest.every(item => item.status === 'failed')) await emitStudioEvent(context, 'consecutive_failures', { message: '连续三个队列任务生成失败，请检查节点和工作流' }, 'consecutive_' + row.id);
      } else if (receipt.progress) {
        await env.KOMA_DB.prepare(
          'UPDATE generation_queue SET progress_json=?, updated_at=? WHERE id=?',
        ).bind(JSON.stringify(receipt.progress), now, row.id).run();
      }
    } catch (error) {
      if (error.status === 404) {
        // An absent receipt permits retry with the same durable node and ID.
        await env.KOMA_DB.prepare("UPDATE generation_queue SET status='queued', updated_at=? WHERE id=? AND status='running' AND do_job_id=?")
          .bind(now, row.id, row.do_job_id).run();
      }
      // Other failures retain ownership until a receipt can be read.
    }
  }

  // 2. Dispatch queued jobs if runtime is ready
  if (await budgetBlocked(env)) return;
  const state = runtime ? await runtime.publicSnapshot(provider) : { phase: 'off', policy: {}, max_concurrency: 1 };
  const stillRunning = (await env.KOMA_DB.prepare(
    "SELECT COUNT(*) AS cnt FROM generation_queue WHERE status='running' AND provider=?",
  ).bind(provider).first())?.cnt || 0;

  const queuedRows = (await env.KOMA_DB.prepare(
    "SELECT * FROM generation_queue WHERE status='queued' AND provider=? ORDER BY created_at ASC LIMIT 40",
  ).bind(provider).all()).results || [];

  if (!queuedRows.length) return;
  const nodes = await listRecords(env, 'nodes');
  const pooled = queuedRows.some(row => usesPool(safeJson(row.snapshot_json, {}), nodes));
  if (state.phase !== 'ready' && !pooled) {
    if (state.policy?.auto_start && ['off', 'error'].includes(state.phase)) {
      try { await runtime.power(provider, 'on', origin, base); } catch {}
    }
    return;
  }

  const maxConc = Math.min(await getConcurrency(env), Math.max(1, Number(state.max_concurrency || 1)));
  let slots = pooled ? 40 : Math.max(0, maxConc - Number(stillRunning));
  for (const row of queuedRows) {
    if (slots <= 0) break;
    const snap = safeJson(row.snapshot_json, {});
    const doJobId = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(provider+':'+row.id))).slice(0,16),byte=>byte.toString(16).padStart(2,'0')).join('');
    let claimed = false;
    try {
      const target = await selectedRuntime(context, snap, true, row.id, doJobId);
      if (!target) continue;
      const assigned = snap.assigned_node_id ? await getRecord(env, 'nodes', snap.assigned_node_id) : null;
      const targetBase = assigned && assigned.provider !== 'external' ? context.routes?.find(route => route.provider === assigned.provider)?.base || (assigned.provider === 'colab' ? '/koma-colab' : '/koma') : base;
      // Commit ownership before POST. Only one concurrent poll may submit this row.
      const reservation = await env.KOMA_DB.prepare(
        "UPDATE generation_queue SET status='running', do_job_id=?, progress_json=?, started_at=?, updated_at=? WHERE id=? AND status='queued'",
      ).bind(doJobId, JSON.stringify({ phase: '正在提交至 GPU…', percent: 5 }), now, now, row.id).run();
      if (!reservation.meta?.changes) continue;
      claimed = true;
      slots -= 1;
      await target.submitGeneration({
        id: doJobId,
        protocol: ['video','seedvr2'].includes(snap.job_type)?'media':'openai',
        body: snapshotToGatewayBody(snap),
        metadata: { title: row.title },
        origin,
        base: targetBase,
      });
      const fresh = await env.KOMA_DB.prepare('SELECT status FROM generation_queue WHERE id=?').bind(row.id).first();
      if (!fresh || fresh.status === 'cancelled') await target.cancelGeneration(doJobId).catch(() => {});
    } catch (error) {
      if (claimed && [400, 401, 403, 404, 409, 413, 415, 422].includes(error.status)) {
        await env.KOMA_DB.prepare("UPDATE generation_queue SET status='failed', error=?, snapshot_json=json_remove(snapshot_json,'$.assigned_node_id'), do_job_id='', completed_at=?, updated_at=? WHERE id=? AND status='running'")
          .bind('上游明确拒绝任务，请检查节点配置和参数', Date.now(), Date.now(), row.id).run();
      }
      // Network errors and 5xx may follow acceptance. Keep the node and receipt ID
      // for reconciliation, including across restarts, instead of dispatching again.
      if (!pooled) break;
    }
  }
}

async function listQueueResponse(context, limit = 100) {
  const { env, provider } = context;
  const capped = Math.max(1, Math.min(Number(limit) || 100, MAX_QUEUE_HISTORY));
  const rows = (await env.KOMA_DB.prepare(
    'SELECT * FROM generation_queue WHERE provider=? ORDER BY created_at DESC LIMIT ?',
  ).bind(provider, capped).all()).results || [];
  const countRows = (await env.KOMA_DB.prepare(
    'SELECT status, COUNT(*) AS cnt FROM generation_queue WHERE provider=? GROUP BY status',
  ).bind(provider).all()).results || [];
  const stats = Object.fromEntries(VALID_STATUSES.map(s => [s, 0]));
  for (const r of countRows) if (r.status in stats) stats[r.status] = Number(r.cnt || 0);
  const concurrency = await getConcurrency(env);
  let maxConcurrency = 1;
  if (env.KOMA_RUNTIMES) {
    try {
      const rt = await getRuntimeStub(env, provider);
      if (rt) {
        const pub = await rt.publicSnapshot(provider);
        maxConcurrency = Math.max(1, Math.min(2, Number(pub.max_concurrency || 1)));
      }
    } catch {}
  }
  return {
    ok: true,
    durable: true,
    concurrency,
    max_concurrency: maxConcurrency,
    stats,
    items: rows.map(rowToItem),
  };
}

export async function handleQueueApi(context, path) {
  if (path !== '/api/queue' && !path.startsWith('/api/queue/')) return null;
  if (!(await authenticate(context.request, context.env)).session) return json({ error: '请先登录' }, 401);
  const { request, env, provider } = context;
  try {
    if (path === '/api/queue' && request.method === 'GET') {
      await syncAndDispatchQueue(context);
      const url = new URL(request.url);
      return json(await listQueueResponse(context, url.searchParams.get('limit')));
    }
    if (!sameOrigin(request)) return json({ error: '跨站请求已拒绝' }, 403);

    if (path === '/api/queue' && request.method === 'POST') {
      const body = await readJsonBody(request);
      const entries = Array.isArray(body.items) ? body.items : [body];
      if (!entries.length) throw new QueueError(400, '至少需要提交一个生成任务');
      if (entries.length > MAX_QUEUE_BATCH) throw new QueueError(400, `单次批量入队最多 ${MAX_QUEUE_BATCH} 个任务`);
      // Reject the complete batch before any task can be persisted or dispatched.
      const snapshots = entries.map(entry => {
        if (!entry || typeof entry !== 'object') throw new QueueError(400, '队列任务项格式无效');
        const snapshot = validateSnapshot('snapshot' in entry ? entry.snapshot : entry);
        if (snapshot.route_requirements) snapshot.route_requirements = routeRequirements(snapshot.route_requirements);
        if (snapshot.wf && snapshot.workflow_bundle) throw new QueueError(400, '命名工作流内容由服务端冻结，请勿提交 workflow_bundle');
        delete snapshot.assigned_node_id;
        return snapshot;
      });
      for (const snapshot of snapshots) {
        if (snapshot.lora_context != null) {
          await freezeLoraSnapshot(env, snapshot);
          continue;
        }
        if (!snapshot.wf) continue;
        const pref = await env.KOMA_DB.prepare('SELECT value FROM studio_records WHERE kind=? AND id=?').bind('workflow-form', snapshot.wf).first();
        const saved = pref ? safeJson(pref.value, {}) : {};
        const submitted = snapshot.workflow_values || {};
        if (saved.locked?.some(key => Object.hasOwn(submitted, key) && submitted[key] !== saved.values?.[key])) throw new QueueError(409, '该工作流输入已锁定');
        const values = { ...(saved.values || {}), ...submitted };
        if (Object.keys(values).length) {
          snapshot.workflow_values = values;
          snapshot._locked_values = Object.fromEntries((saved.locked || []).filter(key => Object.hasOwn(values, key)).map(key => [key, values[key]]));
        }
      }
      const frozenVideos = new Map();
      for(const snapshot of snapshots)if(['video','seedvr2'].includes(snapshot.job_type)){
        await validateMediaSources(context,snapshot);
        const textVideo = snapshot.job_type === 'video' && snapshot.mode === 't2v';
        const nodeId = snapshot.route_requirements?.node_id;
        const selected = textVideo && nodeId && nodeId !== 'primary';
        const workflow = selected ? null : await env.KOMA_DB.prepare('SELECT bundle FROM workflows WHERE name=?').bind(snapshot.wf).first();
        if (workflow) {
          snapshot.workflow_bundle = safeJson(workflow.bundle, null);
        } else if (textVideo && (selected || env.KOMA_RUNTIMES)) {
          const key = JSON.stringify([nodeId || 'primary', snapshot.wf]);
          if (!frozenVideos.has(key)) {
            const raw = await videoNodeJson(context, nodeId, '/workflow/export/' + encodeURIComponent(snapshot.wf), MAX_BYTES);
            try { frozenVideos.set(key, normalizeWorkflow(raw)); }
            catch { throw new QueueError(502, '节点返回的视频工作流格式无效'); }
          }
          snapshot.workflow_bundle = frozenVideos.get(key);
        } else throw new QueueError(404,'媒体工作流不存在');
        const graph=snapshot.workflow_bundle?.workflow;
        if(!graph)throw new QueueError(400,'媒体工作流格式无效');
        for(const targets of Object.values(snapshot.bindings||{}))for(const target of targets)if(!graph[target.node_id]||!Object.hasOwn(graph[target.node_id].inputs||{},target.input))throw new QueueError(400,'媒体绑定的节点或输入不存在');
      }
      for(const snapshot of snapshots)if(snapshot.wf&&!snapshot.workflow_bundle){const saved=await env.KOMA_DB.prepare('SELECT bundle FROM workflows WHERE name=?').bind(snapshot.wf).first();if(saved)snapshot.workflow_bundle=safeJson(saved.bundle,null);}
      for (const snapshot of snapshots) if (snapshot.workflow_bundle && snapshot._locked_values) {
        snapshot.workflow_bundle = { ...snapshot.workflow_bundle, locked_values: snapshot._locked_values };
        delete snapshot._locked_values;
      }
      const baseMs = Date.now();
      const created = [];
      for (let i = 0; i < entries.length; i++) {
        const entry = entries[i];
        const snap = snapshots[i];
        const title = String(entry.title || snap.title || `Koma 生图 · ${snap.width}×${snap.height}`).trim().slice(0, 120);
        const id = 'job_' + randomHex(8);
        const ts = baseMs + i;
        await env.KOMA_DB.prepare(
          `INSERT INTO generation_queue(
             id, provider, title, status, snapshot_json, progress_json, result_json, error, do_job_id,
             created_at, started_at, completed_at, updated_at
           ) VALUES (?, ?, ?, 'queued', ?, NULL, NULL, '', '', ?, 0, 0, ?)`,
        ).bind(id, provider, title, JSON.stringify(snap), ts, ts).run();
        const row = await env.KOMA_DB.prepare('SELECT * FROM generation_queue WHERE id=?').bind(id).first();
        if (row) created.push(rowToItem(row));
      }
      await pruneHistory(env);
      await syncAndDispatchQueue(context);
      return json({ ok: true, items: created, queue: await listQueueResponse(context) });
    }

    if (path === '/api/queue/settings' && request.method === 'PUT') {
      const body = await readJsonBody(request);
      const conc = body.concurrency;
      if (typeof conc === 'boolean' || ![1, 2].includes(Number(conc))) {
        throw new QueueError(400, '并发数仅支持 1（单路）或 2（双端口并发）');
      }
      await env.KOMA_DB.prepare(
        "INSERT INTO queue_meta(key,value) VALUES ('concurrency',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
      ).bind(String(Number(conc))).run();
      return json({ ok: true, concurrency: Number(conc) });
    }

    if (path === '/api/queue/clear' && request.method === 'POST') {
      const res = await env.KOMA_DB.prepare(
        "DELETE FROM generation_queue WHERE provider=? AND status IN ('done','failed','cancelled')",
      ).bind(provider).run();
      return json({ ok: true, removed: Number(res.meta?.changes || 0), queue: await listQueueResponse(context) });
    }

    const cancelMatch = /^\/api\/queue\/([A-Za-z0-9_-]{1,64})\/cancel$/.exec(path);
    if (cancelMatch && request.method === 'POST') {
      const id = cancelMatch[1];
      const row = await env.KOMA_DB.prepare('SELECT * FROM generation_queue WHERE id=? AND provider=?').bind(id, provider).first();
      if (!row) throw new QueueError(404, '未找到指定的队列任务');
      if (!TERMINAL_STATUSES.has(row.status)) {
        if(row.do_job_id){try{const runtime=await selectedRuntime(context,safeJson(row.snapshot_json,{}));await runtime.cancelGeneration(row.do_job_id);}catch{}}
        const now = Date.now();
        await env.KOMA_DB.prepare(
          "UPDATE generation_queue SET status='cancelled', error='', progress_json=?, completed_at=?, updated_at=? WHERE id=?",
        ).bind(JSON.stringify({ phase: '已取消' }), now, now, id).run();
      }
      const fresh = await env.KOMA_DB.prepare('SELECT * FROM generation_queue WHERE id=?').bind(id).first();
      return json({ ok: true, item: rowToItem(fresh) });
    }

    const retryMatch = /^\/api\/queue\/([A-Za-z0-9_-]{1,64})\/retry$/.exec(path);
    if (retryMatch && request.method === 'POST') {
      const id = retryMatch[1];
      const orig = await env.KOMA_DB.prepare('SELECT * FROM generation_queue WHERE id=? AND provider=?').bind(id, provider).first();
      if (!orig) throw new QueueError(404, '未找到指定的队列任务');
      const newId = 'job_' + randomHex(8);
      const now = Date.now();
      await env.KOMA_DB.prepare(
        `INSERT INTO generation_queue(
           id, provider, title, status, snapshot_json, progress_json, result_json, error, do_job_id,
           created_at, started_at, completed_at, updated_at
         ) VALUES (?, ?, ?, 'queued', ?, NULL, NULL, '', '', ?, 0, 0, ?)`,
      ).bind(newId, provider, orig.title, JSON.stringify(Object.fromEntries(Object.entries(safeJson(orig.snapshot_json,{})).filter(([key])=>key!=='assigned_node_id'))), now, now).run();
      await syncAndDispatchQueue(context);
      const fresh = await env.KOMA_DB.prepare('SELECT * FROM generation_queue WHERE id=?').bind(newId).first();
      return json({ ok: true, item: rowToItem(fresh) });
    }

    const delMatch = /^\/api\/queue\/([A-Za-z0-9_-]{1,64})$/.exec(path);
    if (delMatch && request.method === 'DELETE') {
      const id = delMatch[1];
      const row = await env.KOMA_DB.prepare('SELECT status FROM generation_queue WHERE id=? AND provider=?').bind(id, provider).first();
      if (!row) throw new QueueError(404, '未找到指定的队列任务');
      if (row.status === 'running') throw new QueueError(409, '任务正在执行中，请先取消后再删除');
      await env.KOMA_DB.prepare('DELETE FROM generation_queue WHERE id=? AND provider=?').bind(id, provider).run();
      return json({ ok: true, deleted_id: id });
    }

    return json({ error: 'Method not allowed' }, 405);
  } catch (error) {
    if (error instanceof QueueError||error instanceof MediaJobError||error.status) return json({ error: error.message }, error.status);
    return json({ error: '任务队列操作暂未完成，请稍后重试' }, 503);
  }
}
