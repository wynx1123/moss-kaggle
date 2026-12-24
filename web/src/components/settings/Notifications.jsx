import React, { useEffect, useState } from 'react';
import { Pencil, Plus, RefreshCw, Send, Trash2 } from 'lucide-react';
import { StudioApi } from '../../api.js';

const channels = {
  telegram: 'Telegram', discord: 'Discord', bark: 'Bark', ntfy: 'ntfy',
  feishu: '飞书', dingtalk: '钉钉', webhook: 'Webhook',
};
const events = {
  queue_complete: '队列完成', queue_failed: '任务失败', gpu_ready: 'GPU 就绪',
  idle_shutdown: '空闲关机', budget_exceeded: '超出预算', quota_low: '余量不足',
  consecutive_failures: '连续失败', '*': '所有事件',
};

function editChannel(item) {
  return {
    id: item?.id, name: item?.name || '', type: item?.type || 'ntfy', enabled: item?.enabled ?? true,
    events: item?.events || ['queue_complete', 'queue_failed', 'quota_low'], url: '', token: '', chat_id: '',
  };
}

export default function Notifications({ onToast }) {
  const [items, setItems] = useState(null);
  const [draft, setDraft] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function load() {
    const data = await StudioApi.listStudioItems('notifications');
    if (data?.ok === false || !Array.isArray(data?.items)) {
      throw new Error(data?.message || data?.detail || '读取通知渠道失败');
    }
    setItems(data.items);
  }

  async function run(action) {
    setBusy(true);
    setError('');
    try { await action(); }
    catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }

  useEffect(() => { void run(load); }, []);

  const typeChanged = draft?.id && items.some(item => item.id === draft.id && item.type !== draft.type);

  async function save() {
    const { id, name, type, enabled, events: selected } = draft;
    const payload = { name: name.trim(), type, enabled, events: selected };
    // Both backends merge connection fields. Clear the old provider's values on a type change.
    if (typeChanged) Object.assign(payload, { url: '', token: '', chat_id: '' });
    const fields = type === 'telegram' ? ['token', 'chat_id'] : ['url', 'token'];
    for (const key of fields) {
      if (draft[key].trim()) payload[key] = draft[key].trim();
    }
    const result = id
      ? await StudioApi.updateStudioItem('notifications', id, payload)
      : await StudioApi.createStudioItem('notifications', payload);
    if (result?.ok === false || !result?.item?.id) {
      throw new Error(result?.message || result?.detail || '保存通知渠道失败');
    }
    setDraft(null);
    onToast('通知渠道已保存', 'good');
    await load();
  }

  async function test(item) {
    const result = await StudioApi.studioAction('notifications', item.id, 'test', {});
    const failed = result?.ok !== true || result.items?.some(delivery => delivery.ok === false);
    if (failed) setError(result?.message || result?.detail || '测试投递失败，请检查渠道配置。');
    else onToast(result.message || '测试通知已发送', 'good');
    await load();
  }

  const toggle = (key, checked) => setDraft({
    ...draft,
    events: checked ? [...draft.events, key] : draft.events.filter(value => value !== key),
  });

  return (
    <div className="ms-stack">
      <div className="ms-row">
        <button type="button" className="ms-btn ms-btn-primary" disabled={busy || Boolean(draft)} onClick={() => setDraft(editChannel())}>
          <Plus size={15} />新增通知渠道
        </button>
        <button type="button" className="ms-btn ms-btn-ghost" title="刷新" aria-label="刷新" disabled={busy} onClick={() => run(load)}>
          <RefreshCw size={15} />
        </button>
      </div>
      {error && <div role="alert" className="ms-alert error">{error}</div>}
      {draft && (
        <form className="ms-stack ms-notification-form" onSubmit={event => { event.preventDefault(); void run(save); }}>
          <div className="ms-grid-2">
            <label>通知名称<input required className="ms-input" value={draft.name} onChange={event => setDraft({ ...draft, name: event.target.value })} /></label>
            <label>渠道<select className="ms-select" value={draft.type} onChange={event => setDraft({ ...draft, type: event.target.value, url: '', token: '', chat_id: '' })}>
              {Object.entries(channels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
            </select></label>
            {draft.type === 'telegram' ? (
              <label>Chat ID<input className="ms-input" autoComplete="off" value={draft.chat_id} onChange={event => setDraft({ ...draft, chat_id: event.target.value })} /></label>
            ) : (
              <label>Webhook / 服务地址<input className="ms-input" type="url" autoComplete="off" value={draft.url} onChange={event => setDraft({ ...draft, url: event.target.value })} /></label>
            )}
            <label>令牌<input className="ms-input" type="password" autoComplete="new-password" value={draft.token} onChange={event => setDraft({ ...draft, token: event.target.value })} /></label>
          </div>
          {draft.id && <p className="ms-hint">{typeChanged ? '切换渠道后，请填写新渠道的连接信息。' : '连接信息留空时沿用已保存的值。'}</p>}
          <fieldset className="ms-event-options">
            <legend>推送事件</legend>
            {Object.entries(events).map(([key, label]) => (
              <label key={key}><input type="checkbox" checked={draft.events.includes(key)}
                disabled={key !== '*' && draft.events.includes('*')}
                onChange={event => toggle(key, event.target.checked)} />{label}</label>
            ))}
          </fieldset>
          <div className="ms-row">
            <label><input type="checkbox" checked={draft.enabled} onChange={event => setDraft({ ...draft, enabled: event.target.checked })} />启用</label>
            <button className="ms-btn ms-btn-primary" type="submit" disabled={busy || !draft.name.trim()}>保存</button>
            <button className="ms-btn" type="button" disabled={busy} onClick={() => setDraft(null)}>取消</button>
          </div>
        </form>
      )}
      {!draft && items?.length === 0 && <p className="ms-hint">尚未配置通知渠道。</p>}
      {items?.map(item => (
        <div key={item.id} className="ms-managed-row">
          <div>
            <strong>{item.name}</strong>
            <small>{channels[item.type]} · {item.enabled ? '已启用' : '已停用'}
              {item.last_delivery && (item.last_delivery.ok ? ' · 上次投递成功' : ' · 上次投递失败')}</small>
          </div>
          <div className="ms-row">
            <button className="ms-btn" disabled={busy || Boolean(draft)} onClick={() => setDraft(editChannel(item))}><Pencil size={14} />编辑</button>
            <button className="ms-btn" disabled={busy || !item.enabled} onClick={() => run(() => test(item))}><Send size={14} />测试推送</button>
            <button className="ms-btn ms-btn-ghost" title="删除" aria-label={`删除 ${item.name}`} disabled={busy || Boolean(draft)} onClick={() => run(async () => {
              const result = await StudioApi.deleteStudioItem('notifications', item.id);
              if (result?.ok !== true) throw new Error(result?.message || result?.detail || '删除通知渠道失败');
              await load();
            })}><Trash2 size={14} /></button>
          </div>
        </div>
      ))}
    </div>
  );
}
