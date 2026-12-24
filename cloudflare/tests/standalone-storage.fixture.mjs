import {handleStorageApi,cacheImage,setActiveWorkflow,saveDeploymentCredentials,loadDeploymentCredentials} from '../src/standalone/storage.js';
import {handleLogin,json} from '../src/standalone/auth.js';
export default {async fetch(request,env,ctx){
  const url=new URL(request.url),provider=url.pathname.startsWith('/koma-colab/')?'colab':'kaggle',base=provider==='colab'?'/koma-colab':'/koma',path=url.pathname.slice(base.length),context={request,env,ctx,provider,base,origin:url.origin};
  // Test-only hooks call the production helpers against real local bindings.
  if(path==='/__seed'){
    const body=await request.json(),bytes=Uint8Array.from(atob(body.png),c=>c.charCodeAt(0));
    if(body.race){const bucket=env.KOMA_IMAGES;context.env={...env,KOMA_IMAGES:{put:async(...args)=>{await env.KOMA_DB.prepare('INSERT OR IGNORE INTO gallery_deleted VALUES (?,?,?)').bind(provider,body.name,Date.now()).run();return bucket.put(...args);},delete:(...args)=>bucket.delete(...args)}};}
    try{return json(await cacheImage(context,{name:body.name,bytes,metadata:body.metadata||{}}));}catch(error){return json({error:error.message},error.status||500);}
  }
  if(path==='/__select'){const body=await request.json();await setActiveWorkflow(env,provider,body.name);return json({ok:true});}
  if(path==='/__deploy'){if(request.method==='PUT')return json(await saveDeploymentCredentials(env,await request.json()));return json(await loadDeploymentCredentials(env));}
  return await handleLogin(context,path)||await handleStorageApi(context,path)||json({error:'not found'},404);
}};
