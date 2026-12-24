const encoder=new TextEncoder();
export const SESSION_TTL=30*24*3600;
const PASSWORD_KV_KEY='auth:panel_password';
const PBKDF2_ITERS=100000;
export function json(data,status=200,extraHeaders={}){return new Response(JSON.stringify(data),{status,headers:{'content-type':'application/json; charset=utf-8','cache-control':'no-store','x-content-type-options':'nosniff',...extraHeaders}});}
export function sameOrigin(request){return request.headers.get('origin')===new URL(request.url).origin && request.headers.get('sec-fetch-site')!=='cross-site';}
function encode(bytes){return btoa(String.fromCharCode(...bytes)).replaceAll('+','-').replaceAll('/','_').replace(/=+$/,'');}
function decode(value){if(!/^[A-Za-z0-9_-]+$/.test(value))throw new Error();return Uint8Array.from(atob(value.replaceAll('-','+').replaceAll('_','/')+'='.repeat((4-value.length%4)%4)),c=>c.charCodeAt(0));}
function toHex(bytes){return Array.from(bytes,b=>b.toString(16).padStart(2,'0')).join('');}
function fromHex(hex){if(typeof hex!=='string'||hex.length%2!==0||!/^[0-9a-f]+$/i.test(hex))return null;const out=new Uint8Array(hex.length/2);for(let i=0;i<out.length;i++)out[i]=parseInt(hex.slice(i*2,i*2+2),16);return out;}
function constantTimeEqual(a,b){if(!a||!b||a.length!==b.length)return false;let diff=0;for(let i=0;i<a.length;i++)diff|=a[i]^b[i];return diff===0;}
async function sha256Bytes(text){return new Uint8Array(await crypto.subtle.digest('SHA-256',encoder.encode(text)));}
async function pbkdf2Bytes(password,salt,iterations=PBKDF2_ITERS){const base=await crypto.subtle.importKey('raw',encoder.encode(password),'PBKDF2',false,['deriveBits']);return new Uint8Array(await crypto.subtle.deriveBits({name:'PBKDF2',hash:'SHA-256',salt,iterations},base,256));}
async function loadPasswordRecord(env){
  if(!env?.KOMA_CONFIG)return null;
  try{
    const raw=await env.KOMA_CONFIG.get(PASSWORD_KV_KEY);
    if(!raw)return null;
    const rec=JSON.parse(raw);
    if(!rec||rec.algorithm!=='pbkdf2_sha256'||typeof rec.salt!=='string'||typeof rec.hash!=='string'||typeof rec.iterations!=='number'||rec.iterations<100000||rec.iterations>100000)return null;
    if(rec.source_env_digest && env.KOMA_PANEL_PASSWORD){
      const envDigest=toHex(await sha256Bytes(env.KOMA_PANEL_PASSWORD));
      if(rec.source_env_digest!==envDigest)return null;
    }
    return rec;
  }catch{return null;}
}
export async function verifyPanelPassword(env,candidate){
  if(typeof candidate!=='string'||!candidate)return false;
  const rec=await loadPasswordRecord(env);
  if(rec){
    const salt=fromHex(rec.salt),expected=fromHex(rec.hash);
    if(!salt||!expected)return false;
    const derived=await pbkdf2Bytes(candidate,salt,rec.iterations);
    return constantTimeEqual(derived,expected);
  }
  if(!env?.KOMA_PANEL_PASSWORD)return false;
  const expected=await sha256Bytes(env.KOMA_PANEL_PASSWORD),actual=await sha256Bytes(candidate);
  return constantTimeEqual(expected,actual);
}
async function key(env,epoch=''){
  if(!env.KOMA_SECRET)throw new Error('KOMA_SECRET is required');
  const baseKey=await crypto.subtle.importKey('raw',encoder.encode(env.KOMA_SECRET),{name:'HMAC',hash:'SHA-256'},false,['sign','verify']);
  if(!epoch)return baseKey;
  const derived=await crypto.subtle.sign('HMAC',baseKey,encoder.encode('pw-epoch:'+epoch));
  return crypto.subtle.importKey('raw',derived,{name:'HMAC',hash:'SHA-256'},false,['sign','verify']);
}
export async function makeSessionToken(env,expiry=Math.floor(Date.now()/1000)+SESSION_TTL,epoch=null){
  const effectiveEpoch=epoch===null?((await loadPasswordRecord(env))?.session_epoch||''):epoch;
  const bytes=encoder.encode(String(expiry));
  return encode(bytes)+'.'+encode(new Uint8Array(await crypto.subtle.sign('HMAC',await key(env,effectiveEpoch),bytes)));
}
export async function authenticate(request,env){
  let session=false,bearer=false;
  const token=(request.headers.get('cookie')||'').split(';').map(x=>x.trim()).find(x=>x.startsWith('koma_session='))?.slice(13).replace(/^"|"$/g,'');
  if(token && env.KOMA_SECRET){try{const parts=token.split('.');if(parts.length===2){const raw=decode(parts[0]),expiry=new TextDecoder().decode(raw),epoch=(await loadPasswordRecord(env))?.session_epoch||'';session=/^[0-9]{1,12}$/.test(expiry)&&Number(expiry)>Math.floor(Date.now()/1000)&&await crypto.subtle.verify('HMAC',await key(env,epoch),decode(parts[1]),raw);}}catch{}}
  const credential=/^Bearer\s+(.+)$/i.exec(request.headers.get('authorization')||'')?.[1].trim();
  if(credential && env.KOMA_API_KEY){const digest=await sha256Bytes(env.KOMA_API_KEY),supplied=await sha256Bytes(credential);bearer=constantTimeEqual(digest,supplied);}
  return {session:!!session,bearer};
}
async function errorPage(context,message,status=200){
  let body='<html><head><base href="__BASE__/"></head><body><p>{{ERROR}}</p><form method="post" action="login"><input type="password" name="password"><button type="submit">进入工作台</button></form></body></html>';
  if(context.env.ASSETS){const response=await context.env.ASSETS.fetch(new Request(new URL('/login.html',context.request.url)));if(response.ok)body=await response.text();}
  return new Response(body.replaceAll('__BASE__',context.base).replaceAll('{{ERROR}}',message),{status,headers:{'content-type':'text/html; charset=utf-8','cache-control':'no-store'}});
}
async function clientHash(request){const input=request.headers.get('cf-connecting-ip')||'local';return encode(new Uint8Array(await crypto.subtle.digest('SHA-256',encoder.encode(input))));}
export async function handleLogin(context,path){
  const {request,env,base}=context;
  if(path==='/logout' && ['GET','POST'].includes(request.method)){
    if((request.method==='POST'&&!sameOrigin(request))||request.headers.get('sec-fetch-site')==='cross-site')return json({error:'跨站请求已拒绝'},403);
    return new Response(null,{status:302,headers:{location:base+'/login','set-cookie':'koma_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax'+(new URL(request.url).protocol==='https:'?'; Secure':''),'cache-control':'no-store'}});
  }
  if(path!=='/login'||request.method!=='POST')return null;
  if(!sameOrigin(request))return json({error:'跨站请求已拒绝'},403);
  if(!env.KOMA_PANEL_PASSWORD||!env.KOMA_SECRET||!env.KOMA_DB)return json({error:'独立部署登录配置尚未完成'},503);
  const client=await clientHash(request),now=Math.floor(Date.now()/1000);
  const previous=await env.KOMA_DB.prepare('SELECT locked_until FROM auth_attempts WHERE client=?').bind(client).first();
  if(previous?.locked_until>now)return errorPage(context,'尝试次数过多，请稍后重试',429);
  const chunks=[];let size=0;const reader=request.body?.getReader();
  if(reader){try{while(true){const {value,done}=await reader.read();if(done)break;size+=value.byteLength;if(size>16384)return json({error:'登录内容过大'},413);chunks.push(value);}}finally{try{reader.cancel().catch(()=>{});reader.releaseLock();}catch{}}}
  const bytes=new Uint8Array(size);let offset=0;for(const chunk of chunks){bytes.set(chunk,offset);offset+=chunk.byteLength;}
  const password=new URLSearchParams(new TextDecoder().decode(bytes)).get('password')||'';
  if(await verifyPanelPassword(env,password)){
    await env.KOMA_DB.prepare('DELETE FROM auth_attempts WHERE client=?').bind(client).run();
    const token=await makeSessionToken(env);
    return new Response(null,{status:302,headers:{location:base+'/','set-cookie':`koma_session=${token}; Path=/; Max-Age=${SESSION_TTL}; HttpOnly; SameSite=Lax`+(new URL(request.url).protocol==='https:'?'; Secure':''),'cache-control':'no-store'}});
  }
  await env.KOMA_DB.prepare(`INSERT INTO auth_attempts(client,failures,locked_until,updated_at) VALUES (?,1,0,?) ON CONFLICT(client) DO UPDATE SET failures=CASE WHEN updated_at<? THEN 1 ELSE failures+1 END,locked_until=CASE WHEN updated_at>=? AND failures>=4 THEN ? ELSE 0 END,updated_at=excluded.updated_at`).bind(client,now,now-900,now-900,now+900).run();
  const state=await env.KOMA_DB.prepare('SELECT locked_until FROM auth_attempts WHERE client=?').bind(client).first();
  return errorPage(context,state.locked_until>now?'密码错误次数过多，请稍后重试':'密码不正确，请重试',state.locked_until>now?429:200);
}
export async function handlePasswordApi(context,path){
  if(path!=='/api/auth/password')return null;
  const {request,env}=context;
  if(!context.auth?.session)return json({error:'请先登录控制台'},401);
  if(request.method==='GET'){
    const rec=await loadPasswordRecord(env);
    return json({ok:true,editable:!!env.KOMA_CONFIG,overridden:!!rec,updated_at:rec?.updated_at??null,min_length:8,max_length:128});
  }
  if(request.method!=='POST')return json({error:'Method not allowed'},405);
  if(!sameOrigin(request))return json({error:'跨站请求已拒绝'},403);
  if(!env.KOMA_CONFIG||!env.KOMA_DB||!env.KOMA_SECRET)return json({error:'独立部署登录配置尚未完成'},503);
  const client=await clientHash(request),now=Math.floor(Date.now()/1000);
  const previous=await env.KOMA_DB.prepare('SELECT locked_until FROM auth_attempts WHERE client=?').bind(client).first();
  if(previous?.locked_until>now)return json({ok:false,error:'密码尝试次数过多，请稍后重试'},429);
  let body;
  try{body=await request.json();}catch{return json({ok:false,error:'请求格式无效'},400);}
  if(!body||typeof body!=='object'||Array.isArray(body))return json({ok:false,error:'请求格式无效'},400);
  const current=body.current_password,next=body.new_password,confirm=body.confirm_password;
  if(typeof current!=='string'||!current)return json({ok:false,error:'请输入当前密码'},400);
  if(!(await verifyPanelPassword(env,current))){
    await env.KOMA_DB.prepare(`INSERT INTO auth_attempts(client,failures,locked_until,updated_at) VALUES (?,1,0,?) ON CONFLICT(client) DO UPDATE SET failures=CASE WHEN updated_at<? THEN 1 ELSE failures+1 END,locked_until=CASE WHEN updated_at>=? AND failures>=4 THEN ? ELSE 0 END,updated_at=excluded.updated_at`).bind(client,now,now-900,now-900,now+900).run();
    const state=await env.KOMA_DB.prepare('SELECT locked_until FROM auth_attempts WHERE client=?').bind(client).first();
    return json({ok:false,error:state?.locked_until>now?'当前密码错误次数过多，请稍后重试':'当前密码不正确'},state?.locked_until>now?429:403);
  }
  if(typeof next!=='string'||!next.trim()||next.length<8||next.length>128)return json({ok:false,error:'新密码长度需在 8–128 个字符之间且不能全为空格'},400);
  if(/[\x00-\x1f\x7f]/.test(next))return json({ok:false,error:'新密码不能包含控制字符'},400);
  if(confirm!==undefined && confirm!==null && (typeof confirm!=='string'||confirm!==next))return json({ok:false,error:'两次输入的新密码不一致'},400);
  if(constantTimeEqual(await sha256Bytes(next),await sha256Bytes(current)))return json({ok:false,error:'新密码不能与当前密码相同'},400);
  const salt=crypto.getRandomValues(new Uint8Array(16));
  const derived=await pbkdf2Bytes(next,salt,PBKDF2_ITERS);
  const epoch=encode(crypto.getRandomValues(new Uint8Array(16)));
  const updated_at=Math.floor(Date.now()/1000);
  const record={version:1,algorithm:'pbkdf2_sha256',iterations:PBKDF2_ITERS,salt:toHex(salt),hash:toHex(derived),session_epoch:epoch,source_env_digest:env.KOMA_PANEL_PASSWORD?toHex(await sha256Bytes(env.KOMA_PANEL_PASSWORD)):'',updated_at};
  await env.KOMA_CONFIG.put(PASSWORD_KV_KEY,JSON.stringify(record));
  await env.KOMA_DB.prepare('DELETE FROM auth_attempts WHERE client=?').bind(client).run();
  const token=await makeSessionToken(env,Math.floor(Date.now()/1000)+SESSION_TTL,epoch);
  const cookie=`koma_session=${token}; Path=/; Max-Age=${SESSION_TTL}; HttpOnly; SameSite=Lax`+(new URL(request.url).protocol==='https:'?'; Secure':'');
  return json({ok:true,overridden:true,updated_at,message:'面板密码已更新，其他设备会话已失效'},200,{'set-cookie':cookie});
}
