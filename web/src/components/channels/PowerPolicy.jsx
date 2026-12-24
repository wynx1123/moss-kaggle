import React, { useState } from 'react';
import { Save, Timer } from 'lucide-react';
import ChannelSection from './ChannelSection.jsx';

const timers = [
  ['idle_minutes', '空闲关机', 0, 1440],
  ['startup_minutes', '启动超时', 1, 720],
  ['max_runtime_minutes', '总时长上限', 1, 720],
];

function policySummary(powerData, edgeConfig, idleMinutes) {
  const activity = powerData?.activity;
  if (powerData && typeof window !== 'undefined' && window.KomaRuntimeStatus?.powerBadge) {
    return window.KomaRuntimeStatus.powerBadge(powerData, edgeConfig);
  }
  if (activity?.pending > 0) return `${activity.pending} 项任务运行中 · 暂停空闲计时`;
  if (!idleMinutes) return '空闲关机已关闭';
  if (!activity?.ready) return `空闲 ${idleMinutes} 分钟后关机`;
  const remaining = Math.ceil(idleMinutes - (activity.idle_seconds || 0) / 60);
  return `空闲关机剩余 ${Math.max(0, remaining)} 分钟`;
}

export default function PowerPolicy({ managed, powerData, statusPolicy, edgeConfig, policyHint, disabled, saving, onSaving, onSavePolicy, onToast }) {
  // 轮询只更新未编辑的字段，保存失败时继续保留草稿。
  const [edits, setEdits] = useState({});
  const settings = { ...statusPolicy, ...(powerData?.settings ?? powerData) };
  const policy = {
    auto_start: settings.auto_start ?? true,
    idle_minutes: Number(settings.idle_minutes ?? 30),
    startup_minutes: Number(settings.startup_minutes ?? (edgeConfig?.deployment === 'cloudflare' ? 30 : 20)),
    max_runtime_minutes: Number(settings.max_runtime_minutes ?? 120),
    ...edits,
  };

  async function save(event) {
    event.preventDefault();
    if (disabled) return;
    onSaving('policy');
    try {
      await onSavePolicy(policy);
      setEdits({});
      onToast?.('电源策略已保存', 'good');
    } catch (error) {
      onToast?.(error.message, 'bad');
    } finally {
      onSaving('');
    }
  }

  return (
    <ChannelSection icon={Timer} title="自动开关机策略"
      summary={managed ? policySummary(powerData, edgeConfig, policy.idle_minutes) : '观察模式'}>
      {managed ? (
        <form className="ms-channel-form" onSubmit={save}>
          <label className="ms-channel-check">
            <input type="checkbox" checked={policy.auto_start} disabled={disabled}
              onChange={event => setEdits({ ...edits, auto_start: event.target.checked })} />
            点击生成时自动开机
          </label>
          <div className="ms-channel-fields ms-channel-timers">
            {timers.map(([key, label, min, max]) => (
              <label key={key}>{label}（分钟）
                <input className="ms-input ms-mono" type="number" required min={min} max={max} step={1}
                  disabled={disabled} value={policy[key]} onChange={event => setEdits({
                    ...edits, [key]: event.target.value === '' ? '' : event.target.valueAsNumber,
                  })} />
              </label>
            ))}
          </div>
          <div className="ms-channel-actions">
            <p className="ms-hint">空闲关机填 0 可关闭。{policyHint || '生成或排队时暂停计时。'}</p>
            <button type="submit" className="ms-btn ms-btn-primary" disabled={disabled}>
              <Save size={15} /> {saving ? '保存中…' : '保存电源策略'}
            </button>
          </div>
        </form>
      ) : <p className="ms-hint">启用运行时托管后可设置自动开关机。</p>}
    </ChannelSection>
  );
}
