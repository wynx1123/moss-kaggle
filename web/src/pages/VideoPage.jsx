import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Film, Sparkles, Upload, Download, ArrowUp, ArrowDown, X, RefreshCw, Play, Layers, Plus, SlidersHorizontal } from 'lucide-react';
import { StudioApi } from '../api.js';
import ModelSwitcherBar from '../components/ModelSwitcherBar.jsx';
import { getVideoCapabilities, snap32, snapFrameCount, framesToSeconds, secondsToFrames, validateVideoRequest } from '../videoUtils.js';
import { buildMediaSnapshot } from '../mediaJobs.js';
import { formatDuration, isVideoMedia, mediaReference } from '../mediaUtils.js';
import { H3_INPUTS, exportVideoConfig, importVideoConfig, matchingVideoWorkflows, onlyH3Workflow, textToVideoDefaults, videoProbeStatus } from '../videoConfig.js';
import { h3RenderPresets } from '../videoTemplates.js';

const RULES = getVideoCapabilities();
const DEFAULT = { job_type:'video', mode:'ref2v', profile:'minimax-h3', width:512, height:896, frames:124, fps:24, prompt:'', negative_prompt:'', motion_strength:0.5, tail_frames:5, overlap_frames:5, vae_tiling:true, offload:true, vram_gb:'', wf:'', bindings:'', seed:'', steps:20, cfg_scale:3, scale:2, target_mode:'scale', target_short_edge:2048, denoise:0, color_correction:'wavelet', tile_size:512, batch_size:5, keyframe_prompts:[] };
const COLOR_LABELS = {lab:'Lab',wavelet:'Wavelet',wavelet_adaptive:'Wavelet Adaptive',hsv:'HSV',adain:'AdaIN',none:'None'};
function loadDraft() { try { return { ...DEFAULT, ...JSON.parse(localStorage.getItem('koma.media.draft.v1') || '{}') }; } catch { return { ...DEFAULT }; } }
const assetKey = item => item ? item.provider + ':' + item.name : '';

export default function VideoPage({ intent, characterCard, initialKind='video', galleryItems=[], workflowState, mediaNodeId='', status, durable, onSubmit, onImportFiles, onOpenLightbox, onGoTab, onToast }) {
  const [form, setForm] = useState(loadDraft);
  const [references, setReferences] = useState([]);
  const [source, setSource] = useState(null);
  const [selection, setSelection] = useState('');
  const [capabilities, setCapabilities] = useState(null);
  const [capError, setCapError] = useState('');
  const [busy, setBusy] = useState('');
  const [modelSwitcherBusy, setModelSwitcherBusy] = useState(false);
  const [error, setError] = useState('');
  const [advanced, setAdvanced] = useState(false);
  const [seconds, setSeconds] = useState('');
  const [clips, setClips] = useState([]);
  const [clipSelection, setClipSelection] = useState('');
  const [transition, setTransition] = useState('cut');
  const [stitchResult, setStitchResult] = useState(null);
  const uploadRef = useRef(null);
  const configUploadRef = useRef(null);
  const awaitingDefaults = useRef(false);
  const capabilityRequest = useRef(0);
  const modeChosenFor = useRef(null);
  const [capabilitiesNodeId, setCapabilitiesNodeId] = useState(null);
  const textToVideo = form.job_type==='video' && form.mode==='t2v';
  const patch = (key, value) => {
    if (H3_INPUTS.includes(key) && key!=='prompt') awaitingDefaults.current=false;
    setForm(previous => ({ ...previous, [key]:value }));
  };
  useEffect(() => { patch('job_type', initialKind); }, [initialKind]);
  useEffect(() => { if(intent?.prompt){patch('prompt',intent.prompt);if(intent.negative_prompt)patch('negative_prompt',intent.negative_prompt);} }, [intent?.token]);
  useEffect(() => {
    if (!characterCard) return;
    setForm(previous=>({...previous,prompt:[previous.prompt,characterCard.prompt].filter(Boolean).join(', '),negative_prompt:[previous.negative_prompt,characterCard.negative_prompt].filter(Boolean).join(', '),loras:(characterCard.loras || []).map(lora=>({lora_name:lora.name,strength_model:lora.strength??1,enabled:true}))}));
    if (textToVideo) return;
    const refs=(characterCard.reference_images || []).map(reference=>galleryItems.find(item=>assetKey(item)===assetKey(reference))).filter(Boolean);
    if (refs.length) setReferences(refs.slice(0,form.mode==='storyboard'?6:1));
  }, [characterCard?.token]);
  useEffect(() => { try { localStorage.setItem('koma.media.draft.v1', JSON.stringify(form)); } catch {} }, [form]);
  // Clear the previous text-only draft before applying an incoming clip.
  useEffect(() => {
    if (!textToVideo) return;
    setReferences([]); setSource(null); setSelection('');
  }, [textToVideo]);
  useEffect(() => {
    if (!intent?.item) return;
    const item = intent.item;
    setError('');
    if (!intent.asSource && (item.job_type === 'video' || item.job_type === 'seedvr2')) {
      awaitingDefaults.current=false;
      const next = { ...DEFAULT, ...item, bindings: Object.keys(item.bindings || {}).length ? JSON.stringify(item.bindings,null,2) : '', target_mode: item.target_short_edge ? 'short-edge' : 'scale' };
      setForm(next);
      setReferences((item.reference_images || []).map(reference=>galleryItems.find(entry=>assetKey(entry)===assetKey(reference))).filter(Boolean));
      setSource(item.source_media ? galleryItems.find(entry=>assetKey(entry)===assetKey(item.source_media)) || null : null);
      return;
    }
    // A queue result can carry job_type even when explicitly sent as media.
    // Do not restore its original text-only workflow on top of the new task.
    modeChosenFor.current=mediaNodeId;
    awaitingDefaults.current=false;
    const refine=intent.kind==='seedvr2';
    const video=isVideoMedia(item);
    setSelection(''); setSeconds('');
    setSource(refine || video ? item : null);
    setReferences(refine || video ? [] : [item]);
    setForm(previous=>({...previous,job_type:refine?'seedvr2':'video',mode:video?'continuation':'ref2v',
      wf:'',bindings:'',prompt:item.basePrompt || item.prompt || previous.prompt}));
  }, [intent?.token]);
  const refreshCapabilities = async () => {
    const requestId=++capabilityRequest.current;
    setCapabilitiesNodeId(null); setBusy('capabilities'); setCapError('');
    try {
      const data=await StudioApi.getVideoCapabilities(mediaNodeId);
      if(requestId!==capabilityRequest.current)return;
      setCapabilities(data); setCapabilitiesNodeId(mediaNodeId);
      if(data.available===false) setCapError(data.error || 'GPU 离线，开机后重新检查工作流能力');
    }
    catch (failure) { if(requestId===capabilityRequest.current){setCapabilities(null);setCapabilitiesNodeId(mediaNodeId);setCapError(failure.message);} }
    finally { if(requestId===capabilityRequest.current)setBusy(''); }
  };
  useEffect(() => { void refreshCapabilities(); }, [status?.phase, mediaNodeId]);
  const activeCapabilities=capabilitiesNodeId===mediaNodeId?capabilities:null;
  const probe=videoProbeStatus(activeCapabilities);
  const h3Workflows = useMemo(() => matchingVideoWorkflows(activeCapabilities?.media_workflows, 't2v', 'minimax-h3'), [activeCapabilities]);
  const workflows = useMemo(() => textToVideo ? h3Workflows.map(item=>item.name) :
    [...new Set([...(workflowState?.names || []), ...(activeCapabilities?.media_workflows || []).map(item=>item.name)])]
      .filter(name=>!h3Workflows.some(item=>item.name===name && item.modes.length===1)), [workflowState?.names, activeCapabilities, textToVideo, h3Workflows]);
  const selectedWorkflow = (textToVideo ? h3Workflows : activeCapabilities?.media_workflows)?.find(item=>item.name===form.wf);
  useEffect(() => {
    if (modeChosenFor.current===mediaNodeId || initialKind!=='video' || form.job_type!=='video' || !activeCapabilities) return;
    const workflow=onlyH3Workflow(activeCapabilities);
    if (!workflow) return;
    modeChosenFor.current=mediaNodeId;
    if (textToVideo || intent?.item || references.length || source || selection || busy==='import' || form.bindings) return;
    setForm(previous=>({...previous,...textToVideoDefaults(workflow),profile:'minimax-h3',mode:'t2v',wf:workflow.name,bindings:''}));
  }, [mediaNodeId, initialKind, form.job_type, activeCapabilities, textToVideo, intent?.item, references, source, selection, busy, form.bindings]);
  useEffect(() => {
    if (!textToVideo || !h3Workflows.length || workflows.includes(form.wf)) return;
    const workflow=h3Workflows[0];
    const defaults=awaitingDefaults.current ? textToVideoDefaults(workflow) : {};
    awaitingDefaults.current=false;
    setForm(previous=>({...previous,...defaults,wf:workflow.name,bindings:''}));
  }, [textToVideo, h3Workflows, workflows, form.wf]);
  const profile = RULES.profiles.find(item=>item.id===form.profile) || RULES.profiles[0];
  const sourceMode = form.job_type==='seedvr2' || form.mode==='continuation';
  const availableAssets = galleryItems.filter(item => form.job_type==='seedvr2' || (form.mode==='continuation' ? isVideoMedia(item) : !isVideoMedia(item)));
  let duration=NaN;
  try { duration=framesToSeconds(Number(form.frames),Number(form.fps)); } catch {}
  const warningInput = { job_type:'video',profile:form.profile,width:Number(form.width),height:Number(form.height),frames:Number(form.frames),fps:Number(form.fps),vae_tiling:form.vae_tiling,offload:form.offload,...(form.vram_gb!==''?{vram_gb:Number(form.vram_gb)}:{}) };
  const warnings = form.job_type==='video' && !textToVideo ? validateVideoRequest(warningInput).warnings : [];
  const changeVideoMode = mode => {
    modeChosenFor.current=mediaNodeId;
    if (mode===form.mode) return;
    setError(''); setSeconds('');
    if (mode==='t2v') {
      const workflow=h3Workflows[0];
      awaitingDefaults.current=!workflow;
      setForm(previous=>({...previous,...textToVideoDefaults(workflow),profile:'minimax-h3',mode,wf:workflow?.name || '',bindings:''}));
    } else if (textToVideo) {
      const workflow=matchingVideoWorkflows(activeCapabilities?.media_workflows,mode,form.profile)[0];
      setForm(previous=>({...previous,mode,wf:workflow?.name || '',bindings:''}));
    } else patch('mode',mode);
    if (mode==='ref2v') setReferences(previous=>previous.slice(0,1));
  };
  const changeWorkflow = name => {
    if (!textToVideo) { patch('wf',name); return; }
    const workflow=h3Workflows.find(item=>item.name===name);
    if (workflow) setForm(previous=>({...previous,...textToVideoDefaults(workflow),wf:name,bindings:''}));
  };
  const applyRenderPreset = settings => {
    awaitingDefaults.current=false;
    setSeconds(''); setError('');
    setForm(previous => ({ ...previous, ...settings }));
  };
  const changeProfile = id => {
    const next=RULES.profiles.find(item=>item.id===id);
    setForm(previous=>({...previous,profile:id,fps:next.fps.includes(Number(previous.fps))?Number(previous.fps):next.fps[0],frames:snapFrameCount(Math.max(1,Math.min(4096,Number(previous.frames)||next.min_frames)),id)}));
  };
  const addAsset = item => {
    if (!item) return;
    if (sourceMode) setSource(item);
    else if (isVideoMedia(item)) setError('此模式需要图片关键帧');
    else if (form.mode==='ref2v') setReferences([item]);
    else setReferences(previous=> previous.length>=6 ? previous : [...previous,item]);
  };
  const addSelected = () => { addAsset(galleryItems.find(item=>assetKey(item)===selection)); setSelection(''); };
  const move = (index, direction) => setReferences(previous=> { const next=[...previous]; const target=index+direction; if(target<0||target>=next.length)return previous; [next[index],next[target]]=[next[target],next[index]]; return next; });
  const importFiles = async files => {
    setBusy('import'); setError('');
    try { const imported=await onImportFiles(Array.from(files || [])); for(const item of imported || [])addAsset(item); } catch(failure) {setError(failure.message);} finally{setBusy('');}
  };
  const saveVideoConfig = () => {
    setError('');
    try {
      const blob=new Blob([JSON.stringify(exportVideoConfig(form),null,2)],{type:'application/json'});
      const link=document.createElement('a');
      link.href=URL.createObjectURL(blob);
      link.download='koma-video-'+form.profile+'-'+form.mode+'.json';
      link.click();
      setTimeout(()=>URL.revokeObjectURL(link.href),1000);
      onToast?.('已导出视频参数，不含提示词、素材、种子和节点绑定');
    } catch (failure) { setError(failure.message); }
  };
  const applyVideoConfig = settings => {
    modeChosenFor.current=mediaNodeId;
    const workflow=matchingVideoWorkflows(activeCapabilities?.media_workflows,settings.mode,settings.profile)[0];
    awaitingDefaults.current=false;
    setError(''); setReferences([]); setSource(null); setSelection(''); setSeconds('');
    setForm(previous=>({...DEFAULT,prompt:previous.prompt,...(settings.mode==='t2v'?textToVideoDefaults(workflow):{}),...settings,wf:workflow?.name || ''}));
  };
  useEffect(() => {
    if (intent?.settings) applyVideoConfig(intent.settings);
  }, [intent?.token]);
  const loadVideoConfig = async file => {
    if (!file) return;
    setError('');
    try {
      if (file.size>65536) throw new Error('视频配置文件不能超过 64 KiB');
      applyVideoConfig(importVideoConfig(await file.text()));
      onToast?.('已导入视频参数并清除素材引用');
    } catch (failure) { setError(failure.message); }
  };
  const submit = async event => {
    event.preventDefault(); setError('');
    try {
      if(modelSwitcherBusy)throw new Error('模型选项仍在保存，请稍候再提交');
      if(!durable)throw new Error('视频与精修需要服务端持久队列，请等待连接恢复');
      if(textToVideo && !selectedWorkflow?.ready)throw new Error(selectedWorkflow?.error || '请先接入支持 MiniMax H3 文生视频的工作流');
      if(!form.bindings.trim() && !selectedWorkflow?.ready)throw new Error(selectedWorkflow?.error || '尚未确认工作流可用。请开机后检查能力，或在高级参数中配置节点绑定');
      if(selectedWorkflow?.job_types?.length && !selectedWorkflow.job_types.includes(form.job_type))throw new Error('所选工作流不支持当前任务类型');
      const snapshot=buildMediaSnapshot(form,{references,source,workflowNames:workflows,automaticBindings:selectedWorkflow?.bindings || {},supportedParameters:selectedWorkflow?.parameters});
      setBusy('submit');
      await onSubmit(snapshot);
    } catch(failure) {setError(failure.message);} finally{setBusy('');}
  };
  const stitch = async () => {
    setError('');
    try {
      if(clips.length<2)throw new Error('至少选择两段视频');
      if(!Number.isInteger(Number(form.overlap_frames)) || Number(form.overlap_frames)<0)throw new Error('重叠帧须为非负整数');
      setBusy('stitch');
      const response=await StudioApi.stitchVideos({segments:clips.map(mediaReference),overlap_frames:Number(form.overlap_frames),fps:Number(form.fps),transition});
      const item=response.items?.[0];
      if(!item)throw new Error('服务端未返回拼接作品');
      setStitchResult({ ...item, url: item.url || 'files/' + encodeURIComponent(item.name) });
    } catch(failure){setError(failure.message);} finally{setBusy('');}
  };
  const supported = key => !Array.isArray(selectedWorkflow?.parameters) || selectedWorkflow.parameters.includes(key);
  const field = (key,label,options={}) => <label>{label}<input className="ms-input" type="number" {...options} disabled={Boolean(options.disabled)||(form.job_type==='seedvr2'&&['denoise','tile_size','batch_size','scale','target_short_edge'].includes(key)&&!supported(key))} value={form[key]} onChange={event=>patch(key,event.target.value)}/></label>;
  return <form className="ms-stack ms-media-workshop" onSubmit={submit}>
    <div className="ms-media-title">
      <h1>{form.job_type === 'video' ? '视频工坊' : 'SeedVR2 精修'}</h1>
      <button type="button" className="ms-btn ms-btn-sm" onClick={() => onGoTab('queue')}><Layers size={14} /> 查看队列</button>
    </div>
    <div className="ms-media-grid">
      <section className="ms-card ms-stack">
        <div className="ms-card-head"><h3><Film size={16}/> {form.job_type==='video'?'镜头与素材':'原作与精修目标'}</h3></div>
        {form.job_type==='video' && <div className="ms-seg ms-media-mode" role="group" aria-label="视频模式" style={{flexWrap:'wrap'}}>
          {[['t2v','纯文生视频'],['ref2v','单图生视频'],['storyboard','多关键帧'],['continuation','尾段续写']].map(([id,label])=>
            <button key={id} type="button" aria-pressed={form.mode===id} disabled={busy==='import' || modelSwitcherBusy} style={{whiteSpace:'nowrap',justifyContent:'center'}} className={'ms-seg-btn '+(form.mode===id?'active':'')} onClick={()=>changeVideoMode(id)}>{label}</button>)}
        </div>}
        {textToVideo ? <p className="ms-hint">MiniMax H3 FL2VA · 开放权重 · 自托管。用文字描述主体、动作和镜头，无需上传图片。</p> : <>
        <div className="ms-media-source">{sourceMode ? source ? <button type="button" className="ms-media-source-preview" onClick={()=>onOpenLightbox(source)}>{isVideoMedia(source)?<video src={source.url} poster={source.thumbUrl || undefined} muted playsInline preload="metadata"/>:<img src={source.thumbUrl || source.url} alt="待精修原作"/>}<span>{source.name}{isVideoMedia(source)?' · '+formatDuration(source.duration_sec):''}</span></button> : <div className="ms-media-placeholder"><Film size={42}/><strong>{form.job_type==='seedvr2'?'选择一份原作':'选择需要续写的视频'}</strong><span>从图库取用，或上传本地素材</span></div> : references.length ? <div className="ms-keyframe-strip">{references.map((item,index)=><div className="ms-keyframe" key={assetKey(item)+':'+index}><img src={item.thumbUrl || item.url} alt={'关键帧 '+(index+1)}/><span className="ms-keyframe-number">{String(index+1).padStart(2,'0')}</span><div className="ms-row"><button type="button" className="ms-btn ms-btn-sm" aria-label={'关键帧'+(index+1)+'前移'} disabled={index===0} onClick={()=>move(index,-1)}><ArrowUp size={12}/></button><button type="button" className="ms-btn ms-btn-sm" aria-label={'关键帧'+(index+1)+'后移'} disabled={index===references.length-1} onClick={()=>move(index,1)}><ArrowDown size={12}/></button><button type="button" className="ms-btn ms-btn-sm" aria-label={'移除关键帧'+(index+1)} onClick={()=>setReferences(previous=>previous.filter((_,i)=>i!==index))}><X size={12}/></button></div></div>)}</div> : <div className="ms-media-placeholder"><Film size={42}/><strong>{form.mode==='storyboard'?'安排 2–6 张关键帧':'从一张图片开始'}</strong><span>{form.mode==='storyboard'?'按叙事顺序排列，逐段生成并拼接':'参考图会随任务快照一起保留'}</span></div>}</div>
        <div className="ms-row"><select className="ms-select" aria-label="从图库选择素材" value={selection} onChange={event=>setSelection(event.target.value)} style={{flex:1,minWidth:160}}><option value="">从图库选择素材…</option>{availableAssets.map(item=><option key={assetKey(item)} value={assetKey(item)}>{item.name}{item.project?' · '+item.project:''}</option>)}</select><button type="button" className="ms-btn" onClick={addSelected} disabled={!selection}><Plus size={14}/> 取用</button><button type="button" className="ms-btn" onClick={()=>uploadRef.current?.click()} disabled={Boolean(busy)}><Upload size={14}/> 上传</button><input ref={uploadRef} type="file" hidden multiple={!sourceMode && form.mode==='storyboard'} accept={form.job_type==='seedvr2'?'image/png,image/jpeg,image/webp,video/mp4,video/webm':form.mode==='continuation'?'video/mp4,video/webm':'image/png,image/jpeg,image/webp'} onChange={event=>{void importFiles(event.target.files);event.target.value='';}}/></div>
        <p className="ms-hint">{sourceMode?'视频文件上限 100 MB，原文件与精修结果独立保存。':form.mode==='storyboard'?references.length+'/6 张关键帧；每两张之间生成一段。':'上传后素材进入图库，刷新或离开页面不会丢失原作。'}</p>
        </>}
        <label className="ms-label" htmlFor="media-prompt">{form.job_type==='video'?'运镜与画面提示词':'补充提示词（工作流支持时）'}</label><textarea id="media-prompt" className="ms-textarea" rows={textToVideo?8:4} required={textToVideo} maxLength={20000} placeholder={textToVideo?'清晨，一叶小舟驶过薄雾中的湖面，镜头贴近水面向前移动，远处传来鸟鸣…':'镜头缓慢向前推进，保持人物与服装一致，光线从窗边掠过…'} value={form.prompt} onChange={event=>patch('prompt',event.target.value)}/>
        {form.job_type==='video' && form.mode==='storyboard' && references.slice(1).map((_,index)=><label className="ms-stack" style={{gap:6}} key={index}><span className="ms-label">转场 {index+1} → {index+2}</span><input className="ms-input" value={form.keyframe_prompts[index] || ''} placeholder="该段过渡提示词，留空使用上方提示词" onChange={event=>setForm(previous=>({...previous,keyframe_prompts:references.slice(1).map((_,i)=>i===index?event.target.value:previous.keyframe_prompts[i] || '')}))}/></label>)}
        {form.job_type==='video' && form.mode==='continuation' && <div className="ms-media-fields">{field('tail_frames','尾部条件帧',{min:5,max:9})}{field('overlap_frames','接缝重叠帧',{min:0,max:Math.max(0,Number(form.frames)-1)})}</div>}
        {form.job_type==='video' && <details className="ms-media-stitch"><summary>已有片段 · 裁剪与拼接</summary><div className="ms-stack" style={{paddingTop:14}}><p className="ms-hint">按列表顺序合片；每处接缝只裁后段重复开头。结果另存图库。</p><div className="ms-row"><select className="ms-select" aria-label="待拼接视频" value={clipSelection} onChange={event=>setClipSelection(event.target.value)} style={{flex:1}}><option value="">选择视频片段…</option>{galleryItems.filter(isVideoMedia).map(item=><option key={assetKey(item)} value={assetKey(item)}>{item.name}</option>)}</select><button type="button" className="ms-btn ms-btn-sm" disabled={!clipSelection || clips.length>=64} onClick={()=>{const item=galleryItems.find(entry=>assetKey(entry)===clipSelection);if(item)setClips(previous=>[...previous,item]);setClipSelection('');}}>添加</button></div>{clips.map((clip,index)=><div className="ms-row" key={assetKey(clip)+index} style={{justifyContent:'space-between'}}><span className="ms-hint">{index+1}. {clip.name}</span><button type="button" className="ms-btn ms-btn-ghost ms-btn-sm" aria-label={'移除拼接片段'+(index+1)} onClick={()=>setClips(previous=>previous.filter((_,i)=>i!==index))}><X size={13}/></button></div>)}<div className="ms-media-fields">{field('overlap_frames','接缝重叠帧',{min:0})}<label>转场<select className="ms-select" value={transition} onChange={event=>setTransition(event.target.value)}><option value="cut">精确裁剪</option><option value="fade">淡入淡出</option><option value="optical-flow">光流过渡</option></select></label></div><button type="button" className="ms-btn" disabled={Boolean(busy) || clips.length<2} onClick={stitch}>{busy==='stitch'?'拼接中…':'拼接并保存到图库'}</button>{stitchResult && <button type="button" className="ms-btn ms-btn-primary" onClick={()=>onOpenLightbox(stitchResult)}>查看拼接成片</button>}</div></details>}
      </section>
      <aside className="ms-stack">
        <section className="ms-card ms-stack"><div className="ms-card-head"><h3><SlidersHorizontal size={16}/> {form.job_type==='video'?'时长与画幅':'精修参数'}</h3></div>
          {form.job_type==='video'?<>
            <label className="ms-label" htmlFor="video-profile">模型约束</label><select id="video-profile" className="ms-select" disabled={textToVideo} value={form.profile} onChange={event=>changeProfile(event.target.value)}>{RULES.profiles.map(item=><option key={item.id} value={item.id}>{textToVideo && item.id==='minimax-h3'?'MiniMax H3 FL2VA · 自托管':item.name}{item.id==='ltx-video'?' · v0.9.x':''}</option>)}</select>
            {textToVideo && form.profile==='minimax-h3' && <div className="ms-seg" role="group" aria-label="H3 生成预设">
              {h3RenderPresets.map(({ label, settings, measuredSeconds }) => {
                const active = Object.entries(settings).every(([key, value]) => Number(form[key]) === value);
                return <button key={label} type="button" className={'ms-seg-btn' + (active ? ' active' : '')}
                  aria-label={label} aria-pressed={active} disabled={busy==='submit'}
                  onClick={() => applyRenderPreset(settings)} style={{ flex:1, flexDirection:'column', padding:'8px 4px' }}>
                  <strong>{label}</strong>
                  <span>{settings.width}×{settings.height} · {settings.frames} 帧</span>
                  <span>{settings.steps} 步 · AMD 实测 {Math.round(measuredSeconds)} 秒</span>
                </button>;
              })}
            </div>}
            <div className="ms-media-fields">{field('width','宽度',{min:32,max:8192,step:32})}{field('height','高度',{min:32,max:8192,step:32})}</div>
            <div className="ms-row"><button className="ms-chip" type="button" onClick={()=>{try{patch('width',snap32(Number(form.width)));patch('height',snap32(Number(form.height)));}catch(failure){setError(failure.message);}}}>对齐到 32 倍数</button>{[[512,896],[768,1280],[1280,704]].map(([width,height])=><button className="ms-chip" type="button" key={width} onClick={()=>{patch('width',width);patch('height',height);}}>{width}×{height}</button>)}</div>
            <div className="ms-media-fields">{field('frames','单段帧数',{min:profile.min_frames,max:textToVideo?3600:4096,step:profile.frame_step})}<label>帧率<select className="ms-select" value={form.fps} onChange={event=>patch('fps',Number(event.target.value))}>{profile.fps.map(fps=><option key={fps} value={fps}>{fps} fps</option>)}</select></label></div>
            <div className="ms-media-time"><strong>{Number.isFinite(duration)?duration.toFixed(2):'—'}<small> 秒 / 段</small></strong><span className="ms-mono">{profile.frame_base} + {profile.frame_step}k 帧</span></div>
            <div className="ms-row"><input className="ms-input" type="number" min="0.01" step="any" aria-label="目标秒数" placeholder="目标秒数" value={seconds} onChange={event=>setSeconds(event.target.value)} style={{flex:1}}/><button type="button" className="ms-btn ms-btn-sm" onClick={()=>{try{patch('frames',secondsToFrames(Number(seconds),Number(form.fps),form.profile));}catch(failure){setError(failure.message);}}}>换算帧数</button></div>
            {textToVideo ? <div className="ms-media-fields">
              {field('steps','步数',{min:1,max:150})}
              <label>Seed<input className="ms-input ms-mono" value={form.seed} placeholder="留空随机" onChange={event=>patch('seed',event.target.value)}/></label>
            </div> : <>
            <label>运动强度 <span className="ms-mono">{Number(form.motion_strength).toFixed(2)}</span><input aria-label="运动强度" className="ms-range" type="range" min="0" max="1" step="0.05" value={form.motion_strength} onChange={event=>patch('motion_strength',event.target.value)}/></label>
            {form.mode==='storyboard' && field('overlap_frames','段间重叠帧',{min:0})}
            {field('vram_gb','可用显存 GB（预警依据）',{min:1,max:1024,step:0.1,placeholder:'T4 15 / L4 22.5 / A100 40'})}<div className="ms-row"><label><input type="checkbox" checked={form.vae_tiling} onChange={event=>patch('vae_tiling',event.target.checked)}/> VAE 分块</label><label><input type="checkbox" checked={form.offload} onChange={event=>patch('offload',event.target.checked)}/> 模型 Offload</label></div>
            </>}
            <div className="ms-row">
              <button type="button" className="ms-btn ms-btn-sm" disabled={Boolean(busy)||modelSwitcherBusy} onClick={()=>configUploadRef.current?.click()}><Upload size={13}/> 导入视频配置</button>
              <input type="file" ref={configUploadRef} hidden accept="application/json,.json" onChange={event=>{void loadVideoConfig(event.target.files?.[0]);event.target.value='';}}/>
              <button type="button" className="ms-btn ms-btn-sm" onClick={saveVideoConfig}><Download size={13}/> 导出视频配置</button>
            </div>
            <p className="ms-hint">配置只分享生成参数。导入时保留当前提示词，清空素材，并匹配本地工作流。</p>
          </>:<>
            <div className="ms-seg">{[['scale','按倍率'],['short-edge','目标短边']].map(([id,label])=><button type="button" key={id} className={'ms-seg-btn '+(form.target_mode===id?'active':'')} onClick={()=>patch('target_mode',id)}>{label}</button>)}</div>
            {form.target_mode==='scale'?<label>放大倍率<select className="ms-select" value={form.scale} onChange={event=>patch('scale',event.target.value)}>{[1.5,2,4].map(scale=><option key={scale} value={scale}>{scale}×</option>)}</select></label>:field('target_short_edge','目标短边 px',{min:128,max:8192})}
            <label>降噪强度 {form.denoise}<input aria-label="降噪强度" disabled={!supported('denoise')} className="ms-range" type="range" min="0" max="1" step="0.05" value={form.denoise} onChange={event=>patch('denoise',event.target.value)}/></label>
            <label>颜色校正<select disabled={!supported('color_correction')} className="ms-select" value={form.color_correction} onChange={event=>patch('color_correction',event.target.value)}>{Object.entries(COLOR_LABELS).map(([value,label])=><option key={value} value={value}>{label}</option>)}</select></label>
            <div className="ms-media-fields">{field('tile_size','分块尺寸',{min:0,max:2048,step:64})}{field('batch_size','视频批帧 4n+1',{min:1,max:257,step:4,disabled:source && !isVideoMedia(source)})}</div><p className="ms-hint">单图批帧固定为 1。视频按时间窗精修；临时帧由服务端回收。</p>
          </>}
          {warnings.map(warning=><div className="ms-alert warn" key={warning.code}>{warning.message}</div>)}
        </section>
        <section className="ms-card ms-stack"><div className="ms-card-head"><h3><Layers size={16}/> 执行工作流</h3><button type="button" className="ms-btn ms-btn-ghost ms-btn-sm" onClick={refreshCapabilities} disabled={Boolean(busy)}><RefreshCw size={13} className={busy==='capabilities'?'ms-spin':''}/> 检查</button></div>
          <select className="ms-select" aria-label="视频或精修工作流" value={form.wf} disabled={modelSwitcherBusy} onChange={event=>changeWorkflow(event.target.value)}><option disabled={textToVideo} value="">选择已导入工作流…</option>{workflows.map(name=><option key={name} value={name}>{name}</option>)}</select>
          {!workflows.length && <p className="ms-hint">{textToVideo?'尚未检测到 MiniMax H3 文生视频工作流。请接入 H3 节点后点击「检查」。':'请先在工作流页面导入模型对应的 ComfyUI 工作流。'}</p>}
          {capError && <div className="ms-alert warn">{capError}</div>}
          {selectedWorkflow && <div className={'ms-alert '+(selectedWorkflow.ready?'good':'warn')}>{selectedWorkflow.ready?'工作流已通过能力检查':selectedWorkflow.error || '工作流未就绪，请核验模型与节点依赖'}</div>}
          {activeCapabilities && <div className="ms-row"><span className={'ms-tag '+(activeCapabilities.ffmpeg?'good':'')}>ffmpeg {activeCapabilities.ffmpeg?'✓':'缺失'}</span><span className={'ms-tag '+(probe.ready?'good':'')}>{probe.label}</span></div>}
          {probe.hint && <p className="ms-hint">{probe.hint}</p>}
          <ModelSwitcherBar kind="media" nodeId={mediaNodeId} workflowName={form.wf} onBusyChange={setModelSwitcherBusy} onToast={onToast}/>
          {!textToVideo && <>
          <button type="button" className="ms-btn ms-btn-ghost ms-btn-sm" onClick={()=>setAdvanced(value=>!value)}><SlidersHorizontal size={13}/> {advanced?'收起':'展开'}高级参数 / 节点绑定</button>
          {advanced && <div className="ms-stack"><label>负向提示词<textarea className="ms-textarea" rows={2} value={form.negative_prompt} onChange={event=>patch('negative_prompt',event.target.value)}/></label><div className="ms-media-fields">{field('steps','步数',{min:1,max:150})}{field('cfg_scale','CFG',{min:0,max:30,step:0.1})}</div><label>Seed<input className="ms-input ms-mono" value={form.seed} placeholder="留空随机" onChange={event=>patch('seed',event.target.value)}/></label><label>手动节点绑定 JSON<textarea className="ms-textarea ms-mono" rows={5} value={form.bindings} placeholder="留空使用自动识别；绑定 semantic 到 node_id / input" onChange={event=>patch('bindings',event.target.value)}/></label><p className="ms-hint">绑定具体工作流的节点与输入；服务端会验证节点和输入是否存在。无法识别时请先在工作流页检查依赖。</p></div>}
          {form.loras?.length>0 && <div className="ms-stack"><strong>角色 LoRA</strong>{form.loras.map((lora,index)=><div className="ms-row" key={index}><span className="ms-hint">{lora.lora_name} · {lora.strength_model}</span><button type="button" className="ms-btn ms-btn-ghost ms-btn-sm" aria-label={'移除 LoRA '+lora.lora_name} onClick={()=>patch('loras',form.loras.filter((_,i)=>i!==index))}><X size={13}/></button></div>)}<button type="button" className="ms-btn ms-btn-sm" onClick={()=>patch('loras',[])}>清空 LoRA</button></div>}
          </>}
          {error && <div className="ms-alert error" role="alert">{error}</div>}
          <button className="ms-btn ms-btn-primary ms-media-submit" type="submit" disabled={Boolean(busy)||modelSwitcherBusy||(textToVideo&&!selectedWorkflow?.ready)}>{form.job_type==='video'?<Play size={16}/>:<Sparkles size={16}/>} {busy==='submit'?'提交中…':busy==='import'?'素材导入中…':textToVideo?'生成视频 · 加入队列':form.job_type==='video'?'冻结镜头 · 加入队列':'冻结参数 · 加入精修队列'}</button><p className="ms-hint">参数、素材与工作流随任务冻结。任务保存到服务器，页面关闭后继续执行。</p>
        </section>
      </aside>
    </div>
  </form>;
}
