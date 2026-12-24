'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {createParser,generate} = require('../panel/progress.js');
const event = (kind,seq,data={},job='mine') => `event: ${kind}\r\ndata: ${JSON.stringify({job_id:job,seq,...data})}\r\n\r\n`;
function stream(text){
  const bytes = new TextEncoder().encode(text);
  return new Response(new ReadableStream({start(controller){
    for(let i=0;i<bytes.length;i+=3) controller.enqueue(bytes.slice(i,i+3));
    controller.close();
  }}),{headers:{'content-type':'text/event-stream'}});
}
test('parser handles split CRLF, comments and multiline JSON',()=>{
  const events=[]; let beats=0;
  const parse=createParser((kind,data)=>events.push({kind,data}),()=>beats++);
  const text=': keep-alive\r\n\r\nevent: progress\r\ndata: {"phase":\r\ndata: "采样中"}\r\n\r\n';
  for(const char of text) parse(char);
  assert.equal(beats,1); assert.deepEqual(events,[{kind:'progress',data:{phase:'采样中'}}]);
});
test('stream decodes split UTF8, ignores duplicate seq and delivers final',async()=>{
  let posts=0; const steps=[];
  global.fetch=async()=>{posts++;return stream(event('progress',1,{phase:'采样中',current:3,total:8})+
    event('progress',1,{current:99,total:100})+event('final',2,{data:[{url:'https://test/image.png'}]}));};
  const result=await generate({prompt:'x'},{onProgress:p=>steps.push(p)});
  assert.equal(posts,1); assert.equal(steps.length,1); assert.equal(steps[0].phase,'采样中');
  assert.equal(result.j.data[0].url,'https://test/image.png');
});
test('no heartbeat is reported before any response arrives',async()=>{
  let resolve,beats=0;
  global.fetch=()=>new Promise(r=>{resolve=r;});
  const work=generate({prompt:'x'},{onHeartbeat:()=>beats++});
  await Promise.resolve(); assert.equal(beats,0);
  resolve(stream(event('final',1,{data:[{url:'image'}]})));
  await work; assert.ok(beats>0);
});
test('only 404/405 permit a single legacy retry',async()=>{
  for(const status of [404,405]){
    const calls=[];
    global.fetch=async url=>{calls.push(url); return calls.length===1 ? new Response('',{status}) : Response.json({data:[{url:'image'}]});};
    await generate({prompt:'x'},{});
    assert.deepEqual(calls,['api/generate-stream','api/generate']);
  }
});
test('network failures, EOF, mismatched jobs and server errors never resubmit',async()=>{
  for(const fake of [()=>{throw new TypeError('network failed');},()=>stream(event('progress',1,{current:3,total:8})),
    ()=>stream(event('progress',1,{},'other')+event('final',2,{},'mine')),
    ()=>stream(event('error',1,{message:'engine failed'})),()=>new Response('unavailable',{status:502})]){
    let posts=0;global.fetch=async()=>{posts++;return fake();};
    await assert.rejects(generate({prompt:'x'},{}));assert.equal(posts,1);
  }
});
test('user cancellation aborts the request without a second POST',async()=>{
  let posts=0;
  global.fetch=async (url,{signal})=>{posts++; return await new Promise((resolve,reject)=>{
    signal.addEventListener('abort',()=>reject(new DOMException('cancelled','AbortError')),{once:true});
  });};
  const controller=new AbortController();const pending=generate({prompt:'x'},{signal:controller.signal});
  controller.abort();await assert.rejects(pending,{name:'AbortError'});assert.equal(posts,1);
});

test('final result and server errors settle even when stream cancellation never settles',async()=>{
  for(const kind of ['final','error']){
    let posts=0,cancelled=0,released=0;
    global.fetch=async()=>{posts++;return {
      status:200,ok:true,headers:new Headers({'content-type':'text/event-stream'}),
      body:{getReader:()=>({
        read:async()=>({done:false,value:new TextEncoder().encode(event(kind,1,kind==='final'?{data:[{url:'image'}]}:{message:'engine failed'}))}),
        cancel:()=>{cancelled++;return new Promise(()=>{});},
        releaseLock:()=>{released++;}
      })}
    };};
    const work=generate({prompt:'x'},{});
    let deadline;
    const watchdog=new Promise((resolve,reject)=>{deadline=setTimeout(()=>reject(new Error('stream cleanup blocked the result')),150);});
    try{
      if(kind==='final') assert.equal((await Promise.race([work,watchdog])).j.data[0].url,'image');
      else await assert.rejects(Promise.race([work,watchdog]),/engine failed/);
      assert.equal(posts,1);assert.equal(cancelled,1);assert.equal(released,1);
    }finally{clearTimeout(deadline);}
  }
});

test('disconnect after the gateway accepted a job reports its job id for recovery, never resubmits',async()=>{
  // EOF mid-stream
  let posts=0;
  global.fetch=async()=>{posts++;return stream(event('progress',1,{phase:'采样中',current:3,total:8},'job-1'));};
  await assert.rejects(generate({prompt:'x'},{}),error=>error.jobId==='job-1'&&error.disconnected===true&&/请勿重复提交/.test(error.message));
  // network error while reading
  global.fetch=async()=>{posts++;let sent=false;return {status:200,ok:true,headers:new Headers({'content-type':'text/event-stream'}),
    body:{getReader:()=>({read:async()=>{ if(sent) throw new TypeError('network lost'); sent=true; return {done:false,value:new TextEncoder().encode(event('progress',1,{},'job-2'))}; },
      cancel:()=>Promise.resolve(),releaseLock:()=>{}})}};};
  await assert.rejects(generate({prompt:'x'},{}),error=>error.jobId==='job-2'&&error.disconnected===true);
  assert.equal(posts,2);
  // engine errors and pre-acceptance failures carry no job id
  global.fetch=async()=>stream(event('error',1,{message:'engine failed'},'job-3'));
  await assert.rejects(generate({prompt:'x'},{}),error=>!error.jobId&&/engine failed/.test(error.message));
  global.fetch=async()=>{throw new TypeError('network failed');};
  await assert.rejects(generate({prompt:'x'},{}),error=>!error.jobId);
});
