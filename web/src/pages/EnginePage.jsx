import React, { useEffect, useState } from 'react';
import { Power, Cpu, ExternalLink, ShieldCheck, Copy, Sliders, Cloud } from 'lucide-react';
import { StudioApi } from '../api.js';

const PHASE_NAMES = {
  off: '已关机',
  checking: '正在核对平台状态',
  booting: '开机申请 GPU 中',
  deploying: '部署运行环境与模型',
  ready: '已就绪',
  stopping: '正在等待平台确认释放',
  error: '运行异常',
};

export default function EnginePage({
  status,
  powerData,
  edgeConfig,
  onPowerAction,
  onSavePolicy,
  onToast,
}) {
  const view = typeof window !== 'undefined' && window.KomaRuntimeStatus
    ? window.KomaRuntimeStatus.presentation(status || {}, edgeConfig || {})
    : {
        provider: status?.runtime_provider || edgeConfig?.currentProvider || 'kaggle',
        label: (status?.runtime_provider || edgeConfig?.currentProvider) === 'colab' ? 'Colab' : 'Kaggle',
        error: status?.last_error || '',
        showStopLink: false,
        stopLink: '',
        stopLabel: '',
        stopHint: '',
        powerSummary: '',
        policyHint: '',
      };

  const [policy, setPolicy] = useState({
    auto_start: true,
    idle_minutes: 30,
    startup_minutes: 25,
    max_runtime_minutes: 180,
  });
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (powerData?.settings) {
      setPolicy({
        auto_start: Boolean(powerData.settings.auto_start),
        idle_minutes: Number(powerData.settings.idle_minutes ?? 30),
        startup_minutes: Number(powerData.settings.startup_minutes ?? 25),
        max_runtime_minutes: Number(powerData.settings.max_runtime_minutes ?? 180),
      });
    }
  }, [powerData?.settings]);

  const baseHref = typeof document !== 'undefined' ? new URL('.', document.baseURI).href.replace(/\/$/, '') : '';
  const isCloudflare = edgeConfig?.deployment === 'cloudflare';
  const managed = status?.runtime_managed !== false;
  const phase = status?.phase || 'checking';
  const activity = powerData?.activity;
  const startup = powerData?.startup || {};

  const idleLabel = (typeof window !== 'undefined' && window.KomaRuntimeStatus?.powerBadge && powerData)
    ? window.KomaRuntimeStatus.powerBadge(powerData, edgeConfig)
    : (activity?.pending > 0
      ? `${activity.pending} 项任务运行中 · 暂停空闲计时`
      : activity?.ready
        ? policy.idle_minutes
          ? `空闲关机剩余 ${Math.max(0, Math.ceil((policy.idle_minutes * 60 - (activity.idle_seconds || 0)) / 60))} 分钟`
          : '空闲关机已关闭'
        : PHASE_NAMES[phase] || phase);
  const phaseBadgeText = view.queued && view.phaseLabel ? view.phaseLabel : (PHASE_NAMES[phase] || phase);

  const handleSave = async (e) => {
    e.preventDefault();
    setSaving(true);
    try {
      await onSavePolicy(policy);
      onToast?.('自动开关机策略已保存', 'good');
    } catch (err) {
      onToast?.(err.message, 'bad');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="ms-stack">
      <div className="ms-page-head">
        <div>
          <h1>GPU 引擎与电源策略</h1>
        </div>
        <div className="ms-row">
          {isCloudflare && (
            <>
              <a className="ms-btn ms-btn-sm" href="setup"><Sliders size={13} /> 配置引擎</a>
              <a className="ms-btn ms-btn-sm" href="cloudflare"><Cloud size={13} /> Cloudflare 状态</a>
            </>
          )}
          <a className="ms-btn ms-btn-sm" href="admin"><ShieldCheck size={13} /> 管理后台</a>
        </div>
      </div>

      <div className="ms-draw-grid">
        {/* Power Control Card */}
        <div className="ms-card ms-stack">
          <div className="ms-card-head">
            <h3><Cpu size={17} /> {view.label} 运行时状态</h3>
            <span className={`ms-tag ${phase === 'ready' ? 'good' : phase === 'error' ? 'bad' : 'warn'}`}>
              <span className={`ms-dot ${phase}`} style={{ width: 6, height: 6 }} />
              {phaseBadgeText}
            </span>
          </div>

          <p style={{ margin: 0, fontSize: '0.9rem', lineHeight: 1.5 }}>
            {status?.detail || view.phaseHint || view.powerSummary}
          </p>

          {view.error && <div className="ms-alert error">最近错误：{view.error}</div>}
          {view.showStopLink && (
            <div className="ms-alert warn">
              <span>{view.stopHint}</span>
              <a href={view.stopLink} target="_blank" rel="noreferrer" className="ms-btn ms-btn-sm">
                {view.stopLabel} <ExternalLink size={12} />
              </a>
            </div>
          )}

          <div className="ms-row">
            <button
              type="button"
              className="ms-btn ms-btn-primary"
              disabled={!managed || ['booting', 'deploying', 'ready'].includes(phase)}
              onClick={() => onPowerAction('on')}
            >
              <Power size={15} /> 启动 {view.label} GPU
            </button>
            <button
              type="button"
              className="ms-btn ms-btn-danger"
              disabled={!managed || phase === 'off'}
              onClick={() => onPowerAction('off')}
            >
              <Power size={15} /> 释放 GPU 关机
            </button>
          </div>

          {Number.isFinite(startup.mount_link_seconds) && (
            <div className="ms-alert info ms-mono" style={{ fontSize: '0.78rem' }}>
              挂载链接 {startup.mount_link_seconds.toFixed(2)}s
              {Number.isFinite(startup.sample_read_mib_s) ? ` · 实读 ${startup.sample_read_mib_s.toFixed(1)} MiB/s` : ''}
              {Number.isFinite(startup.service_ready_seconds) ? ` · 服务就绪 ${startup.service_ready_seconds.toFixed(1)}s` : ''}
            </div>
          )}

          {/* API Endpoints Info */}
          <div className="ms-stack" style={{ paddingTop: 10, borderTop: '1px solid var(--ms-border)', gap: 8 }}>
            <strong style={{ fontSize: '0.86rem' }}>第三方客户端接口（OpenAI & NovelAI 兼容）</strong>
            <div className="ms-row">
              <input className="ms-input ms-mono" readOnly value={`${baseHref}/v1`} style={{ flex: 1 }} />
              <button
                type="button"
                className="ms-btn ms-btn-sm"
                onClick={() => {
                  navigator.clipboard?.writeText(`${baseHref}/v1`);
                  onToast?.('已复制 OpenAI Base URL');
                }}
              >
                <Copy size={13} /> 复制 OpenAI
              </button>
            </div>
            <p className="ms-hint" style={{ margin: 0 }}>
              NovelAI 协议地址：<span className="ms-mono">{baseHref}</span>（携带 Bearer 密钥）
            </p>
          </div>
        </div>

        {/* Auto Power Policy Card */}
        <form className="ms-card ms-stack" onSubmit={handleSave}>
          <div className="ms-card-head">
            <h3>自动开关机策略</h3>
            <span className="ms-tag accent">{idleLabel}</span>
          </div>

          {!managed ? (
            <p className="ms-hint">当前为观察模式（observer），不控制远程运行时开关机。</p>
          ) : (
            <>
              <label className="ms-row" style={{ cursor: 'pointer', fontWeight: 600, fontSize: '0.88rem' }}>
                <input
                  type="checkbox"
                  checked={policy.auto_start}
                  onChange={(e) => setPolicy((prev) => ({ ...prev, auto_start: e.target.checked }))}
                />
                点击生成时自动开机
              </label>

              <div className="ms-grid-3">
                <div>
                  <label className="ms-label">空闲关机（分钟）</label>
                  <input
                    type="number"
                    min={0}
                    max={1440}
                    className="ms-input ms-mono"
                    value={policy.idle_minutes}
                    onChange={(e) => setPolicy((prev) => ({ ...prev, idle_minutes: Number(e.target.value) }))}
                  />
                </div>
                <div>
                  <label className="ms-label">启动超时（分钟）</label>
                  <input
                    type="number"
                    min={1}
                    max={720}
                    className="ms-input ms-mono"
                    value={policy.startup_minutes}
                    onChange={(e) => setPolicy((prev) => ({ ...prev, startup_minutes: Number(e.target.value) }))}
                  />
                </div>
                <div>
                  <label className="ms-label">总时长上限（分钟）</label>
                  <input
                    type="number"
                    min={1}
                    max={720}
                    className="ms-input ms-mono"
                    value={policy.max_runtime_minutes}
                    onChange={(e) => setPolicy((prev) => ({ ...prev, max_runtime_minutes: Number(e.target.value) }))}
                  />
                </div>
              </div>

              <p className="ms-hint">{view.policyHint || '0 表示关闭空闲关机；正在生成和排队的任务不计入空闲时间。'}</p>

              <div className="ms-row">
                <button type="submit" className="ms-btn ms-btn-primary" disabled={saving}>
                  {saving ? '保存中…' : '保存电源策略'}
                </button>
              </div>
            </>
          )}
        </form>
      </div>
    </div>
  );
}
