import React, { useEffect, useMemo, useState } from 'react';
import {
  Cloud,
  X,
  Check,
  AlertCircle,
  Eye,
  EyeOff,
  RefreshCw,
  Link2,
  Shield,
  Loader2,
} from 'lucide-react';
import { StudioApi } from '../api.js';
import { formatShareLink } from '../galleryUtils.js';

const DEFAULT_CLOUD_CONFIG = {
  configured: false,
  enabled: false,
  provider: 'jsimages',
  endpoint: '',
  username: '',
  has_password: false,
  auto_sync: false,
  delete_remote_on_delete: false,
  link_format: 'url',
};

const LINK_FORMATS = [
  { id: 'url', label: '纯 URL' },
  { id: 'markdown', label: 'Markdown' },
  { id: 'bbcode', label: 'BBCode' },
];

export default function CloudGalleryModal({
  open,
  config,
  onClose,
  onSaved,
  onToast,
}) {
  const [enabled, setEnabled] = useState(false);
  const [provider, setProvider] = useState('jsimages');
  const [endpoint, setEndpoint] = useState('');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [hasPassword, setHasPassword] = useState(false);
  const [showPassword, setShowPassword] = useState(false);
  const [autoSync, setAutoSync] = useState(false);
  const [deleteRemoteOnDelete, setDeleteRemoteOnDelete] = useState(false);
  const [linkFormat, setLinkFormat] = useState('url');

  const [testing, setTesting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [testResult, setTestResult] = useState(null);
  const [error, setError] = useState('');

  const hydrateForm = (src) => {
    const c = { ...DEFAULT_CLOUD_CONFIG, ...(src || {}) };
    setEnabled(Boolean(c.enabled));
    setProvider(c.provider || 'jsimages');
    setEndpoint(c.endpoint || '');
    setUsername(c.username || '');
    setPassword('');
    setHasPassword(Boolean(c.has_password));
    setShowPassword(false);
    setAutoSync(Boolean(c.auto_sync));
    setDeleteRemoteOnDelete(Boolean(c.delete_remote_on_delete));
    setLinkFormat(c.link_format || 'url');
    setTestResult(null);
    setError('');
  };

  useEffect(() => {
    if (!open) return;
    hydrateForm(config);
    let cancelled = false;
    StudioApi.getCloudGalleryConfig()
      .then((fresh) => {
        if (!cancelled && fresh) hydrateForm(fresh);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [open, config]);

  useEffect(() => {
    if (!open) return undefined;
    const onKeyDown = (e) => {
      if (e.key === 'Escape' && !saving) onClose?.();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, saving, onClose]);

  const sampleShare = useMemo(() => {
    const base = endpoint.trim().replace(/\/+$/, '') || 'https://img.example.com';
    return formatShareLink(`${base}/file/koma_sample.png`, linkFormat, 'Koma 作品');
  }, [endpoint, linkFormat]);

  if (!open) return null;

  const buildPayload = () => {
    const payload = {
      enabled: Boolean(enabled),
      provider: provider || 'jsimages',
      endpoint: endpoint.trim().replace(/\/+$/, ''),
      username: username.trim(),
      auto_sync: Boolean(autoSync),
      delete_remote_on_delete: Boolean(deleteRemoteOnDelete),
      link_format: linkFormat || 'url',
    };
    if (password) payload.password = password;
    return payload;
  };

  const handleTest = async () => {
    setError('');
    const payload = buildPayload();
    if (!payload.endpoint) {
      setError('请先填写图床 Endpoint URL（例如 https://img.example.com）');
      return;
    }
    if (!/^https?:\/\//i.test(payload.endpoint)) {
      setError('Endpoint URL 必须以 https:// 或 http:// 开头');
      return;
    }
    setTesting(true);
    setTestResult(null);
    try {
      const res = await StudioApi.testCloudGallery(payload);
      setTestResult({
        ok: Boolean(res?.ok),
        status: res?.status,
        message: res?.message || (res?.ok ? '连接正常，凭据验证通过' : '连接测试未通过'),
      });
    } catch (err) {
      setTestResult({
        ok: false,
        status: err?.status,
        message: err?.message || '无法连接到云图床',
      });
    } finally {
      setTesting(false);
    }
  };

  const handleSave = async (e) => {
    e.preventDefault();
    setError('');
    const payload = buildPayload();
    if (payload.enabled && !payload.endpoint) {
      setError('启用云端图库前请填写 Endpoint URL');
      return;
    }
    if (payload.endpoint && !/^https?:\/\//i.test(payload.endpoint)) {
      setError('Endpoint URL 必须以 https:// 或 http:// 开头');
      return;
    }
    setSaving(true);
    try {
      const saved = await StudioApi.saveCloudGalleryConfig(payload);
      const merged = {
        ...DEFAULT_CLOUD_CONFIG,
        ...payload,
        ...(saved && typeof saved === 'object' ? saved : {}),
        has_password: Boolean(saved?.has_password ?? (hasPassword || Boolean(password))),
      };
      setHasPassword(merged.has_password);
      setPassword('');
      onSaved?.(merged);
      onToast?.('云端图库配置已保存', 'good');
      onClose?.();
    } catch (err) {
      setError(err?.message || '保存失败');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      className="ms-modal-backdrop ms-glass-backdrop"
      style={{ zIndex: 100 }}
      role="dialog"
      aria-modal="true"
      aria-label="云端图库配置"
      onClick={() => {
        if (!saving) onClose?.();
      }}
    >
      <div
        className="ms-modal ms-glass-sheet"
        style={{ width: 'min(640px, 100%)' }}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="ms-modal-head">
          <h2>
            <Cloud size={18} style={{ color: 'var(--ms-accent)' }} />
            <span>云端图库（0-RTT / JSimages · R2）</span>
            <span className={`ms-tag ${enabled ? 'good' : ''}`}>
              <span className={`ms-cloud-dot ${enabled ? 'on' : ''}`} />
              {enabled ? '已启用' : '未启用'}
            </span>
          </h2>
          <button
            type="button"
            className="ms-btn ms-btn-ghost ms-btn-sm"
            onClick={onClose}
            disabled={saving}
            aria-label="关闭"
          >
            <X size={16} />
          </button>
        </div>

        <form onSubmit={handleSave} style={{ display: 'flex', flexDirection: 'column', minHeight: 0, flex: 1 }}>
          <div className="ms-modal-body ms-stack">
            {/* Master Enable Switch */}
            <label className="ms-switch-row">
              <div className="ms-switch-copy">
                <strong>启用外置云图库同步</strong>
                <span>将生成的无损作品推送至个人 Cloudflare R2 / 0-RTT/JSimages 图床并生成外链。</span>
              </div>
              <input
                type="checkbox"
                className="ms-switch"
                checked={enabled}
                onChange={(e) => setEnabled(e.target.checked)}
              />
            </label>

            {/* Provider + Endpoint */}
            <div className="ms-grid-2">
              <div>
                <label className="ms-label" htmlFor="cloud-provider">图床协议类型</label>
                <select
                  id="cloud-provider"
                  className="ms-select"
                  value={provider}
                  onChange={(e) => setProvider(e.target.value)}
                >
                  <option value="jsimages">0-RTT/JSimages (Cloudflare R2)</option>
                  <option value="custom">自定义兼容 R2 图床</option>
                  {provider && provider !== 'jsimages' && provider !== 'custom' && (
                    <option value={provider}>{provider}</option>
                  )}
                </select>
              </div>
              <div>
                <label className="ms-label" htmlFor="cloud-endpoint">Endpoint URL</label>
                <input
                  id="cloud-endpoint"
                  className="ms-input ms-mono"
                  type="url"
                  value={endpoint}
                  onChange={(e) => setEndpoint(e.target.value)}
                  placeholder="https://img.example.com"
                />
              </div>
            </div>

            {/* Basic Auth Credentials */}
            <div className="ms-card" style={{ padding: 14, boxShadow: 'none', background: 'var(--ms-surface-2)' }}>
              <div className="ms-row" style={{ marginBottom: 10, justifyContent: 'space-between' }}>
                <span className="ms-row" style={{ fontSize: '0.82rem', fontWeight: 650, color: 'var(--ms-ink-2)' }}>
                  <Shield size={14} /> Basic Auth 认证凭据
                </span>
                {hasPassword && (
                  <span className="ms-tag good">已保存密码</span>
                )}
              </div>
              <div className="ms-grid-2">
                <div>
                  <label className="ms-label" htmlFor="cloud-user">用户名</label>
                  <input
                    id="cloud-user"
                    className="ms-input ms-mono"
                    autoComplete="username"
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                    placeholder="admin"
                  />
                </div>
                <div>
                  <label className="ms-label" htmlFor="cloud-pass">密码</label>
                  <div className="ms-input-wrap">
                    <input
                      id="cloud-pass"
                      className="ms-input ms-mono"
                      type={showPassword ? 'text' : 'password'}
                      autoComplete="new-password"
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      placeholder={hasPassword ? '已保存密码（留空保持不变）' : '输入访问密码'}
                      style={{ paddingRight: 36 }}
                    />
                    <button
                      type="button"
                      className="ms-input-eye"
                      onClick={() => setShowPassword((v) => !v)}
                      title={showPassword ? '隐藏密码' : '显示密码'}
                      aria-label={showPassword ? '隐藏密码' : '显示密码'}
                    >
                      {showPassword ? <EyeOff size={15} /> : <Eye size={15} />}
                    </button>
                  </div>
                </div>
              </div>
            </div>

            {/* Behavior Toggles */}
            <div className="ms-stack" style={{ gap: 8 }}>
              <label className="ms-switch-row">
                <div className="ms-switch-copy">
                  <strong>生图完成自动推送到云端图库</strong>
                  <span>开启后，每张新生成并入库的作品将在后台自动上传至云端 R2。</span>
                </div>
                <input
                  type="checkbox"
                  className="ms-switch"
                  checked={autoSync}
                  onChange={(e) => setAutoSync(e.target.checked)}
                />
              </label>

              <label className="ms-switch-row">
                <div className="ms-switch-copy">
                  <strong>删除作品时同步清理云端 R2</strong>
                  <span>在删除确认弹窗中默认勾选同时清理远端副本，避免孤儿文件占用空间。</span>
                </div>
                <input
                  type="checkbox"
                  className="ms-switch"
                  checked={deleteRemoteOnDelete}
                  onChange={(e) => setDeleteRemoteOnDelete(e.target.checked)}
                />
              </label>
            </div>

            {/* Default Share Link Format */}
            <div>
              <label className="ms-label">
                <span className="ms-row" style={{ gap: 5 }}>
                  <Link2 size={13} /> 默认一键复制外链格式
                </span>
              </label>
              <div className="ms-row">
                {LINK_FORMATS.map((fmt) => (
                  <button
                    key={fmt.id}
                    type="button"
                    className={`ms-chip ${linkFormat === fmt.id ? 'active' : ''}`}
                    onClick={() => setLinkFormat(fmt.id)}
                  >
                    {fmt.label}
                  </button>
                ))}
              </div>
              <div className="ms-share-preview ms-mono" title={sampleShare}>
                {sampleShare}
              </div>
            </div>

            {/* Connectivity Test Feedback & Validation Errors */}
            {error && (
              <div className="ms-alert error">
                <span className="ms-row" style={{ gap: 6 }}>
                  <AlertCircle size={15} /> {error}
                </span>
              </div>
            )}

            {testResult && (
              <div className={`ms-alert ${testResult.ok ? 'good' : 'error'}`}>
                <span className="ms-row" style={{ gap: 6 }}>
                  {testResult.ok ? <Check size={15} /> : <AlertCircle size={15} />}
                  <span>
                    {testResult.ok ? '连通性测试成功' : '连通性测试失败'}
                    {testResult.status ? ` (HTTP ${testResult.status})` : ''}
                    {testResult.message ? `：${testResult.message}` : ''}
                  </span>
                </span>
              </div>
            )}
          </div>

          <div className="ms-modal-foot">
            <button
              type="button"
              className="ms-btn"
              onClick={handleTest}
              disabled={testing || saving}
            >
              {testing ? <Loader2 size={14} className="ms-spin" /> : <RefreshCw size={14} />}
              测试连通性
            </button>
            <div className="ms-row">
              <button type="button" className="ms-btn ms-btn-ghost" onClick={onClose} disabled={saving}>
                取消
              </button>
              <button type="submit" className="ms-btn ms-btn-primary" disabled={saving}>
                {saving ? <Loader2 size={14} className="ms-spin" /> : <Check size={14} />}
                保存配置
              </button>
            </div>
          </div>
        </form>
      </div>
    </div>
  );
}
