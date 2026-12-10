import {parseBatchPrompts} from './promptParser.js';
export function creativePrompt(text) {const first=parseBatchPrompts(text)[0];return {prompt:first?.prompt || String(text).trim(),negative_prompt:first?.negative_prompt || ''};}
export const CHAT_PRESETS = [
  { id:'storyboard', name:'MOSS 动漫分镜师', prompt:'你是 MOSS 动漫分镜师。把创意拆成连续分镜，每镜使用 ### 分镜 N 标题、正向：英文提示词、负向：英文负向词，保持角色外观与服装一致。' },
  { id:'tags', name:'Danbooru 标签翻译官', prompt:'将用户中文描述转换为精确的英文 Danbooru 标签，以逗号分隔。保留角色、服装、构图、光线细节，并单独提供负向词。' },
  { id:'camera', name:'H3 运镜脚本师', prompt:'你是视频运镜导演。编写可执行的英文视频提示词，依次交代主体、动作、镜头运动、景深、照明和时间连续性；避免突然切镜。' },
];
export function parseSSEEvent(block) {
  const data=String(block).split(/\r?\n/).filter(line=>line.startsWith('data:')).map(line=>line.slice(5).trimStart()).join('\n');
  if (!data) return null;
  if (data.trim()==='[DONE]') return {done:true};
  const value=JSON.parse(data);
  if(value.error) throw new Error(typeof value.error==='string'?value.error:value.error.message || '对话失败');
  return {text:value.choices?.[0]?.delta?.content ?? value.choices?.[0]?.message?.content ?? '',done:false,finished:Boolean(value.choices?.[0]?.finish_reason)};
}
export async function streamChat(payload,{signal,onText,fetcher=fetch}={}) {
  const response=await fetcher('api/studio/chat',{method:'POST',credentials:'same-origin',cache:'no-store',headers:{'content-type':'application/json'},body:JSON.stringify({...payload,stream:true}),signal});
  if(!response.ok) {const data=await response.json().catch(()=>({}));throw new Error(data.error?.message || data.error || data.detail || 'HTTP '+response.status);}
  if(!response.body) throw new Error('服务器没有返回流式响应');
  if(!(response.headers.get('content-type') || '').includes('text/event-stream')) {const data=await response.json();const content=data.choices?.[0]?.message?.content || data.content;if(content==null)throw new Error('响应缺少对话内容');onText?.(content);return content;}
  const reader=response.body.getReader(),decoder=new TextDecoder();let buffer='',result='',finished=false;
  const consume=block=>{const event=parseSSEEvent(block);if(event?.text){result+=event.text;onText?.(event.text);}if(event?.finished)finished=true;return event?.done;};
  try {while(true){const {done,value}=await reader.read();buffer+=decoder.decode(value,{stream:!done});let match;while((match=/\r?\n\r?\n/.exec(buffer))){const block=buffer.slice(0,match.index);buffer=buffer.slice(match.index+match[0].length);if(consume(block)){await reader.cancel();return result;}}if(done){if(buffer.trim())consume(buffer);break;}}}finally{reader.releaseLock();}
  if(!finished)throw new Error('对话流提前结束，已收到的内容仍保留；可继续发送消息。');
  return result;
}
export function markdownBlocks(content) {
  const lines=String(content || '').split(/\r?\n/),blocks=[];let code=null;
  for(const line of lines){if(line.startsWith(String.fromCharCode(96).repeat(3))){if(code){blocks.push(code);code=null;}else code={type:'code',language:line.slice(3).trim(),text:''};continue;}if(code){code.text+=(code.text?'\n':'')+line;continue;}const heading=/^(#{1,3})\s+(.*)$/.exec(line);blocks.push(heading?{type:'heading',level:heading[1].length,text:heading[2]}:{type:'text',text:line});}
  if(code)blocks.push(code);return blocks;
}
export function validateServerUrl(raw) {const value=new URL(String(raw).trim());if(!['http:','https:'].includes(value.protocol)||value.username||value.password||value.search||value.hash)throw new Error('服务器地址必须为无凭据的 HTTP(S) 地址');return value.href.replace(/\/$/,'')+'/';}
export function normalizeWorkflowForm(data={}) {const source=data.form || data;const fields=(Array.isArray(source.fields)?source.fields:(source.groups || []).flatMap(group=>(group.fields || []).map(field=>({...field,group:group.title})))).map(field=>({...field,key:field.key || field.id}));return {...source,fields,values:{...(source.overrides ?? source.values ?? {})},locked:Array.isArray(source.locked)?source.locked:fields.filter(field=>field.locked).map(field=>field.key),hidden:Array.isArray(source.hidden)?source.hidden:fields.filter(field=>field.hidden).map(field=>field.key)};}
export function workflowFormWarning(form) {return form?.verified===false || form?.unverified || form?.offline ? form.warning || '尚未连接 GPU 核验节点选项与范围；离线保存仅检查基础类型。连接后请重新读取。' : '';}
export function stripSecrets(value) {if(Array.isArray(value))return value.map(stripSecrets);if(value&&typeof value==='object')return Object.fromEntries(Object.entries(value).filter(([key])=>!/password|secret|token|api[_-]?key|credential|authorization|cookie|oauth|private[_-]?key/i.test(key)).map(([key,item])=>[key,stripSecrets(item)]));return value;}
