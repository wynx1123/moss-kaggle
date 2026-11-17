"use strict";

const PromptLibraryTools = (() => {
  const hash = value => { let h = 2166136261,g=2246822519; for (const c of value){h=Math.imul(h ^ c.codePointAt(0),16777619);g=Math.imul(g ^ c.codePointAt(0),3266489917);} return (h >>> 0).toString(16)+(g >>> 0).toString(16); };
  function append(current, fragment){
    current = current.trim(); fragment = fragment.trim();
    if (!fragment || current === fragment || (!fragment.includes(",") && current.split(",").map(x => x.trim()).includes(fragment))) return current;
    return current ? current + ", " + fragment : fragment;
  }
  function apply(entry, positive, negative){
    if (entry.kind === "style") return {
      positive: entry.prompt.includes("{prompt}") ? entry.prompt.split("{prompt}").join(positive.trim()) : append(positive,entry.prompt),
      negative: append(negative,entry.negative_prompt)
    };
    return {positive:append(positive,entry.prompt),negative:append(negative,entry.negative_prompt)};
  }
  function string(value, fallback=""){
    if (value === undefined || value === null) return fallback;
    if (typeof value !== "string" || value.length > 10000) throw new Error("词条文字必须是字符串，单字段不能超过 10000 字符");
    return value;
  }
  function normalize(value, filename="自定义词库"){
    const rows = Array.isArray(value) ? value : value && value.entries;
    if (!Array.isArray(rows) || !rows.length || rows.length > 5000) throw new Error("词库应包含 1–5000 个词条，支持 SDXL 风格数组或 moss-prompts/v1 词库包");
    const inputPacks = !Array.isArray(value) && Array.isArray(value.packs) ? value.packs : [!Array.isArray(value) ? value : {}];
    const packs = [], lookup = new Map();
    for (const raw of inputPacks){
      if (!raw || typeof raw !== "object") throw new Error("词库来源信息必须是对象");
      const name=string(raw.name,filename),url=string(raw.url || raw.source_url),license=string(raw.license,"未提供"),author=string(raw.author);
      const id="custom:"+hash(name+"/"+url+"/"+license);
      const pack={id,name,url,license,author,license_url:string(raw.license_url),custom:true};
      packs.push(pack);lookup.set(raw.id || "default",pack);
    }
    if (!packs.length) throw new Error("词库缺少来源信息");
    const entries=rows.map(raw => {
      if (!raw || typeof raw !== "object" || Array.isArray(raw)) throw new Error("每个词条必须是对象");
      const pack=lookup.get(raw.pack_id || "default") || packs[0];
      let prompt=string(raw.prompt),negative=string(raw.negative_prompt),name=string(raw.name);
      if (!name.trim() || (!prompt.trim() && !negative.trim())) throw new Error("每个词条需要 name，以及 prompt 或 negative_prompt");
      const kind=raw.kind === "style" || prompt.includes("{prompt}") ? "style" : "tag";
      const target=raw.target === "negative" || (!prompt && negative) ? "negative" : "positive";
      if (target === "negative" && !negative){negative=prompt;prompt="";}
      return {id:pack.id+":"+hash(name+"/"+prompt+"/"+negative),pack_id:pack.id,name,kind,target,prompt,negative_prompt:negative,
        category:string(raw.category,kind === "style" ? "自定义风格" : "自定义词条"),
        keywords:Array.isArray(raw.keywords) ? raw.keywords.map(x => string(x)) : [],source_url:string(raw.source_url,pack.url)};
    });
    return {format:"moss-prompts/v1",packs,entries};
  }
  function filter(entries, packs, query, packId="", category="", favorites=null){
    const terms=query.toLocaleLowerCase().trim().split(/\s+/).filter(Boolean);
    return entries.filter(e => (!packId || e.pack_id===packId) && (!category || e.category===category) && (!favorites || favorites.has(e.id)) &&
      terms.every(t => [e.name,e.prompt,e.negative_prompt,e.category,...(e.keywords || []),packs.get(e.pack_id)?.name || ""].join(" ").toLocaleLowerCase().includes(t)));
  }
  return {append,apply,normalize,filter};
})();
if (typeof module !== "undefined") module.exports = PromptLibraryTools;

if (typeof document !== "undefined") (() => {
  const IMPORT_KEY="moss.prompt-library.custom.v1",FAV_KEY="moss.prompt-library.favorites.v1",PAGE_SIZE=40;
  let bundled={packs:[],entries:[]},custom={packs:[],entries:[]},loaded=false,loading=false,pageIndex=0,undo=null;
  const savedFavorites=lsGet(FAV_KEY,[]);
  let favorites=new Set(Array.isArray(savedFavorites) ? savedFavorites : []);
  try {const saved=lsGet(IMPORT_KEY,null);if(saved) custom=PromptLibraryTools.normalize(saved);} catch(e){toast("自定义词库读取失败，可重新导入",{bad:true});}
  const allEntries=() => [...bundled.entries,...custom.entries];
  const allPacks=() => new Map([...bundled.packs,...custom.packs].map(x => [x.id,x]));
  const link=(url,text) => {try{const u=new URL(url);if (!["https:","http:"].includes(u.protocol) || u.username || u.password) return "";
    return `<a href="${esc(u.href)}" target="_blank" rel="noopener noreferrer">${esc(text)}</a>`;}catch(e){return "";}};
  function filters(){
    const previous=$("#plPack").value;
    $("#plPack").innerHTML='<option value="">全部词库</option>'+[...allPacks().values()].map(p => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join("");
    if (allPacks().has(previous)) $("#plPack").value=previous;
    categories();
  }
  function categories(){
    const selected=$("#plCategory").value,packId=$("#plPack").value;
    const cats=[...new Set(allEntries().filter(e => !packId || e.pack_id===packId).map(e => e.category))].sort();
    $("#plCategory").innerHTML='<option value="">全部分类</option>'+cats.map(c => `<option value="${esc(c)}">${esc(c)}</option>`).join("");
    if(cats.includes(selected)) $("#plCategory").value=selected;
  }
  function render(){
    const packs=allPacks(),packId=$("#plPack").value;
    const matches=PromptLibraryTools.filter(allEntries(),packs,$("#plSearch").value,packId,$("#plCategory").value,$("#plFavOnly").checked ? favorites : null);
    const pageCount=Math.max(1,Math.ceil(matches.length/PAGE_SIZE));pageIndex=Math.min(pageIndex,pageCount-1);
    $("#plList").innerHTML=matches.slice(pageIndex*PAGE_SIZE,(pageIndex+1)*PAGE_SIZE).map(e => {
      const pack=packs.get(e.pack_id),favorite=favorites.has(e.id);
      return `<article class="pl-entry"><div class="pl-entry-head"><b>${esc(e.name)}</b><button class="btn btn-ghost btn-sm" type="button" data-pl-fav="${esc(e.id)}" aria-label="${favorite ? "取消收藏" : "收藏"} ${esc(e.name)}" aria-pressed="${favorite}">${favorite ? "★" : "☆"}</button></div>
        <div class="pl-meta">${esc(e.category)} · ${esc(pack?.name || "自定义")}</div>
        ${e.prompt ? `<div class="mono">${esc(e.prompt)}</div>` : ""}${e.negative_prompt ? `<div class="mono">负面：${esc(e.negative_prompt)}</div>` : ""}
        <button class="btn btn-sm" type="button" data-pl-apply="${esc(e.id)}">${e.kind === "style" ? "应用风格模板" : e.target === "negative" ? "插入负面词" : "插入正向词"}</button>
        <div class="hint">${link(e.source_url,"原始来源")} · ${esc(pack?.license || "未提供许可信息")}</div></article>`;
    }).join("") || '<div class="pl-empty">'+(loading ? "正在读取离线词库…" : "没有匹配的词条，可切换分类或导入自己的词库")+'</div>';
    $("#plCount").textContent=`${matches.length} 个匹配 · 第 ${pageIndex+1}/${pageCount} 页`;
    $("#plPrev").disabled=pageIndex===0;$("#plNext").disabled=pageIndex>=pageCount-1;
    $("#plExport").disabled=!custom.entries.length;$("#plClear").disabled=!custom.entries.length;
    $("#plSource").innerHTML=[...packs.values()].filter(p => !packId || p.id===packId).map(p => `${link(p.url,p.name) || esc(p.name)} · ${link(p.license_url,p.license) || esc(p.license)}`).join(" / ") || "可导入自己的 JSON 词库";
  }
  function changed(){pageIndex=0;render();$("#plList").scrollTop=0;}
  async function open(){
    $("#pl").hidden=false;lockScroll();$("#plSearch").focus();filters();render();
    if(loaded || loading) return;loading=true;render();
    try {
      const r=await api("api/prompt-library");
      if(!r.ok || r.j.error) throw new Error(errText(r.j.error) || "无法读取提示词库");
      bundled=r.j;loaded=true;filters();
    } catch(e){toast(errText(e),{bad:true});}
    finally {loading=false;render();}
  }
  window.hidePromptLibrary=() => {$("#pl").hidden=true;lockScroll();$("#btnPromptLibrary").focus();};
  $("#btnPromptLibrary").onclick=open;$("#plClose").onclick=window.hidePromptLibrary;
  $("#pl").addEventListener("click",e => {if(e.target===e.currentTarget) window.hidePromptLibrary();});
  $("#pl").addEventListener("keydown",e => {
    if(e.key!=="Tab") return;
    const items=Array.from($("#pl").querySelectorAll('button:not(:disabled),input:not([hidden]),select,a[href]')).filter(x => x.getClientRects().length);
    if(!items.length) return;
    if(e.shiftKey && document.activeElement===items[0]){e.preventDefault();items[items.length-1].focus();}
    else if(!e.shiftKey && document.activeElement===items[items.length-1]){e.preventDefault();items[0].focus();}
  });
  $("#plSearch").oninput=changed;$("#plCategory").onchange=changed;$("#plFavOnly").onchange=changed;
  $("#plPack").onchange=() => {categories();changed();};
  $("#plPrev").onclick=() => {pageIndex--;render();$("#plList").scrollTop=0;};
  $("#plNext").onclick=() => {pageIndex++;render();$("#plList").scrollTop=0;};
  function setPrompts(values){
    $("#prompt").value=values.positive;$("#neg").value=values.negative;
    for(const id of ["#prompt","#neg"]) $(id).dispatchEvent(new Event("input",{bubbles:true}));
  }
  $("#plList").onclick=e => {
    const b=e.target.closest("button");if(!b) return;
    if(b.hasAttribute("data-pl-fav")){
      const id=b.dataset.plFav;if(favorites.has(id)) favorites.delete(id);else favorites.add(id);
      lsSet(FAV_KEY,[...favorites]);render();return;
    }
    const entry=allEntries().find(x => x.id===b.dataset.plApply);if(!entry) return;
    undo={positive:$("#prompt").value,negative:$("#neg").value};
    setPrompts(PromptLibraryTools.apply(entry,undo.positive,undo.negative));$("#plUndo").disabled=false;
    toast("已插入「"+entry.name+"」，可继续编辑");
  };
  $("#plUndo").onclick=() => {if(undo){setPrompts(undo);undo=null;$("#plUndo").disabled=true;toast("已撤销上次插入");}};
  $("#plImport").onchange=async e => {
    const file=e.target.files[0];if(!file) return;
    try {
      if(file.size>2*1024*1024) throw new Error("自定义词库文件不能超过 2 MB");
      const incoming=PromptLibraryTools.normalize(JSON.parse(await file.text()),file.name.replace(/\.json$/i,""));
      const packs=new Map([...custom.packs,...incoming.packs].map(p => [p.id,p]));
      const entries=new Map([...custom.entries,...incoming.entries].map(p => [p.id,p]));
      if(entries.size>5000) throw new Error("自定义词库最多保存 5000 个词条");
      const next={format:"moss-prompts/v1",packs:[...packs.values()],entries:[...entries.values()]};
      localStorage.setItem(IMPORT_KEY,JSON.stringify(next));custom=next;filters();changed();toast("已导入 "+incoming.entries.length+" 个词条");
    } catch(err){toast("导入失败："+errText(err),{bad:true});}
    finally {e.target.value="";}
  };
  $("#plExport").onclick=() => {
    const url=URL.createObjectURL(new Blob([JSON.stringify(custom,null,2)],{type:"application/json"}));
    const a=document.createElement("a");a.href=url;a.download="moss-custom-prompts.json";a.click();setTimeout(() => URL.revokeObjectURL(url),1000);
  };
  $("#plClear").onclick=async () => {
    if(!(await confirmDlg({title:"清除自定义词库？",text:"只清除当前浏览器导入的词条；需要保留时先导出。",ok:"清除",danger:true}))) return;
    lsDel(IMPORT_KEY);custom={packs:[],entries:[]};filters();changed();toast("已清除自定义词库");
  };
})();
