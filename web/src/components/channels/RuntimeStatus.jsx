import React from 'react';
import { Cpu, ExternalLink, Image, MessageSquare, Power, Terminal } from 'lucide-react';
import { providerLabels } from '../../notebookChannels.js';

const phases = {
  off: '已关机', checking: '检查中', booting: '开机中', deploying: '部署中',
  ready: '已就绪', stopping: '等待确认释放', error: '运行异常',
};

function KaggleQuota({ quota }) {
  const total = Number(quota?.total_time_allowed);
  if (!Number.isFinite(total)) return null;
  const used = Number(quota.time_used || 0);
  const reserved = Number(quota.time_reserved || 0);
  const remaining = Math.max(0, total - used - reserved);
  return (
    <div className="ms-channel-quota">
      <span>本周 GPU 额度</span>
      <progress aria-label="已用及预留 GPU 额度" max={total || 1} value={used + reserved} />
      <span>已用 {Math.round(used / 60)} 分钟</span>
      <span>预留 {Math.round(reserved / 60)} 分钟</span>
      <strong>剩余约 {(remaining / 3600).toFixed(1)} 小时</strong>
    </div>
  );
}

function RuntimeMetrics({ status, startup }) {
  const metrics = [
    status.gpu_accelerator || status.gpu_name,
    status.gpu_vram_gb != null && `显存 ${status.gpu_vram_gb} GB`,
    status.max_concurrency >= 2 && `${status.max_concurrency} 路并发`,
    status.phase === 'booting' && status.queue_attempt > 0 && `抢卡重试 ${status.queue_attempt} 次`,
    Number.isFinite(startup?.mount_link_seconds) && `挂载 ${startup.mount_link_seconds.toFixed(2)} s`,
    Number.isFinite(startup?.sample_read_mib_s) && `实读 ${startup.sample_read_mib_s.toFixed(1)} MiB/s`,
    Number.isFinite(startup?.service_ready_seconds) && `就绪 ${startup.service_ready_seconds.toFixed(1)} s`,
  ].filter(Boolean);
  if (!metrics.length) return null;
  return <div className="ms-channel-metrics ms-mono">{metrics.map(metric => <span key={metric}>{metric}</span>)}</div>;
}

export default function RuntimeStatus({
  status, view, provider, direct, managed, canStart, isCloudflare, startup, busy, onPowerAction, onCreate,
}) {
  const phase = status.phase || 'checking';
  const ready = phase === 'ready';
  const phaseLabel = view.queued && view.phaseLabel ? view.phaseLabel : phases[phase] || phase;
  const label = providerLabels[provider] || view.label || provider;
  const detail = status.detail || (!direct && (view.phaseHint || view.powerSummary));
  const canCancelQueue = provider === 'kaggle' && !isCloudflare && status.kaggle === 'QUEUED' && !status.url;

  return (
    <section className="ms-channel-runtime" aria-label="运行状态">
      <div className="ms-channel-actions">
        <div className="ms-row ms-channel-phase">
          <h3><Cpu size={17} /> {label} {direct ? '实例' : '运行状态'}</h3>
          <span role="status"><span className={`ms-dot ${phase}`} />{phaseLabel}</span>
        </div>
        <div className="ms-row">
          {(direct ? status.comfy_ready : ready) && (
            <button type="button" className="ms-btn ms-btn-primary" onClick={() => onCreate('image', 'primary')}>
              <Image size={15} /> 开始生图
            </button>
          )}
          {(direct ? status.llm_ready : ready) && (
            <button type="button" className="ms-btn" onClick={() => onCreate('chat', 'primary')}>
              <MessageSquare size={15} /> {direct ? '开始对话' : '打开对话'}
            </button>
          )}
          {!direct && (ready || status.comfy_proxy_available) && (
            <a href="comfy/" target="_blank" rel="noreferrer" className="ms-btn">
              <Terminal size={15} /> ComfyUI 控制台 <ExternalLink size={12} />
            </a>
          )}
          {!direct && !ready && (
            <button type="button" className="ms-btn ms-btn-primary"
              disabled={busy || !canStart || !['off', 'error'].includes(phase)} onClick={() => onPowerAction('on')}>
              <Power size={15} /> 启动 {label} 并部署
            </button>
          )}
          {!direct && (
            <button type="button" className="ms-btn ms-btn-danger"
              disabled={busy || !managed || ['off', 'stopping', 'checking'].includes(phase)} onClick={() => onPowerAction('off')}>
              <Power size={15} /> 释放 GPU
            </button>
          )}
        </div>
      </div>
      {detail && detail !== view.error && <p className="ms-hint">{detail}</p>}
      {direct && <p className="ms-hint">{provider === 'local' ? '请在本机终端停止服务。' : '请在平台控制台释放实例。'}</p>}
      {view.error && <div role="alert" className="ms-channel-error">{view.error}</div>}
      <RuntimeMetrics status={status} startup={startup} />
      {!direct && provider === 'kaggle' && <KaggleQuota quota={status.quota} />}
      {!direct && view.showStopLink && (
        <div className="ms-channel-actions ms-channel-warning">
          <span>{view.stopHint}</span>
          <div className="ms-row">
            {canCancelQueue && (
              <button type="button" className="ms-btn ms-btn-primary" disabled={busy || Boolean(status.queue_cancel_active)}
                onClick={() => onPowerAction('cancel-queue')}>
                {status.queue_cancel_active ? '撤销排队中…' : '一键撤销排队'}
              </button>
            )}
            <a className="ms-btn" href={view.stopLink} target="_blank" rel="noreferrer">
              {view.stopLabel} <ExternalLink size={12} />
            </a>
          </div>
        </div>
      )}
    </section>
  );
}
