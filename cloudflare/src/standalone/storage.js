import {authenticate,sameOrigin,json} from './auth.js';
import {loadCredentials,saveCredentials} from './credentials.js';
import {WorkflowError,normalizeWorkflow,safeName,workflowHash,applyMappings,inspectWorkflow,checkWorkflow,installWorkflow,activateRuntimeWorkflow,offRuntimeWorkflow,getInstallStatus,runtimeFor,gatewayFetch} from './workflows.js';
export {loadCredentials,saveCredentials};
export {loadDeploymentCredentials,saveDeploymentCredentials} from './credentials.js';
export {ensureSchema,initializeSchema} from './schema.js';
const MAX_JSON=2*1024*1024,MAX_IMAGE=32*1024*1024,MAX_TIME=32503680000000;
class ApiError extends Error{constructor(message,status=400,report=null){super(message);this.status=status;this.report=report;}}
export async function readBytes(request,maximum=MAX_JSON){
  if(Number(request.headers.get('content-length'))>maximum)throw new ApiError('上传内容过大',413);
  if(!request.body)return new Uint8Array();const reader=request.body.getReader(),chunks=[];let total=0;
  try{while(true){const {value,done}=await reader.read();if(done)break;total+=value.byteLength;if(total>maximum)throw new ApiError('上传内容过大',413);chunks.push(value);}}finally{try{reader.cancel().catch(()=>{});reader.releaseLock();}catch{}}
  const output=new Uint8Array(total);let offset=0;for(const chunk of chunks){output.set(chunk,offset);offset+=chunk.byteLength;}return output;
}
async function bodyJson(request){let body;try{const bytes=await readBytes(request);body=bytes.length?JSON.parse(new TextDecoder().decode(bytes)):{};}catch(error){if(error instanceof ApiError)throw error;throw new ApiError('请求必须是有效 JSON');}if(!body||typeof body!=='object'||Array.isArray(body))throw new ApiError('请求必须是 JSON 对象');return body;}
function provider(value){if(!['kaggle','colab'].includes(value))throw new ApiError('图片来源无效');return value;}
function imageName(value){if(typeof value!=='string'||!/^moss_[0-9]{1,13}_[0-9a-f]{8}\.png$/.test(value))throw new ApiError('图片文件名无效');return value;}
function decodePath(value){try{return decodeURIComponent(value);}catch{throw new ApiError('路径编码无效');}}
export const imageKey=(source,name)=>'images/'+provider(source)+'/'+imageName(name);
function providerBase(context,source){const value=source==='colab'?(context.env.MOSS_COLAB_PUBLIC_BASE_PATH||'/moss-colab'):(context.env.MOSS_PUBLIC_BASE_PATH||'/moss');return source===context.provider?context.base:value.replace(/\/$/,'');}
function item(context,row){return {provider:row.provider,name:row.name,...JSON.parse(row.metadata),t:row.t,id:row.provider+':'+row.name,url:providerBase(context,row.provider)+'/files/'+encodeURIComponent(row.name)};}
function text(value,name,max){if(value==null)return null;if(typeof value!=='string'||value.length>max||value.includes('\0'))throw new ApiError('图库 '+name+' 文字无效');return value.trim()?value:null;}
function metadata(value={}){
  if(!value||typeof value!=='object'||Array.isArray(value))throw new ApiError('图库参数应为对象');const result={};
  for(const [name,max]of Object.entries({prompt:20000,basePrompt:20000,neg:20000,wf:160})){if(value[name]!=null){const v=text(value[name],name,max);if(v!==null)result[name]=v;}}
  if(value.artist!=null){if(typeof value.artist==='string')result.artist=text(value.artist,'artist',10000);else if(typeof value.artist==='object'&&!Array.isArray(value.artist)){result.artist={};for(const [name,max]of Object.entries({id:160,name:120,prompt:10000}))if(value.artist[name]!=null){const v=text(value.artist[name],'artist.'+name,max);if(v!==null)result.artist[name]=v;}}else throw new ApiError('画师参数无效');}
  for(const name of ['favorite','upscale'])if(value[name]!=null){if(typeof value[name]!=='boolean')throw new ApiError(name+' 应为布尔值');result[name]=value[name];}
  if(value.steps!=null){if(!Number.isInteger(value.steps)||value.steps<1||value.steps>1000)throw new ApiError('steps 应为 1–1000 的整数');result.steps=value.steps;}
  for(const name of ['cfg','cfg_scale','lora_strength'])if(value[name]!=null){if(typeof value[name]!=='number'||!Number.isFinite(value[name])||value[name]<(name==='lora_strength'?-10:0)||value[name]>(name==='lora_strength'?10:100))throw new ApiError(name+' 数值无效');result[name]=value[name];}
  if(value.workflow_hash!=null){if(typeof value.workflow_hash!=='string'||! /^[a-f0-9]{64}$/.test(value.workflow_hash))throw new ApiError('工作流指纹无效');result.workflow_hash=value.workflow_hash;}
  if(value.seed!=null&&value.seed!==''&&value.seed!=='-1'){const seed=String(value.seed);if((typeof value.seed==='number'&&!Number.isSafeInteger(value.seed))||!/^\d{1,20}$/.test(seed)||BigInt(seed)>18446744073709551615n)throw new ApiError('seed 无效');result.seed=BigInt(seed).toString();}
  if(value.size){const m=/^(\d{1,5})x(\d{1,5})$/.exec(value.size);if(!m||m.slice(1).some(x=>+x<1||+x>32768))throw new ApiError('图片尺寸无效');result.size=+m[1]+'x'+ +m[2];}
  if(value.t!=null){if(!Number.isSafeInteger(value.t)||value.t<0||value.t>MAX_TIME)throw new ApiError('图片时间无效');result.t=value.t;}return result;
}
async function deleted(env,source,name){return !!await env.MOSS_DB.prepare('SELECT 1 FROM gallery_deleted WHERE provider=? AND name=?').bind(source,name).first();}
export async function recordGenerated(context,{name,provider:source=context.provider,r2_key,metadata:values={}}){
  const key=imageKey(source,name);if(r2_key && r2_key!==key)throw new ApiError('图片存储路径无效');
  const fields=metadata(values),specified=fields.t??null;delete fields.t;const epoch=Number(name.split('_')[1])*1000,fallback=epoch<=MAX_TIME?epoch:Date.now();
  const row=await context.env.MOSS_DB.prepare(`INSERT INTO gallery_images(provider,name,t,metadata,r2_key) SELECT ?,?,COALESCE(?,(SELECT t FROM gallery_images WHERE provider=? AND name=?),?),?,? WHERE NOT EXISTS(SELECT 1 FROM gallery_deleted WHERE provider=? AND name=?) ON CONFLICT(provider,name) DO UPDATE SET t=excluded.t,metadata=json_patch(gallery_images.metadata,excluded.metadata),r2_key=excluded.r2_key RETURNING *`).bind(source,name,specified,source,name,fallback,JSON.stringify(fields),key,source,name).first();
  if(!row)throw new ApiError('作品已从图库删除',409);return {...item(context,row),r2_key:key};
}
export async function cacheImage(context,{name,provider:source=context.provider,bytes,metadata:values={}}){
  const key=imageKey(source,name),data=bytes instanceof Uint8Array?bytes:new Uint8Array(bytes);
  if(data.byteLength>MAX_IMAGE)throw new ApiError('图片不能超过 32 MB',413);
  const magic=[137,80,78,71,13,10,26,10];if(data.length<24||!magic.every((v,i)=>data[i]===v))throw new ApiError('图片内容无效',502);
  const view=new DataView(data.buffer,data.byteOffset,data.byteLength),width=view.getUint32(16),height=view.getUint32(20);if(!width||!height||width>32768||height>32768)throw new ApiError('PNG 尺寸无效',502);
  metadata(values);if(await deleted(context.env,source,name))throw new ApiError('作品已从图库删除',409);
  await context.env.MOSS_IMAGES.put(key,data,{httpMetadata:{contentType:'image/png'}});
  try{const result=await recordGenerated(context,{name,provider:source,r2_key:key,metadata:{...values,size:width+'x'+height}});if(await deleted(context.env,source,name))throw new ApiError('作品已从图库删除',409);return result;}catch(error){if(await deleted(context.env,source,name))await context.env.MOSS_IMAGES.delete(key);throw error;}
}
async function listing(context,url){
  const limit=Number(url.searchParams.get('limit')??200),offset=Number(url.searchParams.get('offset')??0);if(!Number.isInteger(limit)||limit<1||limit>500||!Number.isInteger(offset)||offset<0||offset>1e9)throw new ApiError('图库分页无效');
  const results=await context.env.MOSS_DB.batch([context.env.MOSS_DB.prepare('SELECT count(*) total FROM gallery_images WHERE NOT EXISTS(SELECT 1 FROM gallery_deleted d WHERE d.provider=gallery_images.provider AND d.name=gallery_images.name)'),context.env.MOSS_DB.prepare('SELECT * FROM gallery_images WHERE NOT EXISTS(SELECT 1 FROM gallery_deleted d WHERE d.provider=gallery_images.provider AND d.name=gallery_images.name) ORDER BY t DESC,provider,name LIMIT ? OFFSET ?').bind(limit,offset)]);
  return {total:results[0].results[0].total,items:results[1].results.map(row=>item(context,row))};
}
async function imageResponse(context,name){
  const {env,provider:source,request}=context;imageName(name);
  if(await deleted(env,source,name))throw new ApiError('作品已删除',404);
  const row=await env.MOSS_DB.prepare('SELECT r2_key FROM gallery_images WHERE provider=? AND name=?').bind(source,name).first();if(!row)throw new ApiError('图片不存在',404);
  const object=await env.MOSS_IMAGES.get(row.r2_key);if(!object||await deleted(env,source,name))throw new ApiError('图片不存在',404);
  const headers=new Headers({'content-type':'image/png','cache-control':'private, no-store','x-content-type-options':'nosniff','content-disposition':'inline; filename="'+name+'"','etag':object.httpEtag});return new Response(request.method==='HEAD'?null:object.body,{headers});
}
export async function readImage(context,source,name){return imageResponse({...context,provider:provider(source)},name);}
function artistEntries(entries){
  if(!Array.isArray(entries)||entries.length>500)throw new ApiError('画师串库应为数组，最多 500 条');const ids=new Set(),names=new Set();
  return entries.map(row=>{if(!row||typeof row!=='object'||Array.isArray(row))throw new ApiError('每条画师串必须是对象');const result={};for(const [name,max]of Object.entries({id:160,name:120,prompt:10000})){const value=text(row[name],name,max);if(!value)throw new ApiError('画师串 '+name+' 不能为空');result[name]=value.trim();}if(ids.has(result.id)||names.has(result.name))throw new ApiError('画师串名称和标识不能重复');ids.add(result.id);names.add(result.name);return result;});
}
export async function getUserSettings(env){return await env.MOSS_CONFIG.get('user-settings:v1','json')||{};}
export async function saveUserSettings(env,settings){
  if(!settings||typeof settings!=='object'||Array.isArray(settings)||Object.keys(settings).some(x=>!['theme','wallpaper','wall_overlay','wall_blur','gallery_view'].includes(x))||JSON.stringify(settings).length>16384)throw new ApiError('用户设置格式无效');
  await env.MOSS_CONFIG.put('user-settings:v1',JSON.stringify(settings));return settings;
}
export async function getWorkflow(env,name){const row=await env.MOSS_DB.prepare('SELECT * FROM workflows WHERE name=?').bind(safeName(name)).first();return row?{name:row.name,bundle:JSON.parse(row.bundle),workflow_hash:row.workflow_hash,revision:row.revision}:null;}
export async function getActiveWorkflow(env,source){provider(source);const row=await env.MOSS_DB.prepare('SELECT w.* FROM workflow_selection s JOIN workflows w ON w.name=s.active WHERE s.provider=?').bind(source).first();return row?{name:row.name,bundle:JSON.parse(row.bundle),workflow_hash:row.workflow_hash}:null;}
export async function putWorkflow(env,name,bundle,{overwrite=false}={}){
  name=safeName(name);if(typeof overwrite!=='boolean')throw new ApiError('overwrite 必须是布尔值');const normalized=normalizeWorkflow(bundle),hash=await workflowHash(normalized);
  const row=await env.MOSS_DB.prepare(`INSERT INTO workflows(name,bundle,workflow_hash) SELECT ?,?,? WHERE NOT EXISTS(SELECT 1 FROM workflow_selection WHERE active=?) AND ((SELECT count(*) FROM workflows)<100 OR EXISTS(SELECT 1 FROM workflows WHERE name=?)) ON CONFLICT(name) DO UPDATE SET bundle=excluded.bundle,workflow_hash=excluded.workflow_hash,revision=workflows.revision+1 WHERE ? RETURNING *`).bind(name,JSON.stringify(normalized),hash,name,name,overwrite?1:0).first();
  if(!row)throw new ApiError('同名、正在使用或已达到数量上限的工作流无法覆盖，请改名保存',409);return {name,bundle:normalized,workflow_hash:hash,revision:row.revision};
}
export async function setActiveWorkflow(env,source,name,expectedHash=null){provider(source);if(name===null){await env.MOSS_DB.prepare('UPDATE workflow_selection SET active=NULL WHERE provider=?').bind(source).run();return null;}
  const row=await env.MOSS_DB.prepare('UPDATE workflow_selection SET active=? WHERE provider=? AND EXISTS(SELECT 1 FROM workflows WHERE name=? AND (? IS NULL OR workflow_hash=?)) RETURNING active').bind(safeName(name),source,safeName(name),expectedHash,expectedHash).first();if(!row)throw new ApiError('工作流在校验期间已改变，请重新检查',409);return row.active;
}
async function workflowApi(context,path){
  const {env,provider:source,request}=context,action=path.slice('/api/workflows'.length).replace(/^\//,''),method=request.method,body=method==='POST'?await bodyJson(request):{};
  if(method==='GET'&&!action){const [rows,active]=await Promise.all([env.MOSS_DB.prepare('SELECT name FROM workflows ORDER BY name').all(),getActiveWorkflow(env,source)]);let runtime=null,remote=null,sync_error=null;try{runtime=await runtimeFor(context);if(runtime.phase==='ready')remote=await (await gatewayFetch(context,'/workflow',{runtime})).json();}catch{if(runtime?.phase==='ready')sync_error='GPU 工作流状态尚未确认';}const online=runtime?.phase==='ready',verified=!!remote&&remote.active===(active?.name||null)&&(!active||remote.workflow_hash===active.workflow_hash);return {active:active?.name||null,names:rows.results.map(x=>x.name),persistent:true,online,sync_error,placeholders:['%prompt%','%negative%','%width%','%height%','%seed%','%steps%','%cfg%','%lora_strength%'],workflow_hash:active?.workflow_hash||null,runtime_hash:remote?.workflow_hash||null,runtime_active:remote?.active||null,runtime_verified:verified,sync_state:online?(verified?(active?'active':'builtin'):'pending'):'offline'};}
  const existing=async(name)=>{const value=await getWorkflow(env,name||body.name||(await getActiveWorkflow(env,source))?.name||'');if(!value)throw new ApiError('没有这个工作流',404);return value;};
  if(method==='GET'&&action.startsWith('export/'))return (await existing(decodePath(action.slice(7)))).bundle;
  if(method==='POST'&&!action){const stored=await putWorkflow(env,body.name||'imported',normalizeWorkflow(body.workflow,body.sources),{overwrite:body.overwrite??false});const report=await inspectWorkflow(stored.bundle);return {ok:true,name:stored.name,active:(await getActiveWorkflow(env,source))?.name||null,nodes:Object.keys(stored.bundle.workflow).length,placeholders:report.placeholders,report,persistent:true,installing:false};}
  if(method==='POST'&&action==='check'){const bundle=body.workflow?normalizeWorkflow(body.workflow,body.sources):(await existing()).bundle;try{if((await runtimeFor(context)).phase==='ready')return checkWorkflow(context,bundle);}catch{}return inspectWorkflow(bundle);}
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
  if(method==='POST'&&['map','sources'].includes(action)){const stored=await existing(body.name),active=await env.MOSS_DB.prepare('SELECT 1 FROM workflow_selection WHERE active=?').bind(stored.name).first();if(active&&action==='map')throw new ApiError('请先切回内置再修改正在使用的工作流',409);const bundle=action==='map'?applyMappings(stored.bundle,body.mappings):normalizeWorkflow(stored.bundle,body.sources);if(action==='sources'){const result=await env.MOSS_DB.prepare('UPDATE workflows SET bundle=?,revision=revision+1 WHERE name=? AND revision=? RETURNING name').bind(JSON.stringify(bundle),stored.name,stored.revision).first();if(!result)throw new ApiError('工作流在编辑期间已改变，请重新读取',409);return {ok:true,name:stored.name,report:await inspectWorkflow(bundle)};}const saved=await putWorkflow(env,stored.name,bundle,{overwrite:true});return {ok:true,name:saved.name,report:await inspectWorkflow(saved.bundle)};}
  if(method==='DELETE'&&action&&!action.includes('/')){const stored=await existing(decodePath(action));await env.MOSS_DB.batch([env.MOSS_DB.prepare('UPDATE workflow_selection SET active=NULL WHERE active=?').bind(stored.name),env.MOSS_DB.prepare('DELETE FROM workflows WHERE name=?').bind(stored.name)]);return {ok:true,names:(await env.MOSS_DB.prepare('SELECT name FROM workflows ORDER BY name').all()).results.map(x=>x.name)};}
  throw new ApiError('没有这个工作流操作',404);
}
export async function handleStorageApi(context,path){
  if(!path.startsWith('/files/')&&!['/api/artist-library','/api/gallery','/api/settings','/api/workflows/credentials'].includes(path)&&!path.startsWith('/api/gallery/')&&!path.startsWith('/api/workflows'))return null;
  const {request,env}=context;const auth=await authenticate(request,env),file=path.startsWith('/files/');
  if(!auth.session && !(file&&['GET','HEAD'].includes(request.method)&&auth.bearer))return json({error:'请先登录'},401);
  if(!['GET','HEAD'].includes(request.method)&&!sameOrigin(request))return json({error:'跨站请求已拒绝'},403);
  try{
    if(file){const name=decodePath(path.slice(7));if(['GET','HEAD'].includes(request.method))return await imageResponse(context,name);if(request.method==='PUT'){const result=await cacheImage(context,{name,bytes:await readBytes(request,MAX_IMAGE)});return json({ok:true,item:result});}throw new ApiError('Method not allowed',405);}
    if(path==='/api/artist-library'){
      if(request.method==='GET'){const row=await env.MOSS_DB.prepare('SELECT revision,entries FROM artist_library WHERE id=1').first();return json({revision:row.revision,entries:JSON.parse(row.entries)});}
      if(request.method!=='PUT')throw new ApiError('Method not allowed',405);const body=await bodyJson(request),entries=artistEntries(body.entries);if(!Number.isInteger(body.revision)||body.revision<0)throw new ApiError('需要有效的 revision，请先读取画师串库');const row=await env.MOSS_DB.prepare('UPDATE artist_library SET revision=revision+1,entries=? WHERE id=1 AND revision=? RETURNING revision,entries').bind(JSON.stringify(entries),body.revision).first();if(!row)throw new ApiError('画师串库已在另一个面板更新，请重新读取后再保存',409);return json({revision:row.revision,entries:JSON.parse(row.entries)});
    }
    if(path==='/api/settings'){if(request.method==='GET')return json({settings:await getUserSettings(env)});if(!['PUT','POST'].includes(request.method))throw new ApiError('Method not allowed',405);const body=await bodyJson(request);return json({ok:true,settings:await saveUserSettings(env,body.settings||body)});}
    if(path==='/api/workflows/credentials'){if(request.method==='GET'){const values=await loadCredentials(env);return json({configured:Object.fromEntries(['huggingface','civitai','github'].map(x=>[x,!!values[x]]))});}if(request.method==='PUT')return json(await saveCredentials(env,await bodyJson(request)));throw new ApiError('Method not allowed',405);}
    if(path.startsWith('/api/workflows'))return json(await workflowApi(context,path));
    if(path==='/api/gallery'){if(request.method==='GET')return json(await listing(context,new URL(request.url)));if(request.method!=='POST')throw new ApiError('Method not allowed',405);const body=await bodyJson(request);let name=body.name;if(!name&&typeof body.url==='string'){let url;try{url=new URL(body.url,request.url);}catch{throw new ApiError('图片 URL 无效');}if(url.origin!==context.origin||!url.pathname.startsWith(context.base+'/files/'))throw new ApiError('请提供当前生成结果的文件名');name=decodePath(url.pathname.split('/').pop());}imageName(name);if(body.provider&&body.provider!==context.provider)throw new ApiError('图片来源无效');if(!await env.MOSS_IMAGES.head(imageKey(context.provider,name)))throw new ApiError('图片尚未缓存',404);return json({ok:true,item:await recordGenerated(context,{name,metadata:body})});}
    if(path.startsWith('/api/gallery/')&&request.method==='DELETE'){const parts=path.slice(13).split('/'),source=provider(parts[0]),name=imageName(decodePath(parts[1]||''));if(parts.length!==2||source!==context.provider)throw new ApiError('图片不存在',404);const result=await env.MOSS_DB.batch([env.MOSS_DB.prepare('INSERT OR IGNORE INTO gallery_deleted(provider,name,deleted_at) VALUES (?,?,?)').bind(source,name,Date.now()),env.MOSS_DB.prepare('DELETE FROM gallery_images WHERE provider=? AND name=?').bind(source,name)]);await env.MOSS_IMAGES.delete(imageKey(source,name));return json({ok:true,deleted:result[1].meta.changes>0});}
    throw new ApiError('Not found',404);
  }catch(error){return json({error:error instanceof ApiError||error instanceof WorkflowError?error.message:'存储操作暂未完成，请稍后重试',report:error.report||null},error.status||503);}
}
