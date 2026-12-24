import React, { useState } from 'react';
import { Check, Copy, Download, ExternalLink, KeyRound, Lock, Trash2 } from 'lucide-react';
import { StudioApi } from '../../api.js';

function downloadCredentials(text) {
  const blob = new Blob([text], { type: 'application/json;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = 'colab-credentials.json';
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function GoogleAuthorization({ config, onRefreshEngine, onToast }) {
  const [client, setClient] = useState('');
  const [flow, setFlow] = useState(null);
  const [code, setCode] = useState('');
  const [label, setLabel] = useState('');
  const [credentials, setCredentials] = useState(null);
  const [busy, setBusy] = useState('');

  async function start() {
    setBusy('start');
    try {
      const payload = client.trim() ? { client_config: client.trim() } : {};
      setFlow(await StudioApi.startColabOAuth(payload));
      setCode('');
      setCredentials(null);
      onToast?.('授权链接已生成，10 分钟内有效', 'good');
    } catch (error) {
      onToast?.(error.message, 'bad');
    } finally {
      setBusy('');
    }
  }

  async function exchange(event) {
    event.preventDefault();
    setBusy('exchange');
    try {
      const result = await StudioApi.exchangeColabOAuth({
        flow_id: flow.flow_id,
        code: code.trim(),
        label: label.trim() || undefined,
        save: true,
        return_credentials: true,
      });
      setFlow(null);
      setCode('');
      setClient('');
      setLabel('');
      setCredentials(result?.credentials);
      await onRefreshEngine?.();
      const warning = result?.warnings?.[0];
      onToast?.(warning || '已授权并保存 Colab 账号', warning ? 'normal' : 'good');
    } catch (error) {
      onToast?.(error.message, 'bad');
    } finally {
      setBusy('');
    }
  }

  async function copyLink() {
    try {
      await navigator.clipboard.writeText(flow.auth_url);
      onToast?.('已复制授权链接', 'good');
    } catch {
      onToast?.('请从「打开 Google 授权页」手动复制链接', 'bad');
    }
  }

  return (
    <div className="ms-channel-form">
      {!config.oauth_client_available && (
        <label>自定义 Google OAuth Client JSON
          <textarea className="ms-textarea ms-mono" rows={2} value={client} spellCheck={false}
            onChange={event => setClient(event.target.value)} placeholder="粘贴 oauth_config.json 内容" />
        </label>
      )}
      <div className="ms-row">
        <button type="button" className="ms-btn" disabled={Boolean(busy)} onClick={start}>
          <KeyRound size={14} /> {busy === 'start' ? '生成中…' : '生成 Google 授权链接'}
        </button>
        {flow?.auth_url ? (
          <>
            <a className="ms-btn ms-btn-primary" href={flow.auth_url} target="_blank" rel="noreferrer">
              打开 Google 授权页 <ExternalLink size={13} />
            </a>
            <button type="button" className="ms-btn ms-btn-ghost" onClick={copyLink}><Copy size={14} /> 复制链接</button>
          </>
        ) : config.oauth_client_available && <span className="ms-hint">OAuth Client · {config.oauth_client_source || '自动'}</span>}
      </div>
      {flow?.flow_id && (
        <form className="ms-channel-inline" onSubmit={exchange}>
          <input className="ms-input" aria-label="账号备注" value={label} onChange={event => setLabel(event.target.value)}
            placeholder="账号备注（可选）" />
          <input className="ms-input ms-mono" aria-label="Google 授权码" value={code} autoComplete="off" required
            onChange={event => setCode(event.target.value)} placeholder="授权码或完整跳转链接" />
          <button className="ms-btn ms-btn-primary" type="submit" disabled={Boolean(busy) || !code.trim()}>
            <Check size={14} /> {busy === 'exchange' ? '授权中…' : '完成授权并启用 Colab'}
          </button>
        </form>
      )}
      {credentials && (
        <div className="ms-row">
          <button type="button" className="ms-btn" onClick={() => downloadCredentials(JSON.stringify(credentials, null, 2))}>
            <Download size={14} /> 下载 colab-credentials.json
          </button>
        </div>
      )}
    </div>
  );
}

function AccountList({ accounts, onRefreshEngine, onToast }) {
  const [busy, setBusy] = useState(false);

  async function run(action, message) {
    setBusy(true);
    try {
      await action();
      await onRefreshEngine?.();
      onToast?.(message, 'good');
    } catch (error) {
      onToast?.(error.message, 'bad');
    } finally {
      setBusy(false);
    }
  }

  function rename(account) {
    const label = window.prompt('账号备注', account.label || '')?.trim();
    if (!label || label === account.label) return;
    return run(() => StudioApi.renameColabAccount(account.id, label), '账号备注已更新');
  }

  function remove(account) {
    if (!window.confirm(`确认移除 Colab 账号「${account.label}」？`)) return;
    return run(() => StudioApi.deleteColabAccount(account.id), '已移除 Colab 账号');
  }

  return (
    <div className="ms-channel-accounts" aria-busy={busy}>
      {accounts.map(account => (
        <div key={account.id} className="ms-channel-actions">
          <div className="ms-row">
            <strong>{account.label}</strong>
            {account.email && <span className="ms-hint">{account.email}</span>}
            {account.active && <span className="ms-channel-current"><Check size={14} /> 当前账号</span>}
          </div>
          <div className="ms-row">
            {!account.active && <button type="button" className="ms-btn" disabled={busy} title="关机后切换账号"
              onClick={() => run(() => StudioApi.activateColabAccount(account.id), '已切换 Colab 账号')}>切换使用</button>}
            <button type="button" className="ms-btn ms-btn-ghost" disabled={busy} onClick={() => rename(account)}>改名</button>
            <button type="button" className="ms-btn ms-btn-danger" disabled={busy} onClick={() => remove(account)}
              title="移除账号" aria-label={`移除 ${account.label}`}><Trash2 size={14} /></button>
          </div>
        </div>
      ))}
    </div>
  );
}

function AccountExport({ accounts, onToast }) {
  const [password, setPassword] = useState('');
  const [accountId, setAccountId] = useState('');
  const [busy, setBusy] = useState(false);
  const selected = accounts.length > 1 && accounts.some(account => account.id === accountId) ? accountId : '';

  async function download(event) {
    event.preventDefault();
    setBusy(true);
    try {
      const text = await StudioApi.exportColabCredentials(password, selected);
      setPassword('');
      downloadCredentials(text);
      onToast?.('已下载 colab-credentials.json', 'good');
    } catch (error) {
      onToast?.(error.message, 'bad');
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="ms-channel-export">
      <summary><Lock size={14} /> 导出便携凭据</summary>
      <form className="ms-channel-inline" onSubmit={download}>
        {accounts.length > 1 && (
          <select className="ms-select" aria-label="导出账号" value={selected} onChange={event => setAccountId(event.target.value)}>
            <option value="">当前账号</option>
            {accounts.map(account => (
              <option key={account.id} value={account.id}>{account.label}{account.email && ` (${account.email})`}</option>
            ))}
          </select>
        )}
        <input type="password" className="ms-input" aria-label="面板登录密码" autoComplete="current-password" required
          value={password} onChange={event => setPassword(event.target.value)} placeholder="面板登录密码" />
        <button className="ms-btn" type="submit" disabled={busy}>
          <Download size={14} /> {busy ? '验证中…' : '验证并下载 JSON'}
        </button>
      </form>
    </details>
  );
}

export default function ColabAccounts({ config, onRefreshEngine, onToast }) {
  const accounts = Array.isArray(config.accounts) ? config.accounts : [];
  return (
    <>
      <GoogleAuthorization config={config} onRefreshEngine={onRefreshEngine} onToast={onToast} />
      {accounts.length > 0 && <AccountList accounts={accounts} onRefreshEngine={onRefreshEngine} onToast={onToast} />}
      {config.configured && <AccountExport accounts={accounts} onToast={onToast} />}
    </>
  );
}
