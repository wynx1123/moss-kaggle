import React from 'react';
import { ArrowUpRight, Brush, Download, Image as ImageIcon, ImagePlus, Lock, Scan } from 'lucide-react';

function JobProgress({ job }) {
  const { progress, snapshot } = job;
  const percent = progress?.percent;
  const phase = progress?.phase === 'sampling' ? '采样中' : progress?.phase;
  const text = progress?.total
    ? `${phase || '执行中'} ${progress.current ?? 0}/${progress.total}${percent != null ? ` · ${Math.round(percent)}%` : ''}`
    : phase || '已提交，等待 GPU 响应…';

  return (
    <div className="draw-progress" role="status">
      <div className="ms-row">
        <strong>{text}</strong>
        {snapshot?.width && snapshot?.height && (
          <span className="ms-mono">{snapshot.width}×{snapshot.height}{snapshot.steps && ` · ${snapshot.steps}步`}</span>
        )}
      </div>
      <div className="ms-progress-bar">
        <div className="ms-progress-fill" style={{ width: `${Math.max(0, Math.min(100, percent ?? 12))}%` }} />
      </div>
    </div>
  );
}

export default function PreviewStage({
  width, height, updateForm, activeJob, queueCount, latestImage, sessionHistory,
  onOpenLightbox, onSendImageToEdit, onGoTab,
}) {
  const hasSeed = latestImage?.seed != null && latestImage.seed !== '';
  const ratio = width > 0 && height > 0 ? width / height : 1;

  return (
    <section className="ms-stage-col draw-preview" aria-label="实时预览台">
      <div className="draw-preview-head">
        <h3><Scan size={16} /> 实时预览台</h3>
        <span className="ms-mono">{latestImage ? latestImage.size : `${width} × ${height} px`}</span>
        {queueCount > 0 && (
          <button type="button" className="ms-btn ms-btn-sm" onClick={() => onGoTab('queue')}>
            队列待处理：{queueCount}
          </button>
        )}
      </div>
      {activeJob && <JobProgress job={activeJob} />}
      <div className="ms-stage">
        {latestImage ? (
          <button
            type="button" className="draw-result" aria-label="查看大图" title="查看大图"
            onClick={() => onOpenLightbox(latestImage)}
          >
            <img src={latestImage.url} alt={latestImage.prompt || '最新生成作品'} />
          </button>
        ) : (
          <div className="draw-artboard" style={{ '--draw-ratio': ratio }} aria-hidden="true">
            <ImageIcon size={32} strokeWidth={1.25} />
          </div>
        )}
      </div>
      {latestImage && (
        <div className="draw-result-actions">
          {hasSeed && <span className="ms-mono">Seed {latestImage.seed}</span>}
          <div className="ms-row">
            <button type="button" className="ms-btn ms-btn-sm" onClick={() => onSendImageToEdit?.(latestImage, 'img2img')}>
              <ImagePlus size={14} /> 图生图
            </button>
            <button type="button" className="ms-btn ms-btn-sm" onClick={() => onSendImageToEdit?.(latestImage, 'inpaint')}>
              <Brush size={14} /> 局部修图
            </button>
            {hasSeed && (
              <button type="button" className="ms-btn ms-btn-sm" onClick={() => updateForm({ seed: String(latestImage.seed) })}>
                <Lock size={14} /> 锁定种子
              </button>
            )}
            <a className="ms-btn ms-btn-sm" href={latestImage.url} download={latestImage.name || 'koma.png'}>
              <Download size={14} /> 下载
            </a>
          </div>
        </div>
      )}
      {sessionHistory.length > 0 && (
        <div className="draw-history">
          <div className="draw-preview-head">
            <h3>本次会话出图（{sessionHistory.length}）</h3>
            <button type="button" className="ms-btn ms-btn-ghost ms-btn-sm" onClick={() => onGoTab('gallery')}>
              打开完整图库 <ArrowUpRight size={14} />
            </button>
          </div>
          <div className="ms-filmstrip">
            {sessionHistory.slice(0, 12).map((item, index) => (
              <button
                key={item.id || item.name || item.url} type="button" className="ms-filmstrip-item"
                aria-label={`查看本次会话第 ${index + 1} 张图`} onClick={() => onOpenLightbox(item)}
              >
                <img src={item.thumbUrl || item.url} alt="" />
              </button>
            ))}
          </div>
        </div>
      )}
    </section>
  );
}
