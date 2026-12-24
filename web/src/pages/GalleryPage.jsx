import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Image as ImageIcon,
  Search,
  Star,
  Trash2,
  RefreshCw,
  CheckSquare,
  Square,
  Copy,
  RotateCcw,
  Download,
  Folder,
  FolderPlus,
  FolderOpen,
  FolderInput,
  Pencil,
  Check,
  X,
  Cloud,
  CloudUpload,
  Upload,
  Archive,
  Tag,
  CheckCheck,
  Loader2,
  Film,
} from 'lucide-react';
import { acceptsMediaFile, isVideoMedia, formatDuration, gallerySourceLabel } from '../mediaUtils.js';
import GlassConfirmModal from '../components/GlassConfirmModal.jsx';
import {
  collectGalleryTags,
  filterGalleryItems,
  formatShareLink,
  mergeProjectSummaries,
  parseTagInput,
  validateProjectName,
} from '../galleryUtils.js';

export default function GalleryPage({
  items = [],
  projects = [],
  cloudConfig = null,
  loading = false,
  onRefresh,
  onToggleFavorite,
  onDeleteItems,
  onReuseItem,
  onOpenLightbox,
  onCreateProject,
  onRenameProject,
  onDeleteProject,
  onBatchMove,
  onBatchTag,
  onBatchFavorite,
  onBatchZip,
  onBatchCloudPush,
  onImportFiles,
  onOpenCloudConfig,
  onToast,
}) {
  const [query, setQuery] = useState('');
  const [providerFilter, setProviderFilter] = useState('all');
  const [projectFilter, setProjectFilter] = useState('all');
  const [tagFilter, setTagFilter] = useState('');
  const [onlyFav, setOnlyFav] = useState(false);
  const [onlyCloud, setOnlyCloud] = useState(false);
  const [mediaFilter, setMediaFilter] = useState('all');

  const [selectMode, setSelectMode] = useState(false);
  const [selectedKeys, setSelectedKeys] = useState(() => new Set());

  // Project inline create / rename / delete states
  const [creatingProject, setCreatingProject] = useState(false);
  const [newProjectName, setNewProjectName] = useState('');
  const [projectError, setProjectError] = useState('');
  const [renamingProject, setRenamingProject] = useState(false);
  const [renameDraft, setRenameDraft] = useState('');
  const [projectBusy, setProjectBusy] = useState(false);
  const [deleteProjectTarget, setDeleteProjectTarget] = useState('');

  // Batch toolbar states
  const [moveTargetProject, setMoveTargetProject] = useState('');
  const [batchTagOpen, setBatchTagOpen] = useState(false);
  const [batchTagInput, setBatchTagInput] = useState('');
  const [batchBusy, setBatchBusy] = useState('');
  const [batchDeleteOpen, setBatchDeleteOpen] = useState(false);

  // Import & drag-drop states
  const [importing, setImporting] = useState(false);
  const [dragActive, setDragActive] = useState(false);
  const dragDepthRef = useRef(0);
  const fileInputRef = useRef(null);

  // Copy feedback on cloud badges
  const [copiedKey, setCopiedKey] = useState('');

  const keyOf = (it) => `${it.provider || 'kaggle'}:${it.name}`;

  const projectSummary = useMemo(
    () => mergeProjectSummaries(items, projects),
    [items, projects],
  );

  const allTags = useMemo(() => collectGalleryTags(items), [items]);
  const hasImported = useMemo(() => items.some((it) => it.provider === 'imported'), [items]);

  const filtered = useMemo(
    () =>
      filterGalleryItems(items, {
        query,
        providerFilter,
        projectFilter,
        tagFilter,
        onlyFav,
        onlyCloud,
        mediaFilter,
      }),
    [items, query, providerFilter, projectFilter, tagFilter, onlyFav, onlyCloud, mediaFilter],
  );

  const activeProjectTarget =
    projectFilter !== 'all' && projectFilter !== '__none__' ? projectFilter : '';

  const selectedItems = useMemo(
    () => filtered.filter((it) => selectedKeys.has(keyOf(it))),
    [filtered, selectedKeys],
  );

  const allFilteredSelected =
    filtered.length > 0 && selectedItems.length === filtered.length;

  const selectedHasCloud = useMemo(
    () => selectedItems.some((it) => Boolean(it.cloud_url)),
    [selectedItems],
  );

  const allSelectedFav = useMemo(
    () => selectedItems.length > 0 && selectedItems.every((it) => Boolean(it.favorite)),
    [selectedItems],
  );

  // Handle files import (file picker, drag-and-drop, Ctrl+V paste)
  const triggerImportFiles = useCallback(
    async (rawFiles) => {
      if (!onImportFiles || importing) return;
      const imageFiles = Array.from(rawFiles || []).filter(
        acceptsMediaFile,
      );
      if (!imageFiles.length) {
        onToast?.('请选择 PNG / JPG / WebP 图片或 MP4 / WebM 视频', 'bad');
        return;
      }
      setImporting(true);
      try {
        await onImportFiles(imageFiles, activeProjectTarget);
      } finally {
        setImporting(false);
      }
    },
    [onImportFiles, importing, activeProjectTarget, onToast],
  );

  // Ctrl+V paste image directly into currently active project folder
  useEffect(() => {
    const onPaste = (e) => {
      const cd = e.clipboardData;
      if (!cd) return;
      const files = [];
      if (cd.items) {
        for (const item of Array.from(cd.items)) {
          if (item.kind === 'file') {
            const file = item.getAsFile();
            if (acceptsMediaFile(file)) files.push(file);
          }
        }
      }
      if (!files.length && cd.files?.length) {
        for (const f of Array.from(cd.files)) {
          if (acceptsMediaFile(f)) files.push(f);
        }
      }
      if (!files.length) return;
      e.preventDefault();
      void triggerImportFiles(files);
    };
    window.addEventListener('paste', onPaste);
    return () => window.removeEventListener('paste', onPaste);
  }, [triggerImportFiles]);

  const toggleSelect = (it) => {
    const k = keyOf(it);
    setSelectedKeys((prev) => {
      const next = new Set(prev);
      if (next.has(k)) next.delete(k);
      else next.add(k);
      return next;
    });
  };

  const handleToggleSelectAll = () => {
    if (allFilteredSelected) {
      setSelectedKeys(new Set());
    } else {
      setSelectedKeys(new Set(filtered.map(keyOf)));
    }
  };

  // Project Folder CRUD
  const handleCreateProjectSubmit = async (e) => {
    e.preventDefault();
    const res = validateProjectName(newProjectName);
    if (!res.ok) {
      setProjectError(res.error);
      return;
    }
    if (projectSummary.projects.some((p) => p.name === res.name)) {
      setProjectError('同名项目文件夹已存在');
      return;
    }
    setProjectBusy(true);
    setProjectError('');
    try {
      await onCreateProject?.(res.name);
      setNewProjectName('');
      setCreatingProject(false);
      setProjectFilter(res.name);
    } catch (err) {
      setProjectError(err?.message || '新建项目失败');
    } finally {
      setProjectBusy(false);
    }
  };

  const handleRenameProjectSubmit = async (e) => {
    e.preventDefault();
    if (!activeProjectTarget) return;
    const res = validateProjectName(renameDraft);
    if (!res.ok) {
      setProjectError(res.error);
      return;
    }
    if (res.name === activeProjectTarget) {
      setRenamingProject(false);
      setProjectError('');
      return;
    }
    if (projectSummary.projects.some((p) => p.name === res.name)) {
      setProjectError('目标项目名称已存在');
      return;
    }
    setProjectBusy(true);
    setProjectError('');
    try {
      await onRenameProject?.(activeProjectTarget, res.name);
      setProjectFilter(res.name);
      setRenamingProject(false);
    } catch (err) {
      setProjectError(err?.message || '重命名失败');
    } finally {
      setProjectBusy(false);
    }
  };

  // Batch handlers
  const runBatchAction = async (key, fn, { clearSelection = false } = {}) => {
    if (!selectedItems.length || batchBusy) return;
    setBatchBusy(key);
    try {
      await fn(selectedItems);
      if (clearSelection) {
        setSelectedKeys(new Set());
      }
    } finally {
      setBatchBusy('');
    }
  };

  const handleBatchTagSubmit = async (e) => {
    e.preventDefault();
    const tags = parseTagInput(batchTagInput);
    if (!tags.length) {
      onToast?.('请输入至少一个标签（支持逗号、空格或换行分隔）', 'bad');
      return;
    }
    await runBatchAction('tag', async (targets) => {
      await onBatchTag?.(targets, tags);
      setBatchTagInput('');
      setBatchTagOpen(false);
    });
  };

  const handleCopyCloudLink = async (e, item) => {
    e.stopPropagation();
    if (!item.cloud_url) return;
    const fmt = cloudConfig?.link_format || 'url';
    const text = formatShareLink(item.cloud_url, fmt, item.basePrompt || item.prompt || item.name || 'Koma Studio');
    try {
      await navigator.clipboard?.writeText(text);
      const k = keyOf(item);
      setCopiedKey(k);
      setTimeout(() => setCopiedKey((cur) => (cur === k ? '' : cur)), 1600);
      const label = fmt === 'markdown' ? 'Markdown' : fmt === 'bbcode' ? 'BBCode' : 'URL';
      onToast?.(`已复制云端链接（${label}）`, 'good');
    } catch {
      onToast?.('剪贴板写入失败', 'bad');
    }
  };

  // Drag-and-drop handlers
  const handleDragEnter = (e) => {
    if (!e.dataTransfer?.types?.includes('Files')) return;
    e.preventDefault();
    dragDepthRef.current += 1;
    setDragActive(true);
  };

  const handleDragOver = (e) => {
    if (!e.dataTransfer?.types?.includes('Files')) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'copy';
  };

  const handleDragLeave = (e) => {
    if (!e.dataTransfer?.types?.includes('Files')) return;
    e.preventDefault();
    dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
    if (dragDepthRef.current === 0) setDragActive(false);
  };

  const handleDrop = (e) => {
    e.preventDefault();
    dragDepthRef.current = 0;
    setDragActive(false);
    if (e.dataTransfer?.files?.length) {
      void triggerImportFiles(e.dataTransfer.files);
    }
  };

  const handleCardPointerMove = (e) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const mx = ((e.clientX - rect.left) / Math.max(rect.width, 1)) * 100;
    const my = ((e.clientY - rect.top) / Math.max(rect.height, 1)) * 100;
    e.currentTarget.style.setProperty('--mx', `${mx.toFixed(1)}%`);
    e.currentTarget.style.setProperty('--my', `${my.toFixed(1)}%`);
  };

  return (
    <div
      className={`ms-stack ms-gallery-dropwrap ${dragActive ? 'drag-active' : ''}`}
      onDragEnter={handleDragEnter}
      onDragOver={handleDragOver}
      onDragLeave={handleDragLeave}
      onDrop={handleDrop}
    >
      {/* Hidden File Import Input */}
      <input
        ref={fileInputRef}
        type="file"
        accept="image/png,image/jpeg,image/webp,video/mp4,video/webm,.mp4,.webm"
        multiple
        hidden
        onChange={(e) => {
          if (e.target.files?.length) void triggerImportFiles(e.target.files);
          e.target.value = '';
        }}
      />

      {/* Drag-and-drop Overlay */}
      {dragActive && (
        <div className="ms-drop-overlay" aria-live="polite">
          <div className="ms-drop-overlay-card">
            <Upload size={28} style={{ color: 'var(--ms-accent)' }} />
            <strong>松开即可导入作品到图库</strong>
            <span>
              {activeProjectTarget
                ? `目标项目文件夹：「${activeProjectTarget}」`
                : '将导入到「未分类」（支持 PNG / JPG / WebP，也支持 Ctrl+V 粘贴）'}
            </span>
          </div>
        </div>
      )}

      {/* Header */}
      <div className="ms-page-head">
        <div>
          <h1>
            作品图库 · {filtered.length !== items.length ? `${filtered.length} / ${items.length}` : items.length}
          </h1>
        </div>
        <div className="ms-row">
          {onOpenCloudConfig && (
            <button
              type="button"
              className="ms-btn ms-btn-sm"
              onClick={onOpenCloudConfig}
              title="配置 0-RTT/JSimages / Cloudflare R2 云端图库"
            >
              <span className={`ms-cloud-dot ${cloudConfig?.enabled ? 'on' : ''}`} />
              <Cloud size={13} />
              云端图库 (JSimages)
            </button>
          )}
          {onImportFiles && (
            <button
              type="button"
              className="ms-btn ms-btn-sm"
              disabled={importing}
              onClick={() => fileInputRef.current?.click()}
              title={activeProjectTarget ? `上传导入至项目「${activeProjectTarget}」（也支持拖拽或 Ctrl+V）` : '上传导入图片（也支持拖拽或 Ctrl+V）'}
            >
              {importing ? <Loader2 size={13} className="ms-spin" /> : <Upload size={13} />}
              {importing ? '导入中…' : '上传导入'}
            </button>
          )}
          <button type="button" className="ms-btn ms-btn-sm" onClick={onRefresh} disabled={loading}>
            <RefreshCw size={13} className={loading ? 'ms-spin' : ''} /> 刷新
          </button>
          <button
            type="button"
            className={`ms-btn ms-btn-sm ${selectMode ? 'ms-btn-primary' : ''}`}
            onClick={() => {
              setSelectMode((v) => !v);
              setSelectedKeys(new Set());
              setBatchTagOpen(false);
            }}
          >
            <CheckSquare size={13} /> {selectMode ? '退出批量' : '批量管理'}
          </button>
        </div>
      </div>

      {/* Project Folders Bar */}
      <div className="ms-card ms-project-bar">
        <div className="ms-project-pills">
          <button
            type="button"
            className={`ms-project-pill ${projectFilter === 'all' ? 'active' : ''}`}
            onClick={() => {
              setProjectFilter('all');
              setRenamingProject(false);
              setProjectError('');
            }}
          >
            <FolderOpen size={14} />
            <span>全部作品</span>
            <span className="ms-project-count">{projectSummary.total}</span>
          </button>

          <button
            type="button"
            className={`ms-project-pill ${projectFilter === '__none__' ? 'active' : ''}`}
            onClick={() => {
              setProjectFilter('__none__');
              setRenamingProject(false);
              setProjectError('');
            }}
          >
            <Folder size={14} />
            <span>未分类</span>
            <span className="ms-project-count">{projectSummary.uncategorized}</span>
          </button>

          {projectSummary.projects.map((proj) => (
            <button
              key={proj.name}
              type="button"
              className={`ms-project-pill ${projectFilter === proj.name ? 'active' : ''}`}
              onClick={() => {
                setProjectFilter(proj.name);
                setRenamingProject(false);
                setProjectError('');
              }}
            >
              <Folder size={14} />
              <span>{proj.name}</span>
              <span className="ms-project-count">{proj.count}</span>
            </button>
          ))}

          {/* Inline Create Project */}
          {onCreateProject && !creatingProject && (
            <button
              type="button"
              className="ms-project-pill ms-project-add-btn"
              onClick={() => {
                setCreatingProject(true);
                setRenamingProject(false);
                setNewProjectName('');
                setProjectError('');
              }}
            >
              <FolderPlus size={14} />
              <span>+ 新建项目</span>
            </button>
          )}

          {creatingProject && (
            <form className="ms-project-inline-form" onSubmit={handleCreateProjectSubmit}>
              <input
                className="ms-input"
                style={{ width: 170, padding: '4px 9px', fontSize: '0.8rem' }}
                value={newProjectName}
                autoFocus
                maxLength={80}
                placeholder="输入项目名称…"
                disabled={projectBusy}
                onChange={(e) => {
                  setNewProjectName(e.target.value);
                  setProjectError('');
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Escape') {
                    setCreatingProject(false);
                    setProjectError('');
                  }
                }}
              />
              <button type="submit" className="ms-btn ms-btn-primary ms-btn-sm" disabled={projectBusy}>
                <Check size={12} />
              </button>
              <button
                type="button"
                className="ms-btn ms-btn-ghost ms-btn-sm"
                disabled={projectBusy}
                onClick={() => {
                  setCreatingProject(false);
                  setProjectError('');
                }}
              >
                <X size={12} />
              </button>
            </form>
          )}
        </div>

        {/* Active Project Controls (Rename / Delete) */}
        {activeProjectTarget && (onRenameProject || onDeleteProject) && (
          <div className="ms-project-actions">
            {renamingProject ? (
              <form className="ms-project-inline-form" onSubmit={handleRenameProjectSubmit}>
                <input
                  className="ms-input"
                  style={{ width: 170, padding: '4px 9px', fontSize: '0.8rem' }}
                  value={renameDraft}
                  autoFocus
                  maxLength={80}
                  disabled={projectBusy}
                  onChange={(e) => {
                    setRenameDraft(e.target.value);
                    setProjectError('');
                  }}
                  onKeyDown={(e) => {
                    if (e.key === 'Escape') {
                      setRenamingProject(false);
                      setProjectError('');
                    }
                  }}
                />
                <button type="submit" className="ms-btn ms-btn-primary ms-btn-sm" disabled={projectBusy}>
                  <Check size={12} /> 保存
                </button>
                <button
                  type="button"
                  className="ms-btn ms-btn-ghost ms-btn-sm"
                  disabled={projectBusy}
                  onClick={() => {
                    setRenamingProject(false);
                    setProjectError('');
                  }}
                >
                  <X size={12} />
                </button>
              </form>
            ) : (
              <div className="ms-row" style={{ gap: 6 }}>
                {onRenameProject && (
                  <button
                    type="button"
                    className="ms-btn ms-btn-ghost ms-btn-sm"
                    onClick={() => {
                      setRenameDraft(activeProjectTarget);
                      setRenamingProject(true);
                      setCreatingProject(false);
                      setProjectError('');
                    }}
                  >
                    <Pencil size={12} /> 重命名「{activeProjectTarget}」
                  </button>
                )}
                {onDeleteProject && (
                  <button
                    type="button"
                    className="ms-btn ms-btn-danger ms-btn-sm"
                    onClick={() => setDeleteProjectTarget(activeProjectTarget)}
                  >
                    <Trash2 size={12} /> 删除项目
                  </button>
                )}
              </div>
            )}
          </div>
        )}

        {projectError && (
          <div className="ms-alert error" style={{ marginTop: 8, padding: '6px 10px' }}>
            {projectError}
          </div>
        )}
      </div>

      {/* Search, Platform, Favorite, Cloud & Tag Filter Bar */}
      <div className="ms-card ms-stack" style={{ gap: 10 }}>
        <div className="ms-row" aria-label="作品类型">
          {[['all', '全部作品'], ['image', '图像'], ['video', '视频']].map(([id, label]) => <button key={id} type="button" className={`ms-chip ${mediaFilter === id ? 'active' : ''}`} onClick={() => setMediaFilter(id)}>{label}</button>)}
        </div>
        <div className="ms-row" style={{ justifyContent: 'space-between' }}>
          <div className="ms-row" style={{ flex: 1, minWidth: 220 }}>
            <Search size={15} style={{ color: 'var(--ms-ink-3)' }} />
            <input
              className="ms-input"
              style={{ flex: 1 }}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="搜索提示词、标签、项目、工作流或 Seed…"
            />
          </div>
          <div className="ms-row">
            {[
              ['all', '全部'],
              ['kaggle', 'Kaggle'],
              ['colab', 'Colab'],
              ...(hasImported ? [['imported', '导入']] : []),
            ].map(([id, label]) => (
              <button
                key={id}
                type="button"
                className={`ms-chip ${providerFilter === id ? 'active' : ''}`}
                onClick={() => setProviderFilter(id)}
              >
                {label}
              </button>
            ))}
            <button
              type="button"
              className={`ms-chip ${onlyFav ? 'active' : ''}`}
              onClick={() => setOnlyFav((v) => !v)}
            >
              <Star size={12} fill={onlyFav ? 'currentColor' : 'none'} /> 仅收藏
            </button>
            <button
              type="button"
              className={`ms-chip ${onlyCloud ? 'active' : ''}`}
              onClick={() => setOnlyCloud((v) => !v)}
            >
              <Cloud size={12} /> 仅云端已同步
            </button>
          </div>
        </div>

        {/* Auto-collected Tag Filter Chips */}
        {allTags.length > 0 && (
          <div className="ms-tag-filter-row">
            <span className="ms-tag-filter-label">
              <Tag size={12} /> 标签
            </span>
            {tagFilter && (
              <button
                type="button"
                className="ms-chip"
                onClick={() => setTagFilter('')}
              >
                <X size={11} /> 清除筛选
              </button>
            )}
            {allTags.slice(0, 24).map(({ tag, count }) => {
              const active = tagFilter.toLowerCase() === tag.toLowerCase();
              return (
                <button
                  key={tag}
                  type="button"
                  className={`ms-chip ms-tag-chip ${active ? 'active' : ''}`}
                  onClick={() => setTagFilter(active ? '' : tag)}
                >
                  <span>#{tag}</span>
                  <span className="ms-tag-chip-count">{count}</span>
                </button>
              );
            })}
          </div>
        )}
      </div>

      {/* Batch Action Toolbar */}
      {selectMode && (
        <div className="ms-batch-bar">
          <div className="ms-row" style={{ justifyContent: 'space-between', width: '100%' }}>
            <div className="ms-row">
              <span className="ms-tag accent ms-mono">已选 {selectedItems.length} / {filtered.length}</span>
              <button
                type="button"
                className="ms-btn ms-btn-sm"
                onClick={handleToggleSelectAll}
                disabled={filtered.length === 0}
              >
                <CheckCheck size={13} /> {allFilteredSelected ? '取消全选' : '全选当前'}
              </button>
            </div>

            <div className="ms-row">
              {/* Inline Move to Project */}
              {onBatchMove && (
                <div className="ms-row" style={{ gap: 4, flexWrap: 'nowrap' }}>
                  <select
                    className="ms-select"
                    style={{ width: 144, padding: '5px 8px', fontSize: '0.78rem' }}
                    value={moveTargetProject}
                    onChange={(e) => setMoveTargetProject(e.target.value)}
                    aria-label="选择目标项目"
                  >
                    <option value="">未分类（移出）</option>
                    {projectSummary.projects.map((p) => (
                      <option key={p.name} value={p.name}>{p.name}</option>
                    ))}
                  </select>
                  <button
                    type="button"
                    className="ms-btn ms-btn-sm"
                    disabled={!selectedItems.length || Boolean(batchBusy)}
                    onClick={() =>
                      runBatchAction('move', (targets) => onBatchMove(targets, moveTargetProject))
                    }
                  >
                    {batchBusy === 'move' ? <Loader2 size={13} className="ms-spin" /> : <FolderInput size={13} />}
                    移入项目
                  </button>
                </div>
              )}

              {onBatchTag && (
                <button
                  type="button"
                  className={`ms-btn ms-btn-sm ${batchTagOpen ? 'ms-btn-primary' : ''}`}
                  disabled={!selectedItems.length || Boolean(batchBusy)}
                  onClick={() => setBatchTagOpen((v) => !v)}
                >
                  <Tag size={13} /> 批量打标
                </button>
              )}

              {onBatchFavorite && (
                <button
                  type="button"
                  className="ms-btn ms-btn-sm"
                  disabled={!selectedItems.length || Boolean(batchBusy)}
                  onClick={() =>
                    runBatchAction('favorite', (targets) => onBatchFavorite(targets, !allSelectedFav))
                  }
                >
                  {batchBusy === 'favorite' ? (
                    <Loader2 size={13} className="ms-spin" />
                  ) : (
                    <Star size={13} fill={allSelectedFav ? 'currentColor' : 'none'} />
                  )}
                  {allSelectedFav ? '取消收藏' : '批量收藏'}
                </button>
              )}

              {onBatchZip && (
                <button
                  type="button"
                  className="ms-btn ms-btn-sm"
                  disabled={!selectedItems.length || Boolean(batchBusy)}
                  onClick={() => runBatchAction('zip', (targets) => onBatchZip(targets))}
                >
                  {batchBusy === 'zip' ? <Loader2 size={13} className="ms-spin" /> : <Archive size={13} />}
                  打包 ZIP（原文件+JSON）
                </button>
              )}

              {onBatchCloudPush && !selectedItems.some(isVideoMedia) && (
                <button
                  type="button"
                  className="ms-btn ms-btn-sm"
                  disabled={!selectedItems.length || Boolean(batchBusy)}
                  onClick={() => {
                    if (!cloudConfig?.enabled && onOpenCloudConfig) {
                      onToast?.('请先在云端图库设置中启用并配置 JSimages / R2 图床', 'bad');
                      onOpenCloudConfig();
                      return;
                    }
                    void runBatchAction('cloud', (targets) => onBatchCloudPush(targets));
                  }}
                >
                  {batchBusy === 'cloud' ? <Loader2 size={13} className="ms-spin" /> : <CloudUpload size={13} />}
                  推送到云端 (JSimages)
                </button>
              )}

              <button
                type="button"
                className="ms-btn ms-btn-danger ms-btn-sm"
                disabled={!selectedItems.length || Boolean(batchBusy)}
                onClick={() => setBatchDeleteOpen(true)}
              >
                <Trash2 size={13} /> 批量删除
              </button>
            </div>
          </div>

          {batchTagOpen && (
            <form className="ms-row" style={{ width: '100%', paddingTop: 6 }} onSubmit={handleBatchTagSubmit}>
              <input
                className="ms-input"
                style={{ flex: 1, minWidth: 200, padding: '6px 10px', fontSize: '0.82rem' }}
                value={batchTagInput}
                autoFocus
                placeholder="输入要批量添加的标签，用逗号、中文逗号或空格分隔（如：赛博, 夜景, 海报）"
                onChange={(e) => setBatchTagInput(e.target.value)}
              />
              <button
                type="submit"
                className="ms-btn ms-btn-primary ms-btn-sm"
                disabled={!batchTagInput.trim() || Boolean(batchBusy)}
              >
                {batchBusy === 'tag' ? <Loader2 size={13} className="ms-spin" /> : <Check size={13} />}
                应用到 {selectedItems.length} 张作品
              </button>
              <button
                type="button"
                className="ms-btn ms-btn-ghost ms-btn-sm"
                onClick={() => setBatchTagOpen(false)}
              >
                取消
              </button>
            </form>
          )}
        </div>
      )}

      {/* Gallery Grid / Empty State */}
      {filtered.length === 0 ? (
        <div className="ms-card" style={{ textAlign: 'center', padding: 44, color: 'var(--ms-ink-3)' }}>
          <ImageIcon size={34} style={{ opacity: 0.45, marginBottom: 8 }} />
          <p style={{ margin: 0, fontWeight: 600 }}>{loading ? '正在读取图库…' : '没有匹配的作品'}</p>
          {!loading && onImportFiles && (
            <p className="ms-hint" style={{ marginTop: 8 }}>
              拖入图片或 MP4 / WebM 视频，按 Ctrl+V 粘贴，或点击上方「上传导入」。视频上限 100 MB。
            </p>
          )}
        </div>
      ) : (
        <div className="ms-gallery-grid">
          {filtered.map((item) => {
            const k = keyOf(item);
            const checked = selectedKeys.has(k);
            const video = isVideoMedia(item);
            const mediaReuse = video || item.job_type === 'video' || item.job_type === 'seedvr2' || item.operation === 'seedvr2';
            const thumbSrc = item.thumbUrl || (!video ? item.url : '');
            const providerLabel = gallerySourceLabel(item);
            const itemTags = Array.isArray(item.tags) ? item.tags : [];

            return (
              <div
                key={k}
                className={`ms-gal-card ${checked ? 'selected' : ''}`}
                onPointerMove={handleCardPointerMove}
              >
                <div
                  className="ms-gal-thumb"
                  onClick={() => (selectMode ? toggleSelect(item) : onOpenLightbox(item))}
                >
                  {thumbSrc ? <img
                    src={thumbSrc}
                    alt={item.basePrompt || item.prompt || item.name || ''}
                    loading="lazy"
                    decoding="async"
                    onError={(e) => {
                      if (!video && item.url && e.currentTarget.dataset.fallbackDone !== '1') {
                        e.currentTarget.dataset.fallbackDone = '1';
                        e.currentTarget.src = item.url;
                      }
                    }}
                  /> : <div className="ms-media-placeholder"><Film size={42} /><span>视频作品</span></div>}
                  {video && <span className="ms-gal-media-badge"><Film size={12} /> {item.name?.toLowerCase().endsWith('.webm') ? 'WEBM' : 'MP4'} · {formatDuration(item.duration_sec)}</span>}

                  {/* Top-left platform badge */}
                  <span className="ms-gal-badge-platform">{providerLabel}</span>

                  {/* Top-right select checkbox OR 1-click cloud share badge */}
                  {selectMode ? (
                    <span
                      className={`ms-gal-select-indicator ${checked ? 'checked' : ''}`}
                      aria-hidden="true"
                    >
                      {checked ? <CheckSquare size={18} /> : <Square size={18} />}
                    </span>
                  ) : (
                    item.cloud_url && (
                      <button
                        type="button"
                        className="ms-gal-cloud-badge"
                        title={`点击复制云端链接（${cloudConfig?.link_format || 'url'}）`}
                        onClick={(e) => handleCopyCloudLink(e, item)}
                      >
                        {copiedKey === k ? <Check size={12} /> : <Cloud size={12} />}
                        <span>{copiedKey === k ? '已复制' : '已上云'}</span>
                      </button>
                    )
                  )}

                  {/* Bottom-left project pill overlay */}
                  {item.project && (
                    <button
                      type="button"
                      className="ms-gal-project-pill"
                      title={`筛选项目：${item.project}`}
                      onClick={(e) => {
                        e.stopPropagation();
                        if (selectMode) toggleSelect(item);
                        else setProjectFilter(item.project);
                      }}
                    >
                      <Folder size={11} />
                      <span>{item.project}</span>
                    </button>
                  )}
                </div>

                <div className="ms-gal-body">
                  <div className="ms-gal-prompt">{item.basePrompt || item.prompt || '（无提示词记录）'}</div>

                  {itemTags.length > 0 && (
                    <div className="ms-gal-tags">
                      {itemTags.slice(0, 3).map((t) => (
                        <button
                          key={t}
                          type="button"
                          className={`ms-gal-tag-mini ${tagFilter.toLowerCase() === t.toLowerCase() ? 'active' : ''}`}
                          onClick={() => setTagFilter(tagFilter.toLowerCase() === t.toLowerCase() ? '' : t)}
                        >
                          #{t}
                        </button>
                      ))}
                      {itemTags.length > 3 && (
                        <span className="ms-gal-tag-more">+{itemTags.length - 3}</span>
                      )}
                    </div>
                  )}

                  <div className="ms-row" style={{ justifyContent: 'space-between', marginTop: 'auto' }}>
                    <span className="ms-mono" style={{ fontSize: '0.7rem', color: 'var(--ms-ink-3)' }}>
                      {item.size || ''} {item.steps ? `· ${item.steps}步` : ''}
                    </span>
                    <div className="ms-row" style={{ gap: 2 }}>
                      <button
                        type="button"
                        className="ms-btn ms-btn-ghost ms-btn-sm"
                        style={{ padding: 4, color: item.favorite ? 'var(--ms-amber)' : 'var(--ms-ink-3)' }}
                        title="收藏"
                        onClick={() => onToggleFavorite(item)}
                      >
                        <Star size={14} fill={item.favorite ? 'currentColor' : 'none'} />
                      </button>
                      <button
                        type="button"
                        className="ms-btn ms-btn-ghost ms-btn-sm"
                        style={{ padding: 4 }}
                        title={mediaReuse ? '复用参数' : '一键复现'}
                        aria-label={mediaReuse ? '复用参数' : '一键复现'}
                        onClick={() => onReuseItem(item)}
                      >
                        {mediaReuse ? <Copy size={14} /> : <RotateCcw size={14} />}
                      </button>
                      <a
                        className="ms-btn ms-btn-ghost ms-btn-sm"
                        style={{ padding: 4 }}
                        href={item.url}
                        download={item.name}
                        title="下载原文件"
                      >
                        <Download size={14} />
                      </a>
                    </div>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Glass Confirm Modal: Batch Delete */}
      <GlassConfirmModal
        open={batchDeleteOpen}
        title={`永久删除选中的 ${selectedItems.length} 张作品？`}
        description="删除后将同步写入防复活标记，防止旧缓存或跨平台目录再次拉回。"
        confirmLabel={`永久删除（${selectedItems.length}）`}
        tone="danger"
        checkboxLabel={selectedHasCloud ? '同时删除云端 JSimages / R2 副本' : ''}
        checkboxHint={selectedHasCloud ? '已选作品中包含已上云文件，勾选将一并清理远端对象。' : ''}
        defaultChecked={Boolean(selectedHasCloud && cloudConfig?.delete_remote_on_delete)}
        onCancel={() => setBatchDeleteOpen(false)}
        onConfirm={async ({ checked }) => {
          const targets = selectedItems;
          await onDeleteItems?.(targets, { deleteCloud: Boolean(selectedHasCloud && checked) });
          setBatchDeleteOpen(false);
          setSelectedKeys(new Set());
          setSelectMode(false);
        }}
      />

      {/* Glass Confirm Modal: Delete Project Folder */}
      <GlassConfirmModal
        open={Boolean(deleteProjectTarget)}
        title={`删除项目文件夹「${deleteProjectTarget}」？`}
        description="仅删除项目文件夹分类本身，其中的作品图片不会被删除，将自动归入「未分类」。"
        confirmLabel="删除项目"
        tone="danger"
        onCancel={() => setDeleteProjectTarget('')}
        onConfirm={async () => {
          const name = deleteProjectTarget;
          await onDeleteProject?.(name);
          setDeleteProjectTarget('');
          if (projectFilter === name) setProjectFilter('all');
        }}
      />
    </div>
  );
}
