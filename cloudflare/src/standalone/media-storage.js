import { ApiError, imageKey, imageName, mediaMime, metadata, recordGenerated, readImage, galleryItem } from './storage.js';
import { json } from './auth.js';

export const MAX_VIDEO_BYTES = 100 * 1024 * 1024;
const PART_SIZE = 5 * 1024 * 1024;
const encoder = new TextEncoder();
const isDeleted = async (env, provider, name) => !!await env.KOMA_DB.prepare('SELECT 1 FROM gallery_deleted WHERE provider=? AND name=?').bind(provider,name).first();

export function validateVideoHeader(bytes, mime) {
  if(mime==='video/mp4') {
    if(bytes.length<16||String.fromCharCode(...bytes.subarray(4,8))!=='ftyp')throw new ApiError('无效的 MP4 容器',415);
    const length=new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength).getUint32(0);
    if(length<16||length>4096||length>bytes.length)throw new ApiError('无效的 MP4 文件头',415);
    const brands=new TextDecoder().decode(bytes.subarray(8,Math.min(length,128)));
    if(!/(isom|iso[2-9]|mp4[12]|avc1|dash|M4V |MSNV|qt  )/.test(brands))throw new ApiError('不支持的 MP4 容器',415);
  } else if(mime==='video/webm') {
    if(bytes.length<16||bytes[0]!==0x1a||bytes[1]!==0x45||bytes[2]!==0xdf||bytes[3]!==0xa3||!new TextDecoder().decode(bytes.subarray(0,4096)).includes('webm'))throw new ApiError('无效的 WebM 容器',415);
  } else throw new ApiError('媒体导入仅支持 MP4 / WebM',415);
}

/** Bounded multipart writes: at most one 5 MiB part is buffered. */
export async function cacheVideoStream(context,{name,provider=context.provider,stream,metadata:values={},contentLength}) {
  const {env}=context,key=imageKey(provider,name),mime=mediaMime(name);
  if(!mime.startsWith('video/'))throw new ApiError('视频文件名无效');
  const fields=metadata({...values,media_type:'video',mime_type:mime});
  if(values.media_type&&values.media_type!=='video'||values.mime_type&&values.mime_type!==mime)throw new ApiError('媒体类型不一致');
  if(Number(contentLength)>MAX_VIDEO_BYTES)throw new ApiError('视频不能超过 100 MB',413);
  if(!stream)throw new ApiError('视频内容为空');
  if(await isDeleted(env,provider,name))throw new ApiError('作品已从图库删除',409);
  if(fields.poster_name){
    const poster=await env.KOMA_DB.prepare('SELECT 1 FROM gallery_images WHERE provider=? AND name=?').bind(provider,fields.poster_name).first();
    if(!poster||await isDeleted(env,provider,fields.poster_name))throw new ApiError('视频封面尚未入库',404);
  }
  const multipart=await env.KOMA_IMAGES.createMultipartUpload(key,{httpMetadata:{contentType:mime}});
  const reader=stream.getReader(),parts=[];
  let buffer=new Uint8Array(PART_SIZE),used=0,total=0,checked=false,completed=false;
  const flush=async()=>{
    if(!used)return;
    if(!checked){validateVideoHeader(buffer.subarray(0,used),mime);checked=true;}
    parts.push(await multipart.uploadPart(parts.length+1,buffer.subarray(0,used)));
    buffer=new Uint8Array(PART_SIZE);used=0;
  };
  try {
    while(true){
      const {value,done}=await reader.read();if(done)break;
      total+=value.byteLength;if(total>MAX_VIDEO_BYTES)throw new ApiError('视频不能超过 100 MB',413);
      let offset=0;
      while(offset<value.byteLength){const count=Math.min(PART_SIZE-used,value.byteLength-offset);buffer.set(value.subarray(offset,offset+count),used);used+=count;offset+=count;if(used===PART_SIZE)await flush();}
    }
    if(!total)throw new ApiError('视频内容为空');
    await flush();
    if(await isDeleted(env,provider,name))throw new ApiError('作品已从图库删除',409);
    await multipart.complete(parts);completed=true;
    if(await isDeleted(env,provider,name))throw new ApiError('作品已从图库删除',409);
    const item=await recordGenerated(context,{name,provider,r2_key:key,metadata:fields});
    if(await isDeleted(env,provider,name))throw new ApiError('作品已从图库删除',409);
    return item;
  } catch(error) {
    try {if(completed)await env.KOMA_IMAGES.delete(key);else await multipart.abort();} catch {}
    throw error;
  } finally {try{await reader.cancel();}catch{}reader.releaseLock();}
}

export async function handleMediaImport(context){
  const {request}=context;
  if(request.method!=='POST')throw new ApiError('Method not allowed',405);
  const mime=(request.headers.get('content-type')||'').split(';')[0].trim().toLowerCase();
  if(!['video/mp4','video/webm'].includes(mime))throw new ApiError('媒体导入仅支持 video/mp4 或 video/webm',415);
  const header=request.headers.get('x-koma-metadata')||'%7B%7D';
  if(header.length>16384)throw new ApiError('媒体参数头不能超过 16 KiB',413);
  let fields;
  try{const decoded=decodeURIComponent(header);if(encoder.encode(decoded).byteLength>16384)throw new Error();fields=JSON.parse(decoded);if(!fields||typeof fields!=='object'||Array.isArray(fields))throw new Error();}catch{throw new ApiError('媒体参数头必须是 URI 编码的 JSON 对象');}
  const name='koma_'+Math.floor(Date.now()/1000)+'_'+crypto.randomUUID().replaceAll('-','').slice(0,8)+(mime==='video/mp4'?'.mp4':'.webm');
  const item=await cacheVideoStream(context,{name,stream:request.body,metadata:{operation:'import',...fields},contentLength:request.headers.get('content-length')});
  return json({ok:true,item,items:[item],count:1});
}

export async function videoPosterResponse(context,provider,name,variant){
  const {env,request}=context;
  if(await isDeleted(env,provider,name))throw new ApiError('作品已删除',404);
  const row=await env.KOMA_DB.prepare('SELECT metadata FROM gallery_images WHERE provider=? AND name=?').bind(provider,name).first();
  if(!row)throw new ApiError('媒体不存在',404);
  const fields=JSON.parse(row.metadata||'{}'),poster=fields.poster_name;
  if(poster&&!await isDeleted(env,provider,poster)){
    imageName(poster);
    const webp=await env.KOMA_IMAGES.get('media-variants/'+provider+'/'+poster+'/'+variant+'.webp');
    if(webp){const headers={'content-type':'image/webp','cache-control':'private, max-age=31536000, immutable','x-content-type-options':'nosniff','etag':webp.httpEtag};if(request.headers.get('if-none-match')===webp.httpEtag)return new Response(null,{status:304,headers});return new Response(request.method==='HEAD'?null:webp.body,{headers});}
    const source=await env.KOMA_IMAGES.get(imageKey(provider,poster));
    if(!source)throw new ApiError('视频封面不存在',404);
    if(!variant)return new Response(request.method==='HEAD'?null:source.body,{headers:{'content-type':'image/png','cache-control':'private, max-age=31536000, immutable','x-content-type-options':'nosniff','etag':source.httpEtag}});
    return new Response(request.method==='HEAD'?null:source.body,{headers:{'content-type':'image/png','cache-control':'private, no-store','x-content-type-options':'nosniff','etag':source.httpEtag}});
  }
  const svg='<svg xmlns="http://www.w3.org/2000/svg" width="640" height="360" viewBox="0 0 640 360"><rect width="640" height="360" fill="#171b20"/><path d="M280 130L380 180L280 230Z" fill="#a9b6c5"/></svg>';
  return new Response(request.method==='HEAD'?null:svg,{headers:{'content-type':'image/svg+xml','cache-control':'private, no-store','x-content-type-options':'nosniff'}});
}

const CRC_TABLE=Uint32Array.from({length:256},(_,index)=>{let value=index;for(let bit=0;bit<8;bit++)value=value>>>1^(value&1?0xedb88320:0);return value>>>0;});
export function crcUpdate(crc,bytes){for(const byte of bytes)crc=CRC_TABLE[(crc^byte)&255]^(crc>>>8);return crc>>>0;}
function header(size){return new Uint8Array(size);}
/** ZIP_STORED + data descriptors lets large media pass through without buffering. */
export async function streamGalleryZip(context,rows){
  const entries=[],usedNames=new Set();let total=0;
  for(const row of rows.filter(Boolean)){
    const object=await context.env.KOMA_IMAGES.head(row.r2_key);if(!object)continue;
    total+=object.size;if(total>MAX_VIDEO_BYTES)throw new ApiError('批量导出体积超过 100 MB 上限，请减少选择数量',413);
    let name=row.name;if(usedNames.has(name))name=row.provider+'_'+name;usedNames.add(name);
    entries.push({name,key:row.r2_key,size:object.size});
    const sidecar=encoder.encode(JSON.stringify(galleryItem(context,row),null,2));
    entries.push({name:name.replace(/\.(png|mp4|webm)$/i,'')+'.json',bytes:sidecar,size:sidecar.byteLength});
  }
  if(!entries.length)throw new ApiError('没有可导出的作品',404);
  return streamZipEntries(context,entries,'koma-gallery-export.zip');
}
export function streamZipEntries(context,entries,filename='koma-studio-backup.zip'){
  async function* generate(){
    const central=[];let offset=0,centralSize=0;
    for(const entry of entries){
      const name=encoder.encode(entry.name),local=header(30+name.length),view=new DataView(local.buffer),start=offset;
      view.setUint32(0,0x04034b50,true);view.setUint16(4,20,true);view.setUint16(6,0x0808,true);view.setUint16(26,name.length,true);local.set(name,30);yield local;offset+=local.length;
      let crc=0xffffffff,count=0;
      if(entry.bytes){crc=crcUpdate(crc,entry.bytes);count=entry.bytes.length;yield entry.bytes;}
      else{
        const object=await context.env.KOMA_IMAGES.get(entry.key);if(!object)throw new Error('export object unavailable');
        const reader=object.body.getReader();try{while(true){const {value,done}=await reader.read();if(done)break;count+=value.byteLength;if(count>entry.size)throw new Error('export object changed');crc=crcUpdate(crc,value);yield value;}}finally{try{await reader.cancel();}catch{}reader.releaseLock();}
      }
      if(count!==entry.size)throw new Error('export object changed');crc=(crc^0xffffffff)>>>0;offset+=count;
      const descriptor=header(16),dv=new DataView(descriptor.buffer);dv.setUint32(0,0x08074b50,true);dv.setUint32(4,crc,true);dv.setUint32(8,count,true);dv.setUint32(12,count,true);yield descriptor;offset+=16;
      const record=header(46+name.length),cv=new DataView(record.buffer);cv.setUint32(0,0x02014b50,true);cv.setUint16(4,20,true);cv.setUint16(6,20,true);cv.setUint16(8,0x0808,true);cv.setUint32(16,crc,true);cv.setUint32(20,count,true);cv.setUint32(24,count,true);cv.setUint16(28,name.length,true);cv.setUint32(42,start,true);record.set(name,46);central.push(record);centralSize+=record.length;
    }
    for(const record of central)yield record;
    const end=header(22),ev=new DataView(end.buffer);ev.setUint32(0,0x06054b50,true);ev.setUint16(8,entries.length,true);ev.setUint16(10,entries.length,true);ev.setUint32(12,centralSize,true);ev.setUint32(16,offset,true);yield end;
  }
  const iterator=generate();
  const stream=new ReadableStream({async pull(controller){try{const {value,done}=await iterator.next();if(done)controller.close();else controller.enqueue(value);}catch(error){controller.error(error);}},async cancel(){await iterator.return();}});
  return new Response(stream,{headers:{'content-type':'application/zip','content-disposition':'attachment; filename="'+filename+'"','cache-control':'no-store','x-content-type-options':'nosniff'}});
}
