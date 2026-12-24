import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Bookmark, Check, Download, ExternalLink, Layers, Plus, RefreshCw, Search, Undo2, X } from 'lucide-react';
import { StudioApi } from '../api.js';
import archive from '../../../panel/civitai_archive.json' with { type: 'json' };
import amdMarker from '../../../workflows/marker_512_amd.json' with { type: 'json' };
import {
  checkFile, civitai, identifyBase, makeLoraSlot, matchVersion, mergeCivitaiSlot,
  mossCandidates, rankVersions, sameContext, searchParams, workflowMatch,
} from '../civitaiLora.js';
import { buildLoraOverridesPayload } from '../loraSlots.js';
import { appendTagDedup } from '../promptTools.js';
import '../styles/civitai.css';

const amdMarkerName = 'marker_512_amd.json';

function formatSize(bytes) {
  if (bytes == null) return '大小未知';
  return bytes >= 2 ** 30 ? `${(bytes / 2 ** 30).toFixed(1)} GiB` : `${Math.ceil(bytes / 2 ** 20)} MiB`;
}

function selectedFile(item, selected) {
  return item.files.find(file => file.fileId === selected[item.versionId]) || item.files.find(file => file.primary) || item.files[0];
}

function uniqueVersions(items) {
  return [...new Map(items.map(item => [item.versionId, item])).values()];
}

function useCatalog(tab, params, family) {
  const [items, setItems] = useState([]);
  const [cursor, setCursor] = useState('');
  const [page, setPage] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const key = JSON.stringify([tab, params, family]);
  const lastKey = useRef('');
  useEffect(() => {
    let current = true;
    const next = key === lastKey.current ? page : '';
    if (key !== lastKey.current) {
      setItems([]);
      setCursor('');
      setPage('');
      lastKey.current = key;
    }
    setError('');
    setLoading(false);
    if (tab === 'saved' || (tab === 'recommend' && !family)) return;
    setLoading(true);
    async function load() {
      const exact = params.versionId || params.modelId;
      const query = tab === 'recommend' ? { baseModels: family, sort: 'Most Downloaded' } : {
        ...params, ...(!exact && family ? { baseModels: family } : {}), ...(next ? { cursor: next } : {}),
      };
      const requests = [civitai.search(query)];
      if (tab === 'recommend' && family === 'MOSS Image') requests.push(civitai.search({ ids: mossCandidates }));
      const results = await Promise.allSettled(requests);
      if (!current) return;
      const rows = results.flatMap(result => result.value?.items || []);
      if (results.every(result => result.status === 'rejected')) setError(results[0].reason.message);
      else {
        setItems(previous => uniqueVersions(next ? [...previous, ...rows] : rows));
        setCursor(results[0].value?.nextCursor || '');
      }
      setLoading(false);
    }
    void load();
    return () => { current = false; };
  }, [key, page, retry]);
  return { items, loading, error, more: cursor && cursor !== page ? () => setPage(cursor) : null, retry: () => setRetry(value => value + 1) };
}

function WorkflowChoices({ item, file, target, names, busy, onChoose }) {
  const alternatives = [null, ...names].filter(name => name !== target.wf);
  const [rows, setRows] = useState([]);
  const [limit, setLimit] = useState(4);
  const pending = rows.length < Math.min(limit, alternatives.length);
  useEffect(() => {
    if (!pending) return;
    let current = true;
    const wf = alternatives[rows.length];
    const addRow = row => { if (current) setRows(previous => [...previous, { wf, ...row }]); };
    civitai.check({ ...target, wf, files: [checkFile(file)] })
      .then(report => addRow({ report, ...workflowMatch(item, file, report) }))
      .catch(failure => addRow({ blocked: failure.message }));
    return () => { current = false; };
  }, [pending, rows.length, target, item.versionId, file.sha256]);
  return (
    <div className="civ-workflows">
      <div className="civ-meta">只切换本次绘图，沿用所选工作流的原始槽位。原草稿的额外 LoRA 不会带入。</div>
      {[...rows].sort((left, right) => Number(!!left.blocked) - Number(!!right.blocked)).map(row => (
        <div className="civ-between" key={row.wf || ''}>
          <div><strong>{row.wf || '内置 MOSS'}</strong>
            <div className="civ-meta">{row.report?.base_name}</div>
            <div className={row.blocked ? 'civ-warning' : 'civ-meta'}>{row.blocked || `${row.label} · 依赖已就绪`}</div>
          </div>
          {!row.blocked && <button type="button" className="ms-btn ms-btn-sm" disabled={busy} onClick={() => onChoose(row)}>
            {row.local ? '切换并加入' : '下载并切换'}
          </button>}
        </div>
      ))}
      {pending ? <span role="status">正在核验工作流 {rows.length + 1} / {alternatives.length}…</span>
        : rows.length < alternatives.length && <button type="button" className="ms-btn ms-btn-sm" onClick={() => setLimit(value => value + 4)}>继续检查其他工作流</button>}
    </div>
  );
}

export default function CivitaiLoraDrawer({ nodeId, nodeName, workflow, steps, names, prompt, setForm, slots, setSlots, onClose, onFocusSlot, onUseLoraWorkflow, onWorkflowAdded }) {
  const dialog = useRef(null);
  const alive = useRef(false);
  const [tab, setTab] = useState('recommend');
  const [text, setText] = useState('');
  const [mode, setMode] = useState('query');
  const [params, setParams] = useState({});
  const [allBases, setAllBases] = useState(false);
  const [context, setContext] = useState(null);
  const [nodeError, setNodeError] = useState('');
  const [revision, setRevision] = useState(0);
  const [library, setLibrary] = useState([]);
  const [libraryReady, setLibraryReady] = useState(false);
  const [configured, setConfigured] = useState(false);
  const [showCredentials, setShowCredentials] = useState(false);
  const [saving, setSaving] = useState(null);
  const [selected, setSelected] = useState({});
  const [useArchive, setUseArchive] = useState({});
  const [exploring, setExploring] = useState(null);
  const [available, setAvailable] = useState(new Map());
  const [busy, setBusy] = useState(false);
  const [download, setDownload] = useState(null);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [undo, setUndo] = useState(null);
  const target = useMemo(() => ({ node_id: nodeId || 'primary', wf: workflow || null, steps }), [nodeId, workflow, steps]);
  const { family, variant } = identifyBase(context?.base_name);
  const offerMarker = family === 'MOSS Image' && variant === 'SFT' && !names.includes(amdMarkerName);
  const catalog = useCatalog(tab, params, tab === 'search' && allBases ? '' : family);
  const favorites = useMemo(() => new Set(library.map(item => item.versionId)), [library]);
  const candidates = useMemo(() => tab === 'saved' ? library : tab === 'recommend'
    ? uniqueVersions([...library, ...catalog.items]) : catalog.items, [tab, library, catalog.items]);
  const results = tab === 'recommend'
    ? rankVersions(candidates, { context, slots, prompt, favorites, available }) : candidates;

  useEffect(() => {
    alive.current = true;
    const element = dialog.current;
    element.showModal();
    return () => { alive.current = false; element.close(); };
  }, []);

  useEffect(() => {
    let current = true;
    civitai.library().then(data => {
      if (!current) return;
      setLibrary(data.items);
      setConfigured(data.configured);
      setLibraryReady(true);
    }).catch(failure => { if (current) setError(`读取收藏失败 · ${failure.message}`); });
    return () => { current = false; };
  }, []);

  useEffect(() => {
    let current = true;
    setNodeError('');
    setContext(null);
    setAvailable(new Map());
    civitai.check({ ...target, files: [] }).then(data => {
      if (current) setContext(data);
    }).catch(failure => { if (current) setNodeError(failure.message); });
    return () => { current = false; };
  }, [target, revision]);

  useEffect(() => {
    if (!context?.can_append || !candidates.length) return;
    let current = true;
    const files = candidates.map(item => selectedFile(item, selected)).filter(Boolean).map(checkFile);
    async function locate() {
      for (let start = 0; start < files.length && current; start += 16) {
        const result = await civitai.check({ ...target, files: files.slice(start, start + 16) });
        if (!current) return;
        if (!sameContext(context, result)) throw new Error('目标节点或工作流有变化，请刷新核对');
        setAvailable(previous => {
          const updated = new Map(previous);
          for (const item of result.items) {
            if (item.available) updated.set(item.sha256, item.lora_name);
            else updated.delete(item.sha256);
          }
          return updated;
        });
      }
    }
    locate().catch(failure => { if (current) setNodeError(failure.message); });
    return () => { current = false; };
  }, [candidates, selected, context, target]);

  const search = value => {
    try {
      const query = searchParams(value, mode);
      setError('');
      setTab('search');
      setParams(query.modelId || query.versionId ? query : { ...query, sort: params.sort || 'Most Downloaded' });
    } catch (failure) { setError(failure.message); }
  };

  const save = async item => {
    const wanted = !favorites.has(item.versionId);
    setSaving(item.versionId);
    setError('');
    try {
      const response = await civitai.save(item.versionId, wanted);
      setLibrary(previous => wanted ? uniqueVersions([response.item || item, ...previous]) : previous.filter(entry => entry.versionId !== item.versionId));
      setNotice(wanted ? `已收藏 ${item.name} · ${item.version}` : '已取消收藏');
    } catch (failure) { setError(failure.message); }
    finally { setSaving(null); }
  };

  const addMarker = async () => {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const result = await StudioApi.saveWorkflow({ name: amdMarkerName, workflow: amdMarker, overwrite: false, auto_install: false });
      if (!result.ok || result.name !== amdMarkerName) throw new Error('未确认工作流已保存，请刷新工作流库核对');
      onWorkflowAdded(result.name);
      setNotice('已保存 512 测试工作流。点击「适配工作流」核验当前节点的模型和依赖。');
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  };

  const saveCredentials = async event => {
    event.preventDefault();
    const field = event.currentTarget.elements.civitai;
    const token = field.value.trim();
    field.value = '';
    if (!token) return;
    setBusy(true);
    setError('');
    try {
      const result = await StudioApi.saveWorkflowCredentials({ civitai: token });
      if (!result.configured?.civitai) throw new Error('未确认令牌保存状态');
      setConfigured(true);
      setShowCredentials(false);
      setNotice('已保存 Civitai 令牌，可重新尝试下载。');
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  };

  const insert = word => {
    const next = appendTagDedup(prompt, word);
    if (next === prompt) { setNotice('提示词中已包含这个触发词'); return; }
    setUndo({ before: prompt, after: next });
    setForm(previous => ({ ...previous, prompt: next }));
    setNotice(`已插入「${word}」`);
  };

  const attach = async (item, file, destination, expected, switching) => {
    const latest = await civitai.check({ ...destination, files: [checkFile(file)] });
    if (!alive.current) return;
    if (!sameContext(expected, latest)) throw new Error('节点、工作流或底模已变化，文件未加入。请刷新后重试');
    if (!latest.can_append) throw new Error(latest.reason || '当前工作流无法追加 LoRA');
    if (!latest.workflow_ready) throw new Error(latest.workflow_reason || '工作流依赖尚未核实，请更新网关后重试');
    const compatibility = matchVersion(item, latest, switching ? [] : slots);
    if (compatibility.blocked) throw new Error(compatibility.blocked);
    const name = latest.items.find(entry => entry.available && entry.sha256 === file.sha256)?.lora_name;
    if (!name) throw new Error('未找到校验通过且 ComfyUI 可见的文件，请稍后刷新检查');
    const existing = !switching && slots.find(slot => slot.lora_name === name);
    if (existing?.node_id || existing?.character_card_id) return onFocusSlot(existing);
    if (latest.active_loras.includes(name)) throw new Error('工作流已使用该文件，请在原槽位调整');
    const incoming = makeLoraSlot(item, file, name, latest, destination);
    if (switching) {
      onUseLoraWorkflow(incoming);
      onClose();
      return;
    }
    if (buildLoraOverridesPayload(mergeCivitaiSlot(slots, incoming)).length > 16) throw new Error('当前已达 16 个槽位，请先移除一个 LoRA');
    setSlots(previous => mergeCivitaiSlot(previous, incoming));
    setAvailable(previous => new Map(previous).set(file.sha256, name));
    setNotice(`已加入本次「${workflow || '内置 MOSS'}」工作流 · 可在绘图页调整权重`);
  };

  const install = async (item, file, uncertain, alternate) => {
    if (uncertain && !window.confirm(`未能确定适配关系。请确认 ${item.baseModel} LoRA 能用于 ${context.base_name || '当前底模'}，继续加入吗？`)) return;
    const destination = alternate ? { ...target, wf: alternate.wf } : target;
    const expected = alternate?.report || context;
    const apply = () => attach(item, file, destination, expected, !!alternate);
    setBusy(true);
    setNotice('');
    setError('');
    try {
      if (alternate ? alternate.local : available.has(file.sha256)) return await apply();
      const response = await civitai.install({
        ...destination, versionId: item.versionId, fileId: file.fileId, sha256: file.sha256,
        ...(useArchive[file.sha256] ? { source: 'hf-mirror' } : {}),
        instance: expected.instance, base_name: expected.base_name, workflow_hash: expected.workflow_hash || '',
      });
      if (response.lora_name) return await apply();
      if (!response.task?.id) throw new Error('节点未返回下载任务');
      let task = response.task;
      while (alive.current && ['queued', 'downloading'].includes(task.status || 'queued')) {
        setDownload({ ...task, label: item.name });
        await new Promise(resolve => setTimeout(resolve, 1600));
        if (!alive.current) return;
        const data = await StudioApi.listNodeDownloads(target.node_id);
        task = data.items.find(entry => entry.id === task.id);
        if (!task) throw new Error('未找到下载任务，请刷新目标节点');
      }
      if (!alive.current) return;
      if (task.status === 'cancelled') return setNotice('已取消下载');
      if (task.status !== 'done') throw new Error(task.error || '下载失败，请重新检查节点');
      if (task.sha256?.toLowerCase() !== file.sha256) throw new Error('下载摘要不匹配，文件未加入');
      await apply();
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); setDownload(null); }
  };

  const cancel = async () => {
    try { await StudioApi.cancelNodeDownload(download.id, target.node_id); }
    catch (failure) { setError(failure.message); }
  };

  const renderItem = item => {
    const file = selectedFile(item, selected);
    const match = matchVersion(item, context, slots);
    const local = file && available.get(file.sha256);
    const mirror = archive[item.versionId];
    const hasArchive = file && mirror && ['fileId', 'size', 'sha256'].every(key => file[key] === mirror[key]);
    const mounted = file && slots.find(slot => (slot.civitai?.sha256 === file.sha256 && sameContext(context, slot.civitai)
      && slot.civitai.node_id === target.node_id && slot.civitai.wf === target.wf) || (!slot.civitai && slot.lora_name === local));
    const active = local && context?.active_loras.includes(local);
    const saved = favorites.has(item.versionId);
    const expanded = exploring === item.versionId;
    const reason = match.blocked || (!file && '暂无可安全安装的文件') || (!local && context?.free_bytes != null && context.free_bytes < file?.size && '磁盘空间不足');
    return (
      <article className="civ-card" key={item.versionId}>
        <div className="civ-preview">
          <Layers size={26} />
          {item.preview && <img alt="" loading="lazy" referrerPolicy="no-referrer" src={item.preview} onError={event => { event.currentTarget.hidden = true; }} />}
        </div>
        <div className="civ-copy">
          <div className="civ-between">
            <h3>{item.name}</h3>
            <button type="button" aria-label={saved ? '取消收藏' : '收藏版本'} title={saved ? '取消收藏' : '收藏版本'} aria-pressed={saved} disabled={!libraryReady || Boolean(saving)} className="ms-btn ms-btn-ghost" onClick={() => save(item)}>
              <Bookmark size={17} fill={saved ? 'currentColor' : 'none'} />
            </button>
          </div>
          <div className="civ-meta">{item.creator && `@${item.creator} · `}{item.version} · {item.baseModel} · {formatSize(file?.size)}</div>
          {item.files.length > 1 && <select className="ms-select" aria-label="选择模型文件" value={file.fileId} onChange={event => setSelected(previous => ({ ...previous, [item.versionId]: Number(event.target.value) }))}>
            {item.files.map(entry => <option key={entry.fileId} value={entry.fileId}>{entry.name} · {formatSize(entry.size)}</option>)}
          </select>}
          <div className="ms-row">
            {reason ? <span className="civ-warning">{reason}</span> : (item.reasons || [match.label, local && '节点已有']).filter(Boolean).map(label => <span className="ms-tag" key={label}>{label}</span>)}
            {item.trainedWords.map(word => <button type="button" className="ms-chip" key={word} onClick={() => insert(word)} title="插入正向提示词"><Plus size={11} />{word}</button>)}
          </div>
          {hasArchive && !local && !mounted && <label className="civ-meta ms-row">
            下载来源
            <select className="ms-select" disabled={busy} value={useArchive[file.sha256] ? 'hf-mirror' : 'civitai'}
              onChange={event => setUseArchive({ ...useArchive, [file.sha256]: event.target.value === 'hf-mirror' })}>
              <option value="civitai">Civitai 官方</option>
              <option value="hf-mirror">HF Mirror 公开归档 · 同 SHA256</option>
            </select>
          </label>}
          <div className="civ-between civ-actions">
            <a href={`https://civitai.com/models/${item.modelId}?modelVersionId=${item.versionId}`} target="_blank" rel="noreferrer">原页与许可 <ExternalLink size={11} /></a>
            {file && (workflow || names.length > 0) && <button type="button" className="ms-btn ms-btn-sm" aria-expanded={expanded} disabled={busy} onClick={() => setExploring(expanded ? null : item.versionId)}>
              {expanded ? '收起工作流' : '适配工作流'}
            </button>}
            {mounted ? <button type="button" className="ms-btn" onClick={() => onFocusSlot(mounted)}><Check size={14} />查看槽位</button>
              : <button type="button" className="ms-btn ms-btn-primary" disabled={busy || !!reason || !context?.can_append || !context.workflow_ready || !!nodeError || !!active} onClick={() => install(item, file, match.uncertain)}>
                {active ? '工作流已挂载' : local ? <><Plus size={14} />加入</> : <><Download size={14} />下载并加入</>}
              </button>}
          </div>
        </div>
        {expanded && file && <WorkflowChoices key={JSON.stringify([file.sha256, names, revision])} item={item} file={file} target={target} names={names} busy={busy} onChoose={row => install(item, file, false, row)} />}
      </article>
    );
  };

  return (
    <dialog className="civ-drawer" ref={dialog} onCancel={onClose} aria-labelledby="civ-heading">
      <header className="civ-header">
        <div className="civ-between">
          <div><div className="civ-caption">CIVITAI / LoRA</div><h2 id="civ-heading">找 LoRA</h2></div>
          <button type="button" className="ms-btn ms-btn-ghost" aria-label="关闭 LoRA 抽屉" onClick={onClose}><X size={20} /></button>
        </div>
        <div className="civ-node">
          <div>
            <strong>{nodeName} · {family ? [family, variant].filter(Boolean).join(' ') : context ? '底模待确认' : nodeError ? '节点待连接' : '正在检查节点…'}</strong>
            {context?.free_bytes != null && <span> · 可用 {formatSize(context.free_bytes)}</span>}
            <div>本次工作流 · {workflow || '内置 MOSS'}</div>
            <div>{context?.base_name || '可先搜索和收藏，连接 GPU 后再加入'}</div>
            {!nodeId && <div>自动调度时，含此 LoRA 的任务将固定到主引擎。</div>}
            {(nodeError || context?.reason) && <div className="civ-warning">{nodeError || context.reason}</div>}
            {context?.can_append && !context.workflow_ready && <div className="civ-warning">{context.workflow_reason || '尚未核实工作流依赖，请更新 GPU 网关'}</div>}
          </div>
          <button type="button" aria-label="重新检查节点" className="ms-btn ms-btn-ghost" disabled={busy} onClick={() => setRevision(value => value + 1)}><RefreshCw size={15} /></button>
        </div>
        <form className="civ-search" onSubmit={event => { event.preventDefault(); search(text); }}>
          <select aria-label="搜索类型" className="ms-select" value={mode} onChange={event => setMode(event.target.value)}>
            <option value="query">名称</option><option value="tag">标签</option><option value="username">作者</option><option value="versionId">版本 ID</option>
          </select>
          <input className="ms-input" aria-label="搜索 LoRA" placeholder="试试胶片、水彩，或粘贴模型链接" type="search" maxLength={512} value={text} onChange={event => setText(event.target.value)} />
          <button className="ms-btn ms-btn-primary" aria-label="搜索" type="submit"><Search size={16} /></button>
        </form>
        <div className="civ-between">
          <div className="ms-seg">
            {[['recommend', '为你推荐'], ['search', '搜索结果'], ['saved', `收藏 ${library.length}`]].map(([id, label]) => (
              <button type="button" className={`ms-seg-btn${tab === id ? ' active' : ''}`} key={id} aria-pressed={tab === id} onClick={() => setTab(id)}>{label}</button>
            ))}
          </div>
          {tab === 'search' && !params.modelId && !params.versionId && <div className="ms-row">
            {family && <label><input type="checkbox" checked={allBases} onChange={event => setAllBases(event.target.checked)} />全部底模</label>}
            <select className="ms-select" aria-label="排序方式" value={params.sort || 'Most Downloaded'} onChange={event => setParams({ ...params, sort: event.target.value })}>
              <option value="Most Downloaded">下载最多</option><option value="Most Liked">喜欢最多</option><option value="Newest">最新发布</option><option value="Highest Rated">评分最高</option>
            </select>
          </div>}
        </div>
      </header>
      <section className="civ-results" aria-label="LoRA 版本列表">
        {offerMarker && <div className="civ-between">
          <div className="civ-meta">AMD · MOSS SFT · 512×512 · 8 步<br />保存到工作流库，保留当前工作流和槽位。</div>
          <button type="button" className="ms-btn ms-btn-sm" disabled={busy} onClick={addMarker}>
            <Plus size={14} />添加 512 测试工作流
          </button>
        </div>}
        {tab === 'recommend' && <p className="civ-meta">按实际底模、提示词和收藏推荐。提示词仅在本地匹配。</p>}
        {tab === 'search' && params.query && <p className="civ-meta">正在浏览「{params.query}」{family && !allBases && ` · ${family}`}</p>}
        {results.map(renderItem)}
        {catalog.loading && <p role="status">正在读取 Civitai…</p>}
        {catalog.error && <div className="ms-row civ-warning">{catalog.error}<button className="ms-btn" onClick={catalog.retry}>重试</button></div>}
        {!catalog.loading && !results.length && !catalog.error && <div className="civ-empty">
          <Layers size={24} />
          <p>{tab === 'saved' ? '还没有收藏，在版本卡片上点书签即可保存。' : tab === 'recommend' ? family ? '暂无适配推荐，可搜索其他风格。' : '确认底模后会显示推荐，可先搜索或查看收藏。' : '没有匹配的版本，试试其他关键词。'}</p>
          {tab !== 'search' && <button type="button" className="ms-btn" onClick={() => setTab('search')}>浏览 Civitai</button>}
        </div>}
        {tab === 'search' && catalog.more && !catalog.loading && <button type="button" className="ms-btn" onClick={catalog.more}>加载更多</button>}
      </section>
      <footer className="civ-footer" aria-live="polite">
        {download ? <>
          <div className="civ-between"><strong>{download.label} · {Math.round(download.percent || 0)}%</strong><button type="button" className="ms-btn" onClick={cancel}>取消下载</button></div>
          <progress max="100" value={download.percent || 0} />
          <div>关闭后节点会继续下载，完成后请手动加入。</div>
        </> : busy ? '正在核对版本和节点文件…' : <div className="civ-between">
          <span className={error ? 'civ-warning' : ''}>{error || notice || (configured ? 'Civitai 令牌已配置' : '公开搜索无需令牌，部分下载需要授权。')}</span>
          {undo && undo.after === prompt && <button className="ms-btn" type="button" onClick={() => { setForm(previous => ({ ...previous, prompt: undo.before })); setUndo(null); setNotice('已撤销触发词'); }}><Undo2 size={13} />撤销插入</button>}
          <button type="button" className="ms-btn ms-btn-sm" aria-expanded={showCredentials} onClick={() => setShowCredentials(value => !value)}>{configured ? '更新令牌' : '配置令牌'}</button>
        </div>}
        {showCredentials && !busy && <form className="civ-token" onSubmit={saveCredentials}>
          <input type="password" name="civitai" aria-label="Civitai API Token" className="ms-input" maxLength={4096} placeholder="Civitai API Token" required autoComplete="off" />
          <button type="submit" className="ms-btn ms-btn-primary">保存到面板</button>
        </form>}
      </footer>
    </dialog>
  );
}
