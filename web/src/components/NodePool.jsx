import React, { useEffect, useMemo, useState } from 'react';
import { Activity, Copy, Download, Eye, EyeOff, KeyRound, Plus, RefreshCw, Route, Save, Search } from 'lucide-react';
import { readEdgeConfig, StudioApi } from '../api.js';
import { notebookChannel, providerLabels, notebookChannels, channelDraft } from '../notebookChannels.js';
import { NotebookChannelPicker, NotebookChannelHelp } from './NotebookChannels.jsx';
import AmdManagedPanel from './AmdManagedPanel.jsx';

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

const nodeProviders = ['external', 'kaggle', 'colab', ...new Set(notebookChannels.map(item => item.provider))];
const tasks = { image: '生图', video: '视频', llm: '对话' };
const profileTasks = {
  hybrid: ['image', 'video', 'llm'],
  'image-lite': ['image'],
  video: ['video', 'image'],
  'llm-only': ['llm'],
};

function defaultDraft(provider) {
  const channel = notebookChannels.find(item => item.provider === provider && item.instance_type === 'gpu')
    || notebookChannels.find(item => item.provider === provider);
  return channel ? { ...base, ...channelDraft(channel) } : { ...base, provider: provider || base.provider };
}

function usesPlatformRuntime(provider) {
  return provider === 'kaggle' || provider === 'colab';
}

function unsupportedProfile(node, isCloudflare) {
  return isCloudflare && node.managed && node.deploy_profile === 'llm-only';
}

function nodePayload(draft, previous, isCloudflare) {
  const { provider, managed, enabled, capabilities, vram_gb, cost_per_hour, max_concurrency, deploy_profile } = draft;
  const payload = {
    name: draft.name.trim(), provider, managed, enabled, capabilities,
    vram_gb, cost_per_hour, max_concurrency,
  };
  if (!payload.name || !nodeProviders.includes(provider)) throw new Error('请填写节点名称并选择有效的平台');
  // Older managed nodes inherit their deployment profile from the model dataset.
  if (deploy_profile) payload.deploy_profile = deploy_profile;
  const channel = notebookChannel(draft);
  if (channel) payload.instance_type = channel.instance_type;

  if (managed) {
    if (unsupportedProfile(draft, isCloudflare)) throw new Error('请为 Cloudflare 托管节点选择其他部署角色');
    const { account_id, accelerator, high_ram, auto_queue, min_vram_gb, dual_port } = draft;
    Object.assign(payload, { account_id, accelerator, high_ram, auto_queue, min_vram_gb, dual_port });
    if (draft.model_dataset != null) payload.model_dataset = draft.model_dataset.trim();
    if (previous?.url) payload.url = '';
  } else {
    // The Worker merges the previous record before validating a provider change.
    if (isCloudflare && previous?.model_dataset) {
      throw new Error('请先在托管 Colab 节点中清空模型数据集并保存，再切换接入方式');
    }
    if (previous?.managed) payload.account_id = '';
    if (!isCloudflare || !usesPlatformRuntime(provider)) {
      payload.url = draft.url?.trim() || '';
      if (payload.url && draft.api_key?.trim()) payload.api_key = draft.api_key.trim();
    }
  }
  return payload;
}

function RoutePreview({ isCloudflare, busy, run }) {
  const [task, setTask] = useState('image');
  const [result, setResult] = useState(null);
  // The Worker filters image support only when mode is explicitly 'image'.
  const allowStrategy = !isCloudflare || task !== 'image';

  function preview(event) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const models = fields.get('models').split(/[,，]/).map(name => name.trim()).filter(Boolean);
    setResult(null);
    void run(async () => {
      if (models.length > 20 || models.some(name => name.length > 240)) {
        throw new Error('最多指定 20 个模型，每个名称最多 240 个字符');
      }
      const data = await StudioApi.studioAction('nodes', '', 'route', {
        mode: fields.get('strategy') || task,
        needs_video: task === 'video',
        needs_llm: task === 'llm',
        min_vram: Number(fields.get('minVram')),
        ...(models.length ? { preferred_models: models } : {}),
      });
      setResult(data.item?.name || '暂无');
    });
  }

  return (
    <form className="ms-stack" onSubmit={preview} onChange={() => setResult(null)}>
      <div className="ms-media-fields">
        <label>任务类型
          <select className="ms-select" disabled={busy} value={task} onChange={event => setTask(event.target.value)}>
            {Object.entries(tasks).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select>
        </label>
        <label>最低显存 GB
          <input className="ms-input" disabled={busy} name="minVram" type="number" min="0" max="2048" step="any" defaultValue="16" required />
        </label>
        {allowStrategy && <label>调度策略
          <select className="ms-select" name="strategy" disabled={busy}>
            <option value="">默认</option>
            <option value="balanced">均衡</option>
            <option value="cheapest">成本优先</option>
          </select>
        </label>}
        <label>优先匹配模型
          <input className="ms-input" name="models" disabled={busy} placeholder="可选，多个模型名用逗号分隔" />
        </label>
      </div>
      <div className="ms-row">
        <button type="submit" className="ms-btn" disabled={busy}><Route size={15} /> 选择可用节点</button>
        {result && <span role="status">匹配节点：{result}</span>}
      </div>
    </form>
  );
}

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
        : node.url ? '直连网关' : '平台运行时';
  return [platform, modeLabel, node.enabled ? '已启用' : '已停用'].filter(Boolean).join(' · ');
}

function requireVerifiedGateway(health) {
  if (health?.auth_status === 'rejected') throw new Error('授权失败，请重新导入本次开机生成的连接码。');
  if (health?.auth_status !== 'verified') throw new Error('无法验证网关，请确认本控制台能访问该地址。');
  if (!health.online) throw new Error('授权成功，服务尚未就绪。请等待启动完成后重试。');
}

function isOnline(node) {
  return Boolean(node.health?.online) && (!notebookChannel(node) || node.health.auth_status === 'verified');
}

async function checkPendingJobs(id) {
  const { items, stats } = await StudioApi.listQueue(200);
  if (!Array.isArray(items)) throw new Error('无法核实待处理任务，请稍后重试。');
  const active = items.filter(job => ['queued', 'running'].includes(job.status));
  if (active.length < (stats?.queued || 0) + (stats?.running || 0)
      || active.some(job => [job.snapshot?.route_requirements?.node_id, job.snapshot?.assigned_node_id, job.progress?.node_id].includes(id))) {
    throw new Error('原节点可能仍有排队或运行中的任务，请等待任务结束后重新接入。');
  }
}

export default function NodePool({ onToast, onCreate, notebookProvider, deployment, onOpenDownload, onOpenProbe, onOpenTemplates, onDeployModel }) {
  const isCloudflare = useMemo(() => readEdgeConfig().deployment === 'cloudflare', []);
  const [items, setItems] = useState([]);
  const [accounts, setAccounts] = useState([]);
  const [draft, setDraft] = useState(null);
  const [states, setStates] = useState({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [showAllNodes, setShowAllNodes] = useState(false);

  const load = async () => {
    const { items: current = [] } = await StudioApi.listStudioItems('nodes');
    setItems(current);
    return current;
  };

  const refreshNodes = async (force = false) => {
    const current = await load();
    if (!notebookProvider) return;
    const due = current.filter(node => node.enabled && node.provider === notebookProvider && !node.managed
      && (force || !node.health?.checked_at || Date.now() - node.health.checked_at > 30000));
    if (!due.length) return;
    const checks = await Promise.allSettled(due.map(node => StudioApi.studioAction('nodes', node.id, 'health')));
    await load();
    if (checks.some(check => check.status === 'rejected')) throw new Error('部分节点未能刷新，请重新检查健康状态。');
  };

  const [apiPanels, setApiPanels] = useState({});
  const [apiVisible, setApiVisible] = useState({});

  const copyText = async (label, value) => {
    if (!value) return;
    try {
      await navigator.clipboard.writeText(value);
      onToast?.(`已复制 ${label}`, 'good');
    } catch {
      onToast?.(`请手动选中复制 ${label}`, 'bad');
    }
  };

  const toggleApiConfig = async node => {
    if (apiPanels[node.id]) {
      setApiPanels(previous => {
        const next = { ...previous };
        delete next[node.id];
        return next;
      });
      return;
    }
    await run(async () => {
      const cfg = await StudioApi.getNodeClientConfig(node.id);
      setApiPanels(previous => ({ ...previous, [node.id]: cfg }));
    });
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
      await refreshNodes();
      const data = await StudioApi.listColabAccounts().catch(() => ({}));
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

  const changeProvider = provider => {
    const next = defaultDraft(provider);
    setDraft({
      ...next, id: draft.id, name: draft.name || next.name,
      enabled: draft.enabled, cost_per_hour: draft.cost_per_hour, max_concurrency: draft.max_concurrency,
      vram_gb: next.instance_type ? next.vram_gb : draft.vram_gb,
      capabilities: next.instance_type ? next.capabilities : draft.capabilities,
    });
  };

  const visibleItems = useMemo(() => {
    if (!notebookProvider || showAllNodes) return items;
    return items.filter(node => node.provider === notebookProvider);
  }, [items, notebookProvider, showAllNodes]);

  const channelSummary = useMemo(() => {
    const scoped = notebookProvider ? items.filter(node => node.provider === notebookProvider) : items;
    const online = scoped.filter(node => node.enabled && isOnline(node));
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

  const quickConnect = async (parsed, targetId) => {
    setError('');
    if (notebookProvider && parsed.provider !== notebookProvider) throw new Error('连接码与当前平台不匹配，请先切换平台。');
    setBusy(true);
    try {
      const existing = await load();
      const eligible = node => !node.managed && node.provider === parsed.provider;
      const sameUrl = node => node.url?.replace(/\/+$/, '') === parsed.url;
      let match = targetId ? existing.find(node => node.id === targetId && eligible(node))
        : existing.find(node => eligible(node) && sameUrl(node));
      if (targetId && !match) throw new Error('原节点已移除或已切换平台，请重新选择。');
      if (existing.some(node => sameUrl(node) && node.id !== match?.id)) throw new Error('该地址已绑定其他节点，请先核对接入方式。');
      // Health checks need a stored credential. Keep the candidate out of routing until verified.
      const { item: candidate } = await StudioApi.createStudioItem('nodes', { ...parsed, enabled: false });
      if (!candidate?.id) throw new Error('未收到节点编号，请刷新节点列表。');
      let removeCandidate = true;
      try {
        const probe = await StudioApi.studioAction('nodes', candidate.id, 'health');
        if (!probe.item || !eligible(probe.item) || !sameUrl(probe.item) || probe.item.enabled !== false) {
          removeCandidate = false;
          throw new Error('候选节点信息已变更，请重新验证。');
        }
        requireVerifiedGateway(probe.health);
        if (match && !targetId) {
          const result = await StudioApi.studioAction('nodes', match.id, 'health');
          if (!result.item || !eligible(result.item) || !sameUrl(result.item)) throw new Error('原节点已变更，请刷新后重新接入。');
          match = result.item;
          if (result.health?.online && result.health.auth_status === 'verified') {
            onToast?.(match.enabled ? '此网关已接入并通过授权检查' : '此网关已接入，节点仍为停用状态', 'good');
            return;
          }
        }
        if (match) {
          if (!window.confirm('使用新连接码重新接入「' + match.name + '」？将更新网关地址与密钥，保留节点编号及调度设置。')) return false;
          await checkPendingJobs(match.id);
        }
        const { items: latest } = await StudioApi.listStudioItems('nodes');
        const current = latest.find(node => node.id === match?.id);
        const pending = latest.find(node => node.id === candidate.id);
        if (!pending || pending.updated_at !== probe.item.updated_at || pending.enabled !== false) {
          removeCandidate = false;
          throw new Error('候选节点已变更，请刷新后核对。');
        }
        if ((match && (!current || !eligible(current) || current.url !== match.url || current.updated_at !== match.updated_at))
          || latest.some(node => node.id !== candidate.id && node.id !== match?.id && sameUrl(node))) {
          throw new Error('节点信息已变更，请刷新后重新接入。');
        }
        if (match) {
          const { url, api_key, capabilities, deploy_profile, instance_type, vram_gb } = parsed;
          await StudioApi.updateStudioItem('nodes', match.id, { url, api_key, capabilities, deploy_profile, instance_type, vram_gb });
        } else {
          await StudioApi.updateStudioItem('nodes', candidate.id, { enabled: true });
          removeCandidate = false;
        }
      } finally {
        if (removeCandidate) await StudioApi.deleteStudioItem('nodes', candidate.id);
      }
      const { health } = await StudioApi.studioAction('nodes', match?.id || candidate.id, 'health');
      requireVerifiedGateway(health);
      onToast?.(match?.enabled === false ? '已更新连接，节点仍为停用状态' : (match?.name || parsed.name) + ' 已接入并通过授权检查', 'good');
    } finally {
      try { await load(); } finally { setBusy(false); }
    }
  };

  return (
    <div className="ms-stack">
      {error && <div className="ms-alert bad" role="alert">{error}</div>}
      {notebookProvider === 'amd' && !isCloudflare && !globalThis.KOMA_DEMO_MODE && (
        <AmdManagedPanel onToast={onToast} onDeployed={() => void run(() => refreshNodes(true))} />
      )}
      {notebookProvider === 'amd' && !isCloudflare && !globalThis.KOMA_DEMO_MODE ? (
        <details className="ms-card ms-fold">
          <summary>手动终端部署与连接码接入（备用 / 兼容旧实例）</summary>
          <div style={{ marginTop: 12 }}>
            <NotebookChannelPicker provider={notebookProvider} deployment={deployment} busy={busy} nodes={items}
              onDraft={setDraft} onQuickConnect={quickConnect} onError={setError} onToast={onToast} />
          </div>
        </details>
      ) : notebookProvider ? (
        <NotebookChannelPicker provider={notebookProvider} deployment={deployment} busy={busy} nodes={items}
          onDraft={setDraft} onQuickConnect={quickConnect} onError={setError} onToast={onToast} />
      ) : null}

      <div className="ms-card ms-stack" style={{ gap: 10 }}>
        <div className="ms-row" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
          <div className="ms-row" style={{ gap: 8 }}>
            <h3 style={{ margin: 0 }}>
              {notebookProvider && !showAllNodes
                ? `${providerLabels[notebookProvider] || notebookProvider} 已接入节点（${visibleItems.length}）`
                : `全部算力池节点（${visibleItems.length}）`}
            </h3>
            {notebookProvider && items.length > channelSummary.count && (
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
            {notebookProvider && onOpenProbe && channelSummary.count > 0 && <button type="button" className="ms-btn ms-btn-sm" onClick={onOpenProbe}><Activity size={13} /> 负载</button>}
            <button type="button" className="ms-btn ms-btn-sm" disabled={busy} onClick={() => setDraft(defaultDraft(notebookProvider))}>
              <Plus size={13} /> 新增节点
            </button>
            <button type="button" className="ms-btn ms-btn-sm" disabled={busy} onClick={() => run(() => refreshNodes(true))}>
              <RefreshCw size={13} /> 刷新
            </button>
          </div>
        </div>

        {visibleItems.map(node => {
          const online = isOnline(node);
          const blockedProfile = unsupportedProfile(node, isCloudflare);
          const vramTotal = node.health?.vram_total_gb ?? node.health?.vram_gb ?? node.vram_gb ?? 0;
          const vramUsed = node.health?.vram_used_gb;
          const latency = node.health?.latency_ms;
          const apiCfg = apiPanels[node.id];
          const showKey = Boolean(apiVisible[node.id]);
          return (
            <div className="ms-node-item" key={node.id}>
            <div className="ms-managed-row">
              <div>
                <div className="ms-row" style={{ gap: 6 }}>
                  <span className={`ms-dot ${online ? 'ready' : node.health ? 'error' : 'off'}`} />
                  <strong>{node.name}</strong>
                  {latency != null && (
                    <span className="ms-probe-pill ms-mono">{Math.round(latency)} ms</span>
                  )}
                </div>
                <small>{nodeSubtitle(node, accounts)}</small>
                {blockedProfile && <small className="ms-alert warn">纯 LLM 部署仅支持 Python 托管，请更换角色后启动。</small>}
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
                        ? node.health.auth_status === 'rejected' ? '授权失败' : '服务未就绪'
                        : '未检查'}
                </small>
              </div>
              <div className="ms-row" style={{ flexWrap: 'wrap', gap: 6 }}>
                {onCreate && online && node.enabled && node.health?.auth_status === 'verified' && <>
                  {node.health.capabilities?.includes('image') && <button type="button" className="ms-btn ms-btn-sm ms-btn-primary" disabled={busy} onClick={() => onCreate('image', node.id)}>开始生图</button>}
                  {node.health.capabilities?.includes('video') && <button type="button" className="ms-btn ms-btn-sm ms-btn-primary" disabled={busy} onClick={() => onCreate('video', node.id)}>开始生成视频</button>}
                  {node.health.capabilities?.includes('llm') && <button type="button" className="ms-btn ms-btn-sm ms-btn-primary" disabled={busy} onClick={() => onCreate('chat', node.id)}>开始对话</button>}
                </>}
                {onDeployModel && node.enabled && node.capabilities?.includes('llm') && (
                  <button type="button" className="ms-btn ms-btn-sm" disabled={busy} onClick={() => onDeployModel({ id: node.id, provider: node.provider })}>
                    <Search size={13} /> 更换对话模型
                  </button>
                )}
                {onOpenDownload && (
                  <button
                    type="button"
                    className="ms-btn ms-btn-sm ms-btn-primary"
                    disabled={busy || !online || !node.enabled}
                    title={online && node.enabled ? '向该节点后台下发模型下载' : '节点启用并在线后可下发模型下载'}
                    onClick={() => onOpenDownload(node)}
                  >
                    <Download size={13} /> 模型下载
                  </button>
                )}
                {!isCloudflare && (node.url || node.managed) && (
                  <button type="button" className="ms-btn ms-btn-sm" disabled={busy} onClick={() => void toggleApiConfig(node)}>
                    <KeyRound size={13} /> {apiCfg ? '收起 API' : 'API 与密钥'}
                  </button>
                )}
                <button type="button" className="ms-btn ms-btn-sm" disabled={busy}
                  onClick={() => setDraft({ ...base, ...node, deploy_profile: node.deploy_profile, api_key: '' })}>
                  编辑
                </button>
                {node.managed ? (
                  <>
                    <button type="button" className="ms-btn ms-btn-sm" disabled={busy || blockedProfile} onClick={() => power(node, 'on')}>启动节点</button>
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
            {apiCfg && (
              <div className="ms-node-api-box">
                {apiCfg.auth_status === 'rejected' && (
                  <p className="ms-alert warn" style={{ margin: 0 }}>
                    当前节点密钥校验失败（授权失败），请重新粘贴实例终端的 <code>koma-node://</code> 连接码更新密钥，否则第三方客户端调用也会返回 401。
                  </p>
                )}
                <div className="ms-node-api-row">
                  <label>
                    直连 OpenAI Base URL
                    <input className="ms-input ms-mono" readOnly value={apiCfg.direct_base_url || '节点未提供直连地址'} onFocus={e => e.target.select()} />
                  </label>
                  <button type="button" className="ms-btn ms-btn-sm" disabled={!apiCfg.direct_base_url} onClick={() => void copyText('直连 Base URL', apiCfg.direct_base_url)}>
                    <Copy size={13} /> 复制
                  </button>
                </div>
                <div className="ms-node-api-row">
                  <label>
                    直连 API Key（Bearer 密钥）
                    <input className="ms-input ms-mono" readOnly type={showKey ? 'text' : 'password'} value={apiCfg.direct_api_key || ''} placeholder="未保存密钥" onFocus={e => e.target.select()} />
                  </label>
                  <button type="button" className="ms-btn ms-btn-sm" disabled={!apiCfg.direct_api_key} onClick={() => setApiVisible(prev => ({ ...prev, [node.id]: !prev[node.id] }))}>
                    {showKey ? <EyeOff size={13} /> : <Eye size={13} />} {showKey ? '隐藏' : '显示'}
                  </button>
                  <button type="button" className="ms-btn ms-btn-sm" disabled={!apiCfg.direct_api_key} onClick={() => void copyText('节点 API Key', apiCfg.direct_api_key)}>
                    <Copy size={13} /> 复制密钥
                  </button>
                </div>
                <div className="ms-node-api-row">
                  <label>
                    模型名称（Model ID）
                    <input className="ms-input ms-mono" readOnly value={apiCfg.model || 'local-llm'} onFocus={e => e.target.select()} />
                  </label>
                  <button type="button" className="ms-btn ms-btn-sm" onClick={() => void copyText('模型名称', apiCfg.model || 'local-llm')}>
                    <Copy size={13} /> 复制
                  </button>
                </div>
                <p className="ms-hint" style={{ margin: 0 }}>
                  可在 Chatbox、Cherry Studio、SillyTavern、Cursor 或 OpenAI SDK 中直接填入以上 Base URL、API Key 与模型名调用（含密钥，请勿分享）。也可使用下方「第三方客户端接口」通过本机统一代理访问。
                </p>
              </div>
            )}
            </div>
          );
        })}

        {!visibleItems.length && (
          <p className="ms-hint" style={{ margin: 0 }}>
            {notebookProvider
              ? `尚未接入 ${providerLabels[notebookProvider] || notebookProvider} 节点。请粘贴连接码或导入 node.json。`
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
              const payload = nodePayload(draft, items.find(node => node.id === draft.id), isCloudflare);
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
            {field('name', '节点名称', 'text', { required: true, maxLength: 120 })}
            <label>
              平台
              <select
                className="ms-select"
                value={draft.provider}
                onChange={event => changeProvider(event.target.value)}
              >
                {nodeProviders.map(provider => (
                  <option key={provider} value={provider}>{providerLabels[provider]}</option>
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
            {field('vram_gb', '显存 GB', 'number', { max: isCloudflare ? 10000 : 2048 })}
            {field('cost_per_hour', '每小时成本', 'number', { max: isCloudflare ? 10000 : 1000000 })}
            {field('max_concurrency', '最大并发', 'number', { min: 1, max: 8, step: 1, required: true })}
            <div role="group" aria-label="节点能力">
              <span>节点能力</span>
              <div className="ms-row">
                {Object.entries(tasks).map(([key, label]) => (
                  <label key={key} className="ms-row">
                    <input type="checkbox" checked={draft.capabilities.includes(key)} onChange={event => {
                      const capabilities = event.target.checked
                        ? [...draft.capabilities, key]
                        : draft.capabilities.filter(item => item !== key);
                      setDraft({ ...draft, capabilities });
                    }} />
                    {label}
                  </label>
                ))}
              </div>
            </div>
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
                    value={draft.deploy_profile || ''}
                    onChange={event => {
                      const profile = event.target.value;
                      setDraft({ ...draft, deploy_profile: profile, capabilities: profileTasks[profile] });
                    }}
                  >
                    {!draft.deploy_profile && <option value="" disabled>沿用服务端默认角色</option>}
                    <option value="hybrid">全能混合（生图 + 视频 + LLM）</option>
                    <option value="llm-only" disabled={isCloudflare}>
                      {isCloudflare ? '纯大模型（仅 Python 托管）' : '纯大模型（跳过 ComfyUI）'}
                    </option>
                    <option value="image-lite">轻量生图（按需下载工作流）</option>
                    <option value="video">视频精修（优先高显存卡）</option>
                  </select>
                </label>
                {field('min_vram_gb', '最低显存 GB', 'number', { max: isCloudflare ? 2048 : 160 })}
                {field('model_dataset', '模型数据集', 'text', {
                  placeholder: 'huggingface 或 owner/name', maxLength: 160,
                })}
              </div>
              {isCloudflare && draft.deploy_profile === 'video' && <p className="ms-hint">视频精修模式按工作流下载模型，忽略指定的数据集。</p>}
              {unsupportedProfile(draft, isCloudflare) && <p className="ms-alert warn">请选择 Cloudflare 支持的部署角色。</p>}
              {!isCloudflare && draft.deploy_profile === 'llm-only' && <p className="ms-hint">纯大模型启动需要服务端已设置 KOMA_COLAB_LLM_CONFIG。</p>}
              <div className="ms-row">
                {toggle('high_ram', 'High-RAM')}
                {toggle('auto_queue', '自动排队')}
                {toggle('dual_port', '双端口引擎')}
              </div>
              {!accounts.length && <p className="ms-hint">请先在 Colab 账户配置中完成 Google 授权。</p>}
              <p className="ms-hint">每个节点独立记录账户、分配请求与运行时所有权。释放后持续等待官方确认。</p>
            </>
          ) : isCloudflare && usesPlatformRuntime(draft.provider) ? (
            <p className="ms-hint">使用 {providerLabels[draft.provider]} 平台运行时</p>
          ) : (
            <div className="ms-media-fields">
              {field('url', 'API 地址', 'url', {
                required: draft.enabled && !usesPlatformRuntime(draft.provider),
                placeholder: usesPlatformRuntime(draft.provider) ? '留空使用当前主引擎' : isCloudflare ? '公网 HTTPS 地址' : 'HTTP 或 HTTPS 地址',
              })}
              {field('api_key', '网关 API Key（留空保留原密钥，勿手动编造）', 'password', { autoComplete: 'new-password', disabled: !draft.url?.trim() })}
            </div>
          )}
          {toggle('enabled', '启用节点')}
          <div className="ms-row">
            <button type="submit" className="ms-btn ms-btn-primary" disabled={busy || unsupportedProfile(draft, isCloudflare)}><Save size={15} /> 保存节点</button>
            <button type="button" className="ms-btn" disabled={busy} onClick={() => setDraft(null)}>取消</button>
          </div>
        </form>
      )}

      <details className="ms-card ms-fold" open={!notebookProvider}>
        <summary>路由预检</summary>
        <RoutePreview isCloudflare={isCloudflare} busy={busy} run={run} />
      </details>
    </div>
  );
}
