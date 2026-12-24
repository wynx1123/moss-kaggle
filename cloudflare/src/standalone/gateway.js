// Cloudflare-native generation adapter. Durable runtime jobs own each GPU submission.
import { gatewayFetch, WorkflowError } from './workflows.js';
import { budgetBlocked } from './studio-store.js';

const encoder = new TextEncoder();
const PNG_NAME = /^koma_\d{1,13}_[0-9a-f]{8}\.png$/;
const MEDIA_NAME = /^koma_\d{1,13}_[0-9a-f]{8}\.(png|mp4|webm)$/;
const MAX_IMAGE = 32 * 1024 * 1024;
const GENERATION_PATHS = new Set(['/api/generate', '/api/generate-stream', '/v1/images/generations', '/images/generations', '/v1/images/edits', '/images/edits', '/ai/generate-image', '/ai/generate-image-stream']);
const MAX_GENERATION_BODY = 16 * 1024 * 1024;
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
const newName = () => `koma_${Math.floor(Date.now() / 1000)}_${crypto.randomUUID().replaceAll('-', '').slice(0, 8)}.png`;
const publicUrl = (context, name) => context.origin + context.base + '/files/' + name;

function json(value, status = 200) {
  return Response.json(value, { status, headers: { 'cache-control': 'no-store', 'x-content-type-options': 'nosniff' } });
}
function errorResponse(path, message, status = 502, report) {
  return json(path.startsWith('/ai/') ? { status, message, ...(report ? { report } : {}) } : { error: { message, type: status < 500 ? 'invalid_request_error' : 'api_error' }, ...(report ? { report } : {}) }, status);
}
function fromBase64(value) {
  if (typeof value !== 'string' || value.length > MAX_IMAGE * 4 / 3 + 8) throw new WorkflowError('图片内容超过保存上限', 502);
  const binary = atob(value.replace(/^data:image\/png;base64,/, ''));
  return Uint8Array.from(binary, character => character.charCodeAt(0));
}
function toBase64(bytes) {
  let text = '';
  for (let offset = 0; offset < bytes.length; offset += 32768) text += String.fromCharCode(...bytes.subarray(offset, offset + 32768));
  return btoa(text);
}
function imageName(value) {
  try { const name = new URL(value).pathname.split('/').at(-1); return PNG_NAME.test(name) ? name : null; } catch { return null; }
}
async function readLimited(response, limit = MAX_IMAGE) {
  if (!response.ok) throw new WorkflowError('GPU 生成的图片暂不可读取', response.status);
  if (Number(response.headers.get('content-length')) > limit) throw new WorkflowError('图片内容超过保存上限', 502);
  const reader = response.body.getReader();
  const chunks = []; let length = 0;
  try {
    while (true) { const { done, value } = await reader.read(); if (done) break; length += value.byteLength; if (length > limit) throw new WorkflowError('图片内容超过保存上限', 502); chunks.push(value); }
  } catch (error) { await reader.cancel().catch(() => {}); throw error; }
  finally { reader.releaseLock(); }
  const bytes = new Uint8Array(length); let offset = 0;
  for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.length; }
  return bytes;
}
export function generationMetadata(body = {}, extra = {}) {
  const nai = body.parameters ?? {}, prompt = body.prompt ?? body.input ?? '';
  return { prompt, neg: body.negative_prompt ?? nai.negative_prompt ?? nai.uc ?? '', negative: body.negative_prompt ?? nai.negative_prompt ?? nai.uc ?? '',
    negative_prompt: body.negative_prompt ?? nai.negative_prompt ?? nai.uc ?? '',
    size: body.size ?? `${body.width ?? nai.width ?? 1024}x${body.height ?? nai.height ?? 1024}`,
    steps: body.steps ?? nai.steps ?? null, cfg: body.cfg_scale ?? body.guidance_scale ?? nai.scale ?? null,
    seed: body.seed ?? nai.seed ?? null, lora_strength: body.lora_strength ?? nai.lora_strength ?? null,
    upscale: body.upscale ?? nai.upscale ?? false, model: body.model ?? null,
    wf: body.wf ?? body.workflow ?? null, workflow: body.workflow ?? null, workflow_hash: body.workflow_hash ?? null,
    ...(body.parent_id ? { parent_id: body.parent_id } : {}), ...(body.operation || body.mode ? { operation: body.operation || body.mode } : {}), ...extra };
}

/** Called by the runtime DO before a job becomes complete, also after browser disconnect. */
export async function persistGatewayResult(context, result, body = {}) {
  const { cacheImage } = await import('./storage.js');
  const output = structuredClone(result);
  async function persist(item, bytesValue, urlValue, index = 0) {
    if(body.job_type==='video'||body.job_type==='seedvr2'){
      let mediaName=item.name;
      if(!MEDIA_NAME.test(mediaName||'')){try{mediaName=new URL(urlValue).pathname.split('/').at(-1);}catch{}}
      if(!MEDIA_NAME.test(mediaName||''))throw new WorkflowError('GPU 返回的媒体文件名无效',502);
      const fields={...generationMetadata(body),...item,operation:item.operation||body.operation||(body.job_type==='seedvr2'?'seedvr2':body.mode),parent_id:item.parent_id||body.parent_id};
      if(item.poster_name){
        if(!PNG_NAME.test(item.poster_name))throw new WorkflowError('GPU 返回的封面文件名无效',502);
        const posterBytes=await readLimited(await gatewayFetch(context,'/files/'+item.poster_name));
        await cacheImage(context,{name:item.poster_name,provider:context.provider,bytes:posterBytes,metadata:{operation:'extract'}});
        try{
          const webpResponse=await gatewayFetch(context,'/files/'+item.poster_name+'?format=webp');
          const webp=await readLimited(webpResponse,4*1024*1024);
          if(webp.length>12&&String.fromCharCode(...webp.subarray(0,4))==='RIFF'&&String.fromCharCode(...webp.subarray(8,12))==='WEBP')for(const variant of ['thumbnail','preview'])await context.env.KOMA_IMAGES.put('media-variants/'+context.provider+'/'+item.poster_name+'/'+variant+'.webp',webp,{httpMetadata:{contentType:'image/webp'}});
        }catch{}
      }
      let cached;
      if(mediaName.endsWith('.png'))cached=await cacheImage(context,{name:mediaName,provider:context.provider,bytes:await readLimited(await gatewayFetch(context,'/files/'+mediaName)),metadata:fields});
      else{
        const response=await gatewayFetch(context,'/files/'+mediaName);if(!response.ok)throw new WorkflowError('GPU 生成的视频暂不可读取',502);
        cached=await (await import('./media-storage.js')).cacheVideoStream(context,{name:mediaName,provider:context.provider,stream:response.body,contentLength:response.headers.get('content-length'),metadata:fields});
      }
      Object.assign(item,cached,{name:mediaName,url:publicUrl(context,mediaName)});return;
    }
    let name = urlValue ? imageName(urlValue) : null;
    let bytes;
    if (bytesValue) bytes = fromBase64(bytesValue);
    else if (name) {
      // Only the expected filename is used, never an arbitrary URL from a result.
      bytes = await readLimited(await gatewayFetch(context, '/files/' + name));
    } else throw new WorkflowError('GPU 返回的图片地址无效', 502);
    if (!name && (context.job_id || context.jobId)) {
      const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(`${context.provider}:${context.job_id ?? context.jobId}:${index}`)));
      name = `koma_${Math.floor((context.created_at ?? 0) / 1000)}_${Array.from(digest.slice(0, 4), byte => byte.toString(16).padStart(2, '0')).join('')}.png`;
    }
    name ??= newName();
    const metadata = generationMetadata(body, { ...(result.metadata ?? {}), seed: item.seed ?? body.seeds?.[index] ?? body.seed ?? body.parameters?.seed ?? null, revised_prompt: item.revised_prompt ?? body.prompt ?? body.input ?? '' });
    const cached = await cacheImage(context, { name, provider: context.provider, bytes, metadata, generated: true });
    item.name = cached.name ?? name;
    item.url = publicUrl(context, item.name);
    item.r2_key = cached.r2_key ?? `images/${context.provider}/${item.name}`;
  }
  if (Array.isArray(output.data)) for (const [index, item] of output.data.entries()) await persist(item, item.b64_json, item.url, index);
  if (Array.isArray(output.images)) for (const [index, item] of output.images.entries()) await persist(item, item.image, item.url, index);
  if (typeof output.image === 'string') await persist(output, output.image, output.url);
  return output;
}

async function storedBytes(context, item) {
  if (item.b64_json || item.image) return fromBase64(item.b64_json ?? item.image);
  const { readImage } = await import('./storage.js');
  const name = item.name ?? imageName(item.url);
  if (!name) throw new WorkflowError('图片记录缺少文件名', 502);
  const response = await readImage(context, context.provider, name);
  return readLimited(response);
}
async function openaiResult(context, result, body, web = false) {
  const items = result.data ?? result.images ?? (result.image ? [result] : []), data = [];
  for (const item of items) {
    const revised_prompt = item.revised_prompt ?? body.prompt ?? body.input ?? '';
    const seed = item.seed === undefined || item.seed === null ? undefined : String(item.seed);
    if (web || body.response_format === 'url') data.push({ url: item.url ?? publicUrl(context, item.name), revised_prompt, ...(seed === undefined ? {} : { seed }) });
    else data.push({ b64_json: item.b64_json ?? item.image ?? toBase64(await storedBytes(context, item)), revised_prompt, ...(seed === undefined ? {} : { seed }) });
  }
  return { created: result.created ?? Math.floor(Date.now() / 1000), data };
}

// The gateway's NovelAI ZIP uses ZIP_STORED; recreate it from durable PNGs.
function crc32(bytes) {
  let crc = 0xffffffff;
  for (const byte of bytes) { crc ^= byte; for (let bit = 0; bit < 8; bit++) crc = crc >>> 1 ^ (crc & 1 ? 0xedb88320 : 0); }
  return (crc ^ 0xffffffff) >>> 0;
}
export function storedZip(images) {
  const chunks = [], central = []; let offset = 0, directoryLength = 0;
  images.forEach((bytes, index) => {
    const name = encoder.encode(`image_${index}.png`), crc = crc32(bytes);
    const local = new Uint8Array(30 + name.length), lv = new DataView(local.buffer);
    lv.setUint32(0, 0x04034b50, true); lv.setUint16(4, 20, true); lv.setUint32(14, crc, true);
    lv.setUint32(18, bytes.length, true); lv.setUint32(22, bytes.length, true); lv.setUint16(26, name.length, true); local.set(name, 30);
    const entry = new Uint8Array(46 + name.length), cv = new DataView(entry.buffer);
    cv.setUint32(0, 0x02014b50, true); cv.setUint16(4, 20, true); cv.setUint16(6, 20, true); cv.setUint32(16, crc, true);
    cv.setUint32(20, bytes.length, true); cv.setUint32(24, bytes.length, true); cv.setUint16(28, name.length, true); cv.setUint32(42, offset, true); entry.set(name, 46);
    chunks.push(local, bytes); central.push(entry); offset += local.length + bytes.length; directoryLength += entry.length;
  });
  const end = new Uint8Array(22), ev = new DataView(end.buffer);
  ev.setUint32(0, 0x06054b50, true); ev.setUint16(8, images.length, true); ev.setUint16(10, images.length, true); ev.setUint32(12, directoryLength, true); ev.setUint32(16, offset, true);
  return new Blob([...chunks, ...central, end], { type: 'application/zip' });
}
async function naiResult(context, result, body, acceptsJson) {
  const items = result.images ?? result.data ?? (result.image ? [result] : []), images = [];
  for (const [index, item] of items.entries()) images.push({ image: item.image ?? item.b64_json ?? toBase64(await storedBytes(context, item)), index, ...(item.seed === undefined ? {} : { seed: item.seed }) });
  if (acceptsJson) return json({ images }, 201);
  return new Response(storedZip(images.map(item => fromBase64(item.image))), { headers: { 'content-type': 'application/zip', 'content-disposition': 'attachment; filename="images.zip"', 'cache-control': 'no-store' } });
}

function actor(context) { return context.env.KOMA_RUNTIMES.getByName(context.provider); }
async function waitForJob(context, id, onProgress, connected = () => true) {
  let previous = '';
  while (connected()) {
    const job = await actor(context).getGeneration(id);
    if (!job) throw new WorkflowError('生成任务不存在', 404);
    if (job.progress && JSON.stringify(job.progress) !== previous) { previous = JSON.stringify(job.progress); await onProgress?.(job.progress); }
    if (job.phase === 'complete' || job.phase === 'completed') return job.result;
    if (job.phase === 'error' || job.phase === 'failed') throw new WorkflowError(typeof job.error === 'string' ? job.error : job.error?.message ?? 'GPU 生成失败', job.status ?? job.error?.status ?? 502, job.report ?? job.error?.report);
    await pause(250);
  }
  return null;
}
async function eventStream(context, submitted, body, nai) {
  let connected = true;
  const stream = new ReadableStream({
    start(controller) {
      let lastHeartbeat = Date.now();
      const push = (kind, data, important = false) => {
        if (!connected || !important && controller.desiredSize <= 0) return;
        controller.enqueue(encoder.encode(kind ? `event: ${kind}\ndata: ${JSON.stringify(data)}\n\n` : ': keep-alive\n\n'));
      };
      controller.enqueue(encoder.encode(': connected\n\n'));
      const progress = async value => { if (!nai) push('progress', { ...value, job_id: submitted.id }); };
      const heartbeat = setInterval(() => { if (Date.now() - lastHeartbeat >= 10000) { push(null); lastHeartbeat = Date.now(); } }, 10000);
      const work = (async () => {
        try {
          const result = await waitForJob(context, submitted.id, progress, () => connected);
          if (!connected || !result) return;
          if (nai) {
            const item = (result.images ?? result.data ?? [result])[0];
            push('final', { event_type: 'final', gen_id: 0, samp_ix: 0, image: item.image ?? item.b64_json ?? toBase64(await storedBytes(context, item)) }, true);
          } else push('final', { ...(await openaiResult(context, result, body, true)), job_id: submitted.id }, true);
        } catch (error) { push('error', { event_type: 'error', message: error.message, job_id: submitted.id }, true); }
        finally { clearInterval(heartbeat); if (connected) { connected = false; controller.close(); } }
      })();
      // This promise only relays status. The DO owns persistence and keeps running after cancel.
      context.ctx?.waitUntil?.(work);
    },
    cancel() { connected = false; },
  }, { highWaterMark: 8 });
  return new Response(stream, { headers: { 'content-type': 'text/event-stream', 'cache-control': 'no-cache, no-transform', 'x-accel-buffering': 'no', 'x-koma-progress': '1', 'x-koma-job-id': submitted.id } });
}

export async function handleGeneration(context, path) {
  if (['/v1/models', '/models'].includes(path) && context.request.method === 'GET') {
    return json({ object: 'list', data: ['moss-image', 'moss-image-anime'].map(id => ({ id, object: 'model', created: 0, owned_by: 'openmoss' })) });
  }
  if (path === '/ai/upscale' && context.request.method === 'POST') return errorResponse(path, 'upscale is not supported by this deployment', 501);
  if (!GENERATION_PATHS.has(path)) return null;
  if (context.request.method !== 'POST') return errorResponse(path, 'Method not allowed', 405);
  try {
    if (await budgetBlocked(context.env)) throw new WorkflowError('CU 预算保护已暂停生成，请调整预算后重试',409);
    if (!context.env.KOMA_RUNTIMES) throw new WorkflowError('独立 GPU 运行时未配置', 503);
    const { readBytes } = await import('./storage.js');
    const ctype = (context.request.headers.get('content-type') || '').toLowerCase();
    let body;
    if (ctype.includes('multipart/form-data') && (path === '/v1/images/edits' || path === '/images/edits')) {
      const form = await context.request.formData();
      const imageFile = form.get('image') || form.get('image[]');
      if (!imageFile || typeof imageFile.arrayBuffer !== 'function') throw new WorkflowError('multipart 请求缺少 image 文件');
      const imgBytes = new Uint8Array(await imageFile.arrayBuffer());
      if (!imgBytes.length || imgBytes.length > 12 * 1024 * 1024) throw new WorkflowError('参考图为空或超过 12 MB', 413);
      let maskB64 = null;
      const maskFile = form.get('mask');
      if (maskFile && typeof maskFile.arrayBuffer === 'function') {
        const maskBytes = new Uint8Array(await maskFile.arrayBuffer());
        if (maskBytes.length > 12 * 1024 * 1024) throw new WorkflowError('蒙版图不能超过 12 MB', 413);
        if (maskBytes.length) maskB64 = toBase64(maskBytes);
      }
      body = {
        prompt: String(form.get('prompt') || ''),
        mode: maskB64 ? 'inpaint' : 'img2img',
        init_image: toBase64(imgBytes),
        ...(maskB64 ? { mask_image: maskB64 } : {}),
        response_format: String(form.get('response_format') || 'b64_json'),
      };
      if (form.get('size')) body.size = String(form.get('size'));
      if (form.get('n')) body.n = Number(form.get('n'));
      if (form.get('steps')) body.steps = Number(form.get('steps'));
      if (form.get('cfg_scale')) body.cfg_scale = Number(form.get('cfg_scale'));
      if (form.get('denoise')) body.denoise = Number(form.get('denoise'));
      if (form.get('grow_mask_by')) body.grow_mask_by = Number(form.get('grow_mask_by'));
      if (form.get('negative_prompt')) body.negative_prompt = String(form.get('negative_prompt'));
      if (form.get('seed')) body.seed = String(form.get('seed'));
    } else {
      const raw = new TextDecoder().decode(await readBytes(context.request, MAX_GENERATION_BODY));
      body = JSON.parse(raw);
    }
    if (!body || typeof body !== 'object' || Array.isArray(body)) throw new WorkflowError('请求必须是 JSON 对象');
    if ((path === '/v1/images/edits' || path === '/images/edits') && !body.init_image) throw new WorkflowError('edits 接口需要提供 init_image');
    const nai = path.startsWith('/ai/');
    const stream = path.endsWith('-stream') || nai && body.stream === 'sse';
    if (stream && (nai ? (body.parameters?.n_samples ?? 1) !== 1 : (body.n ?? 1) !== 1)) throw new WorkflowError('实时进度接口每次生成一张');
    const prompt = nai ? body.input ?? body.prompt : body.prompt;
    if (typeof prompt !== 'string' || !prompt.trim()) throw new WorkflowError(nai ? 'input is required' : 'prompt is required');
    const key = context.request.headers.get('idempotency-key');
    let id = crypto.randomUUID().replaceAll('-', '');
    if (key) {
      if (key.length > 200) throw new WorkflowError('Idempotency-Key 过长');
      const bytes = new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(context.provider + ':' + key)));
      id = Array.from(bytes.slice(0, 16), byte => byte.toString(16).padStart(2, '0')).join('');
    }
    // Exactly one durable submission. Retried polling never calls submitGeneration again.
    await actor(context).snapshot(context.provider);
    const submitted = await actor(context).submitGeneration({ id, body, protocol: nai ? 'nai' : 'openai', metadata: generationMetadata(body), origin: context.origin, base: context.base });
    if (stream) return eventStream(context, submitted, body, nai);
    const result = await waitForJob(context, submitted.id);
    if (nai) return naiResult(context, result, body, context.request.headers.get('accept')?.includes('application/json'));
    return json(await openaiResult(context, result, body, path === '/api/generate'));
  } catch (error) { return errorResponse(path, error instanceof SyntaxError ? '请求必须是有效 JSON' : error.message, error.status ?? (error instanceof SyntaxError ? 400 : 502), error.report); }
}
export const handleGatewayApi = handleGeneration;
