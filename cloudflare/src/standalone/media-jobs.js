import { validateMediaLoras } from '../../../web/src/loraSlots.js';
import { validateVideoRequest } from '../../../web/src/videoUtils.js';
import { imageKey, mediaMime } from './storage.js';

export class MediaJobError extends Error{constructor(message,status=400){super(message);this.status=status;}}
const VIDEO_FIELDS=['job_type','profile','width','height','frames','fps','vram_gb','vae_tiling','offload'];
const SEED_FIELDS=['job_type','media_type','scale','target_short_edge','denoise','color_correction','tile_size','batch_size'];
const COMMON_FIELDS=['mode','wf','bindings','prompt','negative_prompt','seed','steps','cfg_scale','reference_images','source_media','keyframe_prompts','tail_frames','overlap_frames','motion_strength','segment_frames','favorite','parent_id','operation','title','basePrompt','project','tags','route_requirements','workflow_values','loras'];
const SAFE_NAME=/^koma_\d{1,13}_[0-9a-f]{8}\.(png|mp4|webm)$/;
const fail=message=>{throw new MediaJobError(message);};
export function validateAsset(value,{imageOnly=false,videoOnly=false}={}){
  if(!value||typeof value!=='object'||Array.isArray(value)||!['kaggle','colab'].includes(value.provider)||typeof value.name!=='string'||!SAFE_NAME.test(value.name)||Object.keys(value).some(key=>!['provider','name'].includes(key)))fail('媒体来源必须为图库中的受控资产');
  if(imageOnly&&!value.name.endsWith('.png')||videoOnly&&value.name.endsWith('.png'))fail('媒体来源类型不匹配');
  return {provider:value.provider,name:value.name};
}
export function validateMediaSnapshot(raw){
  if(!raw||typeof raw!=='object'||Array.isArray(raw)||!['video','seedvr2'].includes(raw.job_type))fail('媒体任务格式无效');
  const fields=raw.job_type==='video'?VIDEO_FIELDS:SEED_FIELDS;
  if(Object.keys(raw).some(key=>![...fields,...COMMON_FIELDS].includes(key)))fail('媒体任务包含未支持的字段');
  const checked=validateVideoRequest(Object.fromEntries(fields.filter(key=>raw[key]!==undefined).map(key=>[key,raw[key]])));
  if(!checked.ok)fail('视频或精修参数无效，请先通过参数预检');
  if(typeof raw.wf!=='string'||!/^[0-9A-Za-z_.\-\u4e00-\u9fff]{1,60}$/.test(raw.wf)||['.','..'].includes(raw.wf))fail('请选择已保存的媒体工作流');
  if(raw.bindings!==undefined&&(typeof raw.bindings!=='object'||raw.bindings===null||Array.isArray(raw.bindings)||Object.keys(raw.bindings).length>40||JSON.stringify(raw.bindings).length>16384))fail('请配置媒体工作流参数绑定');
  const bindings={};
  for(const [semantic,value] of Object.entries(raw.bindings||{})){
    if(!/^[a-z][a-z0-9_]{0,39}$/.test(semantic))fail('工作流参数绑定无效');
    const entries=Array.isArray(value)?value:[value];
    if(!entries.length||entries.length>64)fail('工作流参数绑定无效');
    bindings[semantic]=entries.map(entry=>{if(!entry||typeof entry!=='object'||Array.isArray(entry)||Object.keys(entry).some(key=>!['node_id','input'].includes(key))||!['string','number'].includes(typeof entry.node_id)||!/^[0-9A-Za-z_.-]{1,80}$/.test(String(entry.node_id))||typeof entry.input!=='string'||!/^[0-9A-Za-z_.-]{1,80}$/.test(entry.input))fail('工作流参数绑定无效');return {node_id:String(entry.node_id),input:entry.input};});
  }
  for(const key of ['prompt','negative_prompt'])if(raw[key]!==undefined&&(typeof raw[key]!=='string'||raw[key].length>20000))fail('媒体提示词无效');
  const result={...raw,...checked.parameters,job_type:raw.job_type,wf:raw.wf.trim(),bindings,prompt:(raw.prompt||'').trim(),negative_prompt:(raw.negative_prompt||'').trim()};
  if(raw.loras!==undefined){try{result.loras=validateMediaLoras(raw.loras);}catch(error){fail(error.message);}}
  delete result.duration_sec; delete result.segment_frames;
  if(raw.job_type==='video'&&!result.prompt)fail('视频提示词不能为空');
  if(raw.seed!==undefined&&raw.seed!==null&&raw.seed!==''){if(typeof raw.seed==='number'&&!Number.isSafeInteger(raw.seed)||!/^\d{1,20}$/.test(String(raw.seed))||BigInt(raw.seed)>18446744073709551615n)fail('种子无效');result.seed=String(raw.seed);}
  for(const [key,min,max] of [['steps',1,1000],['cfg_scale',0,100],['motion_strength',0,1]])if(raw[key]!==undefined&&(typeof raw[key]!=='number'||!Number.isFinite(raw[key])||raw[key]<min||raw[key]>max||(key==='steps'&&!Number.isInteger(raw[key]))))fail('媒体采样参数无效');
  if(raw.reference_images!==undefined&&(!Array.isArray(raw.reference_images)||raw.reference_images.length>6))fail('参考图数量无效');
  result.reference_images=(raw.reference_images||[]).map(value=>validateAsset(value,{imageOnly:true}));
  if(raw.source_media!==undefined)result.source_media=validateAsset(raw.source_media);
  if(raw.job_type==='video'){
    result.mode=raw.mode||'ref2v';if(!['t2v','ref2v','storyboard','continuation'].includes(result.mode))fail('视频生成模式无效');
    if(result.mode==='t2v'){
      if(result.profile!=='minimax-h3'||result.reference_images.length||result.source_media||result.parent_id)fail('纯文生视频仅支持无参考素材的 MiniMax H3 工作流');
      if(result.frames>3600)fail('MiniMax H3 节点最多接受 3600 帧');
      if(result.operation!==undefined&&result.operation!=='t2v')fail('纯文生视频的操作类型应为 t2v');
      if(result.negative_prompt||result.cfg_scale!==undefined&&result.cfg_scale!==1||result.vae_tiling||result.offload||result.loras?.length)fail('当前纯文生视频工作流不支持负面提示、CFG、VAE 分块、Offload 或 LoRA');
      result.operation='t2v';
    }
    if(result.mode==='ref2v'&&result.reference_images.length!==1)fail('参考生视频需要一张参考图');
    if(result.mode==='storyboard'&&(result.reference_images.length<2||result.reference_images.length>6))fail('关键帧模式需要 2–6 张参考图');
    if(result.mode==='continuation'){validateAsset(result.source_media,{videoOnly:true});}
    if(raw.segment_frames!==undefined&&(!Array.isArray(raw.segment_frames)||result.mode!=='storyboard'||raw.segment_frames.length!==result.reference_images.length-1||raw.segment_frames.some(value=>value!==result.frames)))fail('分镜帧数无效');
    result.tail_frames=raw.tail_frames??5;if(!Number.isInteger(result.tail_frames)||result.tail_frames<5||result.tail_frames>9)fail('续写尾帧数应为 5–9');
    if(raw.overlap_frames==null)delete result.overlap_frames;else result.overlap_frames=raw.overlap_frames;if(result.overlap_frames!==undefined&&(!Number.isInteger(result.overlap_frames)||result.overlap_frames<0||result.overlap_frames>=result.frames))fail('重叠帧数无效');
    if(raw.keyframe_prompts!==undefined&&(!Array.isArray(raw.keyframe_prompts)||raw.keyframe_prompts.length!==(result.mode==='storyboard'?result.reference_images.length-1:0)||raw.keyframe_prompts.some(value=>typeof value!=='string'||value.length>20000)))fail('关键帧过渡提示词无效');
  }else{
    validateAsset(result.source_media);
    if(result.media_type!==(result.source_media.name.endsWith('.png')?'image':'video'))fail('精修来源媒体类型不一致');
  }
  return result;
}

export async function validateMediaSources(context,snapshot){
  const assets=[...(snapshot.reference_images||[]),...(snapshot.source_media?[snapshot.source_media]:[]),...(snapshot.segments||[])];
  for(const asset of assets){
    const row=await context.env.KOMA_DB.prepare('SELECT r2_key FROM gallery_images WHERE provider=? AND name=? AND NOT EXISTS(SELECT 1 FROM gallery_deleted WHERE provider=? AND name=?)').bind(asset.provider,asset.name,asset.provider,asset.name).first();
    if(!row||!await context.env.KOMA_IMAGES.head(row.r2_key))throw new MediaJobError('来源媒体不存在或已被删除',404);
  }
}

export function ownedGatewayUrl(runtime,path){
  if(runtime.phase!=='ready'||!runtime.url||!runtime.gateway_key)throw new MediaJobError('GPU 尚未就绪',503);
  const target=new URL(runtime.url);
  if(!['http:','https:'].includes(target.protocol)||target.username||target.password||target.search||target.hash||target.protocol==='http:'&&!['127.0.0.1','localhost','[::1]'].includes(target.hostname))throw new MediaJobError('GPU 网关地址无效',503);
  target.pathname=target.pathname.replace(/\/$/,'')+path;return target;
}
export async function uploadMediaInputs(context,snapshot,runtime){
  await validateMediaSources(context,snapshot);
  const assets=[...(snapshot.reference_images||[]),...(snapshot.source_media?[snapshot.source_media]:[]),...(snapshot.segments||[])],seen=new Set();
  for(const asset of assets){
    const id=asset.provider+':'+asset.name;if(seen.has(id))continue;seen.add(id);
    const object=await context.env.KOMA_IMAGES.get(imageKey(asset.provider,asset.name));
    if(!object)throw new MediaJobError('来源媒体不存在或已被删除',404);
    const response=await (context.fetcher||fetch)(ownedGatewayUrl(runtime,'/media/inputs/'+encodeURIComponent(asset.name)),{method:'PUT',headers:{authorization:'Bearer '+runtime.gateway_key,'content-type':mediaMime(asset.name),'content-length':String(object.size)},body:object.body,redirect:'manual'});
    await response.body?.cancel();if(!response.ok)throw new MediaJobError('来源媒体传输至 GPU 失败',502);
  }
}
