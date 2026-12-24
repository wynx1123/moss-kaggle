import React, { useState } from 'react';
import { Plus, Trash2 } from 'lucide-react';
import { validateServerUrl } from '../../studioUtils.js';

const storageKey = 'koma.servers.v1';

function loadServers() {
  try {
    const records = JSON.parse(localStorage.getItem(storageKey) || '[]');
    return records.filter(value => {
      try { return Boolean(validateServerUrl(value)); }
      catch { return false; }
    });
  } catch { return []; }
}

export default function ServerAddresses() {
  const [items, setItems] = useState(loadServers);
  const [url, setUrl] = useState('');
  const [error, setError] = useState('');

  function save(next) {
    try {
      localStorage.setItem(storageKey, JSON.stringify(next));
      setItems(next);
      setError('');
      setUrl('');
    } catch { setError('浏览器无法保存地址，请检查本地存储权限。'); }
  }

  function add(event) {
    event.preventDefault();
    try { save([...new Set([...items, validateServerUrl(url)])]); }
    catch (failure) { setError(failure.message); }
  }

  return (
    <div className="ms-stack">
      <p className="ms-hint">保存常用控制台地址。登录状态由目标服务器管理。</p>
      <form className="ms-server-form" onSubmit={add}>
        <input required className="ms-input" aria-label="服务器地址" placeholder="https://studio.example.com/"
          value={url} onChange={event => setUrl(event.target.value)} />
        <button className="ms-btn ms-btn-primary" type="submit"><Plus size={15} />添加</button>
      </form>
      {error && <div role="alert" className="ms-alert bad">{error}</div>}
      {items.map(value => (
        <div className="ms-managed-row" key={value}>
          <a href={value}>{value}</a>
          <button type="button" className="ms-btn ms-btn-ghost" title="移除" aria-label={`移除 ${value}`}
            onClick={() => save(items.filter(item => item !== value))}><Trash2 size={15} /></button>
        </div>
      ))}
    </div>
  );
}
