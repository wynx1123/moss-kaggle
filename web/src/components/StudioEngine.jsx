import React, { useEffect, useMemo, useState } from 'react';
import { StudioApi } from '../api.js';
import NodePool from './NodePool.jsx';
import BackupPanel from './BackupPanel.jsx';
import { isMmprojFilename, validateServerUrl } from '../studioUtils.js';
import { llmTemplates, providerLabels, templateToEngineLlm } from '../notebookChannels.js';

const defaults = {
  llm: {
    source: 'hf', repo: '', filename: '', url: '', sha256: '',
    mmproj_filename: '', mmproj_sha256: '', mmproj_url: '',
    context_length: 8192, gpu_layers: 99, mode: 'exclusive', model: 'koma-llm', speculative_type: 'none', draft_tokens: 3,
  },
  cache: { max_gb: 100, low_watermark_gb: 5, sources: [], drive_root: '', prefetch: true },
  budgets: { enabled: false, daily_cu: 20, session_cu: 10, low_remaining_cu: 10, low_remaining_kaggle_hours: 0 },
};

const notificationFields = [
  ['name', '通知名称'],
  ['type', '渠道', 'select', ['telegram', 'discord', 'bark', 'ntfy', 'feishu', 'dingtalk', 'webhook']],
  ['url', 'Webhook / 服务地址'],
  ['token', '令牌（留空保留）', 'password'],
  ['chat_id', 'Chat / Topic ID'],
  ['events', '事件（逗号分隔）', 'array'],
  ['enabled', '启用', 'boolean'],
];

const DOMESTIC_PROVIDERS = new Set(['amd', 'modelscope']);

function formatBytes(bytes) {
  if (!bytes || !Number.isFinite(Number(bytes))) return '';
  const b = Number(bytes);
  if (b >= 1024 ** 3) return (b / 1024 ** 3).toFixed(2) + ' GB';
  if (b >= 1024 ** 2) return (b / 1024 ** 2).toFixed(1) + ' MB';
  return (b / 1024).toFixed(0) + ' KB';
}

function ManagedCollection({ kind, fields, onToast }) {
  const [items, setItems] = useState([]);
  const [draft, setDraft] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [action, setAction] = useState(null);
  const [minVram, setMinVram] = useState(16);
  const [needs, setNeeds] = useState('image');

  const load = async () => {
    try {
      setItems((await StudioApi.listStudioItems(kind)).items || []);
      setError('');
    } catch (failure) {
      setError(failure.message);
    }
  };
  useEffect(() => { void load(); }, [kind]);

  const edit = item => {
    const safe = { ...(item || { name: '', provider: 'external', type: 'ntfy', enabled: true, capabilities: ['image'], events: ['queue_complete', 'queue_failed', 'quota_low'] }) };
    for (const [key, , type] of fields) if (type === 'password') safe[key] = '';
    setDraft(safe);
  };

  const save = async event => {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      const values = { ...draft };
      for (const [key, , type] of fields) {
        if (type === 'array') values[key] = Array.isArray(values[key]) ? values[key] : String(values[key] || '').split(',').map(item => item.trim()).filter(Boolean);
        if (type === 'password' && !values[key]) delete values[key];
      }
      if (draft.id) await StudioApi.updateStudioItem(kind, draft.id, values);
      else await StudioApi.createStudioItem(kind, values);
      setDraft(null);
      await load();
      onToast?.('配置已保存', 'good');
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
    }
  };

  const run = async (item, verb) => {
    setBusy(true);
    setError('');
    try {
      const data = await StudioApi.studioAction(
        kind,
        item?.id || '',
        verb,
        verb === 'route' ? { min_vram: Number(minVram), needs_video: needs === 'video', needs_llm: needs === 'llm', mode: needs } : {},
      );
      setAction(data);
      await load();
      onToast?.(verb === 'test' ? '测试通知已发送' : '操作完成', 'good');
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
    }
  };

  const remove = async item => {
    setBusy(true);
    try {
      await StudioApi.deleteStudioItem(kind, item.id);
      await load();
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="ms-stack">
      {error && <div role="alert" className="ms-alert bad">{error}</div>}
      <div className="ms-row">
        <button className="ms-btn" disabled={busy} onClick={() => edit(null)}>新增{kind === 'nodes' ? '节点' : '通知渠道'}</button>
        <button className="ms-btn ms-btn-sm" disabled={busy} onClick={load}>刷新</button>
      </div>
      {items.map(item => (
        <div key={item.id} className="ms-managed-row">
          <div>
            <strong>{item.name}</strong>
            <small>{item.provider || item.type} · {item.enabled ? '已启用' : '已停用'}{item.configured || item.key_configured ? ' · 凭据已配置' : ''}</small>
            {kind === 'nodes' && <small>{item.vram_gb || 0} GB · {(item.capabilities || []).join(' / ')} · {item.health?.online ? '在线' : item.status || '未检查'}</small>}
          </div>
          <div className="ms-row">
            <button className="ms-btn ms-btn-sm" disabled={busy} onClick={() => edit(item)}>编辑</button>
            <button className="ms-btn ms-btn-sm" disabled={busy} onClick={() => run(item, kind === 'nodes' ? 'health' : 'test')}>{kind === 'nodes' ? '检查健康' : '测试推送'}</button>
            <button className="ms-btn ms-btn-sm" disabled={busy} onClick={() => remove(item)}>删除</button>
          </div>
        </div>
      ))}
      {!items.length && <p className="ms-hint">尚未配置{kind === 'nodes' ? '额外算力节点' : '通知渠道'}。</p>}
      {kind === 'nodes' && (
        <div className="ms-card ms-stack">
          <h3>路由预检</h3>
          <div className="ms-row">
            <label>最低显存<input className="ms-input" type="number" min="0" value={minVram} onChange={event => setMinVram(event.target.value)} /></label>
            <label>任务类型<select className="ms-select" value={needs} onChange={event => setNeeds(event.target.value)}><option value="image">图像</option><option value="video">视频</option><option value="llm">LLM</option></select></label>
            <button className="ms-btn" disabled={busy} onClick={() => run(null, 'route')}>选择可用节点</button>
          </div>
        </div>
      )}
      {action && <div className="ms-alert info" role="status">{action.item?.name ? '匹配节点：' + action.item.name : action.health?.message || action.message || (action.ok === false ? '操作未成功' : '操作已完成')}</div>}
      {draft && (
        <form className="ms-card ms-stack" onSubmit={save}>
          <h3>{draft.id ? '编辑配置' : '新增配置'}</h3>
          <div className="ms-media-fields">
            {fields.map(([key, label, type, options]) => (
              <label key={key}>
                {label}
                {type === 'boolean' ? (
                  <input type="checkbox" checked={Boolean(draft[key])} onChange={event => setDraft({ ...draft, [key]: event.target.checked })} />
                ) : type === 'select' ? (
                  <select className="ms-select" value={draft[key] || options[0]} onChange={event => setDraft({ ...draft, [key]: event.target.value })}>
                    {options.map(option => <option key={option}>{option}</option>)}
                  </select>
                ) : (
                  <input
                    className="ms-input"
                    type={type === 'number' ? 'number' : type === 'password' ? 'password' : 'text'}
                    autoComplete={type === 'password' ? 'new-password' : 'off'}
                    required={key === 'name'}
                    min={type === 'number' ? 0 : undefined}
                    step={type === 'number' ? 'any' : undefined}
                    value={Array.isArray(draft[key]) ? draft[key].join(', ') : draft[key] ?? ''}
                    onChange={event => setDraft({ ...draft, [key]: type === 'number' ? Number(event.target.value) : event.target.value })}
                  />
                )}
              </label>
            ))}
          </div>
          <div className="ms-row">
            <button className="ms-btn ms-btn-primary" disabled={busy} type="submit">保存</button>
            <button className="ms-btn" type="button" disabled={busy} onClick={() => setDraft(null)}>取消</button>
          </div>
        </form>
      )}
    </div>
  );
}

function Usage({ onToast }) {
  const [period, setPeriod] = useState('week');
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const load = async () => {
    setBusy(true);
    try {
      setData(await StudioApi.getUsage(period));
      setError('');
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
    }
  };
  useEffect(() => { void load(); }, [period]);

  const values = (data?.items || []).map(item => Number(item.consumed ?? item.cu_consumed ?? item.delta_cu ?? item.amount ?? 0));
  const max = Math.max(1, ...values);
  const points = values.map((value, index) => (values.length === 1 ? 300 : 20 + index * 560 / (values.length - 1)) + ',' + (145 - value / max * 120)).join(' ');
  const summary = data?.summary || {};
  const breakdown = value => Array.isArray(value) ? value : Object.entries(value || {}).map(([name, consumed]) => ({ name, consumed }));

  return (
    <div className="ms-stack">
      <div className="ms-row">
        {[['day', '日'], ['week', '周'], ['month', '月']].map(([key, label]) => (
          <button key={key} className={'ms-btn ' + (period === key ? 'ms-btn-primary' : '')} onClick={() => setPeriod(key)}>{label}</button>
        ))}
        <button className="ms-btn" disabled={busy} onClick={async () => {
          setBusy(true);
          try { await StudioApi.sampleUsage(); await load(); onToast?.('消费数据已采样', 'good'); }
          catch (failure) { setError(failure.message); }
          finally { setBusy(false); }
        }}>{busy ? '读取中…' : '立即采样'}</button>
      </div>
      {error && <div role="alert" className="ms-alert bad">{error}</div>}
      <div className="ms-usage-summary">
        {[['已消耗 CU', summary.consumed], ['剩余 CU', summary.remaining], ['CU / 小时', summary.burn_rate]].map(([label, value]) => (
          <div key={label}><small>{label}</small><strong>{value == null ? '—' : Number(value).toFixed(2)}</strong></div>
        ))}
      </div>
      <div className="ms-cu-chart">
        <svg viewBox="0 0 600 170" role="img" aria-label="CU 消耗采样曲线">
          <path d="M20 25V145H580" fill="none" stroke="var(--ms-border)" />
          {values.length > 0 && (
            <>
              <polyline points={points} fill="none" stroke="var(--ms-signal)" strokeWidth="2" />
              {values.map((value, index) => (
                <circle key={index} cx={values.length === 1 ? 300 : 20 + index * 560 / (values.length - 1)} cy={145 - value / max * 120} r="3" fill="var(--ms-signal)">
                  <title>{value.toFixed(3)} CU</title>
                </circle>
              ))}
            </>
          )}
        </svg>
        {!values.length && <p className="ms-hint">暂无采样。连接 Colab 后可采集真实 CU 消费。</p>}
      </div>
      <div className="ms-media-fields">
        {[['运行模式', summary.by_mode], ['账户', summary.by_account]].map(([label, rows]) => (
          <div key={label}>
            <h3>按{label}汇总</h3>
            {breakdown(rows).map((row, index) => (
              <div className="ms-managed-row" key={row.name || row.account_id || row.mode || index}>
                <span>{row.name || row.account_id || row.mode || '未知'}</span>
                <strong className="ms-mono">{Number(row.consumed ?? row.total ?? row.cu ?? 0).toFixed(3)} CU</strong>
              </div>
            ))}
          </div>
        ))}
      </div>
    </div>
  );
}

function ServerAddresses({ onError }) {
  const [items, setItems] = useState(() => {
    try { return JSON.parse(localStorage.getItem('koma.servers.v1') || '[]'); } catch { return []; }
  });
  const [url, setUrl] = useState('');
  const save = next => { setItems(next); localStorage.setItem('koma.servers.v1', JSON.stringify(next)); };
  return (
    <div className="ms-stack">
      <p className="ms-hint">保存常用控制台地址。登录状态由目标服务器管理。</p>
      <form className="ms-row" onSubmit={event => {
        event.preventDefault();
        try { const value = validateServerUrl(url); save([...new Set([...items, value])]); setUrl(''); }
        catch (failure) { onError(failure.message); }
      }}>
        <input required className="ms-input" aria-label="服务器地址" placeholder="https://studio.example.com/" value={url} onChange={event => setUrl(event.target.value)} />
        <button className="ms-btn" type="submit">添加</button>
      </form>
      {items.map(value => (
        <div className="ms-managed-row" key={value}>
          <a href={value}>{value}</a>
          <button className="ms-btn ms-btn-sm" onClick={() => save(items.filter(item => item !== value))}>移除</button>
        </div>
      ))}
    </div>
  );
}

export default function StudioEngine({ onToast, initialTab = 'settings', notebookProvider, prefillLlmTemplate = null, onOpenDownload, onOpenProbe, onOpenTemplates, onExternalSettings }) {
  const [tab, setTab] = useState(initialTab);
  const [settings, setSettings] = useState(defaults);
  const [sources, setSources] = useState('[]');
  const [poolNodes, setPoolNodes] = useState([]);
  const [targetNodeId, setTargetNodeId] = useState('');
  const [resolvedGgufs, setResolvedGgufs] = useState([]);
  const [resolvedMmprojs, setResolvedMmprojs] = useState([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [llm, setLlm] = useState(null);
  const [cacheStatus, setCacheStatus] = useState(null);
  const [cacheUrl, setCacheUrl] = useState('');
  const [cacheHash, setCacheHash] = useState('');
  const [cacheName, setCacheName] = useState('');
  const [cacheSize, setCacheSize] = useState('');
  const [loadedSettings, setLoadedSettings] = useState(false);

  const applyLlmTemplate = (tpl, { notify = true } = {}) => {
    if (!tpl) return;
    const mapped = templateToEngineLlm(tpl);
    setResolvedGgufs([]);
    setResolvedMmprojs([]);
    setSettings(prev => ({
      ...prev,
      llm: { ...defaults.llm, ...prev.llm, ...mapped },
    }));
    if (notify) {
      onToast?.(`已从模板库填入 ${tpl.model || tpl.id}${mapped.mmproj_filename ? '（含视觉 mmproj）' : ''}`, 'good');
    }
  };

  useEffect(() => {
    let live = true;
    StudioApi.getStudioSettings().then(data => {
      if (!live) return;
      const raw = data.settings || data;
      setSettings({
        llm: { ...defaults.llm, ...raw.llm },
        cache: { ...defaults.cache, ...raw.cache },
        budgets: { ...defaults.budgets, ...raw.budgets },
      });
      setSources(JSON.stringify(raw.cache?.sources || [], null, 2));
      setLoadedSettings(true);
    }).catch(failure => { if (live) setError(failure.message); });

    StudioApi.listStudioItems('nodes').then(data => {
      if (!live) return;
      const list = data?.items || [];
      setPoolNodes(list);
      if (notebookProvider) {
        const preferred = list.find(n => n.provider === notebookProvider && n.health?.online)
          || list.find(n => n.provider === notebookProvider);
        if (preferred) setTargetNodeId(preferred.id);
      }
    }).catch(() => {});
    return () => { live = false; };
  }, [notebookProvider]);

  useEffect(() => {
    if (!loadedSettings || !prefillLlmTemplate?._token) return;
    setTab('settings');
    applyLlmTemplate(prefillLlmTemplate, { notify: false });
  }, [loadedSettings, prefillLlmTemplate?._token]);

  const selectedNode = useMemo(() => poolNodes.find(n => n.id === targetNodeId) || null, [poolNodes, targetNodeId]);
  const isDomesticTarget = useMemo(() => {
    if (selectedNode) return DOMESTIC_PROVIDERS.has(selectedNode.provider);
    return DOMESTIC_PROVIDERS.has(notebookProvider);
  }, [selectedNode, notebookProvider]);

  const patch = (group, key, value) => setSettings(previous => ({ ...previous, [group]: { ...previous[group], [key]: value } }));
  const run = async task => {
    setBusy(true);
    setError('');
    try { await task(); }
    catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  };

  const save = async () => {
    const parsed = JSON.parse(sources);
    if (!Array.isArray(parsed)) throw new Error('缓存来源必须是 JSON 数组');
    const payload = { ...settings, llm: { ...settings.llm }, cache: { ...settings.cache, sources: parsed } };
    if (!payload.llm.size) delete payload.llm.size;
    if (!payload.llm.mmproj_size) delete payload.llm.mmproj_size;
    const data = await StudioApi.saveStudioSettings(payload);
    const result = data.settings || payload;
    setSettings(result);
    onToast?.('Studio 设置已保存', 'good');
    return result;
  };

  const handleResolveGguf = () => run(async () => {
    const preferredSource = isDomesticTarget ? 'hf-mirror' : 'huggingface';
    let res;
    try {
      res = await StudioApi.resolveHfRepo(settings.llm.repo, preferredSource);
    } catch (firstErr) {
      if (preferredSource === 'hf-mirror') {
        res = await StudioApi.resolveHfRepo(settings.llm.repo, 'huggingface');
      } else {
        throw firstErr;
      }
    }
    const allGgufs = (res.files || []).filter(f => f.filename.toLowerCase().endsWith('.gguf'));
    const ggufs = allGgufs.filter(f => !isMmprojFilename(f.filename));
    const mmprojs = allGgufs.filter(f => isMmprojFilename(f.filename));
    if (!ggufs.length) throw new Error('仓库中未找到 GGUF 主模型文件');
    setResolvedGgufs(ggufs);
    setResolvedMmprojs(mmprojs);
    const first = ggufs[0];
    const autoMmproj = mmprojs.length === 1 ? mmprojs[0] : null;
    setSettings(prev => ({
      ...prev,
      llm: {
        ...prev.llm,
        source: 'hf',
        filename: first.filename,
        sha256: first.sha256 || prev.llm.sha256,
        size: first.size || prev.llm.size,
        mmproj_filename: autoMmproj ? autoMmproj.filename : '',
        mmproj_sha256: autoMmproj ? (autoMmproj.sha256 || '') : '',
        ...(autoMmproj?.size ? { mmproj_size: autoMmproj.size } : {}),
      },
    }));
    onToast?.(
      `已通过 ${preferredSource === 'hf-mirror' ? 'HF-Mirror 国内镜像' : 'HuggingFace 官方'} 解析出 ${ggufs.length} 个模型文件` + (mmprojs.length ? `与 ${mmprojs.length} 个视觉 mmproj` : ''),
      'good',
    );
  });

  const field = (group, key, label, { type = 'text', min, max, pattern } = {}) => (
    <label key={key}>
      {label}
      <input
        className="ms-input"
        type={type}
        value={settings[group]?.[key] ?? ''}
        min={min}
        max={max}
        pattern={pattern}
        onChange={event => patch(group, key, type === 'number' ? Number(event.target.value) : event.target.value)}
      />
    </label>
  );

  const nodeArg = targetNodeId ? { node_id: targetNodeId } : {};

  return (
    <section className="ms-card ms-studio-engine">
      <div className="ms-card-head">
        <div>
          <span className="ms-eyebrow">ADVANCED</span>
          <h2>高级管理</h2>
        </div>
        <button className="ms-btn ms-btn-sm" type="button" onClick={onExternalSettings}>外部 API 设置</button>
      </div>

      <div className="ms-operations-tabs" role="tablist" aria-label="Studio 管理">
        {[
          ['settings', '模型与预算'],
          ['usage', 'CU 账本'],
          ...(!notebookProvider ? [['nodes', '算力池']] : []),
          ['notifications', '通知'],
          ['backup', '备份迁移'],
          ['servers', '服务器'],
        ].map(([key, label]) => (
          <button key={key} role="tab" aria-selected={tab === key} className={tab === key ? 'active' : ''} onClick={() => { setTab(tab === key ? '' : key); setError(''); }}>
            {label}
          </button>
        ))}
      </div>

      {error && <div className="ms-alert bad" role="alert">{error}</div>}

      {tab === 'settings' && (
        <form className="ms-stack" onSubmit={event => { event.preventDefault(); void run(save); }}>
          {/* Unified target node selector across all clouds */}
          <div
            className="ms-row"
            style={{
              gap: 10,
              flexWrap: 'wrap',
              padding: '9px 12px',
              borderRadius: 10,
              border: '1px solid var(--ms-border)',
              background: 'var(--ms-surface-2)',
              justifyContent: 'space-between',
            }}
          >
            <div className="ms-row" style={{ gap: 8, flexWrap: 'wrap', flex: '1 1 260px' }}>
              <strong style={{ fontSize: '0.84rem' }}>操作目标算力节点：</strong>
              <select
                className="ms-select"
                style={{ width: 'auto', minWidth: 220, flex: '1 1 200px' }}
                value={targetNodeId}
                onChange={e => { setTargetNodeId(e.target.value); setLlm(null); setCacheStatus(null); }}
              >
                <option value="">当前主引擎</option>
                {poolNodes.map(n => (
                  <option key={n.id} value={n.id}>
                    {n.name}（{providerLabels[n.provider] || n.provider}{n.health?.online ? ' · 在线' : ' · 离线'}）
                  </option>
                ))}
              </select>
            </div>
            <span className="ms-tag">
              {isDomesticTarget ? '国内云 · 优先 HF-Mirror 镜像' : '海外云 · 直连 HuggingFace 官方'}
            </span>
          </div>

          <h3>私有大模型</h3>
          <div className="ms-row" style={{ gap: 8, flexWrap: 'wrap' }}>
            <select
              className="ms-select"
              style={{ width: 'auto', minWidth: 220 }}
              value=""
              onChange={event => {
                const tpl = llmTemplates.find(item => item.id === event.target.value);
                if (tpl) applyLlmTemplate(tpl);
              }}
            >
              <option value="">从项目模板库一键填入…</option>
              {llmTemplates.map(tpl => (
                <option key={tpl.id} value={tpl.id}>
                  {tpl.title} · {tpl.mmproj ? '含视觉' : '纯文本'}
                </option>
              ))}
            </select>
            {onOpenTemplates && (
              <button type="button" className="ms-btn ms-btn-sm ms-btn-ghost" onClick={onOpenTemplates}>
                打开完整模板库 →
              </button>
            )}
            <button
              type="button"
              className="ms-btn ms-btn-sm"
              disabled={busy || !settings.llm.repo}
              onClick={handleResolveGguf}
            >
              自动解析 {isDomesticTarget ? 'HF-Mirror / HF' : 'HF'} GGUF
            </button>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
              来源
              <select className="ms-select" value={settings.llm.source || 'hf'} onChange={event => patch('llm', 'source', event.target.value)}>
                <option value="hf">{isDomesticTarget ? 'Hugging Face（国内自动走 HF-Mirror）' : 'Hugging Face（官方直连）'}</option>
                <option value="drive">Google Drive 持久化</option>
                <option value="r2">Cloudflare R2 / HTTPS</option>
                <option value="local">GPU 本地缓存</option>
              </select>
            </label>
          </div>

          {resolvedGgufs.length > 1 && (
            <label>
              选择仓库内的 GGUF 量化版本（已发现 {resolvedGgufs.length} 个）
              <select
                className="ms-select ms-mono"
                value={settings.llm.filename || ''}
                onChange={e => {
                  const chosen = resolvedGgufs.find(f => f.filename === e.target.value);
                  if (!chosen) return;
                  setSettings(prev => ({
                    ...prev,
                    llm: {
                      ...prev.llm,
                      source: 'hf',
                      filename: chosen.filename,
                      sha256: chosen.sha256 || prev.llm.sha256,
                      size: chosen.size || prev.llm.size,
                    },
                  }));
                }}
              >
                {resolvedGgufs.map(f => (
                  <option key={f.filename} value={f.filename}>
                    {f.filename}{f.size ? ` (${formatBytes(f.size)})` : ''}
                  </option>
                ))}
              </select>
            </label>
          )}

          {resolvedMmprojs.length > 0 && (
            <label>
              选择视觉投影 mmproj GGUF（已发现 {resolvedMmprojs.length} 个，多模态看图必需）
              <select
                className="ms-select ms-mono"
                value={settings.llm.mmproj_filename || ''}
                onChange={e => {
                  const chosen = resolvedMmprojs.find(f => f.filename === e.target.value);
                  setSettings(prev => ({
                    ...prev,
                    llm: {
                      ...prev.llm,
                      mmproj_filename: chosen ? chosen.filename : '',
                      mmproj_sha256: chosen ? (chosen.sha256 || '') : '',
                      ...(chosen?.size ? { mmproj_size: chosen.size } : {}),
                    },
                  }));
                }}
              >
                <option value="">不使用视觉权重（纯文本）</option>
                {resolvedMmprojs.map(f => (
                  <option key={f.filename} value={f.filename}>
                    {f.filename}{f.size ? ` (${formatBytes(f.size)})` : ''}
                  </option>
                ))}
              </select>
            </label>
          )}

          <div className="ms-media-fields">
            {field('llm', 'model', '模型别名（如 qwen3.5-4b-vl）')}
            {settings.llm.source === 'r2'
              ? field('llm', 'url', '模型直链 HTTPS URL（如 ModelScope GGUF）')
              : field('llm', 'repo', 'Hugging Face Repo')}
            {field('llm', 'filename', 'GGUF 文件名')}
            {field('llm', 'sha256', 'SHA-256 校验摘要', { pattern: '[0-9a-fA-F]{64}' })}
            {field('llm', 'size', '下载大小上限（字节，留空 8 GiB）', { type: 'number', min: 1 })}
            {field('llm', 'mmproj_filename', '视觉投影 mmproj GGUF（可选，支持看图）')}
            {settings.llm.source === 'r2' && field('llm', 'mmproj_url', 'mmproj 直链 HTTPS URL（可选）')}
            {field('llm', 'mmproj_sha256', 'mmproj SHA-256（可选）', { pattern: '[0-9a-fA-F]{64}' })}
            {field('llm', 'context_length', '上下文长度', { type: 'number', min: 512, max: 1048576 })}
            <label>投机解码<select className="ms-select" value={settings.llm.speculative_type || 'none'} onChange={event => patch('llm', 'speculative_type', event.target.value)}>
              <option value="none">关闭</option><option value="draft-mtp">MTP · 需要模型自带预测头</option>
            </select></label>
            {settings.llm.speculative_type === 'draft-mtp' && field('llm', 'draft_tokens', '每次草拟 token 数', { type: 'number', min: 1, max: 8 })}
            {field('llm', 'gpu_layers', 'GPU 层数', { type: 'number', min: 0 })}
            <label>
              显存运行模式
              <select className="ms-select" value={settings.llm.mode} onChange={event => patch('llm', 'mode', event.target.value)}>
                <option value="exclusive">独占 · 释放 ComfyUI 显存</option>
                <option value="coexist">共存 · 大显存节点</option>
              </select>
            </label>
          </div>

          <label className="ms-row">
            <input type="checkbox" checked={Boolean(settings.llm.trust_on_first_use)} onChange={event => patch('llm', 'trust_on_first_use', event.target.checked)} />
            首次下载后计算并锁定 SHA-256
          </label>

          <div className="ms-row" style={{ flexWrap: 'wrap', gap: 8 }}>
            <button
              type="button"
              className="ms-btn"
              disabled={busy}
              onClick={() => run(async () => {
                if (!/^[0-9a-f]{64}$/i.test(settings.llm.sha256 || '') && !settings.llm.trust_on_first_use) {
                  throw new Error('填写 SHA-256，或启用首次下载指纹锁定');
                }
                if (settings.llm.mmproj_filename && !/^[0-9a-f]{64}$/i.test(settings.llm.mmproj_sha256 || '') && !settings.llm.trust_on_first_use && !settings.llm.mmproj_trust_on_first_use) {
                  throw new Error('请填写 mmproj SHA-256，或启用首次下载指纹锁定');
                }
                await save();
                setLlm(await StudioApi.studioAction('llm', '', 'start', { mode: settings.llm.mode, ...nodeArg }));
              })}
            >
              保存并启动 LLM
            </button>
            <button
              type="button"
              className="ms-btn"
              disabled={busy}
              onClick={() => run(async () => setLlm(await StudioApi.studioAction('llm', '', 'stop', nodeArg)))}
            >
              停止 LLM
            </button>
            <button
              type="button"
              className="ms-btn"
              disabled={busy}
              onClick={() => run(async () => setLlm(await StudioApi.getLlmStatus(targetNodeId)))}
            >
              读取状态
            </button>
            {llm && <span className="ms-hint">{llm.status?.state || llm.state || llm.phase || (llm.running ? '运行中' : '已返回状态')}</span>}
          </div>

          <hr />
          <h3>预算守护</h3>
          <label className="ms-row">
            <input type="checkbox" checked={Boolean(settings.budgets.enabled)} onChange={event => patch('budgets', 'enabled', event.target.checked)} />
            启用 CU 预算熔断
          </label>
          <div className="ms-media-fields">
            {field('budgets', 'daily_cu', '每日 CU 上限', { type: 'number', min: 0 })}
            {field('budgets', 'session_cu', '单次运行 CU 上限', { type: 'number', min: 0 })}
            {field('budgets', 'low_remaining_cu', '低余量告警阈值', { type: 'number', min: 0 })}
            {field('budgets', 'low_remaining_kaggle_hours', 'Kaggle 剩余小时提醒（0 关闭）', { type: 'number', min: 0 })}
          </div>

          <hr />
          <h3>模型资产缓存</h3>
          <div className="ms-media-fields">
            {field('cache', 'max_gb', '磁盘高水位 GB', { type: 'number', min: 1 })}
            {field('cache', 'low_watermark_gb', '清理后水位 GB', { type: 'number', min: 0 })}
            {field('cache', 'drive_root', 'Google Drive 已挂载目录')}
          </div>
          <p className="ms-hint">例如 /content/drive/MyDrive/Koma；请先在 GPU 上挂载 Drive。</p>
          <label className="ms-row">
            <input type="checkbox" checked={Boolean(settings.cache.prefetch)} onChange={event => patch('cache', 'prefetch', event.target.checked)} />
            启动后预取已配置模型
          </label>
          <label>
            缓存来源配置（JSON 数组）
            <textarea
              className="ms-textarea ms-mono"
              value={sources}
              onChange={event => setSources(event.target.value)}
              placeholder='[{"name":"character.safetensors","source":"hf","repo":"owner/model","filename":"character.safetensors","sha256":"填写真实的64位十六进制摘要","size":536870912,"target":"loras/character.safetensors"}]'
            />
          </label>
          <button className="ms-btn ms-btn-primary" disabled={busy} type="submit">
            {busy ? '处理中…' : '保存模型、预算与缓存设置'}
          </button>

          <details>
            <summary>缓存状态与受控下载</summary>
            <div className="ms-stack" style={{ paddingTop: 12 }}>
              <div className="ms-row">
                <button type="button" className="ms-btn" disabled={busy} onClick={() => run(async () => setCacheStatus(await StudioApi.getCacheStatus(targetNodeId)))}>
                  读取缓存
                </button>
                <button type="button" className="ms-btn" disabled={busy} onClick={() => run(async () => setCacheStatus(await StudioApi.studioAction('cache', '', 'cleanup', nodeArg)))}>
                  按水位清理
                </button>
              </div>
              {cacheStatus && <pre className="ms-status-json">{JSON.stringify(cacheStatus, null, 2)}</pre>}
              <div className="ms-media-fields">
                <label>资产 URL<input className="ms-input" value={cacheUrl} onChange={event => setCacheUrl(event.target.value)} /></label>
                <label>目标文件名<input className="ms-input" value={cacheName} onChange={event => setCacheName(event.target.value)} /></label>
                <label>下载大小上限（字节，可选）<input className="ms-input" type="number" min="1" step="1" value={cacheSize} onChange={event => setCacheSize(event.target.value)} /></label>
                <label>SHA-256<input className="ms-input" value={cacheHash} onChange={event => setCacheHash(event.target.value)} /></label>
              </div>
              <button
                type="button"
                className="ms-btn"
                disabled={busy || !cacheUrl || !cacheName || !cacheHash}
                onClick={() => run(async () => setCacheStatus(await StudioApi.studioAction('cache', '', 'fetch', {
                  source: 'r2',
                  name: cacheName,
                  url: cacheUrl,
                  filename: cacheName,
                  sha256: cacheHash,
                  ...(cacheSize !== '' ? { size: Number(cacheSize) } : {}),
                  ...nodeArg,
                })))}
              >
                下载并校验
              </button>
            </div>
          </details>
        </form>
      )}

      {tab === 'usage' && <Usage onToast={onToast} />}
      {tab === 'nodes' && <NodePool onToast={onToast} notebookProvider={notebookProvider} onOpenDownload={onOpenDownload} onOpenProbe={onOpenProbe} />}
      {tab === 'notifications' && <ManagedCollection key="notifications" kind="notifications" fields={notificationFields} onToast={onToast} />}
      {tab === 'servers' && <ServerAddresses onError={setError} />}
      {tab === 'backup' && <BackupPanel onToast={onToast} />}
    </section>
  );
}
