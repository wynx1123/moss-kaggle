const encoder=new TextEncoder();
export const SESSION_TTL=30*24*3600;
export function json(data,status=200){return new Response(JSON.stringify(data),{status,headers:{'content-type':'application/json; charset=utf-8','cache-control':'no-store','x-content-type-options':'nosniff'}});}
export function sameOrigin(request){return request.headers.get('origin')===new URL(request.url).origin && request.headers.get('sec-fetch-site')!=='cross-site';}
function encode(bytes){return btoa(String.fromCharCode(...bytes)).replaceAll('+','-').replaceAll('/','_').replace(/=+$/,'');}
function decode(value){if(!/^[A-Za-z0-9_-]+$/.test(value))throw new Error();return Uint8Array.from(atob(value.replaceAll('-','+').replaceAll('_','/')+'='.repeat((4-value.length%4)%4)),c=>c.charCodeAt(0));}
async function key(env){if(!env.MOSS_SECRET)throw new Error('MOSS_SECRET is required');return crypto.subtle.importKey('raw',encoder.encode(env.MOSS_SECRET),{name:'HMAC',hash:'SHA-256'},false,['sign','verify']);}
export async function makeSessionToken(env,expiry=Math.floor(Date.now()/1000)+SESSION_TTL){const bytes=encoder.encode(String(expiry));return encode(bytes)+'.'+encode(new Uint8Array(await crypto.subtle.sign('HMAC',await key(env),bytes)));}
export async function authenticate(request,env){
  let session=false,bearer=false;
  const token=(request.headers.get('cookie')||'').split(';').map(x=>x.trim()).find(x=>x.startsWith('moss_session='))?.slice(13).replace(/^"|"$/g,'');
  if(token && env.MOSS_SECRET){try{const parts=token.split('.');if(parts.length===2){const raw=decode(parts[0]),expiry=new TextDecoder().decode(raw);session=/^[0-9]{1,12}$/.test(expiry)&&Number(expiry)>Math.floor(Date.now()/1000)&&await crypto.subtle.verify('HMAC',await key(env),decode(parts[1]),raw);}}catch{}}
  const credential=/^Bearer\s+(.+)$/i.exec(request.headers.get('authorization')||'')?.[1].trim();
  if(credential && env.MOSS_API_KEY){const digest=await crypto.subtle.digest('SHA-256',encoder.encode(env.MOSS_API_KEY));const supplied=new Uint8Array(await crypto.subtle.digest('SHA-256',encoder.encode(credential)));let difference=0;new Uint8Array(digest).forEach((value,index)=>{difference|=value^supplied[index];});bearer=difference===0;}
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
    return new Response(null,{status:302,headers:{location:base+'/login','set-cookie':'moss_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax'+(new URL(request.url).protocol==='https:'?'; Secure':''),'cache-control':'no-store'}});
  }
  if(path!=='/login'||request.method!=='POST')return null;
  if(!sameOrigin(request))return json({error:'跨站请求已拒绝'},403);
  if(!env.MOSS_PANEL_PASSWORD||!env.MOSS_SECRET||!env.MOSS_DB)return json({error:'独立部署登录配置尚未完成'},503);
  const client=await clientHash(request),now=Math.floor(Date.now()/1000);
  const previous=await env.MOSS_DB.prepare('SELECT locked_until FROM auth_attempts WHERE client=?').bind(client).first();
  if(previous?.locked_until>now)return errorPage(context,'尝试次数过多，请稍后重试',429);
  const chunks=[];let size=0;const reader=request.body?.getReader();
  if(reader){try{while(true){const {value,done}=await reader.read();if(done)break;size+=value.byteLength;if(size>16384)return json({error:'登录内容过大'},413);chunks.push(value);}}finally{try{reader.cancel().catch(()=>{});reader.releaseLock();}catch{}}}
  const bytes=new Uint8Array(size);let offset=0;for(const chunk of chunks){bytes.set(chunk,offset);offset+=chunk.byteLength;}
  const password=new URLSearchParams(new TextDecoder().decode(bytes)).get('password')||'';
  const expected=new Uint8Array(await crypto.subtle.digest('SHA-256',encoder.encode(env.MOSS_PANEL_PASSWORD))),actual=new Uint8Array(await crypto.subtle.digest('SHA-256',encoder.encode(password)));
  let difference=0;expected.forEach((value,index)=>{difference|=value^actual[index];});
  if(password && difference===0){
    await env.MOSS_DB.prepare('DELETE FROM auth_attempts WHERE client=?').bind(client).run();
    const token=await makeSessionToken(env);
    return new Response(null,{status:302,headers:{location:base+'/','set-cookie':`moss_session=${token}; Path=/; Max-Age=${SESSION_TTL}; HttpOnly; SameSite=Lax`+(new URL(request.url).protocol==='https:'?'; Secure':''),'cache-control':'no-store'}});
  }
  await env.MOSS_DB.prepare(`INSERT INTO auth_attempts(client,failures,locked_until,updated_at) VALUES (?,1,0,?) ON CONFLICT(client) DO UPDATE SET failures=CASE WHEN updated_at<? THEN 1 ELSE failures+1 END,locked_until=CASE WHEN updated_at>=? AND failures>=4 THEN ? ELSE 0 END,updated_at=excluded.updated_at`).bind(client,now,now-900,now-900,now+900).run();
  const state=await env.MOSS_DB.prepare('SELECT locked_until FROM auth_attempts WHERE client=?').bind(client).first();
  return errorPage(context,state.locked_until>now?'密码错误次数过多，请稍后重试':'密码不正确，请重试',state.locked_until>now?429:200);
}
