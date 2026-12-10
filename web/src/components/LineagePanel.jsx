import React,{useEffect,useState} from 'react';
import {StudioApi,resolveGalleryImageUrl,resolveGalleryPreviewUrl} from '../api.js';
import {isVideoMedia} from '../mediaUtils.js';
const identity=item=>item.id || item.provider+':'+item.name;
export default function LineagePanel({item,onSelect}) {
  const [data,setData]=useState(null),[error,setError]=useState(''),[compare,setCompare]=useState(false),[position,setPosition]=useState(50);const id=item.provider+':'+item.name;
  useEffect(()=>{let live=true;setData(null);setError('');setCompare(false);StudioApi.getLineage(id).then(result=>{if(live)setData(result);}).catch(failure=>{if(live)setError(failure.message);});return()=>{live=false;};},[id]);
  const parentId=item.parent_id || data?.edges?.find(edge=>edge.id===id)?.parent_id;
  const parent=data?.items?.find(entry=>identity(entry)===parentId || entry.provider+':'+entry.name===parentId);
  const canCompare=parent&&!isVideoMedia(parent)&&!isVideoMedia(item);
  const hydrate=entry=>({...entry,url:resolveGalleryImageUrl(entry),previewUrl:resolveGalleryPreviewUrl(entry)});
  return <section className="ms-lineage"><div className="ms-card-head"><h3>作品血缘</h3>{canCompare&&<button className="ms-btn ms-btn-sm" onClick={()=>setCompare(!compare)}>{compare?'收起对比':'Before / After'}</button>}</div>{error&&<p className="ms-hint" role="status">{error}</p>}{!data&&!error&&<p className="ms-hint">读取关联作品…</p>}{compare&&canCompare&&<div className="ms-ab-wrap"><div className="ms-ab-stage"><img src={resolveGalleryPreviewUrl(parent)} alt="处理前"/><img className="ms-ab-after" src={item.previewUrl || item.url} alt="处理后" style={{clipPath:'inset(0 '+(100-position)+'% 0 0)'}}/><span className="ms-ab-divider" style={{left:position+'%'}}/><div className="ms-ab-label"><span>AFTER</span><span>BEFORE</span></div></div><label className="ms-label">对比位置<input type="range" min="0" max="100" value={position} onChange={event=>setPosition(Number(event.target.value))} aria-label="Before After 对比位置"/></label></div>}<div className="ms-lineage-items">{(data?.items || []).map(entry=>{const key=entry.provider+':'+entry.name;const edge=data.edges?.find(link=>link.id===key);return <button type="button" key={key} className={'ms-lineage-node '+(key===id?'active':'')} onClick={()=>onSelect?.(hydrate(entry))}><span>{edge?.parent_id?'↳ ':''}{entry.operation || edge?.operation || '原始作品'}</span><small>{entry.name}</small></button>;})}</div>{data&&!data.items?.length&&<p className="ms-hint">尚无关联作品。后续图生图、视频与精修会保留来源。</p>}</section>;
}
