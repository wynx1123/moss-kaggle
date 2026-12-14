import React, { useState } from 'react';
import { ListOrdered, RotateCcw, Square, Trash2, Copy, CheckCircle2, AlertCircle, Clock, Database, Layers } from 'lucide-react';

function snapshotSummary(snapshot = {}) {
  if (snapshot.job_type === 'seedvr2') return 'SeedVR2 · ' + (snapshot.target_short_edge ? '短边 '+snapshot.target_short_edge+'px' : (snapshot.scale || 2)+'×') + ' · ' + (snapshot.media_type === 'video' ? '视频精修' : '单图精修');
  if (snapshot.job_type === 'video') return snapshot.width+'×'+snapshot.height+' · '+snapshot.frames+'帧 / '+snapshot.fps+'fps · '+({t2v:'纯文生视频',ref2v:'单图生视频',storyboard:'关键帧',continuation:'尾段续写'}[snapshot.mode] || '视频');
  return snapshot.width+'×'+snapshot.height+' · '+snapshot.steps+'步 · CFG '+snapshot.cfg_scale;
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
}) {
  const [expandedId, setExpandedId] = useState(null);
  const active = jobs.filter((j) => j.status === 'running');
  const queued = jobs.filter((j) => j.status === 'queued');
  const finished = jobs.filter((j) => ['done', 'failed', 'cancelled'].includes(j.status));

  return (
    <div className="ms-stack">
      <div className="ms-page-head">
        <div className="ms-row" style={{ gap: 10, flexWrap: 'wrap' }}>
          <h1>任务队列 · {jobs.length}</h1>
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
            <div
              className="ms-row"
              style={{
                gap: 4,
                padding: '3px 4px 3px 10px',
                borderRadius: 999,
                background: 'var(--ms-surface-solid)',
                border: '1px solid var(--ms-border)',
              }}
            >
              <span style={{ fontSize: '0.78rem', color: 'var(--ms-ink-2)', display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                <Layers size={13} /> 并发
              </span>
              {[1, 2].map((n) => (
                <button
                  key={n}
                  type="button"
                  className={`ms-btn ms-btn-sm ${concurrency === n ? 'ms-btn-primary' : 'ms-btn-ghost'}`}
                  style={{ borderRadius: 999 }}
                  title={n === 2 && maxConcurrency < 2 ? '需在「GPU 引擎」开启双端口并发（8188+8189）后生效 2 路并发' : ''}
                  onClick={() => void onChangeConcurrency(n)}
                >
                  {n === 1 ? '单路' : '双端口 2×'}
                </button>
              ))}
            </div>
          )}
          {finished.length > 0 && (
            <button type="button" className="ms-btn ms-btn-sm" onClick={onClearFinished}>
              <Trash2 size={14} /> 清理已完成记录
            </button>
          )}
        </div>
      </div>

      {jobs.length === 0 && (
        <div className="ms-card" style={{ textAlign: 'center', padding: 36, color: 'var(--ms-ink-3)' }}>
          <ListOrdered size={32} style={{ opacity: 0.45, marginBottom: 8 }} />
          <p style={{ margin: 0, fontWeight: 600 }}>当前没有排队任务</p>
          <p className="ms-hint">在「绘图台」提交单张、连发，或使用「分镜解析」批量入队。</p>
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
