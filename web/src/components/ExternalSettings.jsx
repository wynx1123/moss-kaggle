import React, { useEffect, useRef, useState } from 'react';
import { Cable, X } from 'lucide-react';
import { StudioApi } from '../api.js';
import { services } from '../externalApi.js';
import '../styles/external.css';

function defaults(kind, protocol = 'openai') {
  const [, base_url, model] = services[kind][protocol];
  return { protocol, base_url, model, api_key: '' };
}

function ServiceForm({ kind, saved, onSave }) {
  const [draft, setDraft] = useState(() => saved || defaults(kind));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const reusable = saved?.base_url === draft.base_url.trim().replace(/\/+$/, '') && saved?.protocol === draft.protocol;
  const title = kind === 'chat' ? '对话 API' : '生图 API';
  const submit = async value => {
    setError('');
    setBusy(true);
    try {
      const { item } = await StudioApi.saveExternal(kind, value);
      onSave(kind, item);
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  };
  const field = name => ({ value: draft[name] || '', onChange: event => setDraft({
    ...draft, [name]: event.target.value, ...(name === 'base_url' ? { api_key: '' } : {}),
  }) });
  return <form onSubmit={event => { event.preventDefault(); void submit(draft); }}>
    <fieldset className="ms-stack" disabled={busy}>
      <div className="ms-card-head"><strong>{title}</strong><span className={`ms-tag ${saved ? 'good' : ''}`}>{saved ? '已配置' : '未配置'}</span></div>
      <label>协议<select className="ms-select" value={draft.protocol} onChange={event => setDraft(defaults(kind, event.target.value))}>
        {Object.entries(services[kind]).map(([id, [label]]) => <option key={id} value={id}>{label}</option>)}
      </select></label>
      <label>Base URL<input className="ms-input ms-mono" type="url" required autoComplete="off" {...field('base_url')}/></label>
      <small className="ms-hint">自动追加 {services[kind][draft.protocol][3]}</small>
      <label>模型 ID<input className="ms-input ms-mono" required maxLength={160} {...field('model')}/></label>
      <label>API Key<input className="ms-input" type="password" autoComplete="new-password" required={!reusable}
        placeholder={reusable ? '已保存，留空沿用' : '输入服务商密钥'} {...field('api_key')}/></label>
      {error && <div role="alert" className="ms-alert bad">{error}</div>}
      <div className="ms-row">
        <button className="ms-btn ms-btn-primary" type="submit">保存{title}</button>
        {saved && <button className="ms-btn ms-btn-ghost" type="button" onClick={() => {
          if (window.confirm(`移除${title}及已保存的密钥？`)) void submit(null);
        }}>移除</button>}
      </div>
    </fieldset>
  </form>;
}

export default function ExternalSettings({ config, onSave, onClose, error }) {
  const dialog = useRef(null);
  useEffect(() => { dialog.current.showModal(); }, []);
  return <dialog ref={dialog} className="ms-external-settings" onClose={onClose} aria-labelledby="external-title">
    <div className="ms-modal-head"><h2 id="external-title"><Cable size={18}/> 外部 API 设置</h2>
      <button className="ms-btn ms-btn-ghost" aria-label="关闭" onClick={() => dialog.current.close()}><X size={17}/></button></div>
    <div className="ms-modal-body ms-stack">
      <p className="ms-hint">在创作页切换到外部服务后才会发送请求。服务商会收到提示词或对话历史与附件，可能按次计费。密钥仅保存在面板服务端。</p>
      {error ? <div role="alert" className="ms-alert bad">{error}</div> : !config ? '正在读取设置…' :
        <div className="ms-external-columns">{['chat', 'image'].map(kind => <ServiceForm key={kind + config[kind]?.revision} kind={kind} saved={config[kind]} onSave={onSave}/>)}</div>}
      <p className="ms-hint">使用兼容服务时填写带版本的基础地址。NovelAI 请填根地址。模型示例可改为账号有权使用的 ID。</p>
    </div>
  </dialog>;
}
