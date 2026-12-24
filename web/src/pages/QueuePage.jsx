import React, { useState } from 'react';
import {
  AlertCircle, CheckCircle2, Clock, Copy, Database, Download,
  ListOrdered, Loader2, RefreshCw, RotateCcw, Sparkles, Square, Trash2,
} from 'lucide-react';

import QueueConcurrency from '../components/QueueConcurrency.jsx';

function snapshotSummary(snapshot = {}) {
  if (snapshot.job_type === 'seedvr2') return 'SeedVR2 · ' + (snapshot.target_short_edge ? '短边 ' + snapshot.target_short_edge + 'px' : (snapshot.scale || 2) + '×') + ' · ' + (snapshot.media_type === 'video' ? '视频精修' : '单图精修');
  if (snapshot.job_type === 'video') return snapshot.width + '×' + snapshot.height + ' · ' + snapshot.frames + '帧 / ' + snapshot.fps + 'fps · ' + ({ t2v: '纯文生视频', ref2v: '单图生视频', storyboard: '关键帧', continuation: '尾段续写' }[snapshot.mode] || '视频');
  return snapshot.width + '×' + snapshot.height + ' · ' + snapshot.steps + '步 · CFG ' + snapshot.cfg_scale;
}

function fmtBytes(bytes) {
  const b = Number(bytes);
  if (!Number.isFinite(b) || b < 0) return '—';
  if (b >= 1024 ** 3) return `${(b / 1024 ** 3).toFixed(2)} GB`;
  if (b >= 1024 ** 2) return `${(b / 1024 ** 2).toFixed(1)} MB`;
  if (b >= 1024) return `${(b / 1024).toFixed(0)} KB`;
  return `${b} B`;
}

function fmtSpeed(bps) {
  const n = Number(bps);
  if (!Number.isFinite(n) || n <= 0) return '';
  return `${fmtBytes(n)}/s`;
}

function fmtEta(seconds) {
  const s = Number(seconds);
  if (!Number.isFinite(s) || s <= 0) return '';
  if (s < 60) return `剩 ${Math.ceil(s)} 秒`;
  const m = Math.ceil(s / 60);
  return m >= 60 ? `剩 ${Math.floor(m / 60)} 小时 ${m % 60} 分钟` : `剩约 ${m} 分钟`;
}

export default function QueuePage({
  jobs,
  durable = false,
  concurrency = 1,
  maxConcurrency = 1,
  onChangeConcurrency,
  onCancelJob,
  onRemovePending,
  onRetryJob,
  onReuseSnapshot,
  onClearFinished,
  onOpenLightbox,
  downloads = [],
  downloadsLoading = false,
  nodeReady = false,
  onRefreshDownloads,
  onCancelDownload,
  onOpenDownloadModal,
  onOpenTemplates,
}) {
  const [expandedId, setExpandedId] = useState(null);
  const active = jobs.filter((j) => j.status === 'running');
  const queued = jobs.filter((j) => j.status === 'queued');
  const finished = jobs.filter((j) => ['done', 'failed', 'cancelled'].includes(j.status));
  const activeDownloads = downloads.filter((d) => d.status === 'queued' || d.status === 'downloading');

  return (
    <div className="ms-stack">
      <div className="ms-page-head">
        <div className="ms-row" style={{ gap: 10, flexWrap: 'wrap' }}>
          <h1>任务队列 · {jobs.length}</h1>
          {activeDownloads.length > 0 && (
            <span className="ms-tag ms-tag-accent">
              <Loader2 size={12} className="ms-spin" /> {activeDownloads.length} 个模型下载中
            </span>
          )}
          {durable && (
            <span
              className="ms-tag good"
              style={{ background: 'var(--ms-surface-solid)', border: '1px solid var(--ms-border)' }}
              title="任务保存在服务器数据库，刷新页面或切换设备后仍自动继续执行"
            >
              <Database size={12} /> 服务端持久化
            </span>
          )}
        </div>
        <div className="ms-row" style={{ gap: 8, flexWrap: 'wrap' }}>
          {durable && onChangeConcurrency && (
            <QueueConcurrency concurrency={concurrency} maxConcurrency={maxConcurrency} onChange={onChangeConcurrency} />
          )}
          {finished.length > 0 && (
            <button type="button" className="ms-btn ms-btn-sm" onClick={onClearFinished}>
              <Trash2 size={14} /> 清理已完成记录
            </button>
          )}
        </div>
      </div>

      {/* Persistent Background Model Downloads Monitor */}
      {(downloads.length > 0 || nodeReady) && (
        <section className="ms-card ms-stack" aria-label="后台模型下载">
          <div className="ms-card-head" style={{ marginBottom: 4 }}>
            <h3>
              <Download size={16} /> 后台模型下载（{downloads.length}）
            </h3>
            <div className="ms-row" style={{ gap: 6, flexWrap: 'wrap' }}>
              {onRefreshDownloads && (
                <button type="button" className="ms-btn ms-btn-ghost ms-btn-sm" disabled={downloadsLoading} onClick={onRefreshDownloads}>
                  <RefreshCw size={13} className={downloadsLoading ? 'ms-spin' : ''} /> 刷新进度
                </button>
              )}
              {onOpenTemplates && (
                <button type="button" className="ms-btn ms-btn-sm" onClick={onOpenTemplates}>
                  <Sparkles size={13} /> 去模板库下载
                </button>
              )}
              {onOpenDownloadModal && (
                <button type="button" className="ms-btn ms-btn-sm ms-btn-primary" onClick={onOpenDownloadModal}>
                  <Download size={13} /> 手动下载模型
                </button>
              )}
            </div>
          </div>

          {downloads.length === 0 ? (
            <p className="ms-hint" style={{ margin: 0 }}>
              当前节点没有正在进行的模型下载任务。从「模板库」点一键下载后，进度、网速和已下载记录会实时显示在这里。
            </p>
          ) : (
            <div className="ms-stack" style={{ gap: 8 }}>
              {downloads.map((task) => {
                const isRunning = task.status === 'queued' || task.status === 'downloading';
                const pctVal = Number.isFinite(Number(task.percent)) ? Number(task.percent) : 0;
                const statusLabel = isRunning && task.phase === 'verifying'
                  ? '校验中'
                  : ({ queued: '排队中', downloading: '下载中', done: '已完成', failed: '失败', cancelled: '已取消' }[task.status] || task.status);
                return (
                  <div key={`${task._nodeId || 'primary'}:${task.id}`} className="ms-dl-task-row">
                    <div className="ms-dl-task-head">
                      <div style={{ minWidth: 0 }}>
                        <strong className="ms-mono" style={{ fontSize: '0.86rem', overflowWrap: 'anywhere' }}>
                          {task.basename || task.filename}
                        </strong>
                        <div className="ms-hint ms-mono" style={{ fontSize: '0.75rem' }}>
                          {task._nodeName ? `${task._nodeName} · ` : ''}
                          {task.target || task.target_dir}
                          {task.download_host ? ` · ${task.download_host}` : ''}
                        </div>
                      </div>
                      <div className="ms-row" style={{ gap: 6 }}>
                        <span className={`ms-tag ${task.status === 'done' ? 'good' : task.status === 'failed' ? 'bad' : isRunning ? 'ms-tag-accent' : ''}`}>
                          {task.status === 'done' && <CheckCircle2 size={11} />}
                          {task.status === 'failed' && <AlertCircle size={11} />}
                          {isRunning && <Loader2 size={11} className="ms-spin" />}
                          {statusLabel}
                        </span>
                        {isRunning && onCancelDownload && (
                          <button type="button" className="ms-btn ms-btn-danger ms-btn-sm" onClick={() => onCancelDownload(task)}>
                            <Square size={11} /> 取消
                          </button>
                        )}
                      </div>
                    </div>

                    {(isRunning || task.status === 'done') && (
                      <div className="ms-probe-bar">
                        <div
                          className={`ms-probe-bar-fill ${task.status === 'done' ? 'good' : 'warn'}`}
                          style={{ width: `${Math.max(isRunning ? 4 : 0, Math.min(100, pctVal))}%` }}
                        />
                      </div>
                    )}

                    <div className="ms-row ms-mono" style={{ justifyContent: 'space-between', fontSize: '0.76rem', color: 'var(--ms-ink-2)', flexWrap: 'wrap', gap: 6 }}>
                      <span>
                        {fmtBytes(task.downloaded_bytes)}
                        {task.total_bytes ? ` / ${fmtBytes(task.total_bytes)} (${pctVal.toFixed(1)}%)` : ''}
                      </span>
                      <span>
                        {isRunning
                          ? [fmtSpeed(task.speed_bps), fmtEta(task.eta_seconds), task.connections ? `${task.connections} 路` : ''].filter(Boolean).join(' · ')
                          : task.status === 'done'
                            ? [fmtSpeed(task.speed_bps) ? `均速 ${fmtSpeed(task.speed_bps)}` : '', task.sha256 ? 'SHA256 已通过' : ''].filter(Boolean).join(' · ')
                            : ''}
                      </span>
                    </div>

                    {task.error && (
                      <div className="ms-hint" style={{ color: task.status === 'failed' ? 'var(--ms-bad)' : 'var(--ms-ink-2)', fontSize: '0.78rem' }}>
                        {task.error}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </section>
      )}

      {jobs.length === 0 && (
        <div className="ms-card" style={{ textAlign: 'center', padding: 36, color: 'var(--ms-ink-3)' }}>
          <ListOrdered size={32} style={{ opacity: 0.45, marginBottom: 8 }} />
          <p style={{ margin: 0, fontWeight: 600 }}>当前没有生图/视频排队任务</p>
          <p className="ms-hint">到创作台提交生成任务，或使用分镜解析批量入队。</p>
        </div>
      )}

      {active.map((job) => (
        <div key={job.id} className="ms-card ms-stack" style={{ borderColor: 'var(--ms-accent)' }}>
          <div className="ms-card-head" style={{ marginBottom: 4 }}>
            <h3>
              <span className="ms-dot booting" /> 正在执行 · {job.title}
            </h3>
            <button type="button" className="ms-btn ms-btn-danger ms-btn-sm" onClick={() => onCancelJob(job.id)}>
              <Square size={13} /> 取消
            </button>
          </div>
          <div className="ms-progress-bar">
            <div className="ms-progress-fill" style={{ width: `${Math.max(8, job.progress?.percent ?? 14)}%` }} />
          </div>
          <div className="ms-row" style={{ justifyContent: 'space-between', fontSize: '0.82rem', color: 'var(--ms-ink-2)' }}>
            <span>
              {job.progress?.total
                ? `${job.progress.phase || 'sampling'} · ${job.progress.current ?? 0}/${job.progress.total}`
                : job.progress?.phase || '等待 GPU 采样进度…'}
            </span>
            <span className="ms-mono">
              {snapshotSummary(job.snapshot)}
            </span>
          </div>
          <p className="ms-hint" style={{ margin: 0 }}>{job.snapshot.prompt}</p>
        </div>
      ))}

      {queued.length > 0 && (
        <div className="ms-card ms-stack">
          <div className="ms-card-head" style={{ marginBottom: 4 }}>
            <h3><Clock size={16} /> 等待队列（{queued.length}）</h3>
          </div>
          {queued.map((job, idx) => (
            <div key={job.id} className="ms-row" style={{ justifyContent: 'space-between', padding: '10px 12px', borderRadius: 10, background: 'var(--ms-surface-2)' }}>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div className="ms-row">
                  <span className="ms-tag ms-mono">#{idx + 1}</span>
                  <strong style={{ fontSize: '0.86rem' }}>{job.title}</strong>
                  <span className="ms-tag ms-mono">{snapshotSummary(job.snapshot)}</span>
                </div>
                <p className="ms-hint" style={{ margin: '4px 0 0', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {job.snapshot.prompt}
                </p>
              </div>
              <button type="button" className="ms-btn ms-btn-ghost ms-btn-sm" onClick={() => onRemovePending(job.id)}>
                <Trash2 size={14} /> 移除
              </button>
            </div>
          ))}
        </div>
      )}

      {finished.length > 0 && (
        <div className="ms-card ms-stack">
          <div className="ms-card-head" style={{ marginBottom: 4 }}>
            <h3>近期执行记录（{finished.length}）</h3>
          </div>
          {finished.map((job) => (
            <div key={job.id} className="ms-stack" style={{ padding: 12, borderRadius: 12, background: 'var(--ms-surface-2)', gap: 8 }}>
              <div className="ms-row" style={{ justifyContent: 'space-between' }}>
                <div className="ms-row">
                  {job.status === 'done' ? (
                    <span className="ms-tag good"><CheckCircle2 size={12} /> 完成</span>
                  ) : job.status === 'failed' ? (
                    <span className="ms-tag bad"><AlertCircle size={12} /> 失败</span>
                  ) : (
                    <span className="ms-tag warn">已取消</span>
                  )}
                  <strong style={{ fontSize: '0.88rem' }}>{job.title}</strong>
                  <span className="ms-tag ms-mono">{snapshotSummary(job.snapshot)}</span>
                </div>
                <div className="ms-row">
                  {job.result && (
                    <button type="button" className="ms-btn ms-btn-sm" onClick={() => onOpenLightbox(job.result)}>
                      查看作品
                    </button>
                  )}
                  <button type="button" className="ms-btn ms-btn-sm" onClick={() => onReuseSnapshot(job.snapshot)}>
                    <Copy size={13} /> 复用快照
                  </button>
                  <button type="button" className="ms-btn ms-btn-sm" onClick={() => onRetryJob(job)}>
                    <RotateCcw size={13} /> 重跑
                  </button>
                  <button
                    type="button"
                    className="ms-btn ms-btn-ghost ms-btn-sm"
                    onClick={() => setExpandedId(expandedId === job.id ? null : job.id)}
                  >
                    {expandedId === job.id ? '收起 JSON' : '快照详情'}
                  </button>
                </div>
              </div>
              {job.error && <div className="ms-alert error">{job.error}</div>}
              {expandedId === job.id && (
                <pre className="ms-mono" style={{ margin: 0, padding: 10, borderRadius: 8, background: 'var(--ms-surface-solid)', overflowX: 'auto', fontSize: '0.74rem' }}>
                  {JSON.stringify(job.snapshot, null, 2)}
                </pre>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
