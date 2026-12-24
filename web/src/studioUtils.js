import {parseBatchPrompts} from './promptParser.js';
import { chatEvent, chatPayload } from './externalApi.js';
export const MAX_CHAT_IMAGES = 4;
const ALLOWED_CHAT_IMAGE_TYPES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif']);
export function messageText(content) {
  if (typeof content === 'string') return content;
  if (!Array.isArray(content)) return '';
  return content.filter(part => part?.type === 'text' && typeof part.text === 'string').map(part => part.text).join('\n');
}
export function messageImages(content) {
  if (!Array.isArray(content)) return [];
  return content.filter(part => part?.type === 'image_url' && typeof part.image_url?.url === 'string').map(part => part.image_url.url);
}
export function buildUserMessageContent(text, images = []) {
  const trimmed = String(text || '').trim();
  const urls = Array.isArray(images) ? images.filter(url => typeof url === 'string' && url.startsWith('data:image/')) : [];
  if (!urls.length) return trimmed;
  const parts = urls.map(url => ({ type: 'image_url', image_url: { url } }));
  if (trimmed) parts.push({ type: 'text', text: trimmed });
  return parts;
}
export function isMmprojFilename(name) {
  return /(?:^|\/)mmproj[^/]*\.gguf$/i.test(String(name || '').trim());
}
export async function encodeChatImageFile(file, { maxEdge = 1280, quality = 0.86 } = {}) {
  if (!file || typeof file.size !== 'number') throw new Error('无效的图片文件');
  const mime = String(file.type || '').toLowerCase();
  if (mime && !ALLOWED_CHAT_IMAGE_TYPES.has(mime)) throw new Error('仅支持 PNG、JPEG、WEBP 或 GIF 图片');
  if (file.size > 12 * 1024 * 1024) throw new Error('单张对话图片不能超过 12 MB');
  const rawDataUrl = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(new Error('读取图片失败'));
    reader.readAsDataURL(file);
  });
  if (!/^data:image\/(?:png|jpe?g|webp|gif);base64,/i.test(rawDataUrl)) {
    throw new Error('仅支持 PNG、JPEG、WEBP 或 GIF 图片');
  }
  if (mime === 'image/gif' || typeof Image === 'undefined' || typeof document === 'undefined') {
    return rawDataUrl;
  }
  try {
    const img = await new Promise((resolve, reject) => {
      const el = new Image();
      el.onload = () => resolve(el);
      el.onerror = () => reject(new Error('图片解码失败'));
      el.src = rawDataUrl;
    });
    const w = img.naturalWidth || 0;
    const h = img.naturalHeight || 0;
    if (!w || !h || (Math.max(w, h) <= maxEdge && file.size <= 350 * 1024)) {
      return rawDataUrl;
    }
    const scale = Math.min(1, maxEdge / Math.max(w, h));
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(w * scale));
    canvas.height = Math.max(1, Math.round(h * scale));
    const ctx = canvas.getContext('2d');
    if (!ctx) return rawDataUrl;
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
    const out = canvas.toDataURL('image/jpeg', quality);
    return out.length < rawDataUrl.length || Math.max(w, h) > maxEdge ? out : rawDataUrl;
  } catch {
    return rawDataUrl;
  }
}
export function creativePrompt(text) {const first=parseBatchPrompts(text)[0];return {prompt:first?.prompt || String(text).trim(),negative_prompt:first?.negative_prompt || ''};}
export const CHAT_PRESETS = [
  { id:'storyboard', name:'MOSS 动漫分镜师', prompt:'你是 MOSS 动漫分镜师。把创意拆成连续分镜，每镜使用 ### 分镜 N 标题、正向：英文提示词、负向：英文负向词，保持角色外观与服装一致。' },
  { id:'tags', name:'Danbooru 标签翻译官', prompt:'将用户中文描述转换为精确的英文 Danbooru 标签，以逗号分隔。保留角色、服装、构图、光线细节，并单独提供负向词。' },
  { id:'camera', name:'H3 运镜脚本师', prompt:'你是视频运镜导演。编写可执行的英文视频提示词，依次交代主体、动作、镜头运动、景深、照明和时间连续性；避免突然切镜。' },
];
export function parseSSEEvent(block, protocol) {
  const data=String(block).split(/\r?\n/).filter(line=>line.startsWith('data:')).map(line=>line.slice(5).trimStart()).join('\n');
  if (!data) return null;
  if (data.trim()==='[DONE]') return {done:true};
  const value=JSON.parse(data);
  if(!protocol && value.error) throw new Error(typeof value.error==='string'?value.error:value.error.message || '对话失败');
  return chatEvent(protocol, value);
}
const thinkingModels = new Set([
  'qwen3.5-35b-a3b-uncensored-q5', 'qwen3.5-35b-a3b-uncensored-q6',
  'qwen4-35b-a3b-rp-uncensored-q5',
]);

export function chatRoute(nodeId, model) {
  return { ...(nodeId ? { node_id: nodeId } : {}), ...(model ? { model } : {}) };
}

// With automatic routing, Studio uses the LLM pool if configured. A typed model ID
// alone does not tell us which chat template is loaded on the gateway.
export function qwenChatOptions({status, nodes, nodeId, model, external, thinking = false}) {
  if (external || (!nodeId && !Array.isArray(nodes))) return undefined;
  let loaded;
  if (nodeId === 'primary' || (!nodeId && !nodes.length)) {
    if (status?.phase === 'ready' && status.llm_ready) loaded = status.loaded_llm;
  } else {
    const target = nodeId ? nodes?.find(node => node.id === nodeId) : nodes.length === 1 ? nodes[0] : null;
    if (target?.health?.online) loaded = target.health.loaded_llm;
  }
  if (!thinkingModels.has(loaded) || (model?.trim() && model.trim() !== loaded)) return undefined;
  return {enable_thinking: thinking === true};
}

export async function streamChat(payload,{signal,onText,fetcher=fetch,external}={}) {
  const path = external ? 'api/studio/external/chat' : 'api/studio/chat';
  const request = external ? { revision: external.revision, payload: chatPayload(external.protocol, payload.messages) } : { ...payload, stream:true };
  const response=await fetcher(path,{method:'POST',credentials:'same-origin',cache:'no-store',headers:{'content-type':'application/json'},body:JSON.stringify(request),signal});
  if(!response.ok) {const data=await response.json().catch(()=>({}));throw new Error(data.error?.message || data.error || data.detail || 'HTTP '+response.status);}
  if(!response.body) throw new Error('服务器没有返回流式响应');
  if(!(response.headers.get('content-type') || '').includes('text/event-stream')) {const data=await response.json();const content=external ? chatEvent(external.protocol,data).text : data.choices?.[0]?.message?.content || data.content;if(!content)throw new Error('响应缺少对话内容');onText?.(content);return content;}
  const reader=response.body.getReader(),decoder=new TextDecoder();let buffer='',result='',finished=false;
  const consume=block=>{const event=parseSSEEvent(block,external?.protocol);if(event?.text){result+=event.text;onText?.(event.text);}if(event?.finished || event?.done)finished=true;return event?.done;};
  try {reading: while(true){const {done,value}=await reader.read();buffer+=decoder.decode(value,{stream:!done});let match;while((match=/\r?\n\r?\n/.exec(buffer))){const block=buffer.slice(0,match.index);buffer=buffer.slice(match.index+match[0].length);if(consume(block))break reading;}if(done){if(buffer.trim())consume(buffer);break;}}}finally{await reader.cancel().catch(()=>{});reader.releaseLock();}
  if(!finished)throw new Error('对话流提前结束，已收到的内容仍保留；可继续发送消息。');
  if(external && !result)throw new Error('外部对话未返回文字');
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
