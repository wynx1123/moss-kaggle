import {authenticate,sameOrigin,json} from './auth.js';
import {loadCredentials,saveCredentials} from './credentials.js';
import {
  CloudGalleryError,
  publicConfig as publicCloudConfig,
  loadCloudGalleryConfig,
  saveCloudGalleryConfig,
  mergeCloudGalleryTestConfig,
  pushToCloud,
  deleteFromCloud,
  testCloudConnection,
} from './cloud_gallery.js';
import {WorkflowError,isUiWorkflow,normalizeWorkflow,safeName,workflowHash,applyMappings,inspectWorkflow,checkWorkflow,convertRuntimeWorkflow,installWorkflow,activateRuntimeWorkflow,offRuntimeWorkflow,getInstallStatus,runtimeFor,gatewayFetch} from './workflows.js';
export {loadCredentials,saveCredentials};
export {loadDeploymentCredentials,saveDeploymentCredentials} from './credentials.js';
export {ensureSchema,initializeSchema} from './schema.js';
export {loadCloudGalleryConfig,saveCloudGalleryConfig,publicCloudConfig};

const encoder=new TextEncoder();
const MAX_JSON=2*1024*1024,MAX_IMAGE=32*1024*1024,MAX_TIME=32503680000000,MAX_ZIP_BYTES=100*1024*1024;
const PNG_MAGIC=[137,80,78,71,13,10,26,10];
const CRC32_TABLE=(()=>{
  const table=new Uint32Array(256);
  for(let i=0;i<256;i++){let c=i;for(let k=0;k<8;k++)c=(c&1)?(0xedb88320^(c>>>1)):(c>>>1);table[i]=c>>>0;}
  return table;
})();

function crc32(bytes,start=0,end=bytes.length){
  let crc=0xffffffff;
  for(let i=start;i<end;i++)crc=CRC32_TABLE[(crc^bytes[i])&0xff]^(crc>>>8);
  return (crc^0xffffffff)>>>0;
}

export class ApiError extends Error{constructor(message,status=400,report=null){super(message);this.status=status;this.report=report;}}

export async function readBytes(request,maximum=MAX_JSON){
  if(Number(request.headers.get('content-length'))>maximum)throw new ApiError('上传内容过大',413);
  if(!request.body)return new Uint8Array();const reader=request.body.getReader(),chunks=[];let total=0;
  try{while(true){const {value,done}=await reader.read();if(done)break;total+=value.byteLength;if(total>maximum)throw new ApiError('上传内容过大',413);chunks.push(value);}}finally{try{reader.cancel().catch(()=>{});reader.releaseLock();}catch{}}
  const output=new Uint8Array(total);let offset=0;for(const chunk of chunks){output.set(chunk,offset);offset+=chunk.byteLength;}return output;
}
async function bodyJson(request,maximum=MAX_JSON){
  let body;
  try{const bytes=await readBytes(request,maximum);body=bytes.length?JSON.parse(new TextDecoder().decode(bytes)):{};}
  catch(error){if(error instanceof ApiError)throw error;throw new ApiError('请求必须是有效 JSON');}
  if(!body||typeof body!=='object'||Array.isArray(body))throw new ApiError('请求必须是 JSON 对象');
  return body;
}
function provider(value){if(!['kaggle','colab'].includes(value))throw new ApiError('图片来源无效');return value;}
export function imageName(value){if(typeof value!=='string'||!/^koma_[0-9]{1,13}_[0-9a-f]{8}\.(png|mp4|webm)$/.test(value))throw new ApiError('媒体文件名无效');return value;}
export function mediaMime(name){imageName(name);return name.endsWith('.mp4')?'video/mp4':name.endsWith('.webm')?'video/webm':'image/png';}
function decodePath(value){try{return decodeURIComponent(value);}catch{throw new ApiError('路径编码无效');}}
export const imageKey=(source,name)=>'images/'+provider(source)+'/'+imageName(name);
function providerBase(context,source){const value=source==='colab'?(context.env.KOMA_COLAB_PUBLIC_BASE_PATH||'/koma-colab'):(context.env.KOMA_PUBLIC_BASE_PATH||'/koma');return source===context.provider?context.base:value.replace(/\/$/,'');}
function safeParseMeta(raw){try{const parsed=JSON.parse(raw);return parsed&&typeof parsed==='object'&&!Array.isArray(parsed)?parsed:{};}catch{return {};}}

function item(context,row){
  const meta=safeParseMeta(row.metadata);
  const encoded=encodeURIComponent(row.name);
  return {
    provider:row.provider,
    name:row.name,
    ...meta,
    media_type:meta.media_type||(row.name.endsWith('.png')?'image':'video'),
    mime_type:meta.mime_type||mediaMime(row.name),
    t:row.t,
    id:row.provider+':'+row.name,
    url:providerBase(context,row.provider)+'/files/'+encoded,
    thumbnail_url:context.base+'/api/gallery/'+row.provider+'/'+encoded+'/thumbnail',
    preview_url:context.base+'/api/gallery/'+row.provider+'/'+encoded+'/preview',
  };
}
export { item as galleryItem };

export function validateProjectName(name){
  if(typeof name!=='string')throw new ApiError('项目名称必须是字符串');
  const trimmed=name.trim();
  if(!trimmed||trimmed.length>80)throw new ApiError('项目名称长度应为 1–80 字符');
  if(trimmed==='.'||trimmed==='..'||trimmed==='__none__')throw new ApiError('项目名称不能使用保留名');
  if(/[\/\\]/.test(trimmed)||/[\x00-\x1f\x7f]/.test(trimmed))throw new ApiError('项目名称不能包含斜杠或控制字符');
  return trimmed;
}

function normalizeTags(raw){
  if(!Array.isArray(raw))throw new ApiError('tags 应为字符串数组');
  if(raw.length>60)throw new ApiError('标签数量过多，最多 30 个');
  const seen=new Set(),output=[];
  for(const entry of raw){
    if(typeof entry!=='string'||/[\x00-\x1f\x7f]/.test(entry))throw new ApiError('标签必须是有效字符串');
    const trimmed=entry.trim();
    if(!trimmed)throw new ApiError('标签不能为空');
    if(trimmed.length>40)throw new ApiError('单个标签不能超过 40 字符');
    const key=trimmed.toLowerCase();
    if(!seen.has(key)){
      seen.add(key);
      output.push(trimmed);
      if(output.length>30)throw new ApiError('标签最多 30 个');
    }
  }
  return output;
}

function validateCloudUrl(raw){
  if(raw===''||raw===null)return '';
  if(typeof raw!=='string'||raw.length>2048||/[\s\x00-\x1f\x7f]/.test(raw))throw new ApiError('cloud_url 无效');
  let parsed;
  try{parsed=new URL(raw);}catch{throw new ApiError('cloud_url 格式无效');}
  if(!['http:','https:'].includes(parsed.protocol)||!parsed.hostname||parsed.username||parsed.password){
    throw new ApiError('cloud_url 必须是不含认证凭据的 http/https 地址');
  }
  return raw;
}

function text(value,name,max){if(value==null)return null;if(typeof value!=='string'||value.length>max||value.includes('\0'))throw new ApiError('图库 '+name+' 文字无效');return value.trim()?value:null;}

export function metadata(value={}){
  if(!value||typeof value!=='object'||Array.isArray(value))throw new ApiError('图库参数应为对象');
  const result={};
  if(value.media_type!==undefined){if(!['image','video'].includes(value.media_type))throw new ApiError('media_type 无效');result.media_type=value.media_type;}
  if(value.mime_type!==undefined){if(!['image/png','video/mp4','video/webm'].includes(value.mime_type))throw new ApiError('mime_type 无效');result.mime_type=value.mime_type;}
  for(const [field,max] of [['duration_sec',86400],['fps',240],['frame_count',20736000]])if(value[field]!==undefined){const number=value[field];if(typeof number!=='number'||!Number.isFinite(number)||number<=0||number>max||(field==='frame_count'&&!Number.isInteger(number)))throw new ApiError(field+' 无效');result[field]=number;}
  if(value.poster_name!==undefined){if(typeof value.poster_name!=='string'||!/^koma_\d{1,13}_[0-9a-f]{8}\.png$/.test(value.poster_name))throw new ApiError('poster_name 无效');result.poster_name=value.poster_name;}
  if(value.parent_id!==undefined&&value.parent_id!==null&&value.parent_id!==''){if(typeof value.parent_id!=='string'||!/^(kaggle|colab):koma_\d{1,13}_[0-9a-f]{8}\.(png|mp4|webm)$/.test(value.parent_id))throw new ApiError('parent_id 无效');result.parent_id=value.parent_id;}
  if(value.operation!==undefined){if(!['txt2img','img2img','inpaint','upscale','seedvr2','ref2v','t2v','storyboard','continuation','import','extract','stitch'].includes(value.operation))throw new ApiError('operation 无效');result.operation=value.operation;}
  for(const [name,max]of Object.entries({prompt:20000,basePrompt:20000,neg:20000,wf:160})){
    if(value[name]!=null){const v=text(value[name],name,max);if(v!==null)result[name]=v;}
  }
  if(value.artist!=null){
    if(typeof value.artist==='string')result.artist=text(value.artist,'artist',10000);
    else if(typeof value.artist==='object'&&!Array.isArray(value.artist)){
      result.artist={};
      for(const [name,max]of Object.entries({id:160,name:120,prompt:10000}))if(value.artist[name]!=null){const v=text(value.artist[name],'artist.'+name,max);if(v!==null)result.artist[name]=v;}
    }else throw new ApiError('画师参数无效');
  }
  for(const name of ['favorite','upscale'])if(value[name]!=null){if(typeof value[name]!=='boolean')throw new ApiError(name+' 应为布尔值');result[name]=value[name];}
  if(value.steps!=null){if(!Number.isInteger(value.steps)||value.steps<1||value.steps>1000)throw new ApiError('steps 应为 1–1000 的整数');result.steps=value.steps;}
  for(const name of ['cfg','cfg_scale','lora_strength'])if(value[name]!=null){if(typeof value[name]!=='number'||!Number.isFinite(value[name])||value[name]<(name==='lora_strength'?-10:0)||value[name]>(name==='lora_strength'?10:100))throw new ApiError(name+' 数值无效');result[name]=value[name];}
  if(value.workflow_hash!=null){if(typeof value.workflow_hash!=='string'||!/^[a-f0-9]{64}$/.test(value.workflow_hash))throw new ApiError('工作流指纹无效');result.workflow_hash=value.workflow_hash;}
  if(value.seed!=null&&value.seed!==''&&value.seed!=='-1'){const seed=String(value.seed);if((typeof value.seed==='number'&&!Number.isSafeInteger(value.seed))||!/^\d{1,20}$/.test(seed)||BigInt(seed)>18446744073709551615n)throw new ApiError('seed 无效');result.seed=BigInt(seed).toString();}
  if(value.size){const m=/^(\d{1,5})x(\d{1,5})$/.exec(value.size);if(!m||m.slice(1).some(x=>+x<1||+x>32768))throw new ApiError('图片尺寸无效');result.size=+m[1]+'x'+ +m[2];}
  if(value.t!=null){if(!Number.isSafeInteger(value.t)||value.t<0||value.t>MAX_TIME)throw new ApiError('图片时间无效');result.t=value.t;}
  if('project' in value && value.project!==undefined){
    result.project=(value.project===null||value.project==='')?'':validateProjectName(value.project);
  }
  if(value.tags!==undefined&&value.tags!==null){
    result.tags=normalizeTags(value.tags);
  }
  if('cloud_url' in value && value.cloud_url!==undefined){
    result.cloud_url=validateCloudUrl(value.cloud_url);
  }
  if('cloud_provider' in value && value.cloud_provider!==undefined){
    if(value.cloud_provider===null||value.cloud_provider==='')result.cloud_provider='';
    else if(['jsimages','custom'].includes(value.cloud_provider))result.cloud_provider=value.cloud_provider;
    else throw new ApiError('cloud_provider 仅支持 jsimages 或 custom');
  }
  if('cloud_synced_at' in value && value.cloud_synced_at!==undefined){
    if(value.cloud_synced_at===null)result.cloud_synced_at=null;
    else if(Number.isSafeInteger(value.cloud_synced_at)&&value.cloud_synced_at>=0&&value.cloud_synced_at<=MAX_TIME)result.cloud_synced_at=value.cloud_synced_at;
    else throw new ApiError('cloud_synced_at 时间无效');
  }
  if(result.cloud_url===''){
    if(!('cloud_provider' in result))result.cloud_provider='';
    if(!('cloud_synced_at' in result))result.cloud_synced_at=null;
  }
  return result;
}

export function validateStrictPng(data,invalidStatus=415){
  if(data.byteLength>MAX_IMAGE)throw new ApiError('图片不能超过 32 MB',413);
  if(data.byteLength<33||!PNG_MAGIC.every((v,i)=>data[i]===v))throw new ApiError('仅支持有效的 PNG 图片',invalidStatus);
  const view=new DataView(data.buffer,data.byteOffset,data.byteLength);
  let offset=8,chunks=0,hasIdat=false,width=0,height=0;
  while(offset+12<=data.byteLength){
    const size=view.getUint32(offset);
    const end=offset+12+size;
    if(end>data.byteLength)throw new ApiError('PNG 文件结构损坏',invalidStatus);
    const t0=data[offset+4],t1=data[offset+5],t2=data[offset+6],t3=data[offset+7];
    const isAsciiAlpha=c=>(c>=0x41&&c<=0x5a)||(c>=0x61&&c<=0x7a);
    if(!isAsciiAlpha(t0)||!isAsciiAlpha(t1)||!isAsciiAlpha(t2)||!isAsciiAlpha(t3))throw new ApiError('PNG 块类型无效',invalidStatus);
    const isIhdr=t0===0x49&&t1===0x48&&t2===0x44&&t3===0x52;
    const isIdat=t0===0x49&&t1===0x44&&t2===0x41&&t3===0x54;
    const isIend=t0===0x49&&t1===0x45&&t2===0x4e&&t3===0x44;
    if(chunks===0){
      if(!isIhdr||size!==13)throw new ApiError('PNG 头部无效',invalidStatus);
      width=view.getUint32(offset+8);
      height=view.getUint32(offset+12);
      if(!width||!height||width>32768||height>32768)throw new ApiError('PNG 尺寸无效',invalidStatus);
    }else if(isIhdr){
      throw new ApiError('PNG 包含重复 IHDR',invalidStatus);
    }
    if(isIdat&&size>0)hasIdat=true;
    if(isIend){
      if(size===0&&hasIdat&&end===data.byteLength)return {width,height};
      throw new ApiError('PNG 结束标记无效',invalidStatus);
    }
    chunks++;
    offset=end;
  }
  throw new ApiError('PNG 文件不完整',invalidStatus);
}

export function storedZipFiles(entries){
  const chunks=[],central=[];
  let offset=0,directoryLength=0;
  for(const entry of entries){
    const nameBytes=encoder.encode(String(entry.name));
    const data=entry.bytes instanceof Uint8Array?entry.bytes:new Uint8Array(entry.bytes);
    const checksum=crc32(data);
    const local=new Uint8Array(30+nameBytes.length),lv=new DataView(local.buffer);
    lv.setUint32(0,0x04034b50,true);
    lv.setUint16(4,20,true);
    lv.setUint16(6,0x0800,true);
    lv.setUint32(14,checksum,true);
    lv.setUint32(18,data.byteLength,true);
    lv.setUint32(22,data.byteLength,true);
    lv.setUint16(26,nameBytes.length,true);
    local.set(nameBytes,30);

    const cd=new Uint8Array(46+nameBytes.length),cv=new DataView(cd.buffer);
    cv.setUint32(0,0x02014b50,true);
    cv.setUint16(4,20,true);
    cv.setUint16(6,20,true);
    cv.setUint16(8,0x0800,true);
    cv.setUint32(16,checksum,true);
    cv.setUint32(20,data.byteLength,true);
    cv.setUint32(24,data.byteLength,true);
    cv.setUint16(28,nameBytes.length,true);
    cv.setUint32(42,offset,true);
    cd.set(nameBytes,46);

    chunks.push(local,data);
    central.push(cd);
    offset+=local.byteLength+data.byteLength;
    directoryLength+=cd.byteLength;
  }
  const end=new Uint8Array(22),ev=new DataView(end.buffer);
  ev.setUint32(0,0x06054b50,true);
  ev.setUint16(8,entries.length,true);
  ev.setUint16(10,entries.length,true);
  ev.setUint32(12,directoryLength,true);
  ev.setUint32(16,offset,true);

  const totalLength=offset+directoryLength+end.byteLength;
  const output=new Uint8Array(totalLength);
  let cursor=0;
  for(const part of chunks){output.set(part,cursor);cursor+=part.byteLength;}
  for(const part of central){output.set(part,cursor);cursor+=part.byteLength;}
  output.set(end,cursor);
  return output;
}

async function deleted(env,source,name){return !!await env.KOMA_DB.prepare('SELECT 1 FROM gallery_deleted WHERE provider=? AND name=?').bind(source,name).first();}

export async function recordGenerated(context,{name,provider:source=context.provider,r2_key,metadata:values={}}){
  const key=imageKey(source,name);if(r2_key && r2_key!==key)throw new ApiError('图片存储路径无效');
  const fields=metadata(values),mime=mediaMime(name),type=mime.startsWith('video/')?'video':'image';
  if(fields.mime_type&&fields.mime_type!==mime||fields.media_type&&fields.media_type!==type)throw new ApiError('媒体类型与文件后缀不一致');
  if(type==='video'){fields.media_type=type;fields.mime_type=mime;}
  const specified=fields.t??null;delete fields.t;const epoch=Number(name.split('_')[1])*1000,fallback=epoch<=MAX_TIME?epoch:Date.now();
  const row=await context.env.KOMA_DB.prepare(`INSERT INTO gallery_images(provider,name,t,metadata,r2_key) SELECT ?,?,COALESCE(?,(SELECT t FROM gallery_images WHERE provider=? AND name=?),?),?,? WHERE NOT EXISTS(SELECT 1 FROM gallery_deleted WHERE provider=? AND name=?) ON CONFLICT(provider,name) DO UPDATE SET t=excluded.t,metadata=json_patch(gallery_images.metadata,excluded.metadata),r2_key=excluded.r2_key RETURNING *`).bind(source,name,specified,source,name,fallback,JSON.stringify(fields),key,source,name).first();
  if(!row)throw new ApiError('作品已从图库删除',409);return {...item(context,row),r2_key:key};
}

async function syncGeneratedImage(context, record, bytes) {
  if (record.cloud_url || !record.name.endsWith('.png')) return record;
  try {
    const config = await loadCloudGalleryConfig(context.env);
    if (!config?.enabled || !config.auto_sync || !config.endpoint) return record;
    if (!bytes) {
      const stored = await context.env.KOMA_IMAGES.get(imageKey(record.provider, record.name));
      bytes = new Uint8Array(await stored.arrayBuffer());
    }
    const remote = await pushToCloud(config, bytes, record.name);
    return await recordGenerated(context, { name: record.name, provider: record.provider,
      metadata: { cloud_url: remote.url, cloud_provider: remote.provider, cloud_synced_at: Date.now() } });
  } catch { return { ...record, cloud_sync_failed: true }; }
}

export async function cacheImage(context,{name,provider:source=context.provider,bytes,metadata:values={},generated=false}){
  if(!String(name).endsWith('.png'))throw new ApiError('图片文件名须为 PNG');
  const key=imageKey(source,name),data=bytes instanceof Uint8Array?bytes:new Uint8Array(bytes);
  if(data.byteLength>MAX_IMAGE)throw new ApiError('图片不能超过 32 MB',413);
  if(data.length<24||!PNG_MAGIC.every((v,i)=>data[i]===v))throw new ApiError('图片内容无效',502);
  const view=new DataView(data.buffer,data.byteOffset,data.byteLength),width=view.getUint32(16),height=view.getUint32(20);if(!width||!height||width>32768||height>32768)throw new ApiError('PNG 尺寸无效',502);
  metadata(values);if(await deleted(context.env,source,name))throw new ApiError('作品已从图库删除',409);
  await context.env.KOMA_IMAGES.put(key,data,{httpMetadata:{contentType:'image/png'}});
  try{const result=await recordGenerated(context,{name,provider:source,r2_key:key,metadata:{...values,size:width+'x'+height}});if(await deleted(context.env,source,name))throw new ApiError('作品已从图库删除',409);return generated ? syncGeneratedImage(context,result,data) : result;}catch(error){if(await deleted(context.env,source,name))await context.env.KOMA_IMAGES.delete(key);throw error;}
}

async function listProjects(env){
  const [explicitRes,countsRes]=await env.KOMA_DB.batch([
    env.KOMA_DB.prepare('SELECT name, created_at FROM gallery_projects ORDER BY name ASC'),
    env.KOMA_DB.prepare(`SELECT json_extract(metadata, '$.project') AS name, COUNT(*) AS count, MIN(t) AS first_t
      FROM gallery_images
      WHERE NOT EXISTS(SELECT 1 FROM gallery_deleted d WHERE d.provider=gallery_images.provider AND d.name=gallery_images.name)
        AND json_type(metadata, '$.project')='text'
        AND json_extract(metadata, '$.project')!=''
      GROUP BY json_extract(metadata, '$.project')`),
  ]);
  const map=new Map();
  for(const row of explicitRes.results){
    map.set(row.name,{name:row.name,count:0,created_at:row.created_at});
  }
  for(const row of countsRes.results){
    if(!row.name)continue;
    const existing=map.get(row.name);
    if(existing){existing.count=Number(row.count)||0;}
    else{map.set(row.name,{name:row.name,count:Number(row.count)||0,created_at:Number(row.first_t)||0});}
  }
  return Array.from(map.values()).sort((a,b)=>a.name.localeCompare(b.name));
}

async function listing(context,url){
  const rawLimit=url.searchParams.get('limit'),rawOffset=url.searchParams.get('offset');
  const limit=rawLimit===null?200:Number(rawLimit),offset=rawOffset===null?0:Number(rawOffset);
  if(!Number.isInteger(limit)||limit<1||limit>500||!Number.isInteger(offset)||offset<0||offset>1e9)throw new ApiError('图库分页无效');

  const conditions=['NOT EXISTS(SELECT 1 FROM gallery_deleted d WHERE d.provider=gallery_images.provider AND d.name=gallery_images.name)'];
  const binds=[];

  const providerParam=url.searchParams.get('provider');
  if(providerParam){
    conditions.push('provider=?');
    binds.push(provider(providerParam));
  }

  const projectParam=url.searchParams.get('project');
  if(projectParam){
    if(projectParam==='__none__'){
      conditions.push(`(json_extract(metadata,'$.project') IS NULL OR json_extract(metadata,'$.project')='')`);
    }else{
      conditions.push(`json_extract(metadata,'$.project')=?`);
      binds.push(validateProjectName(projectParam));
    }
  }

  const tagParam=url.searchParams.get('tag');
  if(tagParam&&tagParam.trim()){
    const cleanTag=tagParam.trim().toLowerCase();
    if(cleanTag.length>40||/[\x00-\x1f\x7f]/.test(cleanTag))throw new ApiError('标签筛选无效');
    conditions.push(`(json_type(metadata,'$.tags')='array' AND EXISTS(SELECT 1 FROM json_each(gallery_images.metadata,'$.tags') WHERE LOWER(CAST(value AS TEXT))=?))`);
    binds.push(cleanTag);
  }

  const favParam=url.searchParams.get('favorite');
  if(favParam==='1'||favParam==='true'){
    conditions.push(`json_type(metadata,'$.favorite')='true'`);
  }

  const cloudParam=url.searchParams.get('cloud');
  if(cloudParam==='1'||cloudParam==='true'){
    conditions.push(`(json_type(metadata,'$.cloud_url')='text' AND json_extract(metadata,'$.cloud_url')!='')`);
  }

  const qParam=url.searchParams.get('q');
  if(qParam&&qParam.trim()){
    const needle=qParam.trim().toLowerCase();
    if(needle.length>200)throw new ApiError('搜索关键字不能超过 200 字符');
    conditions.push(`(
      INSTR(LOWER(COALESCE(json_extract(metadata,'$.prompt'),'')),?)>0
      OR INSTR(LOWER(COALESCE(json_extract(metadata,'$.basePrompt'),'')),?)>0
      OR INSTR(LOWER(COALESCE(json_extract(metadata,'$.wf'),'')),?)>0
      OR INSTR(LOWER(COALESCE(CAST(json_extract(metadata,'$.seed') AS TEXT),'')),?)>0
      OR INSTR(LOWER(COALESCE(json_extract(metadata,'$.project'),'')),?)>0
      OR (json_type(metadata,'$.tags')='array' AND EXISTS(
        SELECT 1 FROM json_each(gallery_images.metadata,'$.tags') WHERE INSTR(LOWER(CAST(value AS TEXT)),?)>0
      ))
    )`);
    binds.push(needle,needle,needle,needle,needle,needle);
  }

  const whereClause=conditions.join(' AND ');
  const [countRes,rowsRes]=await context.env.KOMA_DB.batch([
    context.env.KOMA_DB.prepare(`SELECT count(*) total FROM gallery_images WHERE ${whereClause}`).bind(...binds),
    context.env.KOMA_DB.prepare(`SELECT * FROM gallery_images WHERE ${whereClause} ORDER BY t DESC,provider,name LIMIT ? OFFSET ?`).bind(...binds,limit,offset),
  ]);
  const projects=await listProjects(context.env);
  return {
    total:countRes.results[0].total,
    items:rowsRes.results.map(row=>item(context,row)),
    projects,
    provider:context.provider,
  };
}

function parseSingleRange(rangeHeader,total){
  if(!rangeHeader||rangeHeader.includes(','))return null;
  const match=/^bytes=(\d*)-(\d*)$/i.exec(rangeHeader.trim());
  if(!match)return {invalid:true};
  const [,startStr,endStr]=match;
  if(!startStr&&!endStr)return {invalid:true};
  if(total<=0)return {invalid:true};
  let start,end;
  if(!startStr){
    const suffix=Number(endStr);
    if(!Number.isSafeInteger(suffix)||suffix<=0)return {invalid:true};
    start=Math.max(0,total-suffix);
    end=total-1;
  }else if(!endStr){
    start=Number(startStr);
    if(!Number.isSafeInteger(start)||start<0||start>=total)return {invalid:true};
    end=total-1;
  }else{
    start=Number(startStr);
    end=Number(endStr);
    if(!Number.isSafeInteger(start)||!Number.isSafeInteger(end)||start<0||start>end||start>=total)return {invalid:true};
    end=Math.min(end,total-1);
  }
  return {start,end,length:end-start+1};
}

async function imageResponse(context,name){
  const {env,provider:source,request}=context;imageName(name);
  if(await deleted(env,source,name))throw new ApiError('作品已删除',404);
  const row=await env.KOMA_DB.prepare('SELECT r2_key FROM gallery_images WHERE provider=? AND name=?').bind(source,name).first();
  if(!row)throw new ApiError('图片不存在',404);

  const rangeHeader=request.headers.get('range');
  if(rangeHeader&&request.method==='GET'&&!rangeHeader.includes(',')){
    const meta=await env.KOMA_IMAGES.head(row.r2_key);
    if(!meta||await deleted(env,source,name))throw new ApiError('图片不存在',404);
    const parsed=parseSingleRange(rangeHeader,meta.size);
    if(parsed?.invalid){
      return new Response(null,{
        status:416,
        headers:{
          'content-range':'bytes */'+meta.size,
          'accept-ranges':'bytes',
          'cache-control':'private, no-store',
          'x-content-type-options':'nosniff',
        },
      });
    }
    if(parsed){
      const ranged=await env.KOMA_IMAGES.get(row.r2_key,{range:{offset:parsed.start,length:parsed.length}});
      if(!ranged||await deleted(env,source,name))throw new ApiError('图片不存在',404);
      const headers=new Headers({
        'content-type':mediaMime(name),
        'cache-control':'private, no-store',
        'x-content-type-options':'nosniff',
        'content-disposition':'inline; filename="'+name+'"',
        'etag':ranged.httpEtag,
        'accept-ranges':'bytes',
        'content-range':'bytes '+parsed.start+'-'+parsed.end+'/'+meta.size,
        'content-length':String(parsed.length),
      });
      return new Response(ranged.body,{status:206,headers});
    }
  }

  const object=await env.KOMA_IMAGES.get(row.r2_key);
  if(!object||await deleted(env,source,name))throw new ApiError('图片不存在',404);
  const headers=new Headers({
    'content-type':mediaMime(name),
    'cache-control':'private, no-store',
    'x-content-type-options':'nosniff',
    'content-disposition':'inline; filename="'+name+'"',
    'etag':object.httpEtag,
    'accept-ranges':'bytes',
  });
  if(typeof object.size==='number')headers.set('content-length',String(object.size));
  return new Response(request.method==='HEAD'?null:object.body,{headers});
}

export async function readImage(context,source,name){return imageResponse({...context,provider:provider(source)},name);}

function etagMatches(headerValue,etag){
  if(!headerValue||!etag)return false;
  const clean=v=>v.trim().replace(/^W\//i,'');
  const target=clean(etag);
  return headerValue.split(',').some(part=>part.trim()==='*'||clean(part)===target);
}

async function purgeMediaCache(context,source,name){
  try{
    if(typeof caches==='undefined'||!caches?.default)return;
    for(const variant of ['thumbnail','preview']){
      const key=new Request(new URL(`/__koma_media_cache/${source}/${encodeURIComponent(name)}/${variant}`,context.origin));
      await caches.default.delete(key);
    }
  }catch{}
}

async function mediaVariantResponse(context,source,name,variant){
  const {env,request}=context;
  provider(source);
  imageName(name);
  if(!name.endsWith('.png'))return (await import('./media-storage.js')).videoPosterResponse(context,source,name,variant);
  if(await deleted(env,source,name))throw new ApiError('作品已删除',404);
  const row=await env.KOMA_DB.prepare('SELECT r2_key FROM gallery_images WHERE provider=? AND name=?').bind(source,name).first();
  if(!row)throw new ApiError('图片不存在',404);

  const cacheControl='private, max-age=31536000, immutable';
  const ifNoneMatch=request.headers.get('if-none-match');
  const cacheKey=new Request(new URL(`/__koma_media_cache/${source}/${encodeURIComponent(name)}/${variant}`,context.origin));

  try{
    if(typeof caches!=='undefined'&&caches?.default){
      const cached=await caches.default.match(cacheKey);
      if(cached){
        const cachedEtag=cached.headers.get('etag');
        if(etagMatches(ifNoneMatch,cachedEtag)){
          return new Response(null,{status:304,headers:{'etag':cachedEtag,'cache-control':cacheControl,'x-content-type-options':'nosniff'}});
        }
        const headers=new Headers({
          'content-type':'image/png',
          'cache-control':cacheControl,
          'x-content-type-options':'nosniff',
          'content-disposition':'inline; filename="'+name+'"',
          'x-koma-media-variant':variant,
        });
        if(cachedEtag)headers.set('etag',cachedEtag);
        const len=cached.headers.get('content-length');
        if(len)headers.set('content-length',len);
        return new Response(request.method==='HEAD'?null:cached.body,{status:200,headers});
      }
    }
  }catch{}

  const object=await env.KOMA_IMAGES.get(row.r2_key);
  if(!object||await deleted(env,source,name))throw new ApiError('图片不存在',404);
  if(etagMatches(ifNoneMatch,object.httpEtag)){
    return new Response(null,{status:304,headers:{'etag':object.httpEtag,'cache-control':cacheControl,'x-content-type-options':'nosniff'}});
  }
  const headers=new Headers({
    'content-type':'image/png',
    'cache-control':cacheControl,
    'x-content-type-options':'nosniff',
    'content-disposition':'inline; filename="'+name+'"',
    'etag':object.httpEtag,
    'x-koma-media-variant':variant,
  });
  if(typeof object.size==='number')headers.set('content-length',String(object.size));
  const response=new Response(request.method==='HEAD'?null:object.body,{status:200,headers});

  if(request.method==='GET'){
    try{
      if(typeof caches!=='undefined'&&caches?.default){
        const cacheHeaders=new Headers(headers);
        cacheHeaders.set('cache-control','public, max-age=31536000, immutable');
        const cloned=response.clone();
        const cacheable=new Response(cloned.body,{status:200,headers:cacheHeaders});
        const putPromise=caches.default.put(cacheKey,cacheable).catch(()=>{});
        if(typeof context.ctx?.waitUntil==='function')context.ctx.waitUntil(putPromise);
        else await putPromise;
      }
    }catch{}
  }
  return response;
}

function parseBatchItems(body,defaultProvider){
  const rawList=body.items??body.ids;
  if(!Array.isArray(rawList)||rawList.length===0||rawList.length>200)throw new ApiError('请选择 1–200 张图片进行批量操作');
  const seen=new Set(),items=[];
  for(const entry of rawList){
    let src,nm;
    if(typeof entry==='string'){
      const idx=entry.indexOf(':');
      if(idx>0){src=provider(entry.slice(0,idx));nm=imageName(entry.slice(idx+1));}
      else{src=provider(defaultProvider);nm=imageName(entry);}
    }else if(entry&&typeof entry==='object'&&!Array.isArray(entry)){
      if(typeof entry.name==='string'){
        src=provider(entry.provider||defaultProvider);
        nm=imageName(entry.name);
      }else if(typeof entry.id==='string'&&entry.id.includes(':')){
        const idx=entry.id.indexOf(':');
        src=provider(entry.id.slice(0,idx));
        nm=imageName(entry.id.slice(idx+1));
      }else throw new ApiError('批量操作项格式无效');
    }else throw new ApiError('批量操作项格式无效');
    const key=src+':'+nm;
    if(!seen.has(key)){seen.add(key);items.push({provider:src,name:nm});}
  }
  return items;
}

async function handleGalleryProjects(context,path){
  const {env,request}=context,method=request.method;
  if(path==='/api/gallery/projects'){
    if(method==='GET')return json({projects:await listProjects(env)});
    if(method!=='POST')throw new ApiError('Method not allowed',405);
    const body=await bodyJson(request);
    const name=validateProjectName(body.name);
    const now=Date.now();
    await env.KOMA_DB.prepare('INSERT OR IGNORE INTO gallery_projects(name,created_at) VALUES (?,?)').bind(name,now).run();
    const projects=await listProjects(env);
    const project=projects.find(p=>p.name===name)||{name,count:0,created_at:now};
    return json({ok:true,project});
  }
  const rest=path.slice('/api/gallery/projects/'.length);
  if(!rest||rest.includes('/'))throw new ApiError('Not found',404);
  const projectName=validateProjectName(decodePath(rest));
  if(method==='PATCH'){
    const body=await bodyJson(request);
    const newName=validateProjectName(body.new_name??body.name);
    const [explicitRow,implicitRow]=await env.KOMA_DB.batch([
      env.KOMA_DB.prepare('SELECT name, created_at FROM gallery_projects WHERE name=?').bind(projectName),
      env.KOMA_DB.prepare(`SELECT MIN(t) AS first_t, COUNT(*) AS count FROM gallery_images
        WHERE NOT EXISTS(SELECT 1 FROM gallery_deleted d WHERE d.provider=gallery_images.provider AND d.name=gallery_images.name)
          AND json_extract(metadata,'$.project')=?`).bind(projectName),
    ]);
    const existingExplicit=explicitRow.results[0]||null;
    const implicitCount=Number(implicitRow.results[0]?.count||0);
    if(!existingExplicit&&implicitCount===0)throw new ApiError('项目不存在',404);
    if(newName===projectName){
      const projects=await listProjects(env);
      const project=projects.find(p=>p.name===projectName)||{name:projectName,count:implicitCount,created_at:existingExplicit?.created_at||Date.now()};
      return json({ok:true,old_name:projectName,new_name:newName,project});
    }
    const [targetExplicit,targetImplicit]=await env.KOMA_DB.batch([
      env.KOMA_DB.prepare('SELECT 1 FROM gallery_projects WHERE name=?').bind(newName),
      env.KOMA_DB.prepare(`SELECT 1 FROM gallery_images WHERE NOT EXISTS(SELECT 1 FROM gallery_deleted d WHERE d.provider=gallery_images.provider AND d.name=gallery_images.name) AND json_extract(metadata,'$.project')=? LIMIT 1`).bind(newName),
    ]);
    if(targetExplicit.results.length||targetImplicit.results.length)throw new ApiError('目标项目已存在',409);
    const createdAt=existingExplicit?.created_at||Number(implicitRow.results[0]?.first_t)||Date.now();
    await env.KOMA_DB.batch([
      env.KOMA_DB.prepare('INSERT OR IGNORE INTO gallery_projects(name,created_at) VALUES (?,?)').bind(newName,createdAt),
      env.KOMA_DB.prepare('DELETE FROM gallery_projects WHERE name=?').bind(projectName),
      env.KOMA_DB.prepare(`UPDATE gallery_images SET metadata=json_set(metadata,'$.project',?) WHERE json_extract(metadata,'$.project')=?`).bind(newName,projectName),
    ]);
    const projects=await listProjects(env);
    const project=projects.find(p=>p.name===newName)||{name:newName,count:implicitCount,created_at:createdAt};
    return json({ok:true,old_name:projectName,new_name:newName,project});
  }
  if(method==='DELETE'){
    const res=await env.KOMA_DB.batch([
      env.KOMA_DB.prepare('DELETE FROM gallery_projects WHERE name=?').bind(projectName),
      env.KOMA_DB.prepare(`UPDATE gallery_images SET metadata=json_set(metadata,'$.project','') WHERE json_extract(metadata,'$.project')=?`).bind(projectName),
    ]);
    return json({ok:true,name:projectName,deleted:res[0].meta.changes>0||res[1].meta.changes>0,cleared:res[1].meta.changes,updated:res[1].meta.changes});
  }
  throw new ApiError('Method not allowed',405);
}

async function handleGalleryBatch(context){
  const {env,request}=context;
  if(request.method!=='POST')throw new ApiError('Method not allowed',405);
  const body=await bodyJson(request);
  const action=body.action;
  if(!['move','tag','favorite','delete','zip','cloud_push'].includes(action))throw new ApiError('不支持的批量操作');
  const items=parseBatchItems(body,context.provider);

  if(action==='move'){
    const rawProject=body.project==='__none__'?'':body.project;
    const target=(rawProject===null||rawProject===undefined||rawProject==='')?'':validateProjectName(rawProject);
    const stmts=[];
    if(target)stmts.push(env.KOMA_DB.prepare('INSERT OR IGNORE INTO gallery_projects(name,created_at) VALUES (?,?)').bind(target,Date.now()));
    const updateOffset=stmts.length;
    for(const entry of items){
      stmts.push(env.KOMA_DB.prepare(`UPDATE gallery_images SET metadata=json_set(metadata,'$.project',?)
        WHERE provider=? AND name=? AND NOT EXISTS(SELECT 1 FROM gallery_deleted d WHERE d.provider=gallery_images.provider AND d.name=gallery_images.name)`)
        .bind(target,entry.provider,entry.name));
    }
    const results=await env.KOMA_DB.batch(stmts);
    let updated=0;
    for(let i=updateOffset;i<results.length;i++)updated+=results[i].meta.changes;
    return json({ok:true,action,project:target,updated});
  }

  if(action==='favorite'){
    if(typeof body.favorite!=='boolean')throw new ApiError('favorite 应为布尔值');
    const patch=JSON.stringify({favorite:body.favorite});
    const stmts=items.map(entry=>env.KOMA_DB.prepare(`UPDATE gallery_images SET metadata=json_patch(metadata,?)
      WHERE provider=? AND name=? AND NOT EXISTS(SELECT 1 FROM gallery_deleted d WHERE d.provider=gallery_images.provider AND d.name=gallery_images.name)`)
      .bind(patch,entry.provider,entry.name));
    const results=await env.KOMA_DB.batch(stmts);
    const updated=results.reduce((sum,r)=>sum+r.meta.changes,0);
    return json({ok:true,action,favorite:body.favorite,updated});
  }

  if(action==='tag'){
    const rawMode=body.tag_mode??body.mode;
    const mode=rawMode||(body.add!==undefined?'add':(body.remove!==undefined&&body.tags===undefined?'remove':'replace'));
    if(!['add','remove','set','replace'].includes(mode))throw new ApiError('标签批量操作模式无效');
    const addTags=mode==='add'?normalizeTags(body.add??body.tags??[]):[];
    const removeTags=mode==='remove'?normalizeTags(body.remove??body.tags??[]):(body.remove?normalizeTags(body.remove):[]);
    const setTags=(mode==='set'||mode==='replace')?normalizeTags(body.tags??[]):[];

    const selectStmts=items.map(entry=>env.KOMA_DB.prepare(`SELECT provider, name, metadata FROM gallery_images
      WHERE provider=? AND name=? AND NOT EXISTS(SELECT 1 FROM gallery_deleted d WHERE d.provider=gallery_images.provider AND d.name=gallery_images.name)`)
      .bind(entry.provider,entry.name));
    const rowsRes=await env.KOMA_DB.batch(selectStmts);
    const updateStmts=[];
    for(const res of rowsRes){
      const row=res.results[0];
      if(!row)continue;
      const meta=safeParseMeta(row.metadata);
      const current=Array.isArray(meta.tags)?meta.tags.filter(t=>typeof t==='string'):[];
      let nextTags;
      if(mode==='set'||mode==='replace'){
        nextTags=setTags;
      }else if(mode==='remove'){
        const remSet=new Set(removeTags.map(t=>t.toLowerCase()));
        nextTags=current.filter(t=>!remSet.has(t.toLowerCase()));
      }else{
        const remSet=new Set(removeTags.map(t=>t.toLowerCase()));
        const merged=[...current.filter(t=>!remSet.has(t.toLowerCase())),...addTags];
        nextTags=normalizeTags(merged);
      }
      updateStmts.push(env.KOMA_DB.prepare(`UPDATE gallery_images SET metadata=json_set(metadata,'$.tags',json(?)) WHERE provider=? AND name=?`)
        .bind(JSON.stringify(nextTags),row.provider,row.name));
    }
    let updated=0;
    if(updateStmts.length){
      const updRes=await env.KOMA_DB.batch(updateStmts);
      updated=updRes.reduce((sum,r)=>sum+r.meta.changes,0);
    }
    return json({ok:true,action,mode,tag_mode:mode,updated});
  }

  if(action==='delete'){
    const wantDeleteCloud=body.delete_cloud;
    if(wantDeleteCloud!==undefined&&typeof wantDeleteCloud!=='boolean')throw new ApiError('delete_cloud 应为布尔值');

    const selectRes=await env.KOMA_DB.batch(items.map(entry=>env.KOMA_DB.prepare('SELECT provider, name, metadata FROM gallery_images WHERE provider=? AND name=?').bind(entry.provider,entry.name)));
    const cloudUrls=[];
    for(const res of selectRes){
      const row=res.results[0];
      if(!row)continue;
      const meta=safeParseMeta(row.metadata);
      if(typeof meta.cloud_url==='string'&&meta.cloud_url)cloudUrls.push(meta.cloud_url);
    }

    const now=Date.now();
    const deleteStmts=[];
    for(const entry of items){
      deleteStmts.push(env.KOMA_DB.prepare('INSERT OR IGNORE INTO gallery_deleted(provider,name,deleted_at) VALUES (?,?,?)').bind(entry.provider,entry.name,now));
      deleteStmts.push(env.KOMA_DB.prepare('DELETE FROM gallery_images WHERE provider=? AND name=?').bind(entry.provider,entry.name));
    }
    const delResults=await env.KOMA_DB.batch(deleteStmts);
    let deletedCount=0;
    for(let i=1;i<delResults.length;i+=2)deletedCount+=delResults[i].meta.changes;

    await Promise.all(items.map(async entry=>{
      await env.KOMA_IMAGES.delete(imageKey(entry.provider,entry.name));
      await purgeMediaCache(context,entry.provider,entry.name);
    }));

    let cloudDeleted=0;
    let cloudError=null;
    if(cloudUrls.length&&wantDeleteCloud!==false){
      const cfg=await loadCloudGalleryConfig(env).catch(()=>null);
      const shouldRemote=wantDeleteCloud===true||(cfg?.enabled&&cfg?.delete_remote_on_delete);
      if(shouldRemote&&cfg?.endpoint){
        const prefix=cfg.endpoint.replace(/\/+$/,'')+'/';
        const matching=Array.from(new Set(cloudUrls.filter(u=>u.startsWith(prefix))));
        if(matching.length){
          try{
            const remoteRes=await deleteFromCloud(cfg,matching);
            cloudDeleted=remoteRes.deleted.length;
          }catch(error){
            cloudError=error.message;
          }
        }
      }
    }
    return json({ok:true,action,deleted:deletedCount,cloud_deleted:cloudDeleted,...(cloudError?{cloud_error:cloudError}:{})});
  }

  if(action==='zip'){
    const selectRes=await env.KOMA_DB.batch(items.map(entry=>env.KOMA_DB.prepare(`SELECT * FROM gallery_images
      WHERE provider=? AND name=? AND NOT EXISTS(SELECT 1 FROM gallery_deleted d WHERE d.provider=gallery_images.provider AND d.name=gallery_images.name)`)
      .bind(entry.provider,entry.name)));
    return (await import('./media-storage.js')).streamGalleryZip(context,selectRes.map(result=>result.results[0]));
  }

  if(action==='cloud_push'){
    const cfg=await loadCloudGalleryConfig(env);
    if(!cfg.endpoint)throw new ApiError('请先配置云端图床地址',400);
    const selectRes=await env.KOMA_DB.batch(items.map(entry=>env.KOMA_DB.prepare(`SELECT * FROM gallery_images
      WHERE provider=? AND name=? AND NOT EXISTS(SELECT 1 FROM gallery_deleted d WHERE d.provider=gallery_images.provider AND d.name=gallery_images.name)`)
      .bind(entry.provider,entry.name)));
    const results=[],errors=[];
    let pushed=0,failed=0;
    for(let i=0;i<items.length;i++){
      const entry=items[i];
      const row=selectRes[i].results[0];
      if(!row){failed++;errors.push({provider:entry.provider,name:entry.name,error:'图片不存在'});continue;}
      if(!row.name.endsWith('.png')){failed++;errors.push({provider:entry.provider,name:entry.name,error:'图片云图库不接受视频'});continue;}
      const obj=await env.KOMA_IMAGES.get(row.r2_key);
      if(!obj){failed++;errors.push({provider:entry.provider,name:entry.name,error:'图片文件不存在'});continue;}
      try{
        const bytes=new Uint8Array(await obj.arrayBuffer());
        const remote=await pushToCloud(cfg,bytes,row.name);
        const syncedAt=Date.now();
        const updatedRow=await env.KOMA_DB.prepare(`UPDATE gallery_images SET metadata=json_patch(metadata,?) WHERE provider=? AND name=? RETURNING *`)
          .bind(JSON.stringify({cloud_url:remote.url,cloud_provider:remote.provider,cloud_synced_at:syncedAt}),row.provider,row.name).first();
        pushed++;
        results.push({provider:row.provider,name:row.name,ok:true,cloud_url:remote.url,cloud_provider:remote.provider,cloud_synced_at:syncedAt,item:updatedRow?item(context,updatedRow):null});
      }catch(error){
        failed++;
        errors.push({provider:row.provider,name:row.name,error:error.message});
      }
    }
    return json({ok:pushed>0&&failed===0,action,pushed,failed,results,errors},pushed>0?200:502);
  }
}

function parseFormTags(form){
  const rawValues=form.getAll('tags').filter(v=>typeof v==='string'&&v.trim());
  if(!rawValues.length)return undefined;
  const collected=[];
  for(const raw of rawValues){
    const trimmed=raw.trim();
    if(trimmed.startsWith('[')){
      let parsed;
      try{parsed=JSON.parse(trimmed);}catch{throw new ApiError('tags JSON 格式无效');}
      if(!Array.isArray(parsed))throw new ApiError('tags 应为字符串数组');
      collected.push(...parsed);
    }else{
      for(const part of trimmed.split(/[,，]/)){
        if(part.trim())collected.push(part.trim());
      }
    }
  }
  return normalizeTags(collected);
}

function decodeBase64Png(raw){
  if(typeof raw!=='string'||!raw.trim())throw new ApiError('请提供 PNG 图片数据',400);
  let payload=raw.trim();
  if(/^data:/i.test(payload)){
    const match=/^data:([^;,]+);base64,([\s\S]+)$/i.exec(payload);
    if(!match||match[1].toLowerCase()!=='image/png')throw new ApiError('仅支持 PNG 图片 (image/png)',415);
    payload=match[2];
  }
  const clean=payload.replace(/\s+/g,'');
  if(clean.length>Math.ceil(MAX_IMAGE*4/3)+8)throw new ApiError('图片不能超过 32 MB',413);
  let binary;
  try{binary=atob(clean);}catch{throw new ApiError('图片 Base64 编码无效',400);}
  const bytes=new Uint8Array(binary.length);
  for(let i=0;i<binary.length;i++)bytes[i]=binary.charCodeAt(i);
  return bytes;
}

const newImageName=()=>`koma_${Math.floor(Date.now()/1000)}_${crypto.randomUUID().replaceAll('-','').slice(0,8)}.png`;

async function handleGalleryImport(context){
  const {env,request}=context;
  const generated=request.headers.get('X-Koma-Generated')==='external';
  if(request.method!=='POST')throw new ApiError('Method not allowed',405);
  const ctype=(request.headers.get('content-type')||'').toLowerCase();
  const imported=[];

  if(ctype.includes('multipart/form-data')){
    if(Number(request.headers.get('content-length'))>MAX_IMAGE*2+1024*1024)throw new ApiError('上传内容过大',413);
    let form;
    try{form=await request.formData();}catch{throw new ApiError('无效的表单上传内容',400);}
    const files=[...form.getAll('files'),...form.getAll('file')].filter(f=>f&&typeof f.arrayBuffer==='function');
    if(!files.length)throw new ApiError('请上传至少一个 PNG 图片文件',400);
    if(files.length>20)throw new ApiError('单次最多导入 20 张图片',400);

    const importMeta={};
    const projectVal=form.get('project');
    if(typeof projectVal==='string'&&projectVal.trim())importMeta.project=validateProjectName(projectVal);
    const promptVal=form.get('prompt');
    if(typeof promptVal==='string'&&promptVal.trim())importMeta.prompt=promptVal;
    const negVal=form.get('neg');
    if(typeof negVal==='string'&&negVal.trim())importMeta.neg=negVal;
    const wfVal=form.get('wf');
    if(typeof wfVal==='string'&&wfVal.trim())importMeta.wf=wfVal;
    const seedVal=form.get('seed');
    if(typeof seedVal==='string'&&seedVal.trim())importMeta.seed=seedVal.trim();
    const tags=parseFormTags(form);
    if(tags!==undefined)importMeta.tags=tags;
    const targetProvider=form.get('provider')?provider(String(form.get('provider'))):context.provider;
    metadata(importMeta);

    const prepared=[];
    for(const file of files){
      const bytes=new Uint8Array(await file.arrayBuffer());
      if(!bytes.byteLength)throw new ApiError('上传的文件为空',400);
      validateStrictPng(bytes,415);
      prepared.push(bytes);
    }

    if(importMeta.project){
      await env.KOMA_DB.prepare('INSERT OR IGNORE INTO gallery_projects(name,created_at) VALUES (?,?)').bind(importMeta.project,Date.now()).run();
    }
    for(const bytes of prepared){
      const name=newImageName();
      imported.push(await cacheImage(context,{name,provider:targetProvider,bytes,metadata:importMeta,generated}));
    }
    return json({ok:true,item:imported[0],items:imported,count:imported.length});
  }

  const body=await bodyJson(request,Math.ceil(MAX_IMAGE*4/3)+1024*1024);
  const rawImages=[];
  if(typeof body.image==='string'){
    rawImages.push(body.image);
  }else if(Array.isArray(body.images)&&body.images.length){
    if(body.images.length>20)throw new ApiError('单次最多导入 20 张图片',400);
    for(const entry of body.images){
      if(typeof entry!=='string')throw new ApiError('images 列表项必须为 PNG Base64 字符串',400);
      rawImages.push(entry);
    }
  }else{
    throw new ApiError('请提供 image 字段（PNG Base64 或 data URL）',400);
  }
  const preparedBytes=rawImages.map(raw=>{const b=decodeBase64Png(raw);validateStrictPng(b,415);return b;});
  const targetProvider=body.provider?provider(body.provider):context.provider;
  const importMeta=metadata({
    ...(body.project!==undefined?{project:body.project}:{}),
    ...(body.prompt!==undefined?{prompt:body.prompt}:{}),
    ...(body.basePrompt!==undefined?{basePrompt:body.basePrompt}:{}),
    ...(body.neg!==undefined?{neg:body.neg}:{}),
    ...(body.wf!==undefined?{wf:body.wf}:{}),
    ...(body.seed!==undefined?{seed:body.seed}:{}),
    ...(body.steps!==undefined?{steps:body.steps}:{}),
    ...(body.cfg!==undefined?{cfg:body.cfg}:{}),
    ...(body.favorite!==undefined?{favorite:body.favorite}:{}),
    ...(body.tags!==undefined?{tags:body.tags}:{}),
  });
  if(importMeta.project){
    await env.KOMA_DB.prepare('INSERT OR IGNORE INTO gallery_projects(name,created_at) VALUES (?,?)').bind(importMeta.project,Date.now()).run();
  }
  for(const bytes of preparedBytes){
    const name=newImageName();
    imported.push(await cacheImage(context,{name,provider:targetProvider,bytes,metadata:importMeta,generated}));
  }
  return json({ok:true,item:imported[0],items:imported,count:imported.length});
}

async function handleCloudGalleryApi(context,path){
  const {env,request}=context,method=request.method;
  if(path==='/api/cloud-gallery/config'){
    if(method==='GET')return json(publicCloudConfig(await loadCloudGalleryConfig(env)));
    if(method==='PUT'){
      const body=await bodyJson(request);
      const saved=await saveCloudGalleryConfig(env,body);
      return json({ok:true,...publicCloudConfig(saved)});
    }
    throw new ApiError('Method not allowed',405);
  }
  if(path==='/api/cloud-gallery/test'){
    if(method!=='POST')throw new ApiError('Method not allowed',405);
    const body=await bodyJson(request);
    const existing=await loadCloudGalleryConfig(env).catch(()=>({}));
    const merged=mergeCloudGalleryTestConfig(existing,body);
    return json(await testCloudConnection(merged));
  }
  if(path==='/api/cloud-gallery/push'){
    if(method!=='POST')throw new ApiError('Method not allowed',405);
    const body=await bodyJson(request);
    const source=provider(body.provider||context.provider);
    const name=imageName(body.name);
    if(await deleted(env,source,name))throw new ApiError('作品已删除',404);
    const row=await env.KOMA_DB.prepare('SELECT r2_key FROM gallery_images WHERE provider=? AND name=?').bind(source,name).first();
    if(!row)throw new ApiError('图片不存在',404);
    if(!name.endsWith('.png'))throw new ApiError('图片云图库不接受视频',415);
    const cfg=await loadCloudGalleryConfig(env);
    if(!cfg.endpoint)throw new ApiError('请先配置云端图床地址',400);
    const object=await env.KOMA_IMAGES.get(row.r2_key);
    if(!object)throw new ApiError('图片不存在',404);
    const bytes=new Uint8Array(await object.arrayBuffer());
    const remote=await pushToCloud(cfg,bytes,name);
    const syncedAt=Date.now();
    const updated=await env.KOMA_DB.prepare(`UPDATE gallery_images SET metadata=json_patch(metadata,?) WHERE provider=? AND name=? RETURNING *`)
      .bind(JSON.stringify({cloud_url:remote.url,cloud_provider:remote.provider,cloud_synced_at:syncedAt}),source,name).first();
    return json({
      ok:true,
      url:remote.url,
      cloud_url:remote.url,
      provider:remote.provider,
      cloud_provider:remote.provider,
      cloud_synced_at:syncedAt,
      item:updated?item(context,updated):null,
    });
  }
  if(path==='/api/cloud-gallery/delete-remote'){
    if(method!=='POST')throw new ApiError('Method not allowed',405);
    const body=await bodyJson(request);
    const urls=Array.isArray(body.urls)?body.urls:(typeof body.url==='string'?[body.url]:null);
    if(!urls||!urls.length)throw new ApiError('请提供要删除的远端图片 URL 列表',400);
    const cfg=await loadCloudGalleryConfig(env);
    if(!cfg.endpoint)throw new ApiError('请先配置云端图床地址',400);
    const result=await deleteFromCloud(cfg,urls);
    const clearPatch='{"cloud_url":"","cloud_provider":"","cloud_synced_at":null}';
    const clearRes=await env.KOMA_DB.batch(result.deleted.map(u=>
      env.KOMA_DB.prepare(`UPDATE gallery_images SET metadata=json_patch(metadata,?) WHERE json_extract(metadata,'$.cloud_url')=?`).bind(clearPatch,u)
    ));
    const cleared=clearRes.reduce((sum,r)=>sum+r.meta.changes,0);
    return json({ok:true,deleted:result.deleted.length,cleared,urls:result.deleted});
  }
  throw new ApiError('Not found',404);
}

export function artistEntries(entries){
  if(!Array.isArray(entries)||entries.length>500)throw new ApiError('画师串库应为数组，最多 500 条');const ids=new Set(),names=new Set();
  return entries.map(row=>{if(!row||typeof row!=='object'||Array.isArray(row))throw new ApiError('每条画师串必须是对象');const result={};for(const [name,max]of Object.entries({id:160,name:120,prompt:10000})){const value=text(row[name],name,max);if(!value)throw new ApiError('画师串 '+name+' 不能为空');result[name]=value.trim();}if(ids.has(result.id)||names.has(result.name))throw new ApiError('画师串名称和标识不能重复');ids.add(result.id);names.add(result.name);return result;});
}
export async function getUserSettings(env){return await env.KOMA_CONFIG.get('user-settings:v1','json')||{};}
export async function saveUserSettings(env,settings){
  if(!settings||typeof settings!=='object'||Array.isArray(settings)||Object.keys(settings).some(x=>!['theme','wallpaper','wall_overlay','wall_blur','gallery_view'].includes(x))||JSON.stringify(settings).length>16384)throw new ApiError('用户设置格式无效');
  await env.KOMA_CONFIG.put('user-settings:v1',JSON.stringify(settings));return settings;
}
export async function getWorkflow(env,name){const row=await env.KOMA_DB.prepare('SELECT * FROM workflows WHERE name=?').bind(safeName(name)).first();return row?{name:row.name,bundle:JSON.parse(row.bundle),workflow_hash:row.workflow_hash,revision:row.revision}:null;}
export async function getActiveWorkflow(env,source){provider(source);const row=await env.KOMA_DB.prepare('SELECT w.* FROM workflow_selection s JOIN workflows w ON w.name=s.active WHERE s.provider=?').bind(source).first();return row?{name:row.name,bundle:JSON.parse(row.bundle),workflow_hash:row.workflow_hash}:null;}
export async function putWorkflow(env,name,bundle,{overwrite=false}={}){
  name=safeName(name);if(typeof overwrite!=='boolean')throw new ApiError('overwrite 必须是布尔值');const normalized=normalizeWorkflow(bundle),hash=await workflowHash(normalized);
  const row=await env.KOMA_DB.prepare(`INSERT INTO workflows(name,bundle,workflow_hash) SELECT ?,?,? WHERE NOT EXISTS(SELECT 1 FROM workflow_selection WHERE active=?) AND ((SELECT count(*) FROM workflows)<100 OR EXISTS(SELECT 1 FROM workflows WHERE name=?)) ON CONFLICT(name) DO UPDATE SET bundle=excluded.bundle,workflow_hash=excluded.workflow_hash,revision=workflows.revision+1 WHERE ? RETURNING *`).bind(name,JSON.stringify(normalized),hash,name,name,overwrite?1:0).first();
  if(!row)throw new ApiError('同名、正在使用或已达到数量上限的工作流无法覆盖，请改名保存',409);return {name,bundle:normalized,workflow_hash:hash,revision:row.revision};
}
export async function setActiveWorkflow(env,source,name,expectedHash=null){provider(source);if(name===null){await env.KOMA_DB.prepare('UPDATE workflow_selection SET active=NULL WHERE provider=?').bind(source).run();return null;}
  const row=await env.KOMA_DB.prepare('UPDATE workflow_selection SET active=? WHERE provider=? AND EXISTS(SELECT 1 FROM workflows WHERE name=? AND (? IS NULL OR workflow_hash=?)) RETURNING active').bind(safeName(name),source,safeName(name),expectedHash,expectedHash).first();if(!row)throw new ApiError('工作流在校验期间已改变，请重新检查',409);return row.active;
}
async function workflowApi(context,path){
  const {env,provider:source,request}=context,action=path.slice('/api/workflows'.length).replace(/^\//,''),method=request.method,body=method==='POST'?await bodyJson(request):{};
  if(method==='GET'&&!action){const [rows,active]=await Promise.all([env.KOMA_DB.prepare('SELECT name FROM workflows ORDER BY name').all(),getActiveWorkflow(env,source)]);let runtime=null,remote=null,sync_error=null;try{runtime=await runtimeFor(context);if(runtime.phase==='ready')remote=await (await gatewayFetch(context,'/workflow',{runtime})).json();}catch{if(runtime?.phase==='ready')sync_error='GPU 工作流状态尚未确认';}const online=runtime?.phase==='ready',verified=!!remote&&remote.active===(active?.name||null)&&(!active||remote.workflow_hash===active.workflow_hash);return {active:active?.name||null,names:rows.results.map(x=>x.name),persistent:true,online,sync_error,placeholders:['%prompt%','%negative%','%width%','%height%','%seed%','%steps%','%cfg%','%lora_strength%'],workflow_hash:active?.workflow_hash||null,runtime_hash:remote?.workflow_hash||null,runtime_active:remote?.active||null,runtime_verified:verified,sync_state:online?(verified?(active?'active':'builtin'):'pending'):'offline'};}
  const existing=async(name)=>{const value=await getWorkflow(env,name||body.name||(await getActiveWorkflow(env,source))?.name||'');if(!value)throw new ApiError('没有这个工作流',404);return value;};
  if(method==='GET'&&action.startsWith('export/'))return (await existing(decodePath(action.slice(7)))).bundle;
  const prepareBundle=async(raw,sources)=>{
    if(isUiWorkflow(raw)){
      const rt=await runtimeFor(context).catch(()=>null);
      if(rt?.phase!=='ready')throw new ApiError('检测到 ComfyUI 界面格式（UI JSON）；请先开机以自动转换，或使用 Export (API) 导出',400);
      const res=await convertRuntimeWorkflow(context,raw,sources);
      return {bundle:normalizeWorkflow(res.bundle||res),converted:true};
    }
    return {bundle:normalizeWorkflow(raw,sources),converted:false};
  };
  if(method==='POST'&&!action){const {bundle,converted}=await prepareBundle(body.workflow,body.sources);const stored=await putWorkflow(env,body.name||'imported',bundle,{overwrite:body.overwrite??false});const report=await inspectWorkflow(stored.bundle);return {ok:true,name:stored.name,active:(await getActiveWorkflow(env,source))?.name||null,nodes:Object.keys(stored.bundle.workflow).length,placeholders:report.placeholders,report,persistent:true,installing:false,converted_from_ui:converted};}
  if(method==='POST'&&action==='check'){const bundle=body.workflow?(await prepareBundle(body.workflow,body.sources)).bundle:(await existing()).bundle;try{if((await runtimeFor(context)).phase==='ready')return checkWorkflow(context,bundle);}catch{}return inspectWorkflow(bundle);}
  if(method==='GET'&&action==='install'){try{if((await runtimeFor(context)).phase==='ready')return getInstallStatus(context);}catch{}return {state:'offline',items:[]};}
  if(method==='POST'&&action==='install'){const stored=await existing();if(body.credentials!==undefined)await saveCredentials(env,body.credentials);return {...await installWorkflow(context,stored.bundle,await loadCredentials(env)),name:stored.name};}
  if(method==='POST'&&action==='use'){
    const stored=await existing(),runtime=await runtimeFor(context);
    if(runtime.phase!=='ready'){
      const report=await inspectWorkflow(stored.bundle);
      await setActiveWorkflow(env,source,stored.name,stored.workflow_hash);
      return {ok:true,active:stored.name,report,persistent:true,online:false,sync_state:'offline',runtime_verified:false,workflow_hash:stored.workflow_hash,runtime_hash:null};
    }
    const report=await checkWorkflow(context,stored.bundle);
    if(!report.ok)throw new ApiError('依赖未就绪，未切换工作流',409,report);
    await activateRuntimeWorkflow(context,stored.bundle,stored.name);
    await setActiveWorkflow(env,source,stored.name,stored.workflow_hash);
    return {ok:true,active:stored.name,report,persistent:true,online:true,sync_state:'active',runtime_verified:true,workflow_hash:stored.workflow_hash,runtime_hash:report.workflow_hash};
  }
  if(method==='POST'&&action==='off'){let runtime;try{runtime=await runtimeFor(context);}catch{}if(runtime?.phase==='ready')await offRuntimeWorkflow(context);await setActiveWorkflow(env,source,null);return {ok:true,active:null};}
  if(method==='POST'&&['map','sources'].includes(action)){const stored=await existing(body.name),active=await env.KOMA_DB.prepare('SELECT 1 FROM workflow_selection WHERE active=?').bind(stored.name).first();if(active&&action==='map')throw new ApiError('请先切回内置再修改正在使用的工作流',409);const bundle=action==='map'?applyMappings(stored.bundle,body.mappings):normalizeWorkflow(stored.bundle,body.sources);if(action==='sources'){const result=await env.KOMA_DB.prepare('UPDATE workflows SET bundle=?,revision=revision+1 WHERE name=? AND revision=? RETURNING name').bind(JSON.stringify(bundle),stored.name,stored.revision).first();if(!result)throw new ApiError('工作流在编辑期间已改变，请重新读取',409);return {ok:true,name:stored.name,report:await inspectWorkflow(bundle)};}const saved=await putWorkflow(env,stored.name,bundle,{overwrite:true});return {ok:true,name:saved.name,report:await inspectWorkflow(saved.bundle)};}
  if(method==='DELETE'&&action&&!action.includes('/')){const stored=await existing(decodePath(action));await env.KOMA_DB.batch([env.KOMA_DB.prepare('UPDATE workflow_selection SET active=NULL WHERE active=?').bind(stored.name),env.KOMA_DB.prepare('DELETE FROM workflows WHERE name=?').bind(stored.name)]);return {ok:true,names:(await env.KOMA_DB.prepare('SELECT name FROM workflows ORDER BY name').all()).results.map(x=>x.name)};}
  throw new ApiError('没有这个工作流操作',404);
}

export async function handleStorageApi(context,path){
  const isStoragePath=
    path.startsWith('/files/')||
    ['/api/artist-library','/api/gallery','/api/settings','/api/workflows/credentials'].includes(path)||
    path.startsWith('/api/gallery/')||
    path.startsWith('/api/workflows')||
    path==='/api/cloud-gallery'||
    path.startsWith('/api/cloud-gallery/');
  if(!isStoragePath)return null;
  const {request,env}=context;
  const auth=context.auth||await authenticate(request,env),file=path.startsWith('/files/');
  if(!auth.session && !(file&&['GET','HEAD'].includes(request.method)&&auth.bearer))return json({error:'请先登录'},401);
  if(!['GET','HEAD'].includes(request.method)&&!sameOrigin(request))return json({error:'跨站请求已拒绝'},403);
  try{
    if(file){const name=decodePath(path.slice(7));if(['GET','HEAD'].includes(request.method))return await imageResponse(context,name);if(request.method==='PUT'){if(!name.endsWith('.png'))throw new ApiError('请使用媒体导入接口');const result=await cacheImage(context,{name,bytes:await readBytes(request,MAX_IMAGE)});return json({ok:true,item:result});}throw new ApiError('Method not allowed',405);}
    if(path==='/api/artist-library'){
      if(request.method==='GET'){const row=await env.KOMA_DB.prepare('SELECT revision,entries FROM artist_library WHERE id=1').first();return json({revision:row.revision,entries:JSON.parse(row.entries)});}
      if(request.method!=='PUT')throw new ApiError('Method not allowed',405);const body=await bodyJson(request),entries=artistEntries(body.entries);if(!Number.isInteger(body.revision)||body.revision<0)throw new ApiError('需要有效的 revision，请先读取画师串库');const row=await env.KOMA_DB.prepare('UPDATE artist_library SET revision=revision+1,entries=? WHERE id=1 AND revision=? RETURNING revision,entries').bind(JSON.stringify(entries),body.revision).first();if(!row)throw new ApiError('画师串库已在另一个面板更新，请重新读取后再保存',409);return json({revision:row.revision,entries:JSON.parse(row.entries)});
    }
    if(path==='/api/settings'){if(request.method==='GET')return json({settings:await getUserSettings(env)});if(!['PUT','POST'].includes(request.method))throw new ApiError('Method not allowed',405);const body=await bodyJson(request);return json({ok:true,settings:await saveUserSettings(env,body.settings||body)});}
    if(path==='/api/workflows/credentials'){if(request.method==='GET'){const values=await loadCredentials(env);return json({configured:Object.fromEntries(['huggingface','civitai','github'].map(x=>[x,!!values[x]]))});}if(request.method==='PUT')return json(await saveCredentials(env,await bodyJson(request)));throw new ApiError('Method not allowed',405);}
    if(path.startsWith('/api/workflows'))return json(await workflowApi(context,path));
    if(path==='/api/cloud-gallery'||path.startsWith('/api/cloud-gallery/'))return await handleCloudGalleryApi(context,path);
    if(path==='/api/gallery'){
      if(request.method==='GET')return json(await listing(context,new URL(request.url)));
      if(request.method!=='POST')throw new ApiError('Method not allowed',405);
      const body=await bodyJson(request);
      let name=body.name;
      if(!name&&typeof body.url==='string'){let url;try{url=new URL(body.url,request.url);}catch{throw new ApiError('图片 URL 无效');}if(url.origin!==context.origin||!url.pathname.startsWith(context.base+'/files/'))throw new ApiError('请提供当前生成结果的文件名');name=decodePath(url.pathname.split('/').pop());}
      imageName(name);
      if(body.provider&&body.provider!==context.provider)throw new ApiError('图片来源无效');
      if(!await env.KOMA_IMAGES.head(imageKey(context.provider,name)))throw new ApiError('图片尚未缓存',404);
      const recorded=await syncGeneratedImage(context,await recordGenerated(context,{name,metadata:body}));
      return json({ok:true,item:recorded});
    }
    if(path==='/api/gallery/projects'||path.startsWith('/api/gallery/projects/'))return await handleGalleryProjects(context,path);
    if(path==='/api/gallery/batch')return await handleGalleryBatch(context);
    if(path==='/api/gallery/import')return await handleGalleryImport(context);
    if(path==='/api/gallery/media')return await (await import('./media-storage.js')).handleMediaImport(context);
    if(path.startsWith('/api/gallery/')){
      const parts=path.slice('/api/gallery/'.length).split('/');
      if(parts.length===3&&parts[2]==='cached'){
        if(request.method!=='GET')throw new ApiError('Method not allowed',405);
        const source=provider(parts[0]),name=imageName(decodePath(parts[1]));
        if(!name.endsWith('.png'))throw new ApiError('图片文件名须为 PNG');
        if(source!==context.provider)throw new ApiError('图片不存在',404);
        const key=imageKey(source,name);
        if(!await env.KOMA_IMAGES.head(key))return json({cached:false});
        // Check visibility after the R2 lookup so a delayed upload cannot revive a deleted image.
        const visible=await env.KOMA_DB.prepare(`SELECT 1 FROM gallery_images g
          WHERE g.provider=? AND g.name=? AND g.r2_key=?
          AND NOT EXISTS(SELECT 1 FROM gallery_deleted d WHERE d.provider=g.provider AND d.name=g.name)`)
          .bind(source,name,key).first();
        return json({cached:!!visible});
      }
      if(parts.length===3&&(parts[2]==='thumbnail'||parts[2]==='preview')){
        if(!['GET','HEAD'].includes(request.method))throw new ApiError('Method not allowed',405);
        return await mediaVariantResponse(context,parts[0],decodePath(parts[1]||''),parts[2]);
      }
      if(parts.length===2&&request.method==='DELETE'){
        const source=provider(parts[0]),name=imageName(decodePath(parts[1]||''));
        if(source!==context.provider)throw new ApiError('图片不存在',404);
        const existingRow=await env.KOMA_DB.prepare('SELECT metadata FROM gallery_images WHERE provider=? AND name=?').bind(source,name).first();
        const result=await env.KOMA_DB.batch([
          env.KOMA_DB.prepare('INSERT OR IGNORE INTO gallery_deleted(provider,name,deleted_at) VALUES (?,?,?)').bind(source,name,Date.now()),
          env.KOMA_DB.prepare('DELETE FROM gallery_images WHERE provider=? AND name=?').bind(source,name),
        ]);
        await env.KOMA_IMAGES.delete(imageKey(source,name));
        await purgeMediaCache(context,source,name);
        let cloudDeleted=false;
        const existingMeta=existingRow?safeParseMeta(existingRow.metadata):null;
        if(existingMeta?.cloud_url){
          const reqUrl=new URL(request.url);
          const wantCloud=reqUrl.searchParams.get('delete_cloud')==='1'||reqUrl.searchParams.get('delete_cloud')==='true';
          const cfg=await loadCloudGalleryConfig(env).catch(()=>null);
          if(cfg?.endpoint&&(wantCloud||(cfg.enabled&&cfg.delete_remote_on_delete))){
            const prefix=cfg.endpoint.replace(/\/+$/,'')+'/';
            if(existingMeta.cloud_url.startsWith(prefix)){
              try{await deleteFromCloud(cfg,[existingMeta.cloud_url]);cloudDeleted=true;}catch{}
            }
          }
        }
        return json({ok:true,deleted:result[1].meta.changes>0,...(cloudDeleted?{cloud_deleted:true}:{})});
      }
      if(parts.length===2)throw new ApiError('Method not allowed',405);
    }
    throw new ApiError('Not found',404);
  }catch(error){
    const known=error instanceof ApiError||error instanceof WorkflowError||error instanceof CloudGalleryError;
    return json({error:known?error.message:'存储操作暂未完成，请稍后重试',report:error.report||null},known?(error.status||400):(error.status||503));
  }
}
