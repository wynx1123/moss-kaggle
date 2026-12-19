import React, { useEffect, useRef, useState } from 'react';
import {
  ArrowLeft, ArrowRight, Check, CheckCircle2, ChevronRight, Copy, Cpu, Download,
  HardDrive, MessageCircle, RefreshCw, Search, Send, Square, X,
} from 'lucide-react';
import { StudioApi } from '../api.js';
import { providerLabels } from '../notebookChannels.js';
import { chatRoute, streamChat } from '../studioUtils.js';
import {
  cacheLimitPayload, canRaiseCache, chooseModelFile, deploymentActive, deploymentEndpoint, deploymentPayload, deploymentTarget,
  endpointNotice, formatBytes, preferredSource,
  rememberDeployment, RP_MODEL, runningModel, STAGES,
} from '../modelDeployment.js';
import '../styles/model-deploy.css';

const rollbackMessage = {
  restored: '已重新启动原模型。', unchanged: '原服务未变更。',
  failed: '原模型也未能恢复，请在 GPU 引擎中检查节点状态。',
};

function DeploymentProgress({ job, onCancel, pending, onClose }) {
  const step = STAGES.findIndex(([key]) => key === job.state);
  const percent = job.total > 0 ? Math.min(100, Math.floor(100 * (job.downloaded || 0) / job.total)) : null;
  const verifying = job.phase === 'verifying' || job.phase === 'verified';
  return <section className="md-stack" aria-label="部署进度">
    <strong className="md-name">{job.filename || job.model}</strong>
    <ol className="md-stages">
      {STAGES.map(([key, label], i) => <li key={key} aria-current={i === step ? 'step' : undefined} className={i < step ? 'done' : ''}>
        {i < step ? <Check size={15} /> : '0' + (i + 1)} {label}
      </li>)}
    </ol>
    {job.state === 'downloading' ? <>
      <div className="md-line ms-mono">
        <span>{!verifying && formatBytes(job.downloaded || 0) + ' / '}{formatBytes(job.total)} {job.bytes_per_second > 0 && ' · ' + formatBytes(job.bytes_per_second) + '/s'}</span>
        <b>{verifying ? '正在校验文件' : job.phase === 'connecting' || percent == null ? '正在连接' : percent + '%'}</b>
      </div>
      <progress max="100" value={verifying ? undefined : percent ?? undefined} aria-label="模型下载与校验" />
    </> : <p role="status">{job.state === 'starting' ? '正在把新模型加载到显卡，对话会短暂停用。' : '正在发送测试问题，收到有效回答后即可试聊。'}</p>}
    <p>可以关闭窗口，任务会在节点上继续。随时从「搜索换模型」选回这个节点查看进度。</p>
    <div className="md-line">
      {job.state === 'downloading' && <button className="ms-btn ms-btn-danger" disabled={!job.id || pending} onClick={onCancel}>
        <Square size={12} /> {pending ? '取消中…' : '取消下载'}
      </button>}
      <button className="ms-btn" onClick={onClose}>在后台继续</button>
    </div>
  </section>;
}

function CopyField({ label, value }) {
  const [copied, setCopied] = useState('');
  useEffect(() => { setCopied(''); }, [value]);
  return <div className="md-copy">
    <span>{label}</span><code>{value}</code>
    <button className="ms-btn ms-btn-sm" aria-label={'复制' + label} onClick={async () => {
      try { await navigator.clipboard.writeText(value); setCopied('已复制'); }
      catch { setCopied('请手动复制'); }
    }}><Copy size={13} />{copied || '复制'}</button>
  </div>;
}

function TryModel({ job, model, nodeId, onChat }) {
  const [prompt, setPrompt] = useState('你好，请用一句话介绍自己。');
  const [reply, setReply] = useState('');
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  const controller = useRef(null);
  useEffect(() => () => controller.current?.abort(), []);
  const endpoint = deploymentEndpoint(job.base_url);
  const notice = endpointNotice(endpoint);
  const send = async event => {
    event.preventDefault();
    if (pending || !prompt.trim()) return;
    setPending(true);
    setReply('');
    setError('');
    controller.current = new AbortController();
    try {
      const text = await streamChat({
        ...chatRoute(nodeId, model), messages: [{ role: 'user', content: prompt.trim() }],
        max_tokens: 512, chat_template_kwargs: { enable_thinking: false },
      }, { signal: controller.current.signal, onText: chunk => setReply(prev => prev + chunk) });
      if (!text.trim()) setError('没有收到文字回答，请换个问题再试。');
    } catch (failure) {
      if (failure.name !== 'AbortError') setError(failure.message);
    } finally { setPending(false); }
  };
  return <div className="md-stack md-try">
    {job.state === 'ready' && job.answer && !pending && !reply && <p className="md-reply">自动测试收到回复「{job.answer}」</p>}
    <form className="md-input-row" onSubmit={send}>
      <input className="ms-input" value={prompt} onChange={e => setPrompt(e.target.value)} disabled={pending}
        aria-label="试聊问题" maxLength={1000} placeholder="写一句话试试…" />
      {pending ? <button type="button" className="ms-btn" onClick={() => controller.current?.abort()}><Square size={13} /> 停止</button>
        : <button className="ms-btn ms-btn-primary" disabled={!prompt.trim()}><Send size={14} /> 试聊</button>}
    </form>
    {(pending || reply) && <div className="md-reply" role="status">{reply || '正在等待模型回复…'}</div>}
    {error && <p role="alert">{error}</p>}
    <div className="md-api">
      <strong>电脑客户端 · OpenAI 兼容</strong>
      {endpoint && <CopyField label="Base URL" value={endpoint} />}
      <CopyField label="模型 ID" value={model} />
      {job.current_engine && <CopyField label="推理引擎" value={job.current_engine === 'strata' ? 'Strata' : job.current_engine} />}
      {Number.isSafeInteger(job.context_length) && <CopyField label="上下文" value={String(job.context_length)} />}
      {notice && <p className="md-warning">{notice}</p>}
      {endpoint && <p>复制以上两项，地址已包含 <code>/v1</code>。API Key 填这个节点的网关密钥。导入的云节点可在私有 <code>node.json</code> 中找到 <code>api_key</code>，请勿分享。</p>}
    </div>
    <div className="md-line"><span>试聊不会写入对话档案。</span>
      <button className="ms-btn" disabled={pending} onClick={onChat}><MessageCircle size={15} /> 进入对话</button>
    </div>
  </div>;
}

function ModelVersions({ repo, node, job, onDeploy, pending, adjusting, setAdjusting, onBack, retryFile }) {
  const [options, setOptions] = useState(null);
  const [filename, setFilename] = useState('');
  const [engine, setEngine] = useState(job?.current_engine === 'strata' ? 'strata' : 'llama.cpp');
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const [source, setSource] = useState(() => preferredSource(node?.provider));
  const [raised, setRaised] = useState(null);
  const preferredFile = useRef(retryFile);
  const nodeId = job?.supported && job.installed ? node?.id : '';
  const locked = pending || adjusting;
  useEffect(() => {
    let live = true;
    setError('');
    setOptions(null);
    StudioApi.getLlmOptions(repo, nodeId, source).then(data => {
      if (!live) return;
      if (!data?.files?.length || data.repo !== repo) throw new Error('未找到可用的单文件 GGUF 模型，请换一个仓库。');
      setOptions(data);
      setFilename(chooseModelFile(data.files, preferredFile.current)?.filename || '');
    }).catch(err => { if (live) setError(err.message); });
    return () => { live = false; };
  }, [repo, nodeId, source, attempt]);
  const file = options?.files.find(f => f.filename === filename);
  const hasStrata = file?.engines?.includes('strata');
  const payload = deploymentPayload(nodeId, job, options, filename, hasStrata ? engine : 'llama.cpp');
  const limit = cacheLimitPayload(nodeId, job, options, filename);
  const raiseCache = async () => {
    if (locked || !limit) return;
    preferredFile.current = filename;
    setAdjusting(true);
    setRaised(null);
    try {
      const result = await StudioApi.raiseLlmCacheLimit(limit);
      if (!result?.ok || result.max_gib !== limit.raise_cache_to_gib) throw new Error('未收到节点确认。');
      setRaised(limit);
      setOptions(null);
      setAttempt(n => n + 1);
    } catch (failure) {
      setError('无法确认缓存上限。' + failure.message + ' 请重试以刷新版本和容量。');
    } finally { setAdjusting(false); }
  };
  const current = runningModel(job);
  return <section className="md-stack">
    <div className="md-line">
      <button className="ms-btn ms-btn-sm ms-btn-ghost" disabled={locked} onClick={onBack}><ArrowLeft size={14} /> 返回搜索</button>
      <strong className="md-name">{repo}</strong>
    </div>
    {raised && <p className="md-good" role="status">已将此节点缓存上限调至 {raised.raise_cache_to_gib} GiB。尚未开始下载，请确认版本后再部署。</p>}
    {error ? <div className="md-line"><span role="alert">{error}</span><button className="ms-btn" onClick={() => setAttempt(n => n + 1)}>重试</button></div>
      : !options ? <p role="status">正在检查模型文件和存储空间…</p> : <>
        <label className="md-stack md-version">
          <span>{nodeId ? '选择版本' : '查看版本'} · 共 {options.files.length} 个文件</span>
          <select className="ms-select" value={filename} disabled={locked} onChange={e => { preferredFile.current = e.target.value; setFilename(e.target.value); }}>
            {!filename && <option value="">请手动选择一个版本</option>}
            {options.files.map(item => <option value={item.filename} key={item.filename} disabled={item.blocked && !canRaiseCache(item)}>
              {item.recommended ? '推荐 · ' : ''}{item.cached ? '已缓存 · ' : ''}{canRaiseCache(item) ? '需调高缓存 · ' : item.blocked ? '不可用 · ' : ''}
              {item.quant} · {formatBytes(item.size)} · {item.filename}
            </option>)}
          </select>
        </label>
        {retryFile && !options.files.some(item => item.filename === retryFile && (!item.blocked || canRaiseCache(item))) &&
          <p className="md-warning">上次选择的文件已不可用，请核对当前版本后再部署。</p>}
        {raised && !options.files.some(item => item.filename === raised.filename && item.sha256 === raised.sha256) &&
          <p className="md-warning">所选文件已变化，请确认现在显示的版本和大小。</p>}
        {!file && <p className="md-warning">{options.files[0].warning || '暂无推荐版本，请尝试较小的模型。'}</p>}
        {file && <>
          {nodeId && hasStrata && <label className="md-source">推理引擎
            <select className="ms-select" disabled={locked} value={engine} onChange={e => setEngine(e.target.value)}>
              <option value="llama.cpp">llama.cpp</option>
              <option value="strata">Strata · AMD HIP</option>
            </select>
          </label>}
          <div className="md-line"><code>{file.filename}</code>
            {file.cached && <b className="md-good">{node?.provider === 'local' ? '复用本地缓存' : '复用云端缓存'}</b>}
          </div>
          {file.cached && <p>节点已有这个文件。校验通过就直接加载，无需再次下载 {formatBytes(file.size)}。</p>}
          {Number.isSafeInteger(file.context_length) && <p>部署后上下文为 <b>{file.context_length.toLocaleString('zh-CN')}</b> token，输入和回复共用。
            {file.context_length >= 131072 && '长对话首次回复可能需要几分钟。'}</p>}
          {file.warning ? <p className="md-warning">{file.warning}</p>
            : file.recommended && <p className="md-good">预计适合所选显卡，已为对话和运行环境预留显存。</p>}
          {limit && <div className="md-stack md-limit">
            <button className="ms-btn" type="button" disabled={locked} onClick={raiseCache}>
              <HardDrive size={15} />{adjusting ? '正在调整缓存上限…' : '将此节点缓存上限调至 ' + limit.raise_cache_to_gib + ' GiB'}
            </button>
            <p>只调整所选节点的模型缓存上限，不会删除文件，也不会自动开始下载。</p>
          </div>}
          {nodeId && !file.cached && <label className="md-source">下载来源
            <select className="ms-select" value={source} disabled={locked} onChange={e => { setOptions(null); setSource(e.target.value); }}>
              <option value="hf-mirror">HF-Mirror 镜像</option>
              <option value="hf">Hugging Face 官方</option>
            </select>
          </label>}
          {nodeId && retryFile && !file.cached && <p>若上次因连接失败中断，可切换下载来源再试。节点会尝试续传可用的下载进度。</p>}
          {nodeId && <p>{node.name}会校验文件，启动后自动测试回答。{current && '若新模型启动或测试失败，将尝试恢复当前模型。'}</p>}
        </>}
        {nodeId ? <div className="md-footer md-line">
          <span>{current ? <>校验通过后会替换 <strong>{current}</strong>，对话会短暂停用。</> : '服务启动后即可在此试聊。'}</span>
          <button type="button" className="ms-btn ms-btn-primary ms-btn-lg" disabled={locked || !payload} onClick={() => onDeploy(payload)}>
            <Download size={15} /> {pending ? '正在提交…' : file?.cached ? '校验并部署' : '下载并部署'}
          </button>
        </div> : <p>请先在上方选择已接入的对话节点，再按节点容量选择版本。</p>}
      </>}
  </section>;
}

function ModelSearch({ catalog, update }) {
  const { query, items } = catalog;
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const live = useRef(false);
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);
  const search = async event => {
    event.preventDefault();
    if (!query.trim() || pending) return;
    setPending(true);
    setError('');
    update({ query });
    try {
      const data = await StudioApi.searchLlm(query.trim());
      if (!live.current) return;
      if (!data?.items?.length) throw new Error('没找到公开的 GGUF 对话模型，请换个名称或粘贴模型链接。');
      update(data.direct ? { query, repo: data.items[0].repo } : { query, items: data.items });
    } catch (failure) { if (live.current) setError(failure.message); }
    finally { if (live.current) setPending(false); }
  };
  return <section className="md-stack" aria-label="搜索对话模型">
    <form className="md-input-row" onSubmit={search}>
      <input className="ms-input" type="search" aria-label="模型名称或 Hugging Face 链接"
        placeholder="输入模型名或粘贴 Hugging Face 链接" maxLength={1024} value={query} disabled={pending}
        onChange={event => { update({ query: event.target.value }); setError(''); }} />
      <button className="ms-btn ms-btn-primary ms-btn-lg" disabled={pending || !query.trim()}><Search size={16} /> {pending ? '搜索中…' : '搜索'}</button>
    </form>
    {error && <p role="alert">{error}</p>}
    {items ? <div className="md-results">
      <span role="status">{items.length} 个公开仓库 · 选择查看版本</span>
      {items.map(item => <button key={item.repo} onClick={() => update({ ...catalog, repo: item.repo })}>
        <span><strong>{item.repo.split('/')[1]}</strong><small>{item.repo.split('/')[0]}</small></span>
        <small><Download size={13} /> {Number(item.downloads || 0).toLocaleString('zh-CN')}</small>
        <ChevronRight size={16} />
      </button>)}
    </div> : <>
      <p>试试「千问」或「DeepSeek」。支持公开的单文件 GGUF 文本模型。</p>
      <button className="md-shortcut" disabled={pending} onClick={() => update({ query, repo: RP_MODEL })}>
        <span><strong>千问 Qwen4 · 35B A3B</strong><small>master-is-six / RP Uncensored · 角色扮演</small></span>
        <span>查看版本 <ArrowRight size={15} /></span>
      </button>
    </>}
  </section>;
}

function DeploymentSession({ node, chooser, catalog, update, onChat, onTemplates, onClose }) {
  const [job, setJob] = useState(null);
  const [connectionError, setConnectionError] = useState('');
  const [operationError, setOperationError] = useState('');
  const [pending, setPending] = useState(false);
  const [adjusting, setAdjusting] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const uncertain = useRef(false);
  const nodeId = node?.id;
  const active = deploymentActive(job);
  const model = runningModel(job);
  const ready = job?.state === 'ready' && model && model === job.model;
  const interrupted = job?.state === 'failed' || job?.state === 'cancelled';
  const refresh = () => setAttempt(n => n + 1);

  useEffect(() => {
    if (!nodeId || pending) return;
    let live = true, timer;
    const read = async () => {
      try {
        const result = await StudioApi.getLlmDeployment(nodeId);
        if (!live) return;
        setConnectionError('');
        if (uncertain.current) {
          uncertain.current = false;
          setOperationError(result.state === 'idle' ? '没有查到新任务，请重新确认版本后再试。' : '');
          if (result.state !== 'idle') update({ query: '' });
        }
        setJob(result);
        if (deploymentActive(result)) timer = setTimeout(read, 2000);
      } catch (failure) {
        if (!live) return;
        setConnectionError(failure.message);
        if (active) timer = setTimeout(read, 5000);
      }
    };
    void read();
    return () => { live = false; clearTimeout(timer); };
  }, [nodeId, attempt, pending, active]);

  useEffect(() => {
    if (active || pending) rememberDeployment(node);
    else if (job) rememberDeployment(null);
  }, [nodeId, active, pending, job]);

  const submit = async payload => {
    if (pending || !nodeId) return;
    setPending(true);
    setOperationError('');
    try {
      const result = payload ? await StudioApi.deployLlm(payload) : await StudioApi.cancelLlmDeployment(nodeId, job.id);
      setJob(result);
      if (payload) update({ query: '' });
    } catch (failure) {
      if (!failure.status) {
        uncertain.current = true;
        setJob(null);
        setConnectionError('');
        setOperationError('未收到节点确认，正在核对任务。');
      } else setOperationError(failure.message);
    }
    finally { setPending(false); }
  };

  const unavailable = !node || connectionError || (job && (!job.supported || !job.installed));
  const checking = node && !job && !connectionError;
  return <>
    <section className="md-target md-stack">
      <div className="md-line">
        {chooser(pending || active || adjusting)}
        {node && <button className="ms-btn ms-btn-sm ms-btn-ghost" disabled={pending || checking || adjusting} onClick={refresh}>
          <RefreshCw size={14} /> 刷新状态
        </button>}
      </div>
      {checking && <p role="status">正在读取节点状态…</p>}
      {unavailable ? <div className="md-line md-warning">
        <span>{connectionError || (!node ? '可以先浏览模型，部署前请选择对话节点。'
          : job.supported && !job.installed ? '当前节点未安装对话引擎。请用对话模板完成首次部署。'
          : '请先使用新版对话模板更新节点网关。')}</span>
        {!active && <button className="ms-btn ms-btn-sm" onClick={onTemplates}>打开模板库</button>}
      </div> : job && <div className="ms-row md-capacity">
        <span><Cpu size={14} /> 总显存 {formatBytes(job.gpu_total_bytes || undefined)}</span>
        <span><HardDrive size={14} /> 可用磁盘 {formatBytes(job.disk_free_bytes)}</span>
      </div>}
    </section>
    <div className="md-body md-stack">
      {operationError && <p role="alert">{operationError}</p>}
      {active ? <DeploymentProgress job={job} pending={pending} onCancel={() => submit(null)} onClose={onClose} /> : <>
        {interrupted && !catalog.repo && <div className="md-line">
          {job.state === 'failed' ? <span role="alert">上次部署失败。{job.failure_message || '请检查节点状态或选择较小版本。'} {rollbackMessage[job.rollback]}</span>
            : <span role="status">已取消上次下载。选择同一文件后可以重新部署。</span>}
          {job.repo && <button className="ms-btn" onClick={() => update({ query: job.repo, repo: job.repo, retryFile: job.filename })}>重新选择版本</button>}
        </div>}
        {model && !unavailable && !catalog.repo && !catalog.items && (
          <details className="md-current" key={model} open={Boolean(ready)}>
            <summary><CheckCircle2 size={17} /><span>{ready ? '测试通过' : '当前模型'} · <b>{model}</b></span><span>试聊与 API</span></summary>
            <TryModel job={job} model={model} nodeId={nodeId} onChat={() => onChat(nodeId, model)} />
          </details>
        )}
        {catalog.repo ? (!checking && <ModelVersions key={catalog.repo + (unavailable ? ':offline' : ':online')}
          repo={catalog.repo} node={node} job={unavailable ? null : job} pending={pending} onDeploy={submit} retryFile={catalog.retryFile}
          adjusting={adjusting} setAdjusting={setAdjusting}
          onBack={() => { update({ ...catalog, repo: '' }); setOperationError(''); }} />)
          : <ModelSearch catalog={catalog} update={update} />}
      </>}
    </div>
  </>;
}

export default function ModelDeployDialog({ initialTarget, nodes, status, onClose, onTemplates, onChat }) {
  const dialog = useRef(null);
  const provider = status.runtime_provider;
  const targets = [
    { id: 'primary', provider, name: '主引擎 · ' + (providerLabels[provider] || provider), online: status.phase === 'ready' },
    ...nodes.map(n => ({ id: n.id, provider: n.provider, name: n.name, online: n.health?.online })),
  ];
  const [target, setTarget] = useState(() => initialTarget.id ? initialTarget : { id: deploymentTarget(initialTarget, targets), provider: initialTarget.provider });
  const [catalog, update] = useState({ query: '' });
  const node = targets.find(item => item.id === target.id && (!target.provider || item.provider === target.provider));
  useEffect(() => {
    const element = dialog.current;
    if (!element.open) element.showModal();
    return () => element.close();
  }, []);
  const close = () => { rememberDeployment(null); onClose(); };
  return <dialog className="ms-model-deploy" ref={dialog} aria-labelledby="md-title" onCancel={close}>
    <header className="md-line">
      <div><span className="ms-eyebrow">KOMA / GGUF</span><h2 id="md-title">搜索换模型</h2></div>
      <button className="ms-btn ms-btn-ghost" type="button" aria-label="关闭模型部署" onClick={close}><X size={20} /></button>
    </header>
    <DeploymentSession key={JSON.stringify([target.id, node?.provider])} node={node} onClose={close} onChat={(id, model) => { close(); onChat(id, model); }}
      onTemplates={() => { close(); onTemplates(); }} catalog={catalog} update={update} chooser={locked => (
        <label>部署到
          <select className="ms-select" disabled={locked} value={node?.id || ''} onChange={e => setTarget(targets.find(item => item.id === e.target.value) || {})}>
            <option value="">仅浏览，暂不部署</option>
            {targets.map(item => <option key={item.id} value={item.id}>{item.name}{item.online ? ' · 在线' : ''}</option>)}
          </select>
        </label>
      )} />
  </dialog>;
}
