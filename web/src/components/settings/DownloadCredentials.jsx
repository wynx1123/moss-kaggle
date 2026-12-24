import React, { useEffect, useState } from 'react';
import { RefreshCw, Save, Trash2 } from 'lucide-react';
import { StudioApi } from '../../api.js';

const providers = [
  ['huggingface', 'Hugging Face', 'Hugging Face Token'],
  ['civitai', 'Civitai', 'Civitai API Token'],
  ['github', 'GitHub', 'GitHub PAT'],
];

export function pendingCredentials(draft) {
  const patch = {};
  for (const [key, name] of providers) {
    const token = draft[key]?.trim();
    if (!token) continue;
    if (token.length > 4096 || /[\r\n\0]/.test(token)) {
      throw new Error(`${name} 令牌须为单行，最多 4096 个字符`);
    }
    patch[key] = token;
  }
  return patch;
}

function readStatus(result) {
  if (!providers.every(([key]) => typeof result?.configured?.[key] === 'boolean')) {
    throw new Error('未收到完整的令牌配置状态，请刷新后重试');
  }
  return result.configured;
}

export default function DownloadCredentials({ onToast, value, onChange, disabled = false, onSavingChange, refreshKey }) {
  const [localDraft, setLocalDraft] = useState({});
  const draft = value ?? localDraft;
  const setDraft = onChange ?? setLocalDraft;
  const [configured, setConfigured] = useState(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [reload, setReload] = useState(0);

  useEffect(() => {
    let live = true;
    async function load() {
      setLoading(true);
      setError('');
      try {
        const result = await StudioApi.getWorkflowCredentials();
        if (live) setConfigured(readStatus(result));
      } catch (failure) {
        if (live) {
          setConfigured(null);
          setError(`读取下载权限失败，${failure.message}`);
        }
      } finally {
        if (live) setLoading(false);
      }
    }
    void load();
    return () => { live = false; };
  }, [reload, refreshKey]);

  const busy = disabled || saving || loading;
  const hasChanges = providers.some(([key]) => draft[key]?.trim());

  async function save(clearKey) {
    if (busy) return;
    const name = providers.find(([key]) => key === clearKey)?.[1];
    if (clearKey && !window.confirm(`确定清除已保存的 ${name} 下载令牌？`)) return;
    setError('');
    setSaving(true);
    onSavingChange?.(true);
    try {
      // Omission keeps stored tokens. Only an explicit clear sends an empty string.
      const patch = clearKey ? { [clearKey]: '' } : pendingCredentials(draft);
      const status = readStatus(await StudioApi.saveWorkflowCredentials(patch));
      setConfigured(status);
      if (Object.entries(patch).some(([key, token]) => status[key] !== Boolean(token))) {
        throw new Error('返回的令牌状态与操作不符，请刷新后重试');
      }
      setDraft(clearKey ? { ...draft, [clearKey]: '' } : {});
      onToast?.(clearKey ? `已清除 ${name} 下载令牌` : '下载令牌已保存', 'good');
    } catch (failure) {
      const message = `${clearKey ? `清除 ${name} 令牌` : '保存下载令牌'}失败，${failure.message}`;
      setError(message);
      onToast?.(message, 'bad');
    } finally {
      setSaving(false);
      onSavingChange?.(false);
    }
  }

  return (
    <section className="ms-stack" aria-label="下载权限" aria-busy={loading || saving}>
      {providers.map(([key, name, placeholder]) => (
        <div key={key} className="ms-row">
          <label className="ms-row" style={{ flex: '1 1 15rem', minWidth: 0 }}>
            <span className="ms-row" style={{ minWidth: '10rem' }}>
              {name}
              <span className={`ms-tag ${configured?.[key] && !loading ? 'good' : ''}`} role="status">
                {loading ? '读取中' : !configured ? '状态未知' : configured[key] ? '已配置' : '未配置'}
              </span>
            </span>
            <input
              type="password"
              className="ms-input ms-mono"
              style={{ flex: '1 1 12rem', minWidth: 0 }}
              aria-label={`${name} 下载令牌`}
              autoComplete="new-password"
              placeholder={configured?.[key] ? '留空保留原令牌' : placeholder}
              value={draft[key] ?? ''}
              disabled={disabled || saving}
              onChange={event => setDraft({ ...draft, [key]: event.target.value })}
            />
          </label>
          <button type="button" className="ms-btn ms-btn-sm ms-btn-ghost" title={`清除 ${name} 令牌`}
            aria-label={`清除 ${name} 令牌`} disabled={busy || !configured?.[key]} onClick={() => save(key)}>
            <Trash2 size={15} /> 清除
          </button>
        </div>
      ))}
      {error && <div className="ms-alert error" role="alert">{error}</div>}
      <div className="ms-row">
        <button type="button" className="ms-btn ms-btn-primary ms-btn-sm" disabled={busy || !hasChanges} onClick={() => save()}>
          <Save size={14} /> {saving ? '正在更新…' : '保存令牌'}
        </button>
        <button type="button" className="ms-btn ms-btn-sm" disabled={busy} onClick={() => setReload(count => count + 1)}>
          <RefreshCw size={14} /> 刷新状态
        </button>
      </div>
    </section>
  );
}
