"use strict";

const ArtistLibraryTools = (() => {
  const LIMIT = 500, FIELD_LIMIT = 10000;
  const hash = value => { let h=2166136261; for (const c of value) h=Math.imul(h^c.codePointAt(0),16777619); return (h>>>0).toString(16); };
  function entry(raw, index=0) {
    if (typeof raw === "string") raw={prompt:raw};
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) throw new Error("每条画师串应为文字或包含 name、prompt 的对象");
    const prompt=raw.prompt ?? raw.artist_string ?? raw.tags ?? raw.value ?? raw.content;
    if (typeof prompt !== "string" || !prompt.trim() || prompt.length>FIELD_LIMIT) throw new Error("画师串不能为空，且不能超过 10000 字符");
    const name=raw.name ?? raw.title ?? `画师串 ${index+1}`;
    if (typeof name!=="string" || !name.trim() || name.length>120) throw new Error("名称应为 1–120 字符");
    return {id:"artist:"+hash(name.trim()+"\n"+prompt.trim()),name:name.trim(),prompt:prompt.trim()};
  }
  function normalize(value) {
    let rows;
    if (Array.isArray(value)) rows=value;
    else if (value && typeof value==="object") {
      rows=value.entries ?? value.artists ?? value.styles;
      if (!rows) rows=("prompt" in value || "artist_string" in value || "tags" in value) ? [value] : Object.entries(value).map(([name,prompt])=>({name,prompt}));
    }
    if (!Array.isArray(rows) || !rows.length || rows.length>LIMIT) throw new Error(`请导入 1–${LIMIT} 条画师串`);
    return [...new Map(rows.map((row,i)=>{const item=entry(row,i);return [item.name,item];})).values()];
  }
  function parse(text, filename="") {
    text=text.replace(/^\uFEFF/,"").trim();
    if (!text) throw new Error("导入内容为空");
    if (/\.json$/i.test(filename) || (!/\.txt$/i.test(filename) && /^[\[{]/.test(text))) {
      let value;
      try {value=JSON.parse(text);} catch(e) {
        if(/\.json$/i.test(filename) || /^\{\s*"|^\[\s*(?:"|\{\s*")/.test(text)) throw new Error("JSON 画师串格式错误："+e.message);
        // NovelAI-style braces and brackets are valid plain-text artist weights.
      }
      if(value!==undefined) return normalize(value);
    }
    return normalize(text.split(/\r?\n/).map(x=>x.trim()).filter(Boolean).map((line,i)=>{
      const tab=line.indexOf("\t");
      return tab>=0 ? {name:line.slice(0,tab),prompt:line.slice(tab+1)} : {name:`画师串 ${i+1}`,prompt:line};
    }));
  }
  function merge(current, incoming) {
    const next=current.map(x=>({...x}));
    for (const row of incoming) {
      const index=next.findIndex(x=>x.name===row.name);
      if (index>=0) next[index]={...row,id:next[index].id};
      else if (!next.some(x=>x.prompt===row.prompt)) next.push(row);
    }
    if (next.length>LIMIT) throw new Error(`最多保存 ${LIMIT} 条画师串`);
    return next;
  }
  function apply(prompt, artist) {
    prompt=String(prompt ?? "").trim();
    const fragment=artist?.prompt?.trim();
    if (!fragment) return prompt;
    // Compare complete comma-delimited fragments without rewriting weights or punctuation.
    const canonical=value=>value.split(",").map(x=>x.trim()).join(",");
    if ((","+canonical(prompt)+",").includes(","+canonical(fragment)+",")) return prompt;
    return prompt ? prompt+", "+fragment : fragment;
  }
  return {entry,normalize,parse,merge,apply,LIMIT};
})();
if (typeof module!=="undefined") module.exports=ArtistLibraryTools;

if (typeof document!=="undefined") (() => {
  const KEY="koma.artist-library.v1";
  let state={entries:[],selected:null},editing=null,undo=null,revision=null,queued=null,syncing=false,serverReady=false,libraryEdited=false;
  try {
    const saved=JSON.parse(localStorage.getItem(KEY));
    if (saved?.entries?.length) {
      state.entries=saved.entries.map((raw,i)=>({...ArtistLibraryTools.entry(raw,i),id:typeof raw.id==="string" ? raw.id : ArtistLibraryTools.entry(raw,i).id}));
      state.selected=state.entries.some(x=>x.id===saved.selected) ? saved.selected : null;
    }
  } catch { toast("画师串库读取失败，可重新导入",{bad:true}); }
  const selected=()=>state.entries.find(x=>x.id===state.selected) || null;
  const host=document.querySelector("#artistControls");
  if (!host) return;
  host.innerHTML=`<div class="artist-controls"><label for="artistSelect">画师串</label><select class="field" id="artistSelect" aria-describedby="artistState"></select><button class="btn btn-sm" id="btnArtists" type="button">导入 / 管理</button></div><p class="artist-state" id="artistState" aria-live="polite"></p><details class="artist-preview" id="artistPreview"><summary>查看实际提交的提示词</summary><p class="mono" id="artistEffective"></p></details>`;
  const dialog=document.createElement("dialog");
  dialog.className="artist-dialog";dialog.id="artistDialog";dialog.setAttribute("aria-labelledby","artistTitle");
  dialog.innerHTML=`<header class="artist-header"><h2 id="artistTitle">我的画师串</h2><button class="btn btn-ghost btn-sm" id="artistClose" type="button" aria-label="关闭画师串库">关闭</button></header>
    <div class="artist-body"><p class="hint">画师串库保存在服务器，Kaggle 与 Colab 共用；当前浏览器会保留缓存。选择后自动加入生成请求。</p><p class="hint" id="artistStorage">正在读取服务器画师串库…</p>
      <div class="artist-actions"><button class="btn btn-sm" id="artistNew" type="button">新建画师串</button><label class="btn btn-sm artist-file">导入 TXT / JSON<input id="artistFile" type="file" accept=".txt,.json,text/plain,application/json" hidden></label><button class="btn btn-sm" id="artistPasteToggle" type="button" aria-expanded="false">粘贴导入</button><button class="btn btn-ghost btn-sm" id="artistExport" type="button">导出</button><button class="btn btn-ghost btn-sm" id="artistReload" type="button">从服务器重读</button></div>
      <section id="artistPasteBox" hidden><label class="lbl" for="artistPaste">批量导入内容</label><textarea class="field mono" id="artistPaste" rows="4" placeholder='[{"name":"柔和风格","prompt":"artist:a, artist:b"}]'></textarea><button class="btn btn-sm" id="artistPasteImport" type="button">导入这些画师串</button></section>
      <p class="hint artist-format">TXT 每行一串，可用「名称 + Tab + 画师串」。JSON 支持数组、entries / artists 列表或名称到画师串的映射；同名导入会更新。</p>
      <div class="artist-workspace"><div id="artistList" class="artist-list" aria-label="已保存的画师串"></div><form id="artistEditor" class="artist-editor">
        <label class="lbl" for="artistName">名称</label><input class="field" id="artistName" maxlength="120" required placeholder="例如：柔和水彩">
        <label class="lbl" for="artistText">画师串 / 风格标签</label><textarea class="field mono" id="artistText" rows="6" maxlength="10000" required placeholder="artist:a, artist:b, (artist:c:1.2)"></textarea>
        <p class="hint">保留原始权重写法，直接追加到画面描述后。保存后即可自由切换，也可在主页面选择「不使用」。</p>
        <div class="artist-actions"><button class="btn btn-primary" type="submit">保存并启用</button><button class="btn btn-ghost" id="artistDelete" type="button" disabled>删除</button><button class="btn btn-sm" id="artistUndo" type="button" hidden>撤销删除</button></div>
      </form></div><p class="artist-status" id="artistStatus" role="status" aria-live="polite"></p></div>`;
  document.body.append(dialog);
  const el=id=>document.getElementById(id);
  const status=(message,bad=false)=>{el("artistStatus").textContent=message;el("artistStatus").classList.toggle("bad",bad);};
  function persist(next) {
    const edited=JSON.stringify(next.entries)!==JSON.stringify(state.entries);
    localStorage.setItem(KEY,JSON.stringify(next));state=next;
    if(edited){libraryEdited=true;queued=next.entries;if(serverReady) void saveRemote();}
  }
  async function saveRemote() {
    if(syncing || revision===null || !queued) return;
    syncing=true;
    try {
      while(queued){
        const entries=queued;queued=null;
        const r=await postJson("api/artist-library",{entries,revision},{method:"PUT"});
        if(!r.ok){queued=queued || entries;throw new Error(r.status===409 ? "另一个面板已更新画师串，请导出本地修改，再从服务器重读。" : errText(r.j.error) || "服务器保存失败");}
        revision=r.j.revision;
      }
      el("artistStorage").textContent="已同步到服务器 · Kaggle 与 Colab 共用";status("画师串库已保存到服务器，Kaggle 与 Colab 共用。");
    }catch(e){el("artistStorage").textContent="有本地修改尚未同步 · 可先导出备份，再重新读取";status("当前修改已保存在浏览器；"+e.message,true);toast("画师串尚未同步到服务器："+e.message,{bad:true});}
    finally{syncing=false;}
  }
  async function loadRemote(replace=false) {
    try {
      const r=await api("api/artist-library");
      if(!r.ok || !Array.isArray(r.j.entries) || !Number.isInteger(r.j.revision)) throw new Error(errText(r.j.error) || "无法读取服务器画师串库");
      revision=r.j.revision;serverReady=true;
      const remote=r.j.entries;
      const entries=replace ? remote : libraryEdited ? ArtistLibraryTools.merge(remote,state.entries) : ArtistLibraryTools.merge(state.entries,remote);
      const next={entries,selected:entries.some(x=>x.id===state.selected) ? state.selected : null};
      localStorage.setItem(KEY,JSON.stringify(next));state=next;renderControls();if(dialog.open) edit(state.selected);
      queued=JSON.stringify(entries)!==JSON.stringify(remote) ? entries : null;
      if(queued) void saveRemote();else {el("artistStorage").textContent="已读取服务器画师串库 · Kaggle 与 Colab 共用";status("已读取服务器画师串库，Kaggle 与 Colab 共用。");}
    }catch(e){el("artistStorage").textContent="服务器暂不可用 · 当前使用浏览器缓存";status("当前使用浏览器画师串库；"+e.message,true);}
  }
  function changed() {renderControls();if(typeof formChanged==="function") formChanged();}
  function renderPreview() {
    const item=selected();
    el("artistEffective").textContent=ArtistLibraryTools.apply(el("prompt").value,item);
    el("artistPreview").hidden=!item;
  }
  function renderControls() {
    el("artistSelect").innerHTML='<option value="">不使用画师串</option>'+state.entries.map(x=>`<option value="${esc(x.id)}">${esc(x.name)}</option>`).join("");
    el("artistSelect").value=state.selected || "";
    const item=selected();el("artistState").textContent=item ? `已启用「${item.name}」 · 提交时自动追加` : "未启用 · 可导入或新建自己的画师串";
    el("artistState").classList.toggle("on",!!item);renderPreview();
  }
  function renderList() {
    el("artistList").innerHTML=state.entries.map(x=>`<button class="artist-item ${editing===x.id ? "editing" : ""}" type="button" data-artist="${esc(x.id)}"><b>${esc(x.name)}${state.selected===x.id ? " · 已启用" : ""}</b><span>${esc(x.prompt)}</span></button>`).join("") || '<p class="hint">还没有画师串。可以在右侧新建，也可以导入自己的文件。</p>';
    el("artistExport").disabled=!state.entries.length;
  }
  function edit(id) {
    editing=id;const item=state.entries.find(x=>x.id===id);
    el("artistName").value=item?.name || "";el("artistText").value=item?.prompt || "";el("artistDelete").disabled=!item;
    renderList();status(item ? "编辑后点击「保存并启用」即可更新。" : "输入名称和画师串，再保存。");
  }
  function open() {edit(selected()?.id || state.entries[0]?.id || null);dialog.showModal();el("artistName").focus();}
  function close() {dialog.close();el("btnArtists").focus();}
  function importText(text,filename="") {
    const incoming=ArtistLibraryTools.parse(text,filename),entries=ArtistLibraryTools.merge(state.entries,incoming);
    const imported=entries.find(x=>x.name===incoming[0].name);
    persist({entries,selected:imported.id});changed();edit(imported.id);status(`已导入 ${incoming.length} 条，已启用「${imported.name}」。`);
    toast(`画师串已导入：${incoming.length} 条`);
  }
  window.KomaArtists={
    apply:prompt=>ArtistLibraryTools.apply(prompt,selected()),
    snapshot:()=>selected() ? {...selected()} : null,
    refresh:renderPreview,
    restore:snapshot=>{
      try {
        if (!snapshot) {persist({...state,selected:null});renderControls();return;}
        const row=ArtistLibraryTools.entry(snapshot);
        let existing=state.entries.find(x=>x.name===row.name && x.prompt===row.prompt),entries=state.entries;
        if (!existing) {
          let name=row.name,index=1;
          while(entries.some(x=>x.name===name)) name=`${row.name.slice(0,100)}（历史 ${index++}）`;
          existing=ArtistLibraryTools.entry({...row,name});entries=[...entries,existing];
          if(entries.length>ArtistLibraryTools.LIMIT) throw new Error("画师串库已满，请删除一条再复用");
        }
        persist({entries,selected:existing.id});renderControls();
      } catch(e) {toast("恢复画师串失败："+e.message,{bad:true});}
    },open
  };
  el("btnArtists").onclick=open;el("artistClose").onclick=close;
  el("artistReload").onclick=async()=>{el("artistReload").disabled=true;await loadRemote(true);el("artistReload").disabled=false;};
  dialog.addEventListener("click",e=>{if(e.target===dialog){const r=dialog.getBoundingClientRect();if(e.clientX<r.left || e.clientX>r.right || e.clientY<r.top || e.clientY>r.bottom) close();}});
  dialog.addEventListener("close",()=>el("btnArtists").focus());
  el("artistSelect").onchange=e=>{try {persist({...state,selected:e.target.value || null});changed();}catch(err){renderControls();toast("保存画师串失败："+err.message,{bad:true});}};
  el("prompt").addEventListener("input",renderPreview);
  el("artistPreview").addEventListener("toggle",renderPreview);
  el("artistNew").onclick=()=>{edit(null);el("artistName").focus();};
  el("artistList").onclick=e=>{const b=e.target.closest("[data-artist]");if(b) edit(b.dataset.artist);};
  el("artistEditor").onsubmit=e=>{
    e.preventDefault();
    try {
      const row=ArtistLibraryTools.entry({name:el("artistName").value,prompt:el("artistText").value});
      const entries=state.entries.map(x=>({...x})),index=entries.findIndex(x=>x.id===editing);
      if (entries.some(x=>x.name===row.name && x.id!==editing)) throw new Error("名称已存在，请换个名称或编辑已有画师串");
      if (index>=0) entries[index]={...row,id:editing};else entries.push(row);
      if(entries.length>ArtistLibraryTools.LIMIT) throw new Error("画师串库已满");
      const id=index>=0 ? editing : row.id;persist({entries,selected:id});changed();edit(id);status(`已保存并启用「${row.name}」。`);toast("画师串已保存并启用");
    } catch(err) {status(err.message,true);}
  };
  el("artistDelete").onclick=()=>{
    if (!editing) return;
    try {
      const previous=state,name=state.entries.find(x=>x.id===editing)?.name;
      persist({entries:state.entries.filter(x=>x.id!==editing),selected:state.selected===editing ? null : state.selected});
      undo=previous;el("artistUndo").hidden=false;changed();edit(state.entries[0]?.id || null);status(`已删除「${name}」，可以撤销。`);
    } catch(err) {status(err.message,true);}
  };
  el("artistUndo").onclick=()=>{try {if(undo){persist(undo);undo=null;el("artistUndo").hidden=true;changed();edit(state.selected);status("已恢复删除前的画师串库。");}}catch(err){status(err.message,true);}};
  el("artistPasteToggle").onclick=()=>{const box=el("artistPasteBox");box.hidden=!box.hidden;el("artistPasteToggle").setAttribute("aria-expanded",String(!box.hidden));if(!box.hidden) el("artistPaste").focus();};
  el("artistPasteImport").onclick=()=>{try {importText(el("artistPaste").value);el("artistPaste").value="";}catch(err){status(err.message,true);}};
  el("artistFile").onchange=async e=>{
    const file=e.target.files[0];if(!file) return;
    try {if(file.size>1024*1024) throw new Error("画师串文件不能超过 1 MB");importText(await file.text(),file.name);}catch(err){status("导入失败："+err.message,true);}finally{e.target.value="";}
  };
  el("artistExport").onclick=()=>{
    const url=URL.createObjectURL(new Blob([JSON.stringify({format:"koma-artists/v1",entries:state.entries},null,2)],{type:"application/json"}));
    const a=document.createElement("a");a.href=url;a.download="koma-artists.json";a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);status("已导出画师串库。");
  };
  window.addEventListener("storage",e=>{if(e.key===KEY) {try {const saved=e.newValue ? JSON.parse(e.newValue) : {entries:[],selected:null};if(!Array.isArray(saved.entries)) return;state=saved;renderControls();if(dialog.open) edit(state.selected);}catch{}}});
  renderControls();
  void loadRemote();
})();
