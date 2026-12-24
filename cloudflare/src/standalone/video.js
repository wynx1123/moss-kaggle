import { authenticate, json, sameOrigin } from './auth.js';
import { getVideoCapabilities, validateVideoRequest } from '../../../web/src/videoUtils.js';
import { gatewayFetch, runtimeFor } from './workflows.js';
import { getRecord, validId, object } from './studio-store.js';
import { nodeFetch } from './studio-pool.js';
import { ensureSchema, readBytes } from './storage.js';
import { validateAsset, uploadMediaInputs, MediaJobError } from './media-jobs.js';
import { persistGatewayResult } from './gateway.js';

const MAX_BODY_BYTES = 16 * 1024;

export async function videoNodeJson(context, nodeId, path, limit) {
  const {env} = context;
  let response;
  if (nodeId && nodeId !== 'primary') {
    if (!validId(nodeId)) throw new MediaJobError('节点编号无效');
    if (!env.KOMA_DB) throw new MediaJobError('计算节点存储未配置', 503);
    const node = await getRecord(env, 'nodes', nodeId);
    if (!node) throw new MediaJobError('计算节点不存在', 404);
    if (node.enabled === false || !node.capabilities?.includes('video')) {
      throw new MediaJobError('所选节点未启用视频生成', 409);
    }
    response = await nodeFetch(context, node, path);
  } else {
    if (!env.KOMA_RUNTIMES) throw new MediaJobError('GPU 尚未就绪', 503);
    response = await gatewayFetch(context, path);
  }
  if (!response.ok) {
    await response.body?.cancel();
    throw new MediaJobError('节点未返回所需的视频配置', response.status === 404 ? 404 : 502);
  }
  try {
    const payload = JSON.parse(new TextDecoder().decode(await readBytes(response, limit)));
    if (object(payload)) return payload;
  } catch { /* Keep provider errors and credentials out of the public response. */ }
  throw new MediaJobError('节点视频配置格式无效', 502);
}

class PreflightError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

async function readPreflightBody(request) {
  const contentType = (request.headers.get('content-type') || '').split(';')[0].trim().toLowerCase();
  if (contentType !== 'application/json') throw new PreflightError(415, '请使用 application/json 提交参数');
  if (Number(request.headers.get('content-length')) > MAX_BODY_BYTES) throw new PreflightError(413, '预检参数不能超过 16 KiB');
  const chunks = [];
  let size = 0;
  const reader = request.body?.getReader();
  if (reader) {
    try {
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        size += value.byteLength;
        if (size > MAX_BODY_BYTES) throw new PreflightError(413, '预检参数不能超过 16 KiB');
        chunks.push(value);
      }
    } finally {
      try { await reader.cancel(); } catch {}
      reader.releaseLock();
    }
  }
  const bytes = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength; }
  try {
    const body = JSON.parse(new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(bytes));
    if (!body || typeof body !== 'object' || Array.isArray(body)) throw new Error();
    return body;
  } catch {
    throw new PreflightError(400, '请提交有效 JSON 对象');
  }
}

// Parameter preflight is deliberately independent of storage and GPU runtimes.
export async function handleVideoApi(context, path) {
  if (!['/api/video/profiles', '/api/video/validate','/api/video/capabilities','/api/video/extract-frames','/api/video/stitch'].includes(path)) return null;
  const { request, env } = context;
  try {
    const auth = context.auth || await authenticate(request, env);
    if (!auth.session) return json({ error: '请先登录' }, 401);
    const expectedMethod = ['/api/video/profiles','/api/video/capabilities'].includes(path) ? 'GET' : 'POST';
    if (request.method !== expectedMethod) return json({ error: 'Method not allowed' }, 405);
    if (request.method === 'POST' && !sameOrigin(request)) {
      return json({ error: '跨站请求已拒绝' }, 403);
    }
    if (path === '/api/video/profiles' && request.method === 'GET') {
      return json({ ...getVideoCapabilities(), preflight_only: true });
    }
    if (path === '/api/video/validate' && request.method === 'POST') {
      const result = validateVideoRequest(await readPreflightBody(request));
      return json({ ...result, preflight_only: true }, result.ok ? 200 : 400);
    }
    if(path==='/api/video/capabilities'){
      const nodeId = new URL(request.url).searchParams.get('node_id');
      if (nodeId && nodeId !== 'primary' && env.KOMA_DB) await ensureSchema(env);
      try {
        return json(await videoNodeJson(context, nodeId, '/media/capabilities', 65536));
      } catch (error) {
        return json({available:false,error:error instanceof MediaJobError ? error.message : '节点视频配置暂不可用'}, error.status || 502);
      }
    }
    if(['/api/video/extract-frames','/api/video/stitch'].includes(path)){
      const body=await readPreflightBody(request);
      if(!env.KOMA_DB||!env.KOMA_IMAGES||!env.KOMA_RUNTIMES)return json({error:'媒体存储或 GPU 尚未就绪'},503);
      let parameters;
      if(path.endsWith('extract-frames')){
        if(Object.keys(body).some(key=>!['source_media','tail_frames','timestamps','timestamps_sec'].includes(key)))throw new PreflightError(400,'抽帧参数包含未支持的字段');
        const source_media=validateAsset(body.source_media,{videoOnly:true});
        const timestamps_sec=body.timestamps_sec??body.timestamps;
        const tail_frames=body.tail_frames??1;
        if(!Number.isInteger(tail_frames)||tail_frames<1||tail_frames>9)throw new PreflightError(400,'尾帧数应为 1–9');
        if(timestamps_sec!==undefined&&(!Array.isArray(timestamps_sec)||!timestamps_sec.length||timestamps_sec.length>12||timestamps_sec.some(value=>typeof value!=='number'||!Number.isFinite(value)||value<0||value>86400)))throw new PreflightError(400,'抽帧时间戳无效');
        parameters={source_media,...(timestamps_sec!==undefined?{timestamps_sec}:{tail_frames})};
      }else{
        if(Object.keys(body).some(key=>!['segments','overlap_frames','fps','transition'].includes(key)))throw new PreflightError(400,'拼接参数包含未支持的字段');
        if(!Array.isArray(body.segments)||body.segments.length<2||body.segments.length>64)throw new PreflightError(400,'拼接需要 2–64 段视频');
        const segments=body.segments.map(value=>validateAsset(value,{videoOnly:true}));
        const overlaps=Array.isArray(body.overlap_frames)?body.overlap_frames:Array(segments.length-1).fill(body.overlap_frames??0);
        if(overlaps.length!==segments.length-1||overlaps.some(value=>!Number.isInteger(value)||value<0||value>4095))throw new PreflightError(400,'重叠帧参数无效');
        if(![16,24,25].includes(body.fps??24)||!['cut','fade','optical-flow','optical_flow'].includes(body.transition??'cut'))throw new PreflightError(400,'拼接参数无效');
        parameters={segments,overlap_frames:body.overlap_frames??0,fps:body.fps??24,transition:body.transition??'cut'};
      }
      const runtime=await runtimeFor(context);await uploadMediaInputs(context,parameters,runtime);
      const response=await gatewayFetch(context,path.replace('/api',''),{method:'POST',body:parameters,runtime});
      if(!response.ok)return json({error:'GPU 视频处理失败，请检查源文件与 ffmpeg 依赖'},response.status>=500?502:response.status);
      const result=JSON.parse(new TextDecoder().decode(await readBytes(response,1024*1024)));
      const parent=parameters.source_media||parameters.segments[0];
      const persisted=await persistGatewayResult(context,result,{job_type:'video',operation:path.endsWith('stitch')?'stitch':'extract',parent_id:parent.provider+':'+parent.name});
      return json({...persisted,ok:true});
    }
    return json({ error: 'Method not allowed' }, 405);
  } catch (error) {
    if (error instanceof PreflightError) return json({ error: error.message }, error.status);
    if(error instanceof MediaJobError)return json({error:error.message},error.status);
    return json({ error: '视频参数预检暂未完成，请稍后重试' }, 503);
  }
}
