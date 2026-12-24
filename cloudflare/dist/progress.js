/* Small POST-SSE reader. Progress is never extrapolated from elapsed time. */
(function(root){
  'use strict';
  function createParser(onEvent,onHeartbeat){
    let buffer = '';
    return function feed(text){
      buffer += text;
      if(buffer.length > 256 * 1024) throw new Error('进度响应格式异常');
      let match;
      while((match = /\r?\n\r?\n/.exec(buffer))){
        const block = buffer.slice(0,match.index); buffer = buffer.slice(match.index + match[0].length);
        let kind = 'message', data = [], heartbeat = false;
        for(const line of block.split(/\r?\n/)){
          if(line.startsWith(':')){ heartbeat = true; continue; }
          const colon = line.indexOf(':'), field = colon < 0 ? line : line.slice(0,colon);
          const value = colon < 0 ? '' : line.slice(colon + 1).replace(/^ /,'');
          if(field === 'event') kind = value;
          if(field === 'data') data.push(value);
        }
        if(heartbeat && onHeartbeat) onHeartbeat();
        if(data.length) onEvent(kind,JSON.parse(data.join('\n')));
      }
    };
  }
  const errorText = value => typeof value === 'string' ? value : value?.message || JSON.stringify(value || '请求失败');
  function cancelWithoutWaiting(stream){
    // Fetch body cancellation can remain pending after a final SSE packet.
    // Release transport resources without delaying the result or its error.
    try{Promise.resolve(stream.cancel()).catch(()=>{});}catch{}
  }
  async function generate(body,{signal,onProgress,onHeartbeat}){
    const controller = new AbortController();
    const abort = () => controller.abort(signal.reason);
    if(signal?.aborted) abort(); else signal?.addEventListener('abort',abort,{once:true});
    let reader, timer, timedOut = false, job = null;
    const disconnected = () => {
      // 已被网关接收的任务：断线后 GPU 仍会跑完。带上 job_id，调用方可到最近结果中取回，绝不重复提交。
      const error = new Error(timedOut ? '35 秒未收到进度或心跳，连接可能中断；当前任务不会自动重复提交'
        : '进度连接已断开，当前图片可能仍在生成；请勿重复提交当前任务');
      error.jobId = job; error.disconnected = true;
      return error;
    };
    const touch = (notify=true) => { clearTimeout(timer); timer = setTimeout(() => { timedOut = true; controller.abort(); },35000); if(notify) onHeartbeat?.(); };
    const options = {method:'POST',headers:{'content-type':'application/json','accept':'text/event-stream'},body:JSON.stringify(body),signal:controller.signal};
    try{
      touch(false);
      let response = await fetch('api/generate-stream',options);
      if(response.status === 404 || response.status === 405){
        // Only a missing endpoint is safe to retry through the old protocol.
        // Once an SSE request is accepted, disconnects must never resubmit it.
        if(response.body) cancelWithoutWaiting(response.body); clearTimeout(timer);
        onProgress?.({source:'legacy',phase:'waiting',transport:'unsupported',current:null,total:null,percent:null});
        response = await fetch('api/generate',{...options,headers:{'content-type':'application/json'}});
        if(response.status === 401){ root.location.href = 'login'; throw new Error('登录已失效'); }
        const json = await response.json();
        if(!response.ok || json.error) throw new Error(errorText(json.error || json.detail));
        return {ok:true,status:response.status,j:json};
      }
      if(response.status === 401){ root.location.href = 'login'; throw new Error('登录已失效'); }
      if(!response.ok){
        let json; try{json = await response.json();}catch{}
        throw new Error(errorText(json?.error || json?.detail || `HTTP ${response.status}`));
      }
      if(!response.headers.get('content-type')?.startsWith('text/event-stream') || !response.body) throw new Error('网关未提供流式进度响应，请更新网关；当前请求不会自动重复提交');
      touch();
      let final = null, lastSeq = 0, failure = null;
      const parse = createParser((kind,packet) => {
        if(!packet || typeof packet !== 'object') throw new Error('进度事件格式错误');
        if(packet.job_id){ if(job && job !== packet.job_id) throw new Error('进度事件与当前任务不匹配'); job = packet.job_id; }
        if(Number.isFinite(packet.seq)){ if(packet.seq <= lastSeq) return; lastSeq = packet.seq; }
        if(kind === 'progress') onProgress?.(packet);
        else if(kind === 'final') final = packet;
        else if(kind === 'error') failure = errorText(packet.message);
      },touch);
      reader = response.body.getReader();
      const decoder = new TextDecoder();
      while(!final && !failure){
        let chunk;
        try{ chunk = await reader.read(); }
        catch(error){ if(signal?.aborted || !job) throw error; throw disconnected(); }
        const {value,done} = chunk;
        if(done){ parse(decoder.decode()); break; }
        touch(); parse(decoder.decode(value,{stream:true}));
      }
      if(failure) throw new Error(failure);
      if(!final) throw disconnected();
      return {ok:true,status:200,j:final};
    }catch(error){
      if(timedOut && !error.disconnected) throw new Error('35 秒未收到进度或心跳，连接可能中断；当前任务不会自动重复提交');
      throw error;
    }finally{
      clearTimeout(timer); signal?.removeEventListener('abort',abort);
      if(reader) { cancelWithoutWaiting(reader); try{reader.releaseLock();}catch{} }
    }
  }
  const api = {createParser,generate};
  if(typeof module !== 'undefined' && module.exports) module.exports = api;
  if(root) root.KomaProgress = api;
})(typeof window !== 'undefined' ? window : globalThis);
