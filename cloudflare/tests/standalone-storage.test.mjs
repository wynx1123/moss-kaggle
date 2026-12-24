import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile,mkdtemp,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {Miniflare,convertV4MiniflareOptions} from 'miniflare';
import {build} from 'esbuild';
import {SCHEMA_SQL} from '../src/standalone/schema.js';
import {makeSessionToken} from '../src/standalone/auth.js';
import {handleStorageApi} from '../src/standalone/storage.js';
const origin='https://studio.test';
const png='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jf9cAAAAASUVORK5CYII=';
const name='koma_1700000000_aabbccdd.png';
let bundled;
async function cleanup(dir){assert.equal(path.dirname(path.resolve(dir)),path.resolve(tmpdir()));assert.match(path.basename(dir),/^koma-(storage|tombstone|auth)-/);await rm(dir,{recursive:true,force:true});}
async function instance(persist){bundled??=(await build({entryPoints:[fileURLToPath(new URL('./standalone-storage.fixture.mjs',import.meta.url))],bundle:true,write:false,format:'esm',platform:'browser',target:'es2022'})).outputFiles[0].text;return new Miniflare(convertV4MiniflareOptions({modules:true,script:bundled,compatibilityDate:'2026-11-17',d1Databases:['KOMA_DB'],r2Buckets:['KOMA_IMAGES'],kvNamespaces:['KOMA_CONFIG'],resourcePersistencePath:persist,bindings:{KOMA_PANEL_PASSWORD:'fixture-password',KOMA_SECRET:'fixture-secret',KOMA_API_KEY:'fixture-api-key',KOMA_PUBLIC_BASE_PATH:'/koma',KOMA_COLAB_PUBLIC_BASE_PATH:'/koma-colab'}}));}
async function login(mf){const r=await mf.dispatchFetch(origin+'/koma/login',{method:'POST',headers:{origin,'content-type':'application/x-www-form-urlencoded'},body:'password=fixture-password',redirect:'manual'});assert.equal(r.status,302);const raw=r.headers.get('set-cookie');assert.match(raw,/Path=\/;/);assert.match(raw,/HttpOnly/);assert.match(raw,/Secure/);return raw.split(';')[0];}
function call(mf,cookie,url,method='GET',body,headers={}){return mf.dispatchFetch(origin+url,{method,headers:{cookie,...(method==='GET'?{}:{origin,'content-type':'application/json'}),...headers},...(body===undefined?{}:{body:JSON.stringify(body)}),redirect:'manual'});}
test('real D1/R2/KV persist shared revisions, workflow choices, encrypted credentials and PNGs across restart',async()=>{
  const dir=await mkdtemp(path.join(tmpdir(),'koma-storage-'));let mf;
  try{
    assert.equal((await readFile(new URL('../src/standalone/schema.sql',import.meta.url),'utf8')).replace(/\r\n/g,'\n').trim(),SCHEMA_SQL.replace(/\r\n/g,'\n').trim());
    mf=await instance(dir);await (await mf.getD1Database('KOMA_DB')).exec(SCHEMA_SQL);const cookie=await login(mf);
    assert.equal((await call(mf,'','/koma/api/gallery')).status,401);
    assert.equal((await call(mf,'','/koma/api/artist-library','GET',undefined,{authorization:'Bearer fixture-api-key'})).status,401);
    assert.equal((await call(mf,cookie,'/koma/api/artist-library','PUT',{revision:0,entries:[]},{origin:'https://other.test'})).status,403);
    const entries=[{id:'artist:1',name:'水彩',prompt:'artist:watercolor, (artist:ink:1.2)'}];
    const edits=await Promise.all([call(mf,cookie,'/koma/api/artist-library','PUT',{revision:0,entries}),call(mf,cookie,'/koma-colab/api/artist-library','PUT',{revision:0,entries})]);
    assert.deepEqual(edits.map(r=>r.status).sort(),[200,409]);
    const shared=await (await call(mf,cookie,'/koma-colab/api/artist-library')).json();assert.equal(shared.revision,1);assert.deepEqual(shared.entries,entries);
    assert.equal((await call(mf,cookie,'/koma-colab/__seed','POST',{name,png,metadata:{prompt:'safe lake',basePrompt:'safe lake',neg:'blurry',seed:'18446744073709551615',steps:8,artist:entries[0],cfg:1,lora_strength:0.7,workflow_hash:'a'.repeat(64),t:1234}})).status,200);
    const gallery=await (await call(mf,cookie,'/koma/api/gallery')).json();assert.equal(gallery.total,1);assert.equal(gallery.items[0].url,'/koma-colab/files/'+name);assert.equal(gallery.items[0].seed,'18446744073709551615');assert.equal(gallery.items[0].workflow_hash,'a'.repeat(64));
    const image=await call(mf,'','/koma-colab/files/'+name,'GET',undefined,{authorization:'Bearer fixture-api-key'});assert.equal(image.status,200);assert.deepEqual(Buffer.from(await image.arrayBuffer()),Buffer.from(png,'base64'));
    assert.equal((await call(mf,'','/koma-colab/files/'+name,'PUT',undefined,{authorization:'Bearer fixture-api-key'})).status,401);
    const tokens={huggingface:'fixture-hf-private',github:'fixture-gh-private'};
    assert.equal((await call(mf,cookie,'/koma/api/workflows/credentials','PUT',{huggingface:'bad\nheader'})).status,400);
    const response=await call(mf,cookie,'/koma/api/workflows/credentials','PUT',tokens);assert.equal(response.status,200);assert.deepEqual(await response.json(),{configured:{huggingface:true,civitai:false,github:true}});
    const kv=await mf.getKVNamespace('KOMA_CONFIG'),encrypted=await kv.get('dependency-credentials:v1');assert.ok(!encrypted.includes(tokens.huggingface)&&!encrypted.includes(tokens.github));
    await call(mf,cookie,'/koma/__deploy','PUT',{KOMA_COLAB_OAUTH:{refresh_token:'fixture-oauth-private'},KOMA_KAGGLE_KERNEL:'sample/kernel'});
    assert.ok(!(await kv.get('deployment-credentials:v1')).includes('fixture-oauth-private'));
    assert.equal((await call(mf,cookie,'/koma/api/settings','PUT',{theme:'dark',gallery_view:'compact'})).status,200);
    const workflow={'1':{class_type:'CLIPTextEncode',inputs:{text:'%prompt%'}}};
    const upload=await call(mf,cookie,'/koma/api/workflows','POST',{name:'推荐工作流',workflow});assert.equal(upload.status,200);
    await call(mf,cookie,'/koma-colab/__select','POST',{name:'推荐工作流'});
    assert.equal((await (await call(mf,cookie,'/koma/api/workflows')).json()).active,null);
    assert.equal((await (await call(mf,cookie,'/koma-colab/api/workflows')).json()).active,'推荐工作流');
    assert.equal((await call(mf,cookie,'/koma/api/workflows','POST',{name:'推荐工作流',workflow,overwrite:true})).status,409);
    assert.equal((await call(mf,cookie,'/koma/api/workflows/check','POST',{name:'推荐工作流'})).status,200);
    await mf.dispose();mf=await instance(dir);
    assert.deepEqual((await (await call(mf,cookie,'/koma/api/artist-library')).json()).entries,entries);
    assert.equal((await (await call(mf,cookie,'/koma/api/gallery')).json()).total,1);
    assert.equal((await (await call(mf,cookie,'/koma/api/workflows')).json()).names.length,1);
    assert.equal((await (await call(mf,cookie,'/koma-colab/api/workflows')).json()).active,'推荐工作流');
    assert.equal((await (await call(mf,cookie,'/koma/api/settings')).json()).settings.theme,'dark');
    assert.equal((await (await call(mf,cookie,'/koma/api/workflows/credentials')).json()).configured.huggingface,true);
    assert.equal((await (await call(mf,cookie,'/koma/__deploy')).json()).KOMA_COLAB_OAUTH.refresh_token,'fixture-oauth-private');
    assert.equal((await call(mf,cookie,'/koma-colab/files/'+name)).status,200);
  }finally{if(mf)await mf.dispose();await cleanup(dir);}
});
test('cached PNG status requires a visible gallery row and only reads same-provider R2 metadata',async()=>{
  const dir=await mkdtemp(path.join(tmpdir(),'koma-storage-'));let mf;
  try{
    mf=await instance(dir);
    const db=await mf.getD1Database('KOMA_DB'),bucket=await mf.getR2Bucket('KOMA_IMAGES');
    await db.exec(SCHEMA_SQL);
    const cookie=await login(mf),route='/api/gallery/colab/'+name+'/cached',url='/koma-colab'+route;
    const key='images/colab/'+name;
    assert.equal((await call(mf,'',url)).status,401);
    assert.equal((await call(mf,cookie,url,'POST')).status,405);
    assert.equal((await call(mf,cookie,url.replace(name,'invalid.png'))).status,400);
    assert.equal((await call(mf,cookie,url.replace('.png','.mp4'))).status,400);
    assert.deepEqual(await (await call(mf,cookie,url)).json(),{cached:false});
    await bucket.put(key,Buffer.from(png,'base64'));
    assert.deepEqual(await (await call(mf,cookie,url)).json(),{cached:false});
    assert.equal((await call(mf,cookie,'/koma-colab/__seed','POST',{name,png})).status,200);
    assert.equal((await call(mf,cookie,'/koma'+route)).status,404);
    const cached=await call(mf,cookie,url);
    assert.equal(cached.headers.get('cache-control'),'no-store');
    assert.deepEqual(await cached.json(),{cached:true});

    // The handler must also work without a body reader or a runtime binding.
    const heads=[];
    const env={KOMA_DB:db,KOMA_IMAGES:{head:k=>{heads.push(k);return bucket.head(k);}}};
    const ctx={env,provider:'colab',request:new Request(origin+url),auth:{session:true}};
    assert.deepEqual(await (await handleStorageApi(ctx,route)).json(),{cached:true});
    assert.deepEqual(heads,[key]);
    await bucket.delete(key);
    assert.deepEqual(await (await call(mf,cookie,url)).json(),{cached:false});
    await bucket.put(key,Buffer.from(png,'base64'));
    await db.prepare('INSERT INTO gallery_deleted VALUES (?,?,?)').bind('colab',name,Date.now()).run();
    assert.deepEqual(await (await call(mf,cookie,url)).json(),{cached:false});
  }finally{if(mf)await mf.dispose();await cleanup(dir);}
});
test('permanent D1 tombstones defeat delayed R2 upload and repeated imports; deletion remains available offline',async()=>{
  const dir=await mkdtemp(path.join(tmpdir(),'koma-tombstone-'));let mf;
  try{
    mf=await instance(dir);await (await mf.getD1Database('KOMA_DB')).exec(SCHEMA_SQL);const cookie=await login(mf);
    const raceName='koma_1700000001_deadbeef.png';
    const race=await call(mf,cookie,'/koma-colab/__seed','POST',{name:raceName,png,race:true});assert.equal(race.status,409);
    const r2=await mf.getR2Bucket('KOMA_IMAGES');assert.equal(await r2.head('images/colab/'+raceName),null);
    assert.equal((await call(mf,cookie,'/koma-colab/files/'+raceName)).status,404);
    await call(mf,cookie,'/koma-colab/__seed','POST',{name,png});
    assert.equal((await call(mf,cookie,'/koma/api/gallery/colab/'+name,'DELETE')).status,404);
    assert.equal((await call(mf,cookie,'/koma-colab/api/gallery/colab/'+name,'DELETE')).status,200);
    assert.equal((await (await call(mf,cookie,'/koma-colab/api/gallery/colab/'+name,'DELETE')).json()).deleted,false);
    assert.equal((await call(mf,cookie,'/koma-colab/__seed','POST',{name,png})).status,409);
    assert.equal((await call(mf,cookie,'/koma-colab/files/'+name)).status,404);
    assert.equal((await (await call(mf,cookie,'/koma/api/gallery')).json()).total,0);
    assert.equal((await call(mf,cookie,'/koma/api/gallery?limit=0')).status,400);
  }finally{if(mf)await mf.dispose();await cleanup(dir);}
});
test('signed cookies reject tampering/expiry and persistent D1 login limits reject the sixth attempt',async()=>{
  const dir=await mkdtemp(path.join(tmpdir(),'koma-auth-'));let mf;
  try{
    mf=await instance(dir);await (await mf.getD1Database('KOMA_DB')).exec(SCHEMA_SQL);const cookie=await login(mf);
    assert.equal((await call(mf,cookie+'broken','/koma/api/gallery')).status,401);
    const expired=await makeSessionToken({KOMA_SECRET:'fixture-secret'},Math.floor(Date.now()/1000)-1);
    assert.equal((await call(mf,'koma_session='+expired,'/koma/api/gallery')).status,401);
    const invalid=await mf.dispatchFetch(origin+'/koma/login',{method:'POST',headers:{origin:'https://other.test'},body:'password=fixture-password'});assert.equal(invalid.status,403);
    for(let i=0;i<5;i++){const r=await mf.dispatchFetch(origin+'/koma/login',{method:'POST',headers:{origin,'cf-connecting-ip':'test-remote-ip'},body:'password=wrong'});assert.equal(r.status,i===4?429:200);}
    assert.equal((await mf.dispatchFetch(origin+'/koma/login',{method:'POST',headers:{origin,'cf-connecting-ip':'test-remote-ip'},body:'password=fixture-password'})).status,429);
    const out=await call(mf,cookie,'/koma/logout');assert.equal(out.status,302);assert.match(out.headers.get('set-cookie'),/Max-Age=0/);
  }finally{if(mf)await mf.dispose();await cleanup(dir);}
});
