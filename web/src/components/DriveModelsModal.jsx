import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Cloud, Copy, Download, ExternalLink, KeyRound, Link2, RefreshCw, Search, X,
} from 'lucide-react';
import { StudioApi } from '../api.js';

function formatBytes(bytes) {
  if (bytes == null || !Number.isFinite(Number(bytes))) return '—';
  const b = Number(bytes);
  if (b >= 1024 ** 3) return (b / 1024 ** 3).toFixed(2) + ' GB';
  if (b >= 1024 ** 2) return (b / 1024 ** 2).toFixed(1) + ' MB';
  if (b >= 1024) return (b / 1024).toFixed(1) + ' KB';
  return `${b} B`;
}

function formatDate(iso) {
  if (!iso) return '';
  try {
    return new Date(iso).toLocaleDateString('zh-CN');
  } catch {
    return '';
  }
}

const TARGET_OPTIONS = {
  lora: [
    { id: 'loras', label: 'loras（默认）' },
    { id: 'checkpoints', label: 'checkpoints' },
    { id: 'diffusion_models', label: 'diffusion_models' },
    { id: 'vae', label: 'vae' },
    { id: 'text_encoders', label: 'text_encoders' },
  ],
  gguf: [
    { id: 'diffusion_models', label: 'diffusion_models（默认）' },
    { id: 'llm', label: 'llm（大模型缓存）' },
    { id: 'unet', label: 'unet' },
    { id: 'text_encoders', label: 'text_encoders' },
  ],
};

function classifyName(name) {
  const lower = String(name || '').trim().toLowerCase();
  if (lower.endsWith('.safetensors')) return { category: 'lora', label: 'LoRA', defaultDir: 'loras' };
  if (lower.endsWith('.gguf')) return { category: 'gguf', label: '模型（GGUF）', defaultDir: 'diffusion_models' };
  return null;
}

export default function DriveModelsModal({
  open,
  nodes: initialNodes = [],
  onClose,
  onDispatched,
  onToast,
}) {
  const [authorized, setAuthorized] = useState(true);
  const [needsReauth, setNeedsReauth] = useState(false);
  const [accounts, setAccounts] = useState([]);
  const [accountId, setAccountId] = useState('');
  const [items, setItems] = useState([]);
  const [summary, setSummary] = useState({ total: 0, lora: 0, gguf: 0 });
  const [category, setCategory] = useState('all');
  const [query, setQuery] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  // Target node & per-row target dir overrides
  const [nodes, setNodes] = useState(initialNodes);
  const [selectedNodeId, setSelectedNodeId] = useState('');
  const [dirMap, setDirMap] = useState({});
  const [dispatchingId, setDispatchingId] = useState('');

  // Quick Google Drive shared link dispatch (works without restricted drive.readonly scope)
  const [linkUrl, setLinkUrl] = useState('');
  const [linkFilename, setLinkFilename] = useState('');
  const [linkTargetDir, setLinkTargetDir] = useState('loras');
  const [linkBusy, setLinkBusy] = useState(false);

  // Inline OAuth2 PKCE flow (reusing Colab OAuth credentials)
  const [showAuthBox, setShowAuthBox] = useState(false);
  const [oauthFlow, setOauthFlow] = useState(null);
  const [oauthCode, setOauthCode] = useState('');
  const [oauthLabel, setOauthLabel] = useState('');
  const [customClientJson, setCustomClientJson] = useState('');
  const [driveReadonly, setDriveReadonly] = useState(false);
  const [oauthBusy, setOauthBusy] = useState(false);

  const loadModels = useCallback(async (opts = {}) => {
    setLoading(true);
    setError('');
    setNeedsReauth(false);
    try {
      const res = await StudioApi.listDriveModels({
        account_id: opts.accountId !== undefined ? opts.accountId : accountId,
        q: opts.query !== undefined ? opts.query : query,
      });
      setAuthorized(res?.authorized !== false);
      if (Array.isArray(res?.accounts)) setAccounts(res.accounts);
      if (res?.account_id) setAccountId(res.account_id);
      setItems(Array.isArray(res?.items) ? res.items : []);
      setSummary(res?.summary || { total: 0, lora: 0, gguf: 0 });
      if (res?.authorized === false) setShowAuthBox(true);
    } catch (err) {
      setError(err.message || '读取 Google Drive 模型列表失败');
      if (err.status === 401 || err.status === 403) {
        setNeedsReauth(true);
        setShowAuthBox(true);
      }
    } finally {
      setLoading(false);
    }
  }, [accountId, query]);

  useEffect(() => {
    if (!open) return;
    setError('');
    setShowAuthBox(false);
    setOauthFlow(null);
    setOauthCode('');
    void loadModels({ query: '' });
    if (initialNodes.length > 0) {
      setNodes(initialNodes);
    } else {
      StudioApi.probeNodes(false)
        .then(res => {
          const list = [];
          if (res?.primary) list.push(res.primary);
          if (Array.isArray(res?.nodes)) list.push(...res.nodes);
          setNodes(list);
        })
        .catch(() => {});
    }
  }, [open, initialNodes]);

  const onlineNodes = useMemo(() => nodes.filter(n => n?.health?.online), [nodes]);

  useEffect(() => {
    if (!open) return;
    if (selectedNodeId && nodes.some(n => n.id === selectedNodeId)) return;
    const preferred = onlineNodes[0] || nodes[0];
    if (preferred) setSelectedNodeId(preferred.id);
  }, [open, nodes, onlineNodes, selectedNodeId]);

  const filteredItems = useMemo(() => {
    const q = query.trim().toLowerCase();
    return items.filter(item => {
      if (category !== 'all' && item.category !== category) return false;
      if (q && !String(item.name || '').toLowerCase().includes(q)) return false;
      return true;
    });
  }, [items, category, query]);

  if (!open) return null;

  const handleStartOAuth = async () => {
    setOauthBusy(true);
    setError('');
    try {
      const payload = {};
      if (customClientJson.trim()) {
        payload.client_config = customClientJson.trim();
        if (driveReadonly) payload.drive_readonly = true;
      }
      const res = await StudioApi.startColabOAuth(payload);
      setOauthFlow(res);
      setOauthCode('');
      onToast?.('Google 授权链接已生成，请在浏览器完成授权', 'good');
    } catch (err) {
      setError(err.message || '生成 Google 授权链接失败');
    } finally {
      setOauthBusy(false);
    }
  };

  const handleExchangeOAuth = async () => {
    if (!oauthFlow?.flow_id || !oauthCode.trim()) {
      setError('请先生成授权链接并粘贴 Google 页面显示的授权码');
      return;
    }
    setOauthBusy(true);
    setError('');
    try {
      const res = await StudioApi.exchangeColabOAuth({
        flow_id: oauthFlow.flow_id,
        code: oauthCode.trim(),
        label: oauthLabel.trim() || undefined,
        save: true,
      });
      setOauthFlow(null);
      setOauthCode('');
      setOauthLabel('');
      setShowAuthBox(false);
      setNeedsReauth(false);
      const nextId = res?.account?.id || '';
      if (nextId) setAccountId(nextId);
      onToast?.('Google OAuth 授权成功并已保存', 'good');
      await loadModels({ accountId: nextId, query: '' });
    } catch (err) {
      setError(err.message || '授权码换取令牌失败');
    } finally {
      setOauthBusy(false);
    }
  };

  const handleDispatch = async (item) => {
    const targetNode = nodes.find(n => n.id === selectedNodeId);
    if (!targetNode) {
      setError('请先选择目标算力节点');
      return;
    }
    setDispatchingId(item.id);
    setError('');
    try {
      const targetDir = dirMap[item.id] || item.default_target_dir || (item.category === 'lora' ? 'loras' : 'diffusion_models');
      await StudioApi.dispatchDriveModel({
        file_id: item.id,
        filename: item.name,
        target_dir: targetDir,
        node_id: targetNode.is_primary ? 'primary' : targetNode.id,
        account_id: accountId || undefined,
      });
      onToast?.(`已将「${item.name}」下发至节点「${targetNode.name}」后台下载`, 'good');
      onDispatched?.(targetNode);
    } catch (err) {
      setError(err.message || '下发云盘模型失败');
    } finally {
      setDispatchingId('');
    }
  };

  const handleDispatchLink = async (e) => {
    e.preventDefault();
    const targetNode = nodes.find(n => n.id === selectedNodeId);
    if (!targetNode) {
      setError('请先选择目标算力节点');
      return;
    }
    const info = classifyName(linkFilename);
    if (!info) {
      setError('文件名需以 .safetensors（LoRA）或 .gguf（模型）结尾');
      return;
    }
    setLinkBusy(true);
    setError('');
    try {
      await StudioApi.dispatchDriveModel({
        mode: 'public_link',
        file_id: linkUrl.trim(),
        filename: linkFilename.trim(),
        target_dir: linkTargetDir || info.defaultDir,
        node_id: targetNode.is_primary ? 'primary' : targetNode.id,
      });
      setLinkUrl('');
      setLinkFilename('');
      onToast?.(`已从 Google Drive 链接下发至「${targetNode.name}」后台下载`, 'good');
      onDispatched?.(targetNode);
    } catch (err) {
      setError(err.message || '链接下发失败');
    } finally {
      setLinkBusy(false);
    }
  };

  const linkClass = classifyName(linkFilename);

  return (
    <div
      className="ms-modal-backdrop ms-glass-backdrop"
      style={{ zIndex: 105 }}
      role="dialog"
      aria-modal="true"
      aria-label="Google Drive 模型库"
      onClick={onClose}
    >
      <div
        className="ms-modal ms-glass-sheet"
        style={{ width: 'min(780px, 100%)', maxHeight: '90vh', overflowY: 'auto' }}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="ms-modal-head">
          <h2>
            <Cloud size={18} style={{ color: 'var(--ms-accent)' }} />
            <span>Google Drive 模型库（复用 Colab OAuth）</span>
          </h2>
          <button type="button" className="ms-btn ms-btn-ghost ms-btn-sm" onClick={onClose} aria-label="关闭">
            <X size={16} />
          </button>
        </div>

        <div className="ms-modal-body ms-stack" style={{ gap: 12 }}>
          <div className="ms-row" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
            <div className="ms-row" style={{ gap: 8, flexWrap: 'wrap' }}>
              {accounts.length > 0 && (
                <select
                  className="ms-select"
                  style={{ width: 'auto', minWidth: 180 }}
                  value={accountId}
                  onChange={(e) => {
                    const next = e.target.value;
                    setAccountId(next);
                    void loadModels({ accountId: next });
                  }}
                >
                  {accounts.map(acc => (
                    <option key={acc.id} value={acc.id}>
                      {acc.label || acc.email || acc.id}{acc.active ? '（当前）' : ''}
                    </option>
                  ))}
                </select>
              )}
              <button type="button" className="ms-btn ms-btn-sm" onClick={() => setShowAuthBox(v => !v)}>
                <KeyRound size={13} /> {authorized && !needsReauth ? '重新授权 / 新增账号' : '网页授权 Google 账号'}
              </button>
            </div>
            <button type="button" className="ms-btn ms-btn-sm" disabled={loading} onClick={() => void loadModels({})}>
              <RefreshCw size={13} className={loading ? 'ms-spin' : ''} /> {loading ? '检索中…' : '刷新云盘'}
            </button>
          </div>

          {error && <div className="ms-alert bad" role="alert">{error}</div>}

          {/* Inline OAuth2 PKCE Box (reuses colab-credentials.json system) */}
          {showAuthBox && (
            <div
              className="ms-stack"
              style={{
                gap: 9,
                padding: 12,
                borderRadius: 10,
                border: '1px solid var(--ms-border)',
                background: 'var(--ms-surface-2)',
              }}
            >
              <strong style={{ fontSize: '0.86rem' }}>
                <KeyRound size={14} style={{ verticalAlign: -2, marginRight: 5 }} />
                网页端一键授权 Google / Colab（复用 colab-credentials.json）
              </strong>
              <p className="ms-hint" style={{ margin: 0 }}>
                默认使用官方已审核的 Colab OAuth 权限（含 <code className="ms-mono">drive.file</code>，不会被 Google 拦截）。若需扫描整个个人云盘的所有历史文件，请在下方高级选项粘贴自建 Google Cloud OAuth Client JSON 并勾选全盘只读，或直接使用下方的「分享链接直下」。
              </p>

              <details>
                <summary className="ms-hint" style={{ cursor: 'pointer' }}>
                  高级：使用自建 Google Cloud OAuth Client 开启全盘 drive.readonly 检索（选填）
                </summary>
                <div className="ms-stack" style={{ gap: 8, marginTop: 8 }}>
                  <textarea
                    className="ms-textarea ms-mono"
                    rows={2}
                    value={customClientJson}
                    onChange={(e) => setCustomClientJson(e.target.value)}
                    placeholder='粘贴自建桌面端 OAuth Client JSON（{"installed":{"client_id":"...","client_secret":"..."}}）'
                  />
                  <label className="ms-row" style={{ fontSize: '0.82rem', cursor: 'pointer' }}>
                    <input
                      type="checkbox"
                      checked={driveReadonly}
                      disabled={!customClientJson.trim()}
                      onChange={(e) => setDriveReadonly(e.target.checked)}
                    />
                    <span>附加 <code className="ms-mono">drive.readonly</code> 全盘只读权限（仅自建 OAuth Client 测试模式支持）</span>
                  </label>
                </div>
              </details>

              <div className="ms-row" style={{ flexWrap: 'wrap', gap: 8 }}>
                <button type="button" className="ms-btn ms-btn-primary ms-btn-sm" disabled={oauthBusy} onClick={() => void handleStartOAuth()}>
                  {oauthBusy && !oauthFlow ? '生成中…' : '1. 生成 Google 授权链接'}
                </button>
                {oauthFlow?.auth_url && (
                  <>
                    <a href={oauthFlow.auth_url} target="_blank" rel="noreferrer" className="ms-btn ms-btn-sm">
                      打开 Google 授权页 <ExternalLink size={12} />
                    </a>
                    <button
                      type="button"
                      className="ms-btn ms-btn-ghost ms-btn-sm"
                      onClick={() => {
                        navigator.clipboard?.writeText(oauthFlow.auth_url);
                        onToast?.('已复制授权链接');
                      }}
                    >
                      <Copy size={12} /> 复制链接
                    </button>
                  </>
                )}
              </div>
              {oauthFlow && (
                <div className="ms-row" style={{ flexWrap: 'wrap', gap: 8 }}>
                  <input
                    className="ms-input ms-mono"
                    style={{ flex: '2 1 240px' }}
                    value={oauthCode}
                    onChange={(e) => setOauthCode(e.target.value)}
                    placeholder="2. 粘贴 Google 页面返回的授权码（或完整回调 URL）"
                  />
                  <input
                    className="ms-input"
                    style={{ flex: '1 1 130px' }}
                    value={oauthLabel}
                    onChange={(e) => setOauthLabel(e.target.value)}
                    placeholder="账号备注（可选）"
                  />
                  <button
                    type="button"
                    className="ms-btn ms-btn-primary ms-btn-sm"
                    disabled={oauthBusy || !oauthCode.trim()}
                    onClick={() => void handleExchangeOAuth()}
                  >
                    {oauthBusy ? '绑定中…' : '完成授权'}
                  </button>
                </div>
              )}
            </div>
          )}

          {/* Target Node Picker for One-Click Dispatch */}
          <div className="ms-row" style={{ gap: 8, flexWrap: 'wrap', padding: '8px 10px', borderRadius: 8, background: 'var(--ms-bg-subtle)', border: '1px solid var(--ms-border)' }}>
            <span className="ms-hint" style={{ margin: 0 }}>下发目标节点：</span>
            <select
              className="ms-select"
              style={{ width: 'auto', minWidth: 220, flex: '1 1 200px' }}
              value={selectedNodeId}
              onChange={(e) => setSelectedNodeId(e.target.value)}
            >
              {nodes.length === 0 && <option value="">暂无可用节点</option>}
              {nodes.map(n => (
                <option key={n.id} value={n.id}>
                  {n.name} {n.health?.online ? '（在线）' : '（离线）'}
                </option>
              ))}
            </select>
            <span className="ms-hint" style={{ margin: 0 }}>
              规则：<code className="ms-mono">.safetensors</code> → LoRA，<code className="ms-mono">.gguf</code> → 模型（GGUF）
            </span>
          </div>

          {/* Direct Google Drive Share Link Dispatch */}
          <form
            className="ms-stack"
            style={{ gap: 8, padding: 11, borderRadius: 10, border: '1px solid var(--ms-border)', background: 'var(--ms-surface-2)' }}
            onSubmit={handleDispatchLink}
          >
            <strong style={{ fontSize: '0.84rem', display: 'flex', alignItems: 'center', gap: 6 }}>
              <Link2 size={14} /> Google Drive 分享链接 / 文件 ID 直下（免额外全盘权限）
            </strong>
            <div className="ms-row" style={{ flexWrap: 'wrap', gap: 6 }}>
              <input
                className="ms-input ms-mono"
                style={{ flex: '2 1 220px' }}
                required
                value={linkUrl}
                onChange={(e) => setLinkUrl(e.target.value)}
                placeholder="粘贴 https://drive.google.com/file/d/.../view 或文件 ID"
              />
              <input
                className="ms-input ms-mono"
                style={{ flex: '1.2 1 160px' }}
                required
                value={linkFilename}
                onChange={(e) => {
                  const val = e.target.value;
                  setLinkFilename(val);
                  const cls = classifyName(val);
                  if (cls) setLinkTargetDir(cls.defaultDir);
                }}
                placeholder="文件名（.safetensors / .gguf）"
              />
              <select
                className="ms-select"
                style={{ width: 'auto' }}
                value={linkTargetDir}
                onChange={(e) => setLinkTargetDir(e.target.value)}
              >
                {(linkClass ? TARGET_OPTIONS[linkClass.category] : [...TARGET_OPTIONS.lora, ...TARGET_OPTIONS.gguf]).map(opt => (
                  <option key={opt.id} value={opt.id}>{opt.label}</option>
                ))}
              </select>
              <button type="submit" className="ms-btn ms-btn-primary ms-btn-sm" disabled={linkBusy || !selectedNodeId}>
                <Download size={13} /> {linkBusy ? '下发中…' : '下发到节点'}
              </button>
            </div>
          </form>

          {/* Filter & Search Bar */}
          <div className="ms-row" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
            <div className="ms-probe-filters" role="tablist" aria-label="按模型类型筛选">
              {[
                { id: 'all', label: '全部', count: summary.total },
                { id: 'lora', label: 'LoRA (.safetensors)', count: summary.lora },
                { id: 'gguf', label: '模型（GGUF）(.gguf)', count: summary.gguf },
              ].map(tab => (
                <button
                  key={tab.id}
                  type="button"
                  role="tab"
                  aria-selected={category === tab.id}
                  className={`ms-probe-filter-btn ${category === tab.id ? 'active' : ''}`}
                  onClick={() => setCategory(tab.id)}
                >
                  {tab.label} <span className="ms-mono">{tab.count}</span>
                </button>
              ))}
            </div>

            <div className="ms-row" style={{ gap: 6, flex: '1 1 220px', justifyContent: 'flex-end' }}>
              <input
                className="ms-input"
                style={{ maxWidth: 220 }}
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => { if (e.key === 'Enter') void loadModels({ query }); }}
                placeholder="搜索云盘文件名…"
              />
              <button type="button" className="ms-btn ms-btn-sm" disabled={loading} onClick={() => void loadModels({ query })}>
                <Search size={13} /> 搜索
              </button>
            </div>
          </div>

          {/* Model File List */}
          <div className="ms-drive-list">
            {!authorized ? (
              <p className="ms-hint" style={{ textAlign: 'center', padding: 16 }}>
                尚未绑定 Google 账号，可直接使用上方「分享链接直下」，或点击「网页授权 Google 账号」完成绑定。
              </p>
            ) : filteredItems.length === 0 ? (
              <p className="ms-hint" style={{ textAlign: 'center', padding: 16 }}>
                {loading
                  ? '正在从 Google Drive 检索模型文件…'
                  : '当前 OAuth 授权范围下未检索到 .safetensors / .gguf 文件（可使用上方「分享链接直下」，或在授权高级选项中绑定自建 OAuth Client 开启全盘检索）。'}
              </p>
            ) : (
              filteredItems.map(item => {
                const options = TARGET_OPTIONS[item.category] || TARGET_OPTIONS.lora;
                const selectedDir = dirMap[item.id] || item.default_target_dir || options[0].id;
                const busy = dispatchingId === item.id;
                return (
                  <div key={item.id} className="ms-drive-row">
                    <div className="ms-drive-row-info">
                      <strong className="ms-mono">{item.name}</strong>
                      <div className="ms-row" style={{ gap: 6, flexWrap: 'wrap' }}>
                        <span className={`ms-probe-pill ${item.category === 'lora' ? 'accent' : 'good'}`}>
                          {item.category_label}
                        </span>
                        <span className="ms-hint ms-mono">{formatBytes(item.size)}</span>
                        {item.modified_time && <span className="ms-hint ms-mono">{formatDate(item.modified_time)}</span>}
                      </div>
                    </div>
                    <div className="ms-drive-row-actions">
                      <select
                        className="ms-select"
                        style={{ width: 'auto', fontSize: '0.78rem', padding: '4px 8px' }}
                        value={selectedDir}
                        onChange={(e) => setDirMap(prev => ({ ...prev, [item.id]: e.target.value }))}
                      >
                        {options.map(opt => <option key={opt.id} value={opt.id}>{opt.label}</option>)}
                      </select>
                      <button
                        type="button"
                        className="ms-btn ms-btn-primary ms-btn-sm"
                        disabled={busy || !selectedNodeId}
                        onClick={() => void handleDispatch(item)}
                      >
                        <Download size={13} /> {busy ? '下发中…' : '下发到节点'}
                      </button>
                    </div>
                  </div>
                );
              })
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
