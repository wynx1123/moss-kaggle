import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity, AlertTriangle, ArrowRight, CheckCircle2, Clock, Cloud, Cpu,
  Download, Globe, HardDrive, Layers, MemoryStick, Pause, Play, RefreshCw,
  Server, Sliders, Sparkles, XCircle, Zap,
} from 'lucide-react';
import { StudioApi } from '../api.js';
import DiagnosticExport from '../components/DiagnosticExport.jsx';
import { analyzeNodeHardware } from '../hardwareProfile.js';
import { notebookChannel, providerLabels } from '../notebookChannels.js';

const POLL_INTERVAL_MS = 5000;

const PROVIDER_FILTERS = [
  { id: 'all', label: '全部平台' },
  { id: 'kaggle', label: 'Kaggle' },
  { id: 'colab', label: 'Colab' },
  { id: 'modelscope', label: '魔搭 ModelScope' },
  { id: 'amd', label: 'AMD Radeon' },
  { id: 'external', label: '外部节点' },
];

function fmtGb(value) {
  if (value == null || !Number.isFinite(Number(value))) return '—';
  const n = Number(value);
  return n >= 100 ? n.toFixed(0) : n.toFixed(1);
}

function pct(used, total) {
  if (!Number.isFinite(used) || !Number.isFinite(total) || total <= 0) return null;
  return Math.max(0, Math.min(100, (used / total) * 100));
}

function barTone(percent) {
  if (percent == null) return 'neutral';
  if (percent >= 90) return 'bad';
  if (percent >= 75) return 'warn';
  return 'good';
}

function latencyTone(ms) {
  if (!Number.isFinite(ms)) return 'neutral';
  if (ms < 200) return 'good';
  if (ms < 600) return 'warn';
  return 'bad';
}

function formatClock(ts) {
  if (!ts) return '尚未探测';
  try {
    return new Date(ts).toLocaleTimeString('zh-CN', { hour12: false });
  } catch {
    return '';
  }
}

function ProbeBar({ icon: Icon, label, valueText, subText, percent }) {
  const tone = barTone(percent);
  return (
    <div className="ms-probe-metric">
      <div className="ms-probe-metric-head">
        <span className="ms-probe-metric-label">
          {Icon && <Icon size={12} />} {label}
        </span>
        <span className="ms-probe-metric-val ms-mono">
          {valueText}
          {subText ? <small> {subText}</small> : null}
        </span>
      </div>
      <div className="ms-probe-bar">
        <div
          className={`ms-probe-bar-fill ${tone}`}
          style={{ width: percent == null ? '0%' : `${Math.max(percent > 0 ? 3 : 0, Math.min(100, percent))}%` }}
        />
      </div>
    </div>
  );
}

function ProbeNodeCard({
  node,
  probingId,
  onProbeSingle,
  onOpenDownload,
  onOpenEngine,
  onOpenTemplates,
}) {
  const health = node.health || {};
  const hw = useMemo(() => analyzeNodeHardware(node), [node]);
  const isOnline = Boolean(health.online);
  const isBooting = !isOnline && ['booting', 'deploying', 'stopping'].includes(node.phase);
  const statusClass = isOnline ? 'ready' : isBooting ? 'booting' : health.checked_at ? 'error' : 'off';
  const statusText = isOnline
    ? '在线'
    : isBooting
      ? ({ booting: '开机中', deploying: '部署中', stopping: '释放中' }[node.phase] || '运行中')
      : node.enabled === false
        ? '已停用'
        : health.checked_at
          ? '离线 / 不可达'
          : node.is_primary && node.phase === 'off'
            ? '已关机'
            : '未探测';

  const channel = notebookChannel(node);
  const providerName = providerLabels[node.provider] || node.provider;
  const backendTag = (hw?.gpuBackend || channel?.backend || '').toUpperCase() || (node.is_primary ? '主引擎' : (node.managed ? '托管' : ''));

  const vramTotal = hw?.vramGb || 0;
  const vramUsed = hw?.vramUsedGb ?? null;
  const vramFree = hw?.vramFreeGb ?? null;
  const vramPct = vramUsed != null && vramTotal > 0 ? pct(vramUsed, vramTotal) : null;

  const cpuPct = health.cpu_percent != null && Number.isFinite(Number(health.cpu_percent))
    ? Number(health.cpu_percent)
    : null;

  const ramTotal = hw?.ramGb ?? null;
  const ramUsed = hw?.ramUsedGb ?? null;
  const ramFree = hw?.ramFreeGb ?? null;
  const ramPct = ramUsed != null && ramTotal ? pct(ramUsed, ramTotal) : null;

  const diskTotal = hw?.diskTotalGb ?? null;
  const diskFree = hw?.diskFreeGb ?? null;
  const diskUsed = diskTotal != null && diskFree != null ? Math.max(0, diskTotal - diskFree) : null;
  const diskPct = diskUsed != null && diskTotal ? pct(diskUsed, diskTotal) : null;

  const latency = health.latency_ms != null && Number.isFinite(Number(health.latency_ms))
    ? Number(health.latency_ms)
    : null;
  const qRunning = health.queue_running != null ? Number(health.queue_running) : null;
  const qPending = health.queue_pending != null ? Number(health.queue_pending) : null;
  const cachedCount = Array.isArray(health.cached_models) ? health.cached_models.length : 0;
  const capabilities = (health.capabilities?.length ? health.capabilities : node.capabilities) || [];

  const isBusy = probingId === node.id;

  return (
    <article className={`ms-probe-card ${isOnline ? 'online' : 'offline'}`}>
      <div className="ms-probe-card-head">
        <div className="ms-probe-title-wrap">
          <div className="ms-probe-title-row">
            <span className={`ms-dot ${statusClass} ${isOnline ? 'ms-probe-pulse' : ''}`} />
            <strong title={node.name}>{node.name}</strong>
          </div>
          <div className="ms-probe-badges">
            <span className="ms-probe-pill">{providerName}</span>
            {backendTag && <span className="ms-probe-pill accent">{backendTag}</span>}
            {hw?.tierLabel && (isOnline || vramTotal > 0) && (
              <span className="ms-probe-pill">{hw.tierLabel}</span>
            )}
            <span className={`ms-probe-pill ${isOnline ? 'good' : isBooting ? 'warn' : 'muted'}`}>{statusText}</span>
          </div>
        </div>
        <div className="ms-probe-latency-wrap">
          <span className={`ms-probe-latency ms-mono ${latency != null && isOnline ? latencyTone(latency) : 'muted'}`}>
            {latency != null ? `${Math.round(latency)} ms` : '— ms'}
          </span>
          {health.checked_at ? (
            <small className="ms-hint ms-mono">{formatClock(health.checked_at)}</small>
          ) : null}
        </div>
      </div>

      {/* Detailed Hardware Banner: GPU Model, Arch, Precision Matrix, Region & Source */}
      <div className="ms-probe-hw-box">
        <div className="ms-probe-gpu-line">
          <span className="ms-probe-gpu-name" title={health.gpu_name || hw?.gpuName || ''}>
            <Zap size={13} />
            <strong>{hw?.gpuName || (vramTotal > 0 ? `${fmtGb(vramTotal)} GB GPU` : channel?.backend === 'cpu' ? 'CPU 推理节点' : '待探测设备信息')}</strong>
            {hw?.gpuArch ? <span className="ms-probe-arch ms-mono">{hw.gpuArch}</span> : null}
          </span>
          <div className="ms-probe-caps">
            {capabilities.map(cap => (
              <span key={cap} className="ms-probe-cap">{cap}</span>
            ))}
          </div>
        </div>

        {(hw?.precisions?.length > 0 || hw?.regionLabel || hw?.cpuCores || hw?.driverVersion) && (
          <div className="ms-probe-spec-chips">
            {hw?.precisions?.map(item => (
              <span
                key={item.name}
                className={`ms-probe-prec ${item.supported ? 'ok' : 'no'}`}
                title={item.supported ? `支持原生 ${item.name} 加速` : `不支持原生 ${item.name}`}
              >
                {item.supported ? <CheckCircle2 size={11} /> : <XCircle size={11} />}
                {item.name}
              </span>
            ))}
            {hw?.cpuCores ? (
              <span className="ms-probe-spec-tag ms-mono">{hw.cpuCores} 核 CPU</span>
            ) : null}
            {hw?.regionLabel ? (
              <span className="ms-probe-spec-tag" title={`下载权重将自动走：${hw.sourceLabel}`}>
                <Globe size={11} /> {hw.regionLabel} · {hw.sourceLabel}
              </span>
            ) : null}
            {hw?.driverVersion ? (
              <span className="ms-probe-spec-tag ms-mono">驱动 {hw.driverVersion}</span>
            ) : null}
            {hw?.pytorchVersion ? (
              <span className="ms-probe-spec-tag ms-mono">PyTorch {hw.pytorchVersion}</span>
            ) : null}
          </div>
        )}
      </div>

      {/* Resource Metric Bars */}
      <div className="ms-probe-metrics">
        <ProbeBar
          icon={Layers}
          label="VRAM 显存"
          valueText={vramUsed != null && vramTotal > 0
            ? `${fmtGb(vramUsed)} / ${fmtGb(vramTotal)} GB`
            : vramTotal > 0 ? `${fmtGb(vramTotal)} GB 总量` : '—'}
          subText={vramFree != null && vramTotal > 0 ? `· 剩 ${fmtGb(vramFree)}G` : vramPct != null ? `(${vramPct.toFixed(0)}%)` : ''}
          percent={vramPct}
        />
        <ProbeBar
          icon={MemoryStick}
          label="RAM 系统内存"
          valueText={ramUsed != null && ramTotal != null ? `${fmtGb(ramUsed)} / ${fmtGb(ramTotal)} GB` : '—'}
          subText={ramFree != null ? `· 可用 ${fmtGb(ramFree)}G` : ramPct != null ? `(${ramPct.toFixed(0)}%)` : ''}
          percent={ramPct}
        />
        <ProbeBar
          icon={Cpu}
          label={hw?.cpuCores ? `CPU 负载（${hw.cpuCores} 核）` : 'CPU 负载'}
          valueText={cpuPct != null ? `${cpuPct.toFixed(1)}%` : '—'}
          percent={cpuPct}
        />
        <ProbeBar
          icon={HardDrive}
          label="DISK 磁盘空间"
          valueText={diskUsed != null && diskTotal != null ? `${fmtGb(diskUsed)} / ${fmtGb(diskTotal)} GB` : '—'}
          subText={diskFree != null ? `· 剩 ${fmtGb(diskFree)}G` : ''}
          percent={diskPct}
        />
      </div>

      {/* Bottleneck Warnings */}
      {hw?.warnings?.length > 0 && (
        <div className="ms-probe-warnings">
          {hw.warnings.map((text, idx) => (
            <div key={idx} className="ms-probe-warning-row">
              <AlertTriangle size={13} />
              <span>{text}</span>
            </div>
          ))}
        </div>
      )}

      {/* Plain-Language Model Recommendations */}
      {hw && (isOnline || vramTotal > 0) && (
        <div className="ms-probe-recommend">
          <div className="ms-probe-recommend-head">
            <span><Sparkles size={13} /> 这台机器适合跑什么</span>
            {onOpenTemplates && (
              <button
                type="button"
                className="ms-probe-recommend-link"
                onClick={() => onOpenTemplates(node)}
              >
                按本机配置选模型 <ArrowRight size={12} />
              </button>
            )}
          </div>
          <p className="ms-probe-recommend-summary">{hw.summaryLine}</p>
          {(hw.recommendedImage.length > 0 || hw.recommendedLlm.length > 0) && (
            <div className="ms-probe-recommend-groups">
              {hw.recommendedImage.length > 0 && (
                <div className="ms-probe-recommend-row">
                  <small>推荐生图</small>
                  <div className="ms-probe-recommend-chips">
                    {hw.recommendedImage.map(name => (
                      <span key={name} className="ms-tag">{name}</span>
                    ))}
                  </div>
                </div>
              )}
              {hw.recommendedLlm.length > 0 && (
                <div className="ms-probe-recommend-row">
                  <small>推荐对话</small>
                  <div className="ms-probe-recommend-chips">
                    {hw.recommendedLlm.map(name => (
                      <span key={name} className="ms-tag ms-tag-accent">{name}</span>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* Queue & Cache Strip */}
      <div className="ms-probe-meta-strip ms-mono">
        <span>
          队列：{qRunning != null || qPending != null ? `运行 ${qRunning ?? 0} · 排队 ${qPending ?? 0}` : '—'}
        </span>
        <span>已缓存模型：{cachedCount}</span>
        {health.loaded_llm ? <span title={health.loaded_llm}>运行中 LLM：{health.loaded_llm}</span> : null}
      </div>

      {/* Card Actions */}
      <div className="ms-probe-actions">
        <button
          type="button"
          className="ms-btn ms-btn-sm"
          disabled={isBusy}
          onClick={() => onProbeSingle(node)}
        >
          <RefreshCw size={13} className={isBusy ? 'ms-spin' : ''} /> {isBusy ? '探测中' : '立即探测'}
        </button>
        {onOpenTemplates && (
          <button
            type="button"
            className="ms-btn ms-btn-sm ms-btn-primary"
            onClick={() => onOpenTemplates(node)}
          >
            <Sparkles size={13} /> 挑适合的模型
          </button>
        )}
        {onOpenDownload && (
          <button
            type="button"
            className="ms-btn ms-btn-sm"
            disabled={!isOnline}
            title={isOnline ? '向该节点后台下发模型下载任务' : '节点在线后可下发模型下载'}
            onClick={() => onOpenDownload(node)}
          >
            <Download size={13} /> 模型下载
          </button>
        )}
        <button
          type="button"
          className="ms-btn ms-btn-ghost ms-btn-sm"
          onClick={() => onOpenEngine?.(node)}
        >
          <Sliders size={13} /> 管理
        </button>
      </div>
    </article>
  );
}

export default function ProbePage({
  deployment,
  status,
  onToast,
  onGoEngine,
  onOpenDownload,
  onOpenDrive,
  onOpenTemplates,
}) {
  const [primary, setPrimary] = useState(null);
  const [nodes, setNodes] = useState([]);
  const [probedAt, setProbedAt] = useState(null);
  const [filter, setFilter] = useState('all');
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [loading, setLoading] = useState(false);
  const [probingId, setProbingId] = useState('');
  const [error, setError] = useState(null);
  const inflightRef = useRef(false);

  const runProbe = useCallback(async ({ refresh = true, silent = false } = {}) => {
    if (inflightRef.current) return;
    inflightRef.current = true;
    if (!silent) setLoading(true);
    try {
      const data = await StudioApi.probeNodes(refresh);
      if (data?.primary) setPrimary(data.primary);
      if (Array.isArray(data?.nodes)) setNodes(data.nodes);
      setProbedAt(data?.probed_at || Date.now());
      setError(null);
    } catch (err) {
      setError({ message: err.message || '探测节点状态失败', failure: { status: err.status, name: err.name } });
    } finally {
      inflightRef.current = false;
      if (!silent) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void runProbe({ refresh: true, silent: false });
  }, [runProbe]);

  useEffect(() => {
    if (!autoRefresh) return undefined;
    const timer = setInterval(() => {
      if (!document.hidden) {
        void runProbe({ refresh: true, silent: true });
      }
    }, POLL_INTERVAL_MS);
    return () => clearInterval(timer);
  }, [autoRefresh, runProbe]);

  const handleProbeSingle = async (node) => {
    setProbingId(node.id);
    try {
      if (node.is_primary) {
        await runProbe({ refresh: true, silent: true });
        onToast?.(`已完成 ${node.name} 实时探测`, 'good');
      } else {
        const res = await StudioApi.studioAction('nodes', node.id, 'health');
        if (res?.item) {
          setNodes(prev => prev.map(item => (item.id === node.id ? res.item : item)));
        } else {
          await runProbe({ refresh: false, silent: true });
        }
        const ok = res?.health?.online ?? res?.item?.health?.online;
        const ms = res?.health?.latency_ms ?? res?.item?.health?.latency_ms;
        onToast?.(
          ok
            ? `${node.name} 在线${ms != null ? ` (${Math.round(ms)} ms)` : ''}`
            : `${node.name} 当前离线或不可达`,
          ok ? 'good' : 'warn',
        );
      }
    } catch (err) {
      onToast?.(`探测失败：${err.message}`, 'bad');
    } finally {
      setProbingId('');
    }
  };

  const allNodes = useMemo(() => {
    const list = [];
    if (primary) list.push(primary);
    for (const node of nodes) list.push(node);
    return list;
  }, [primary, nodes]);

  const filteredNodes = useMemo(() => {
    if (filter === 'all') return allNodes;
    return allNodes.filter(node => node.provider === filter);
  }, [allNodes, filter]);

  const stats = useMemo(() => {
    let onlineCount = 0;
    let totalVram = 0;
    let usedVram = 0;
    let totalRam = 0;
    let freeDisk = 0;
    let runningJobs = 0;
    let pendingJobs = 0;
    const latencies = [];
    for (const node of allNodes) {
      const h = node.health || {};
      if (h.online) {
        onlineCount += 1;
        const vt = Number(h.vram_total_gb ?? h.vram_gb ?? node.vram_gb ?? 0);
        if (Number.isFinite(vt) && vt > 0) totalVram += vt;
        if (h.vram_used_gb != null && Number.isFinite(Number(h.vram_used_gb))) usedVram += Number(h.vram_used_gb);
        if (h.ram_total_gb != null && Number.isFinite(Number(h.ram_total_gb))) totalRam += Number(h.ram_total_gb);
        if (h.disk_free_gb != null && Number.isFinite(Number(h.disk_free_gb))) freeDisk += Number(h.disk_free_gb);
        if (h.queue_running != null && Number.isFinite(Number(h.queue_running))) runningJobs += Number(h.queue_running);
        if (h.queue_pending != null && Number.isFinite(Number(h.queue_pending))) pendingJobs += Number(h.queue_pending);
        if (h.latency_ms != null && Number.isFinite(Number(h.latency_ms))) latencies.push(Number(h.latency_ms));
      }
    }
    const avgLatency = latencies.length ? Math.round(latencies.reduce((a, b) => a + b, 0) / latencies.length) : null;
    return { total: allNodes.length, onlineCount, totalVram, usedVram, totalRam, freeDisk, runningJobs, pendingJobs, avgLatency };
  }, [allNodes]);

  return (
    <div className="ms-stack ms-probe-page">
      <div className="ms-page-head">
        <div>
          <h1><Activity size={20} style={{ verticalAlign: -3, marginRight: 6 }} />机器配置与负载探针</h1>
          <p className="ms-hint" style={{ margin: '2px 0 0' }}>
            清楚查看显卡架构、精度支持、显存/内存/磁盘余量与下载线路，并直接推荐这台机器能流畅跑的模型
          </p>
        </div>
        <div className="ms-row" style={{ flexWrap: 'wrap', gap: 8 }}>
          <span className="ms-tag ms-mono" title="最近一次探测时间">
            <Clock size={12} /> {formatClock(probedAt)}
          </span>
          <button
            type="button"
            className={`ms-btn ms-btn-sm ${autoRefresh ? 'ms-btn-primary' : ''}`}
            onClick={() => setAutoRefresh(prev => !prev)}
          >
            {autoRefresh ? <><Pause size={13} /> 自动 5s 中</> : <><Play size={13} /> 已暂停轮询</>}
          </button>
          <button
            type="button"
            className="ms-btn ms-btn-sm"
            disabled={loading}
            onClick={() => void runProbe({ refresh: true, silent: false })}
          >
            <RefreshCw size={13} className={loading ? 'ms-spin' : ''} /> {loading ? '探测中…' : '立即全量探测'}
          </button>
          <DiagnosticExport deployment={deployment} phase={status?.phase}
            primary={primary} nodes={nodes} probeFailure={error?.failure} />
          {onOpenDrive && (
            <button
              type="button"
              className="ms-btn ms-btn-sm"
              onClick={() => onOpenDrive(allNodes)}
            >
              <Cloud size={13} /> Google Drive 模型库
            </button>
          )}
        </div>
      </div>

      {error && <div className="ms-alert bad" role="alert">{error.message}</div>}

      {/* Top KPI Summary Strip */}
      <section className="ms-probe-kpi-grid" aria-label="集群负载总览">
        <div className="ms-card ms-probe-kpi">
          <small>在线节点</small>
          <strong className="ms-mono">
            <span className={stats.onlineCount > 0 ? 'ms-text-good' : ''}>{stats.onlineCount}</span>
            <span> / {stats.total}</span>
          </strong>
        </div>
        <div className="ms-card ms-probe-kpi">
          <small>在线总显存</small>
          <strong className="ms-mono">
            {fmtGb(stats.totalVram)} GB
            {stats.usedVram > 0 ? <small> (已用 {fmtGb(stats.usedVram)}G)</small> : null}
          </strong>
        </div>
        <div className="ms-card ms-probe-kpi">
          <small>在线内存 / 剩余磁盘</small>
          <strong className="ms-mono">
            {stats.totalRam > 0 ? `${fmtGb(stats.totalRam)}G` : '—'}
            <small> / 盘剩 {stats.freeDisk > 0 ? `${fmtGb(stats.freeDisk)}G` : '—'}</small>
          </strong>
        </div>
        <div className="ms-card ms-probe-kpi">
          <small>队列负载 · 平均延迟</small>
          <strong className="ms-mono">
            {stats.runningJobs} 运行 · {stats.avgLatency != null ? `${stats.avgLatency}ms` : '—'}
          </strong>
        </div>
      </section>

      {/* Platform Filter Tabs */}
      <div className="ms-probe-filters" role="tablist" aria-label="按平台筛选节点">
        {PROVIDER_FILTERS.map(item => {
          const count = item.id === 'all'
            ? allNodes.length
            : allNodes.filter(n => n.provider === item.id).length;
          return (
            <button
              key={item.id}
              type="button"
              role="tab"
              aria-selected={filter === item.id}
              className={`ms-probe-filter-btn ${filter === item.id ? 'active' : ''}`}
              onClick={() => setFilter(item.id)}
            >
              {item.label}
              <span className="ms-mono">{count}</span>
            </button>
          );
        })}
      </div>

      {/* Probe Cards Grid */}
      {filteredNodes.length > 0 ? (
        <div className="ms-probe-grid">
          {filteredNodes.map(node => (
            <ProbeNodeCard
              key={node.id}
              node={node}
              probingId={probingId}
              onProbeSingle={handleProbeSingle}
              onOpenDownload={onOpenDownload}
              onOpenEngine={onGoEngine}
              onOpenTemplates={onOpenTemplates}
            />
          ))}
        </div>
      ) : (
        <div className="ms-card ms-probe-empty">
          <Server size={28} />
          <strong>该平台下暂无已接入节点</strong>
          <p className="ms-hint">到设置中心的「渠道设置 → 算力池」接入节点。</p>
          <button type="button" className="ms-btn ms-btn-primary ms-btn-sm" onClick={() => onGoEngine?.(null)}>
            前往接入算力节点
          </button>
        </div>
      )}
    </div>
  );
}
