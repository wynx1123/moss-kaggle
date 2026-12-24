import React, { useEffect, useMemo, useState } from 'react';
import {
  X,
  Copy,
  Download,
  Star,
  Trash2,
  Sparkles,
  RotateCcw,
  ImagePlus,
  Brush,
  Folder,
  Tag,
  Plus,
  Cloud,
  CloudUpload,
  CloudOff,
  ExternalLink,
  Check,
  Settings,
  Loader2,
  Film,
  Scissors,
} from 'lucide-react';
import { isVideoMedia, formatDuration, gallerySourceLabel } from '../mediaUtils.js';
import GlassConfirmModal from './GlassConfirmModal.jsx';
import LineagePanel from './LineagePanel.jsx';
import { formatShareLink, parseTagInput } from '../galleryUtils.js';

function formatSyncTime(value) {
  if (!value) return '';
  const num = Number(value);
  const date = Number.isFinite(num)
    ? new Date(num > 1e12 ? num : num * 1000)
    : new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  return date.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
}

export default function LightboxModal({
  item,
  projects = [],
  cloudConfig = null,
  onClose,
  onReuse,
  onSendToEdit,
  onSendToVideo,
  onSeedVR2,
  onExtractFrames,
  onToggleFavorite,
  onUpdateMetadata,
  onPushToCloud,
  onDeleteCloudCopy,
  onOpenCloudConfig,
  onDelete,
  onToast,
  onSelectItem,
}) {
  const [tagDraft, setTagDraft] = useState('');
  const [savingMeta, setSavingMeta] = useState(false);
  const [pushingCloud, setPushingCloud] = useState(false);
  const [copiedFmt, setCopiedFmt] = useState('');
  const [deleteConfirmOpen, setDeleteConfirmOpen] = useState(false);
  const [cloudDeleteConfirmOpen, setCloudDeleteConfirmOpen] = useState(false);
  const [playbackError, setPlaybackError] = useState(false);

  useEffect(() => {
    setTagDraft('');
    setCopiedFmt('');
    setDeleteConfirmOpen(false);
    setCloudDeleteConfirmOpen(false);
    setPlaybackError(false);
  }, [item?.provider, item?.name, item?.url]);

  useEffect(() => {
    if (!item) return undefined;
    const onKeyDown = (e) => {
      if (e.key === 'Escape' && !deleteConfirmOpen && !cloudDeleteConfirmOpen) {
        onClose?.();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [item, deleteConfirmOpen, cloudDeleteConfirmOpen, onClose]);

  const projectOptions = useMemo(() => {
    const names = new Set();
    for (const p of Array.isArray(projects) ? projects : []) {
      const n = typeof p === 'string' ? p : p?.name;
      if (n) names.add(n);
    }
    if (item?.project) names.add(item.project);
    return [...names].sort((a, b) => a.localeCompare(b, 'zh-CN'));
  }, [projects, item?.project]);

  if (!item) return null;

  const canEditMeta = Boolean(item.name);
  const tags = Array.isArray(item.tags) ? item.tags : [];
  const preferredFormat = cloudConfig?.link_format || 'url';
  const previewSrc = item.previewUrl || item.url;
  const video = isVideoMedia(item);
  const mediaReuse = video || item.job_type === 'video' || item.job_type === 'seedvr2' || item.operation === 'seedvr2';
  const providerLabel = gallerySourceLabel(item);

  const handleProjectChange = async (nextProject) => {
    if (!canEditMeta || !onUpdateMetadata) return;
    setSavingMeta(true);
    try {
      await onUpdateMetadata(item, { project: nextProject });
    } finally {
      setSavingMeta(false);
    }
  };

  const handleAddTags = async (e) => {
    e?.preventDefault?.();
    if (!canEditMeta || !onUpdateMetadata) return;
    const incoming = parseTagInput(tagDraft);
    if (!incoming.length) return;
    const merged = parseTagInput([...tags, ...incoming]);
    setTagDraft('');
    setSavingMeta(true);
    try {
      await onUpdateMetadata(item, { tags: merged });
    } finally {
      setSavingMeta(false);
    }
  };

  const handleRemoveTag = async (tagToRemove) => {
    if (!canEditMeta || !onUpdateMetadata) return;
    const next = tags.filter((t) => t !== tagToRemove);
    setSavingMeta(true);
    try {
      await onUpdateMetadata(item, { tags: next });
    } finally {
      setSavingMeta(false);
    }
  };

  const handleCopyShare = async (fmt) => {
    if (!item.cloud_url) return;
    const text = formatShareLink(item.cloud_url, fmt, item.basePrompt || item.prompt || item.name || 'MOSS image');
    try {
      await navigator.clipboard?.writeText(text);
      setCopiedFmt(fmt);
      setTimeout(() => setCopiedFmt((cur) => (cur === fmt ? '' : cur)), 1800);
      const label = fmt === 'markdown' ? 'Markdown' : fmt === 'bbcode' ? 'BBCode' : 'URL';
      onToast?.(`已复制 ${label} 云端外链`, 'good');
    } catch {
      onToast?.('剪贴板写入失败，请手动复制', 'bad');
    }
  };

  const handlePushCloud = async () => {
    if (!canEditMeta || !onPushToCloud || pushingCloud) return;
    setPushingCloud(true);
    try {
      await onPushToCloud(item);
    } finally {
      setPushingCloud(false);
    }
  };

  return (
    <>
      <div className="ms-modal-backdrop" onClick={onClose}>
        <div className="ms-modal" style={{ width: 'min(1160px, 100%)' }} onClick={(e) => e.stopPropagation()}>
          <div className="ms-modal-head">
            <h2>
              <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', maxWidth: 420 }}>
                {item.name || '作品预览'}
              </span>
              <span className="ms-tag accent">{providerLabel}</span>
              {item.cloud_url && (
                <span className="ms-tag good">
                  <Cloud size={11} /> 已上云
                </span>
              )}
            </h2>
            <div className="ms-row">
              <button
                type="button"
                className="ms-btn ms-btn-sm"
                style={{ color: item.favorite ? 'var(--ms-amber)' : undefined }}
                onClick={() => onToggleFavorite?.(item)}
              >
                <Star size={14} fill={item.favorite ? 'currentColor' : 'none'} /> {item.favorite ? '已收藏' : '收藏'}
              </button>
              <a className="ms-btn ms-btn-sm" href={item.url} download={item.name || 'moss.png'}>
                <Download size={14} /> 下载原文件
              </a>
              <button type="button" className="ms-btn ms-btn-ghost ms-btn-sm" onClick={onClose} aria-label="关闭">
                <X size={16} />
              </button>
            </div>
          </div>

          <div className="ms-modal-body">
            <div className="ms-draw-grid" style={{ gridTemplateColumns: 'minmax(0, 1.32fr) minmax(290px, 0.9fr)' }}>
              <div className="ms-stage" style={{ minHeight: 440 }}>
                {video ? <div className="ms-stack" style={{ width: '100%' }}>
                  <video key={`${item.provider}:${item.name}`} src={item.url} poster={item.thumbUrl || undefined} controls playsInline preload="metadata"
                    onError={() => setPlaybackError(true)} onCanPlay={() => setPlaybackError(false)}
                    style={{ maxHeight: '72vh', width: '100%' }} aria-label="视频作品预览" />
                  {playbackError && <p role="alert" className="ms-alert warn">浏览器无法播放这段视频，请下载原文件查看。</p>}
                </div> : <img
                  key={`${item.provider || 'kaggle'}:${item.name || ''}:${previewSrc || ''}`}
                  src={previewSrc}
                  alt={item.basePrompt || item.prompt || ''}
                  style={{ cursor: 'default', maxHeight: '72vh' }}
                  onError={(e) => {
                    if (item.url && e.currentTarget.dataset.fallbackDone !== '1') {
                      e.currentTarget.dataset.fallbackDone = '1';
                      e.currentTarget.src = item.url;
                    }
                  }}
                />}
              </div>

              <div className="ms-stack">
                <LineagePanel item={item} onSelect={onSelectItem}/>
                <div className="ms-row">
                  {video && <span className="ms-tag accent"><Film size={12} /> {formatDuration(item.duration_sec)} {item.fps ? `· ${item.fps} fps` : ''}</span>}
                  {item.size && <span className="ms-tag ms-mono">{item.size}</span>}
                  {item.steps && <span className="ms-tag ms-mono">{item.steps} 步</span>}
                  {item.seed != null && item.seed !== '' && <span className="ms-tag ms-mono">Seed {item.seed}</span>}
                  {item.wf && <span className="ms-tag">工作流：{item.wf}</span>}
                  {item.upscale && <span className="ms-tag good">2× 放大</span>}
                </div>

                {/* Project Folder & Tags Editor */}
                {canEditMeta && onUpdateMetadata && (
                  <div className="ms-meta-box">
                    <div className="ms-stack" style={{ gap: 10 }}>
                      <div>
                        <label className="ms-label" htmlFor="lb-project-select">
                          <span className="ms-row" style={{ gap: 5 }}>
                            <Folder size={13} /> 所属项目文件夹
                          </span>
                          {savingMeta && <span className="ms-hint" style={{ margin: 0 }}>保存中…</span>}
                        </label>
                        <select
                          id="lb-project-select"
                          className="ms-select"
                          value={item.project || ''}
                          disabled={savingMeta}
                          onChange={(e) => handleProjectChange(e.target.value)}
                          style={{ padding: '7px 10px', fontSize: '0.84rem' }}
                        >
                          <option value="">未分类</option>
                          {projectOptions.map((name) => (
                            <option key={name} value={name}>{name}</option>
                          ))}
                        </select>
                      </div>

                      <div>
                        <div className="ms-label">
                          <span className="ms-row" style={{ gap: 5 }}>
                            <Tag size={13} /> 标签（{tags.length}/30）
                          </span>
                        </div>
                        {tags.length > 0 && (
                          <div className="ms-row" style={{ gap: 5, marginBottom: 7 }}>
                            {tags.map((t) => (
                              <span key={t} className="ms-tag accent" style={{ gap: 5 }}>
                                #{t}
                                <button
                                  type="button"
                                  className="ms-tag-remove"
                                  disabled={savingMeta}
                                  onClick={() => handleRemoveTag(t)}
                                  title={`移除标签 ${t}`}
                                  aria-label={`移除标签 ${t}`}
                                >
                                  <X size={11} />
                                </button>
                              </span>
                            ))}
                          </div>
                        )}
                        <form className="ms-row" style={{ gap: 6, flexWrap: 'nowrap' }} onSubmit={handleAddTags}>
                          <input
                            className="ms-input"
                            style={{ padding: '6px 9px', fontSize: '0.82rem' }}
                            value={tagDraft}
                            onChange={(e) => setTagDraft(e.target.value)}
                            placeholder="输入标签（逗号或空格分隔）…"
                            disabled={savingMeta}
                          />
                          <button
                            type="submit"
                            className="ms-btn ms-btn-sm"
                            disabled={savingMeta || !tagDraft.trim()}
                          >
                            <Plus size={13} /> 添加
                          </button>
                        </form>
                      </div>
                    </div>
                  </div>
                )}

                {/* Cloud Gallery (0-RTT/JSimages / R2) Section */}
                {canEditMeta && !video && (
                  <div className="ms-cloud-box">
                    <div className="ms-row" style={{ justifyContent: 'space-between', marginBottom: 8 }}>
                      <span className="ms-row" style={{ gap: 6, fontSize: '0.82rem', fontWeight: 650 }}>
                        <Cloud size={14} style={{ color: item.cloud_url ? 'var(--ms-good)' : 'var(--ms-accent)' }} />
                        云端图库（JSimages / R2）
                      </span>
                      {item.cloud_url ? (
                        <span className="ms-tag good">
                          已同步{item.cloud_synced_at ? ` · ${formatSyncTime(item.cloud_synced_at)}` : ''}
                        </span>
                      ) : (
                        <span className="ms-tag">{cloudConfig?.enabled ? '未同步' : '未启用'}</span>
                      )}
                    </div>

                    {item.cloud_url ? (
                      <div className="ms-stack" style={{ gap: 8 }}>
                        <div className="ms-row" style={{ gap: 6, flexWrap: 'nowrap' }}>
                          <input
                            className="ms-input ms-mono"
                            readOnly
                            value={item.cloud_url}
                            style={{ padding: '6px 9px', fontSize: '0.76rem' }}
                            onFocus={(e) => e.target.select()}
                          />
                          <a
                            className="ms-btn ms-btn-sm"
                            href={item.cloud_url}
                            target="_blank"
                            rel="noreferrer"
                            title="新标签页打开 CDN 原图"
                          >
                            <ExternalLink size={13} />
                          </a>
                        </div>
                        <div className="ms-row" style={{ justifyContent: 'space-between', gap: 6 }}>
                          <div className="ms-row" style={{ gap: 5 }}>
                            {[
                              ['url', 'URL'],
                              ['markdown', 'Markdown'],
                              ['bbcode', 'BBCode'],
                            ].map(([fmt, label]) => (
                              <button
                                key={fmt}
                                type="button"
                                className={`ms-btn ms-btn-sm ${preferredFormat === fmt ? 'ms-btn-primary' : ''}`}
                                onClick={() => handleCopyShare(fmt)}
                              >
                                {copiedFmt === fmt ? <Check size={12} /> : <Copy size={12} />} {label}
                              </button>
                            ))}
                          </div>
                          {onDeleteCloudCopy && (
                            <button
                              type="button"
                              className="ms-btn ms-btn-danger ms-btn-sm"
                              onClick={() => setCloudDeleteConfirmOpen(true)}
                            >
                              <CloudOff size={12} /> 清理云端副本
                            </button>
                          )}
                        </div>
                      </div>
                    ) : (
                      <div className="ms-row" style={{ justifyContent: 'space-between' }}>
                        <button
                          type="button"
                          className="ms-btn ms-btn-primary ms-btn-sm"
                          disabled={pushingCloud || !onPushToCloud}
                          onClick={handlePushCloud}
                        >
                          {pushingCloud ? <Loader2 size={13} className="ms-spin" /> : <CloudUpload size={13} />}
                          {pushingCloud ? '推送中…' : '推送到云端图库 (JSimages)'}
                        </button>
                        {!cloudConfig?.enabled && onOpenCloudConfig && (
                          <button
                            type="button"
                            className="ms-btn ms-btn-ghost ms-btn-sm"
                            onClick={onOpenCloudConfig}
                          >
                            <Settings size={13} /> 去配置
                          </button>
                        )}
                      </div>
                    )}
                  </div>
                )}

                <div>
                  <div className="ms-label">
                    <span>提示词</span>
                    {(item.basePrompt || item.prompt) && (
                      <button
                        type="button"
                        className="ms-btn ms-btn-ghost ms-btn-sm"
                        onClick={() => {
                          navigator.clipboard?.writeText(item.basePrompt || item.prompt);
                          onToast?.('已复制提示词');
                        }}
                      >
                        <Copy size={12} /> 复制
                      </button>
                    )}
                  </div>
                  <textarea
                    className="ms-textarea ms-mono"
                    readOnly
                    value={item.basePrompt || item.prompt || ''}
                    style={{ minHeight: 96 }}
                  />
                </div>

                {item.neg && (
                  <div>
                    <label className="ms-label">负向提示词</label>
                    <textarea className="ms-textarea ms-mono" readOnly value={item.neg} style={{ minHeight: 58 }} />
                  </div>
                )}

                {item.artist && (
                  <div className="ms-alert info">
                    <span>画师串：{typeof item.artist === 'string' ? item.artist : item.artist.name || item.artist.prompt}</span>
                  </div>
                )}

                <div className="ms-row" style={{ marginTop: 'auto', paddingTop: 4 }}>
                  <button
                    type="button"
                    className="ms-btn ms-btn-primary"
                    onClick={() => {
                      onReuse?.(item);
                      onClose?.();
                    }}
                  >
                    {mediaReuse ? <><Sparkles size={14} /> 复用参数</> : <><RotateCcw size={14} /> 一键复现</>}
                  </button>
                  {!video && <button
                    type="button"
                    className="ms-btn"
                    onClick={() => {
                      onSendToEdit?.(item, 'img2img');
                      onClose?.();
                    }}
                  >
                    <ImagePlus size={14} /> 图生图
                  </button>}
                  {!video && <button
                    type="button"
                    className="ms-btn"
                    onClick={() => {
                      onSendToEdit?.(item, 'inpaint');
                      onClose?.();
                    }}
                  >
                    <Brush size={14} /> 局部重绘
                  </button>}
                  {onSendToVideo && <button type="button" className="ms-btn" onClick={() => { onSendToVideo(item); onClose?.(); }}><Film size={14} /> {video ? '尾段续写' : '送入视频工坊'}</button>}
                  {onSeedVR2 && <button type="button" className="ms-btn" onClick={() => { onSeedVR2(item); onClose?.(); }}><Sparkles size={14} /> SeedVR2 精修</button>}
                  {video && onExtractFrames && <button type="button" className="ms-btn" onClick={() => onExtractFrames(item)}><Scissors size={14} /> 抽末帧到创作台</button>}
                  {item.name && (
                    <button
                      type="button"
                      className="ms-btn ms-btn-danger"
                      onClick={() => setDeleteConfirmOpen(true)}
                    >
                      <Trash2 size={14} /> 永久删除
                    </button>
                  )}
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>

      {/* Delete Work Confirmation */}
      <GlassConfirmModal
        open={deleteConfirmOpen}
        title="永久删除这张作品？"
        description={`将永久删除「${item.name || '当前作品'}」并写入防复活标记，避免旧缓存重新拉回。`}
        confirmLabel="确认永久删除"
        tone="danger"
        checkboxLabel={item.cloud_url ? '同时删除云端 JSimages / R2 副本' : ''}
        checkboxHint={item.cloud_url ? '勾选后会向已配置的云图床发起远端删除请求。' : ''}
        defaultChecked={Boolean(item.cloud_url && cloudConfig?.delete_remote_on_delete)}
        onCancel={() => setDeleteConfirmOpen(false)}
        onConfirm={async ({ checked }) => {
          await onDelete?.(item, { deleteCloud: Boolean(item.cloud_url && checked) });
          setDeleteConfirmOpen(false);
          onClose?.();
        }}
      />

      {/* Delete Cloud Copy Only Confirmation */}
      <GlassConfirmModal
        open={cloudDeleteConfirmOpen}
        title="清理云端图库副本？"
        description="仅从外置 JSimages / Cloudflare R2 图床移除该图片，MOSS 本地/跨平台图库原图与元数据将完整保留。"
        confirmLabel="清理云端副本"
        tone="danger"
        onCancel={() => setCloudDeleteConfirmOpen(false)}
        onConfirm={async () => {
          await onDeleteCloudCopy?.(item);
          setCloudDeleteConfirmOpen(false);
        }}
      />
    </>
  );
}
