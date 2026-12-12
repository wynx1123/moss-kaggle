import React, { useEffect, useMemo, useState } from 'react';
import { Activity, Download, Plus, RefreshCw } from 'lucide-react';
import { StudioApi } from '../api.js';
import { notebookChannel, providerLabels, notebookChannels, channelDraft } from '../notebookChannels.js';
import { NotebookChannelPicker, NotebookChannelHelp } from './NotebookChannels.jsx';

const base = {
  name: '',
  provider: 'external',
  managed: false,
  enabled: true,
  capabilities: ['image'],
  deploy_profile: 'hybrid',
  vram_gb: 16,
  cost_per_hour: 0,
  max_concurrency: 1,
  accelerator: 'T4',
  account_id: '',
  min_vram_gb: 0,
  high_ram: false,
  auto_queue: false,
  dual_port: false,
  url: '',
  api_key: '',
};

function statusLabel(value) {
  const status = value?.status && typeof value.status === 'object' ? value.status : value;
  if (status?.phase === 'off') return status.confirmed === true ? '已确认释放' : '尚未确认运行时状态';
  return ({
    ready: '已就绪',
    booting: '启动中',
    deploying: '部署中',
    stopping: '等待官方释放确认',
    checking: '核对中',
  })[status?.phase] || status?.phase || '未读取状态';
}

function nodeSubtitle(node, accounts) {
  const ch = notebookChannel(node);
  const platform = ch?.label || providerLabels[node.provider] || node.provider;
  const modeLabel = node.managed
    ? '托管 Colab · ' + (accounts.find(account => account.id === node.account_id)?.label || node.account_id)
    : node.provider === 'external'
      ? ''
      : ch
        ? `${ch.backend.toUpperCase()} 直连`
        : '直连网关';
  return [platform, modeLabel, node.enabled ? '已启用' : '已停用'].filter(Boolean).join(' · ');
}

export default function NodePool({ onToast, notebookProvider, onOpenDownload, onOpenProbe }) {
  const [items, setItems] = useState([]);
  const [accounts, setAccounts] = useState([]);
  const [draft, setDraft] = useState(null);
  const [states, setStates] = useState({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [minVram, setMinVram] = useState(16);
  const [mode, setMode] = useState('image');
  const [route, setRoute] = useState(null);
  const [showAllNodes, setShowAllNodes] = useState(false);

  const load = async () => {
    setItems((await StudioApi.listStudioItems('nodes')).items || []);
  };

  const run = async task => {
    setBusy(true);
    setError('');
    try {
      await task();
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    void run(async () => {
      await load();
      const data = await StudioApi.listColabAccounts();
      setAccounts(data.accounts || data.items || []);
    });
  }, []);

  useEffect(() => {
    if (!items.some(item => item.managed)) return;
    let live = true;
    const update = async () => {
      for (const node of items.filter(item => item.managed)) {
        try {
          const value = await StudioApi.getNodeStatus(node.id);
          if (live) setStates(previous => ({ ...previous, [node.id]: value }));
        } catch {
          /* A manual refresh surfaces status errors. */
        }
      }
    };
    void update();
    const timer = setInterval(update, 5000);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [items]);

  const createDefaultDraft = () => {
    if (notebookProvider) {
      const ch = notebookChannels.find(c => c.provider === notebookProvider && c.instance_type === 'gpu')
        || notebookChannels.find(c => c.provider === notebookProvider);
      if (ch) return { ...base, ...channelDraft(ch) };
    }
    return { ...base };
  };

  const visibleItems = useMemo(() => {
    if (!notebookProvider || showAllNodes) return items;
    return items.filter(node => node.provider === notebookProvider);
  }, [items, notebookProvider, showAllNodes]);

  const channelSummary = useMemo(() => {
    const scoped = notebookProvider ? items.filter(node => node.provider === notebookProvider) : items;
    const online = scoped.filter(node => node.health?.online);
    const totalVram = online.reduce((sum, n) => sum + Number(n.health?.vram_total_gb ?? n.health?.vram_gb ?? n.vram_gb ?? 0), 0);
    return { count: scoped.length, onlineCount: online.length, totalVram };
  }, [items, notebookProvider]);

  const field = (key, label, type = 'text', extra = {}) => (
    <label key={key}>
      {label}
      <input
        className="ms-input"
        type={type}
        value={draft[key] ?? ''}
        min={type === 'number' ? 0 : undefined}
        step={type === 'number' ? 'any' : undefined}
        onChange={event => setDraft({ ...draft, [key]: type === 'number' ? Number(event.target.value) : event.target.value })}
        {...extra}
      />
    </label>
  );

  const toggle = (key, label) => (
    <label className="ms-row" key={key}>
      <input
        type="checkbox"
        checked={Boolean(draft[key])}
        onChange={event => setDraft({ ...draft, [key]: event.target.checked })}
      />
      {label}
    </label>
  );

  const power = (node, action) => run(async () => {
    const value = await StudioApi.studioAction('nodes', node.id, 'power', { action });
    setStates(previous => ({ ...previous, [node.id]: value }));
    onToast?.(action === 'on' ? '节点启动请求已提交' : '释放请求已提交，等待官方确认', 'good');
    await load();
  });

  const quickConnect = async parsed => {
    setError('');
    const created = await StudioApi.createStudioItem('nodes', parsed);
    const nodeId = created?.item?.id || created?.id;
    let healthResult = null;
    if (nodeId) {
      try {
        healthResult = await StudioApi.studioAction('nodes', nodeId, 'health');
      } catch {
        /* health status will still be reflected after reload */
      }
    }
    await load();
    const online = healthResult?.item?.health?.online ?? healthResult?.health?.online ?? healthResult?.online;
    const vram = healthResult?.item?.health?.vram_gb ?? healthResult?.health?.vram_gb ?? parsed.vram_gb;
    if (online) onToast?.(`已接入 ${parsed.name} 并通过健康检查（显存 ${vram ?? 0} GB）`, 'good');
    else onToast?.(`已保存 ${parsed.name}，但暂未连上健康检查，请确认隧道或网关地址可达`, 'warn');
  };

  return (
    <div className="ms-stack">
      {error && <div className="ms-alert bad" role="alert">{error}</div>}

      {notebookProvider && (
        <div className="ms-card ms-row" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
          <div className="ms-row" style={{ gap: 10, flexWrap: 'wrap' }}>
            <span className={`ms-dot ${channelSummary.onlineCount > 0 ? 'ready' : 'off'}`} />
            <strong>{providerLabels[notebookProvider] || notebookProvider}</strong>
            <span className={`ms-tag ${channelSummary.onlineCount > 0 ? 'good' : ''}`}>
              在线 {channelSummary.onlineCount} / {channelSummary.count}
            </span>
            {channelSummary.totalVram > 0 && (
              <span className="ms-tag ms-mono">可用显存 {channelSummary.totalVram.toFixed(1)} GB</span>
            )}
          </div>
          <div className="ms-row" style={{ gap: 6 }}>
            {onOpenProbe && (
              <button type="button" className="ms-btn ms-btn-sm" onClick={onOpenProbe}>
                <Activity size={13} /> 实时负载探针
              </button>
            )}
            <button type="button" className="ms-btn ms-btn-sm" disabled={busy} onClick={() => run(load)}>
              <RefreshCw size={13} /> 刷新节点
            </button>
          </div>
        </div>
      )}

      <NotebookChannelPicker
        provider={notebookProvider}
        busy={busy}
        onDraft={setDraft}
        onQuickConnect={quickConnect}
        onError={setError}
        onToast={onToast}
      />

      <div className="ms-card ms-stack" style={{ gap: 10 }}>
        <div className="ms-row" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
          <div className="ms-row" style={{ gap: 8 }}>
            <h3 style={{ margin: 0 }}>
              {notebookProvider && !showAllNodes
                ? `${providerLabels[notebookProvider] || notebookProvider} 已接入节点（${visibleItems.length}）`
                : `全部算力池节点（${visibleItems.length}）`}
            </h3>
            {notebookProvider && items.length > visibleItems.length && (
              <button
                type="button"
                className="ms-btn ms-btn-ghost ms-btn-sm"
                onClick={() => setShowAllNodes(v => !v)}
              >
                {showAllNodes ? '仅看当前渠道' : `查看全部 (${items.length})`}
              </button>
            )}
          </div>
          <div className="ms-row" style={{ gap: 6 }}>
            <button type="button" className="ms-btn ms-btn-sm" disabled={busy} onClick={() => setDraft(createDefaultDraft())}>
              <Plus size={13} /> 手动新增节点
            </button>
            <button type="button" className="ms-btn ms-btn-sm" disabled={busy} onClick={() => run(load)}>
              <RefreshCw size={13} /> 刷新
            </button>
          </div>
        </div>

        {visibleItems.map(node => {
          const online = Boolean(node.health?.online);
          const vramTotal = node.health?.vram_total_gb ?? node.health?.vram_gb ?? node.vram_gb ?? 0;
          const vramUsed = node.health?.vram_used_gb;
          const latency = node.health?.latency_ms;
          return (
            <div className="ms-managed-row" key={node.id}>
              <div>
                <div className="ms-row" style={{ gap: 6 }}>
                  <span className={`ms-dot ${online ? 'ready' : node.health ? 'error' : 'off'}`} />
                  <strong>{node.name}</strong>
                  {latency != null && (
                    <span className="ms-probe-pill ms-mono">{Math.round(latency)} ms</span>
                  )}
                </div>
                <small>{nodeSubtitle(node, accounts)}</small>
                <small className="ms-mono">
                  {vramUsed != null ? `${Number(vramUsed).toFixed(1)} / ${Number(vramTotal).toFixed(1)} GB 显存` : `${vramTotal} GB 显存`}
                  {' · '}
                  {(node.capabilities || []).join(' / ')}
                  {' · '}
                  {node.managed
                    ? statusLabel(states[node.id])
                    : online
                      ? '在线'
                      : node.health
                        ? '离线 / 不可达'
                        : '未检查'}
                </small>
              </div>
              <div className="ms-row" style={{ flexWrap: 'wrap', gap: 6 }}>
                {onOpenDownload && (
                  <button
                    type="button"
                    className="ms-btn ms-btn-sm ms-btn-primary"
                    disabled={busy || !online}
                    title={online ? '向该节点后台下发模型下载' : '节点在线后可下发模型下载'}
                    onClick={() => onOpenDownload(node)}
                  >
                    <Download size={13} /> 模型下载
                  </button>
                )}
                <button type="button" className="ms-btn ms-btn-sm" disabled={busy} onClick={() => setDraft({ ...base, ...node, api_key: '' })}>
                  编辑
                </button>
                {node.managed ? (
                  <>
                    <button type="button" className="ms-btn ms-btn-sm" disabled={busy} onClick={() => power(node, 'on')}>启动节点</button>
                    <button type="button" className="ms-btn ms-btn-sm" disabled={busy} onClick={() => power(node, 'off')}>释放节点</button>
                    <button
                      type="button"
                      className="ms-btn ms-btn-sm"
                      disabled={busy}
                      onClick={() => run(async () => {
                        const value = await StudioApi.getNodeStatus(node.id);
                        setStates(previous => ({ ...previous, [node.id]: value }));
                      })}
                    >
                      读取状态
                    </button>
                  </>
                ) : (
                  <button
                    type="button"
                    className="ms-btn ms-btn-sm"
                    disabled={busy}
                    onClick={() => run(async () => {
                      await StudioApi.studioAction('nodes', node.id, 'health');
                      await load();
                    })}
                  >
                    检查健康
                  </button>
                )}
                <button
                  type="button"
                  className="ms-btn ms-btn-sm"
                  disabled={busy}
                  onClick={() => run(async () => {
                    await StudioApi.deleteStudioItem('nodes', node.id);
                    await load();
                  })}
                >
                  删除
                </button>
              </div>
            </div>
          );
        })}

        {!visibleItems.length && (
          <p className="ms-hint" style={{ margin: 0 }}>
            {notebookProvider
              ? `尚未接入 ${providerLabels[notebookProvider] || notebookProvider} 节点，使用上方 3 步向导复制命令并粘贴连接码即可一键完成。`
              : '尚未配置额外算力节点。'}
          </p>
        )}
      </div>

      {draft && (
        <form
          className="ms-card ms-stack"
          onSubmit={event => {
            event.preventDefault();
            void run(async () => {
              const payload = { ...draft };
              if (!payload.api_key) delete payload.api_key;
              payload.capabilities = Array.isArray(payload.capabilities)
                ? payload.capabilities
                : String(payload.capabilities).split(',').map(item => item.trim()).filter(Boolean);
              if (draft.id) await StudioApi.updateStudioItem('nodes', draft.id, payload);
              else await StudioApi.createStudioItem('nodes', payload);
              setDraft(null);
              await load();
              onToast?.('节点已保存', 'good');
            });
          }}
        >
          <h3>{draft.id ? '编辑节点' : '新增节点'}</h3>
          <div className="ms-media-fields">
            {field('name', '节点名称', 'text', { required: true })}
            <label>
              平台
              <select
                className="ms-select"
                value={draft.provider}
                onChange={event => {
                  const provider = event.target.value;
                  const channel = notebookChannels.find(item => item.provider === provider && item.instance_type === 'gpu')
                    || notebookChannels.find(item => item.provider === provider);
                  if (channel) {
                    setDraft({
                      ...channelDraft(channel),
                      ...(draft.id ? { id: draft.id } : {}),
                      name: draft.name || channel.label,
                    });
                  } else {
                    const next = { ...draft, provider, managed: false };
                    delete next.instance_type;
                    setDraft(next);
                  }
                }}
              >
                {Object.entries(providerLabels).map(([provider, label]) => (
                  <option key={provider} value={provider}>{label}</option>
                ))}
              </select>
            </label>
            {draft.provider === 'modelscope' && (
              <label>
                实例类型
                <select
                  className="ms-select"
                  value={draft.instance_type || 'gpu'}
                  onChange={event => {
                    const channel = notebookChannels.find(item => item.provider === 'modelscope' && item.instance_type === event.target.value);
                    setDraft({ ...draft, instance_type: channel.instance_type, vram_gb: channel.vram_gb });
                  }}
                >
                  {notebookChannels.filter(item => item.provider === 'modelscope').map(item => (
                    <option key={item.instance_type} value={item.instance_type}>{item.label}</option>
                  ))}
                </select>
              </label>
            )}
            {field('vram_gb', '显存 GB（非内存）', 'number')}
            {field('cost_per_hour', '每小时成本', 'number')}
            {field('max_concurrency', '最大并发', 'number', { min: 1, max: 8 })}
            {field('capabilities', '能力标签（image,video,llm）', 'text', {
              value: Array.isArray(draft.capabilities) ? draft.capabilities.join(', ') : draft.capabilities,
            })}
          </div>
          <NotebookChannelHelp node={draft} />
          {draft.provider === 'colab' && toggle('managed', '由工作台管理 Colab 生命周期')}
          {draft.managed ? (
            <>
              <div className="ms-media-fields">
                <label>
                  Colab 账户
                  <select className="ms-select" required value={draft.account_id} onChange={event => setDraft({ ...draft, account_id: event.target.value })}>
                    <option value="">选择已授权账户</option>
                    {accounts.map(account => (
                      <option key={account.id} value={account.id}>{account.label || account.email || account.id}</option>
                    ))}
                  </select>
                </label>
                <label>
                  目标显卡
                  <select className="ms-select" value={draft.accelerator} onChange={event => setDraft({ ...draft, accelerator: event.target.value })}>
                    {['T4', 'L4', 'G4', 'V100', 'A100', 'H100'].map(value => <option key={value}>{value}</option>)}
                  </select>
                </label>
                <label>
                  部署角色预设
                  <select
                    className="ms-select"
                    value={draft.deploy_profile || 'hybrid'}
                    onChange={event => {
                      const dp = event.target.value;
                      setDraft({
                        ...draft,
                        deploy_profile: dp,
                        capabilities: dp === 'llm-only' ? ['llm'] : dp === 'video' ? ['video', 'image'] : dp === 'image-lite' ? ['image'] : ['image', 'video', 'llm'],
                      });
                    }}
                  >
                    <option value="hybrid">全能混合（生图 + 视频 + LLM）</option>
                    <option value="llm-only">纯大模型（跳过 ComfyUI · 免 Kaggle 凭据）</option>
                    <option value="image-lite">轻量生图（按需下载工作流）</option>
                    <option value="video">视频精修（优先高显存卡）</option>
                  </select>
                </label>
                {field('min_vram_gb', '最低显存 GB', 'number')}
                {field('model_dataset', '模型数据集（owner/name，可选）')}
              </div>
              <div className="ms-row">
                {toggle('high_ram', 'High-RAM')}
                {toggle('auto_queue', '自动排队')}
                {toggle('dual_port', '双端口引擎')}
              </div>
              {!accounts.length && <p className="ms-hint">请先在 Colab 账户配置中完成 Google 授权。</p>}
              <p className="ms-hint">每个节点独立记录账户、分配请求与运行时所有权。释放后持续等待官方确认。</p>
            </>
          ) : (
            <div className="ms-media-fields">
              {field('url', 'API 地址', 'url', { required: true })}
              {field('api_key', 'API Key（留空保留）', 'password', { autoComplete: 'new-password' })}
            </div>
          )}
          {toggle('enabled', '启用节点')}
          <div className="ms-row">
            <button type="submit" className="ms-btn ms-btn-primary" disabled={busy}>保存节点</button>
            <button type="button" className="ms-btn" disabled={busy} onClick={() => setDraft(null)}>取消</button>
          </div>
        </form>
      )}

      {notebookProvider ? (
        <details className="ms-card">
          <summary style={{ cursor: 'pointer', fontWeight: 600, fontSize: '0.88rem' }}>高级：路由预检（模拟任务调度匹配）</summary>
          <div className="ms-stack" style={{ marginTop: 10 }}>
            <div className="ms-row" style={{ flexWrap: 'wrap', gap: 8 }}>
              <label>最低显存<input className="ms-input" type="number" min="0" value={minVram} onChange={event => setMinVram(event.target.value)} /></label>
              <label>任务类型<select className="ms-select" value={mode} onChange={event => setMode(event.target.value)}>{['image', 'video', 'llm'].map(value => <option key={value}>{value}</option>)}</select></label>
              <button type="button" className="ms-btn" disabled={busy} onClick={() => run(async () => setRoute(await StudioApi.studioAction('nodes', '', 'route', { min_vram: Number(minVram), needs_video: mode === 'video', needs_llm: mode === 'llm', mode })))}>选择可用节点</button>
            </div>
            {route && <div role="status" className="ms-alert info">匹配节点：{route.item?.name || '暂无'}</div>}
          </div>
        </details>
      ) : (
        <div className="ms-card ms-stack">
          <h3>路由预检</h3>
          <div className="ms-row" style={{ flexWrap: 'wrap', gap: 8 }}>
            <label>最低显存<input className="ms-input" type="number" min="0" value={minVram} onChange={event => setMinVram(event.target.value)} /></label>
            <label>任务类型<select className="ms-select" value={mode} onChange={event => setMode(event.target.value)}>{['image', 'video', 'llm'].map(value => <option key={value}>{value}</option>)}</select></label>
            <button type="button" className="ms-btn" disabled={busy} onClick={() => run(async () => setRoute(await StudioApi.studioAction('nodes', '', 'route', { min_vram: Number(minVram), needs_video: mode === 'video', needs_llm: mode === 'llm', mode })))}>选择可用节点</button>
          </div>
          {route && <div role="status" className="ms-alert info">匹配节点：{route.item?.name || '暂无'}</div>}
        </div>
      )}
    </div>
  );
}
