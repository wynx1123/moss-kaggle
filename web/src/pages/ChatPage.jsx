import React,{useEffect,useRef,useState} from 'react';
import {ImagePlus,X} from 'lucide-react';
import {StudioApi} from '../api.js';
import {CHAT_PRESETS,MAX_CHAT_IMAGES,buildUserMessageContent,chatRoute,encodeChatImageFile,markdownBlocks,messageImages,messageText,qwenChatOptions,streamChat} from '../studioUtils.js';
import ModelSwitcherBar from '../components/ModelSwitcherBar.jsx';
function InlineText({text}) {return String(text).split(/(\*\*[^*]+\*\*|\x60[^\x60]+\x60)/g).map((part,index)=>part.startsWith('**')?<strong key={index}>{part.slice(2,-2)}</strong>:part.charCodeAt(0)===96?<code key={index}>{part.slice(1,-1)}</code>:part);}
export function MarkdownMessage({content}) {return <div className="ms-markdown">{markdownBlocks(content).map((block,index)=>block.type==='code'?<pre key={index}><span className="ms-code-language">{block.language || 'text'}</span><code>{block.text.split(/("[^"\n]*"|'[^'\n]*'|\b(?:const|let|return|function|def|class|import|from|true|false|null|if|else)\b|\b\d+(?:\.\d+)?\b)/g).map((part,i)=><span key={i} className={/^(const|let|return|function|def|class|import|from|true|false|null|if|else)$/.test(part)?'ms-code-keyword':/^["']/.test(part)?'ms-code-string':/^\d/.test(part)?'ms-code-number':undefined}>{part}</span>)}</code></pre>:block.type==='heading'?<h3 key={index}><InlineText text={block.text}/></h3>:<p key={index}><InlineText text={block.text || ' '}/></p>)}</div>;}
export default function ChatPage({llmNodeId='',status,llmNodes,external,onImage,onStoryboard,onVideo,onToast,deployedModel,setDeployedModel}) {
  const [items,setItems]=useState([]),[current,setCurrent]=useState(null),[messages,setMessages]=useState([]),[draft,setDraft]=useState(''),[pendingImages,setPendingImages]=useState([]),[encodingImages,setEncodingImages]=useState(false),[dragOver,setDragOver]=useState(false),[title,setTitle]=useState(''),[preset,setPreset]=useState(CHAT_PRESETS[0].id),[model,setModel]=useState(''),[busy,setBusy]=useState(false),[error,setError]=useState('');const abort=useRef(null),tail=useRef(null),fileInput=useRef(null);
  const [thinking,setThinking]=useState(false);
  useEffect(() => {
    if (!deployedModel) return;
    if (!external && deployedModel.nodeId === llmNodeId) {
      setModel(deployedModel.model);
      setThinking(false);
      setError('');
    }
    setDeployedModel(null);
  }, [deployedModel, setDeployedModel, external, llmNodeId]);
  const chatOptions=qwenChatOptions({status,nodes:llmNodes,nodeId:llmNodeId,model,external,thinking});
  const refresh=async()=>{try{const data=await StudioApi.listConversations();setItems(data.items || []);}catch(failure){setError(failure.message);}};
  useEffect(()=>{void refresh();return()=>abort.current?.abort();},[]);useEffect(()=>{tail.current?.scrollIntoView({block:'nearest'});},[messages]);
  const addImageFiles=async fileList=>{
    const files=Array.from(fileList || []).filter(Boolean);
    if(!files.length||busy)return;
    const room=Math.max(0,MAX_CHAT_IMAGES-pendingImages.length);
    if(!room){setError(`每次最多附加 ${MAX_CHAT_IMAGES} 张图片`);return;}
    setError('');setEncodingImages(true);
    try{
      const encoded=[];
      for(const file of files.slice(0,room))encoded.push(await encodeChatImageFile(file));
      if(files.length>room)onToast?.(`已达到单条上限，只保留前 ${room} 张图片`);
      setPendingImages(prev=>[...prev,...encoded].slice(0,MAX_CHAT_IMAGES));
    }catch(failure){setError(failure.message);}
    finally{setEncodingImages(false);}
  };
  const handlePaste=event=>{
    const items=Array.from(event.clipboardData?.items || []);
    const pastedFiles=items.filter(item=>item.kind==='file'&&item.type.startsWith('image/')).map(item=>item.getAsFile()).filter(Boolean);
    const fallbackFiles=pastedFiles.length?pastedFiles:Array.from(event.clipboardData?.files || []).filter(file=>file.type.startsWith('image/'));
    if(!fallbackFiles.length)return;
    if(!event.clipboardData?.getData('text/plain'))event.preventDefault();
    void addImageFiles(fallbackFiles);
  };
  const handleDrop=event=>{
    event.preventDefault();setDragOver(false);
    const files=Array.from(event.dataTransfer?.files || []).filter(file=>file.type.startsWith('image/'));
    if(files.length)void addImageFiles(files);
  };
  const select=async id=>{if(busy)return;setError('');try{const data=await StudioApi.getConversation(id);const item=data.item || data;setCurrent(item);setMessages(item.messages || []);setTitle(item.title || '');setModel(item.model || '');}catch(failure){setError(failure.message);}};
  const create=async()=>{const data=await StudioApi.createConversation({title:'新的创作对话',messages:[],system_prompt:CHAT_PRESETS.find(item=>item.id===preset).prompt,model});const item=data.item || data;setCurrent(item);setMessages([]);setTitle(item.title);await refresh();return item;};
  const send=async event=>{event.preventDefault();if((!draft.trim()&&!pendingImages.length)||busy||encodingImages)return;setBusy(true);setError('');const controller=new AbortController();abort.current=controller;let conversation=current,answer='';const sentText=draft.trim(),sentImages=[...pendingImages],content=buildUserMessageContent(sentText,sentImages),next=[...messages.filter(item=>item.role!=='system'),{role:'user',content}];setMessages([...next,{role:'assistant',content:''}]);setDraft('');setPendingImages([]);
    try{if(!conversation)conversation=await create();setMessages([...next,{role:'assistant',content:''}]);const system=conversation.system_prompt || CHAT_PRESETS.find(item=>item.id===preset).prompt;await streamChat({conversation_id:conversation.id,chat_template_kwargs:chatOptions,...chatRoute(llmNodeId,model),messages:[{role:'system',content:system},...next]},{external,signal:controller.signal,onText:text=>{answer+=text;setMessages([...next,{role:'assistant',content:answer}]);}});}
    catch(failure){setError(failure.name==='AbortError'?'已停止生成；已收到的内容仍保留。':failure.message);}
    finally{if(conversation){try{const autoTitle=sentText.slice(0,36) || '[图片对话]';const saved=await StudioApi.saveConversation(conversation.id,{...conversation,title:conversation.title==='新的创作对话'?autoTitle:conversation.title,model,messages:answer?[...next,{role:'assistant',content:answer}]:next});setCurrent(saved.item || conversation);setTitle(saved.item?.title || conversation.title);await refresh();}catch(failure){setError('保存对话失败：'+failure.message);}}setBusy(false);abort.current=null;}
  };
  const saveTitle=async()=>{if(!current||!title.trim())return;try{const data=await StudioApi.saveConversation(current.id,{...current,title:title.trim(),messages});setCurrent(data.item || {...current,title});await refresh();}catch(failure){setError(failure.message);}};
  const remove=async()=>{if(!current||busy)return;try{await StudioApi.deleteConversation(current.id);setCurrent(null);setMessages([]);setTitle('');await refresh();}catch(failure){setError(failure.message);}};
  return <div className="ms-chat-page"><aside className="ms-card ms-chat-list"><div className="ms-card-head"><h2>对话档案</h2><button type="button" className="ms-btn ms-btn-sm" disabled={busy} onClick={()=>create().catch(failure=>setError(failure.message))}>新建</button></div><label className="ms-label">创作预设</label><select className="ms-select" value={preset} disabled={busy} onChange={event=>setPreset(event.target.value)}>{CHAT_PRESETS.map(item=><option key={item.id} value={item.id}>{item.name}</option>)}</select><p className="ms-hint">预设应用于新对话。历史消息由服务端保存。</p><div className="ms-stack">{items.map(item=><button key={item.id} className={'ms-conversation '+(current?.id===item.id?'active':'')} type="button" disabled={busy} onClick={()=>select(item.id)}><span>{item.title || '未命名对话'}</span><small>{new Date(item.updated_at || item.created_at || Date.now()).toLocaleDateString('zh-CN')}</small></button>)}</div></aside><section className="ms-card ms-chat-main"><div className="ms-chat-head"><div><h1>创作副驾驶</h1></div><div className="ms-stack" style={{gap:6,alignItems:'flex-end'}}><input className="ms-input ms-mono" aria-label="LLM 模型" placeholder="模型 ID（留空使用已加载模型）" value={model} disabled={busy} onChange={event=>setModel(event.target.value)}/><ModelSwitcherBar kind="llm" nodeId={llmNodeId} currentModel={model} onSelectModel={setModel} onToast={onToast}/></div></div>{current&&<div className="ms-row"><input className="ms-input" aria-label="对话标题" value={title} onChange={event=>setTitle(event.target.value)}/><button className="ms-btn ms-btn-sm" disabled={busy} onClick={saveTitle}>改名</button><button className="ms-btn ms-btn-sm" disabled={busy} onClick={remove}>删除</button></div>}{error&&<div className="ms-alert bad" role="alert">{error}</div>}<div className="ms-chat-messages" aria-live="polite">{!messages.length&&<div className="ms-chat-empty"><span>从一个镜头开始。</span><p>写下场景、人物或情绪，或上传/粘贴图片，让对话变成可继续制作的分镜与运镜稿。</p></div>}{messages.filter(item=>item.role!=='system').map((message,index)=>{const images=messageImages(message.content),text=messageText(message.content);return <article key={index} className={'ms-chat-message '+message.role}><small>{message.role==='user'?'你':'KOMA · LLM'}</small>{images.length>0&&<div className="ms-chat-images">{images.map((src,imgIdx)=><img key={imgIdx} src={src} alt={`对话图片 ${imgIdx+1}`}/>)}</div>}{(text||!images.length)&&<MarkdownMessage content={text || (busy?'正在思考…':'')}/>}{message.role==='assistant'&&text&&<div className="ms-row ms-chat-actions"><button className="ms-btn ms-btn-sm" disabled={busy} onClick={()=>onImage(text)}>送到创作台</button><button className="ms-btn ms-btn-sm" disabled={busy} onClick={()=>onStoryboard(text)}>解析分镜队列</button><button className="ms-btn ms-btn-sm" disabled={busy} onClick={()=>onVideo(text)}>送到视频工坊</button></div>}</article>;})}<div ref={tail}/></div><form className={'ms-chat-compose'+(dragOver?' drag-over':'')} onSubmit={send} onDragOver={event=>{event.preventDefault();setDragOver(true);}} onDragLeave={event=>{if(!event.currentTarget.contains(event.relatedTarget))setDragOver(false);}} onDrop={handleDrop}><input ref={fileInput} type="file" accept="image/png,image/jpeg,image/webp,image/gif" multiple hidden onChange={event=>{void addImageFiles(event.target.files);event.target.value='';}}/>{pendingImages.length>0&&<div className="ms-chat-attach-strip" aria-label="待发送图片">{pendingImages.map((src,idx)=><div key={idx} className="ms-chat-thumb"><img src={src} alt={`待发送图片 ${idx+1}`}/><button type="button" className="ms-chat-thumb-remove" aria-label={`移除图片 ${idx+1}`} onClick={()=>setPendingImages(prev=>prev.filter((_,i)=>i!==idx))}><X size={12}/></button></div>)}</div>}<textarea className="ms-textarea" aria-label="对话内容" placeholder="描述一个场景，粘贴或上传图片，或整理分镜脚本…" value={draft} disabled={busy} onPaste={handlePaste} onChange={event=>setDraft(event.target.value)} onKeyDown={event=>{if(event.key==='Enter'&&(event.ctrlKey||event.metaKey)){event.preventDefault();event.currentTarget.form.requestSubmit();}}}/><div className="ms-row" style={{justifyContent:'space-between',gap:8}}><div className="ms-row" style={{gap:8}}><button type="button" className="ms-btn ms-btn-sm" disabled={busy||encodingImages||pendingImages.length>=MAX_CHAT_IMAGES} onClick={()=>fileInput.current?.click()}><ImagePlus size={14}/> {encodingImages?'处理图片…':'上传图片'}</button>{chatOptions&&<select className="ms-select" aria-label="回答模式" style={{width:'auto'}} value={thinking?'deep':'fast'} disabled={busy} onChange={event=>setThinking(event.target.value==='deep')}>
          <option value="fast">快速回答</option>
          <option value="deep">深度思考</option>
        </select>}<span className="ms-hint">支持 Ctrl+V 贴图 · {pendingImages.length}/{MAX_CHAT_IMAGES} · Ctrl/⌘+Enter 发送</span></div>{busy?<button className="ms-btn" type="button" onClick={()=>abort.current?.abort()}>停止生成</button>:<button className="ms-btn ms-btn-primary" disabled={encodingImages||(!draft.trim()&&!pendingImages.length)} type="submit">发送</button>}</div></form></section></div>;
}
