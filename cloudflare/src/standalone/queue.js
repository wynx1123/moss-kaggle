import { authenticate, json, sameOrigin } from './auth.js';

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
  if (!env.KOMA_RUNTIMES) return;
  let runtime;
  try {
    runtime = await getRuntimeStub(env, provider);
    if (!runtime) return;
  } catch {
    return;
  }

  // 1. Reconcile running jobs with Durable Object receipts
  const runningRows = (await env.KOMA_DB.prepare(
    "SELECT * FROM generation_queue WHERE status='running' AND provider=? ORDER BY created_at ASC",
  ).bind(provider).all()).results || [];

  const now = Date.now();
  for (const row of runningRows) {
    if (!row.do_job_id) continue;
    try {
      const receipt = await runtime.getGeneration(row.do_job_id);
      if (receipt.phase === 'complete') {
        const snap = safeJson(row.snapshot_json, {});
        const first = Array.isArray(receipt.result?.data) ? receipt.result.data[0] : receipt.result;
        const name = first?.name || '';
        const encoded = encodeURIComponent(name);
        const resultObj = {
          id: `${provider}:${name || row.id}`,
          provider,
          name,
          url: first?.url || (name ? `${base}/files/${encoded}` : ''),
          thumbUrl: name ? `${base}/api/gallery/${provider}/${encoded}/thumbnail` : (first?.url || ''),
          previewUrl: name ? `${base}/api/gallery/${provider}/${encoded}/preview` : (first?.url || ''),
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
        };
        await env.KOMA_DB.prepare(
          "UPDATE generation_queue SET status='done', result_json=?, error='', progress_json=?, completed_at=?, updated_at=? WHERE id=?",
        ).bind(JSON.stringify(resultObj), JSON.stringify({ phase: '已完成', percent: 100 }), now, now, row.id).run();
      } else if (receipt.phase === 'error') {
        const errMsg = String(receipt.error?.message || '生成失败').slice(0, 500);
        await env.KOMA_DB.prepare(
          "UPDATE generation_queue SET status='failed', error=?, completed_at=?, updated_at=? WHERE id=?",
        ).bind(errMsg, now, now, row.id).run();
      } else if (receipt.progress) {
        await env.KOMA_DB.prepare(
          'UPDATE generation_queue SET progress_json=?, updated_at=? WHERE id=?',
        ).bind(JSON.stringify(receipt.progress), now, row.id).run();
      }
    } catch {
      // Runtime may be temporarily unavailable; leave job running until confirmed.
    }
  }

  // 2. Dispatch queued jobs if runtime is ready
  const state = await runtime.publicSnapshot(provider);
  const stillRunning = (await env.KOMA_DB.prepare(
    "SELECT COUNT(*) AS cnt FROM generation_queue WHERE status='running' AND provider=?",
  ).bind(provider).first())?.cnt || 0;

  const queuedRows = (await env.KOMA_DB.prepare(
    "SELECT * FROM generation_queue WHERE status='queued' AND provider=? ORDER BY created_at ASC LIMIT 2",
  ).bind(provider).all()).results || [];

  if (!queuedRows.length) return;
  if (state.phase !== 'ready') {
    if (state.policy?.auto_start && ['off', 'error'].includes(state.phase)) {
      try { await runtime.power(provider, 'on', origin, base); } catch {}
    }
    return;
  }

  const maxConc = Math.min(await getConcurrency(env), Math.max(1, Number(state.max_concurrency || 1)));
  let slots = Math.max(0, maxConc - Number(stillRunning));
  for (const row of queuedRows) {
    if (slots <= 0) break;
    const snap = safeJson(row.snapshot_json, {});
    const doJobId = randomHex(16);
    try {
      await runtime.submitGeneration({
        id: doJobId,
        protocol: 'openai',
        body: snapshotToGatewayBody(snap),
        metadata: { title: row.title },
        origin,
        base,
      });
      await env.KOMA_DB.prepare(
        "UPDATE generation_queue SET status='running', do_job_id=?, progress_json=?, started_at=?, updated_at=? WHERE id=? AND status='queued'",
      ).bind(doJobId, JSON.stringify({ phase: '正在提交至 GPU…', percent: 5 }), now, now, row.id).run();
      slots -= 1;
    } catch {
      break;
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
      const baseMs = Date.now();
      const created = [];
      for (let i = 0; i < entries.length; i++) {
        const entry = entries[i];
        if (!entry || typeof entry !== 'object') throw new QueueError(400, '队列任务项格式无效');
        const snap = validateSnapshot('snapshot' in entry ? entry.snapshot : entry);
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
      ).bind(newId, provider, orig.title, orig.snapshot_json, now, now).run();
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
    if (error instanceof QueueError) return json({ error: error.message }, error.status);
    return json({ error: '任务队列操作暂未完成，请稍后重试' }, 503);
  }
}
