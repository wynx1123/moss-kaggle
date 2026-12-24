import React, { useEffect, useMemo, useState } from 'react';
import { BookOpen, Search, Star, Undo2, X } from 'lucide-react';
import { StudioApi } from '../api.js';

const FAV_KEY = 'koma.prompt.favs.v2';

export default function PromptLibraryDrawer({ open, onClose, onInsertPositive, onInsertNegative, onApplyStyle, onUndo, canUndo }) {
  const [catalog, setCatalog] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [query, setQuery] = useState('');
  const [packId, setPackId] = useState('all');
  const [category, setCategory] = useState('all');
  const [onlyFav, setOnlyFav] = useState(false);
  const [page, setPage] = useState(1);
  const [favs, setFavs] = useState(() => {
    try {
      return new Set(JSON.parse(localStorage.getItem(FAV_KEY) || '[]'));
    } catch {
      return new Set();
    }
  });

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e) => {
      if (e.key === 'Escape') onClose?.();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onClose]);

  useEffect(() => {
    if (!open || catalog) return;
    setLoading(true);
    StudioApi.getPromptCatalog()
      .then((data) => {
        setCatalog(data);
        setError('');
      })
      .catch((err) => setError(err.message || '词库加载失败'))
      .finally(() => setLoading(false));
  }, [open, catalog]);

  const entries = catalog?.entries || [];
  const packs = catalog?.packs || [];

  const categories = useMemo(() => {
    const set = new Set();
    for (const item of entries) {
      if (packId === 'all' || item.pack_id === packId) {
        if (item.category) set.add(item.category);
      }
    }
    return [...set];
  }, [entries, packId]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return entries.filter((item) => {
      if (packId !== 'all' && item.pack_id !== packId) return false;
      if (category !== 'all' && item.category !== category) return false;
      if (onlyFav && !favs.has(item.id)) return false;
      if (!q) return true;
      return (
        (item.name || '').toLowerCase().includes(q) ||
        (item.prompt || '').toLowerCase().includes(q) ||
        (item.negative_prompt || '').toLowerCase().includes(q) ||
        (item.category || '').toLowerCase().includes(q) ||
        (item.keywords || []).some((k) => String(k).toLowerCase().includes(q))
      );
    });
  }, [entries, packId, category, onlyFav, favs, query]);

  if (!open) return null;

  const pageSize = 36;
  const maxPage = Math.max(1, Math.ceil(filtered.length / pageSize));
  const safePage = Math.min(page, maxPage);
  const slice = filtered.slice((safePage - 1) * pageSize, safePage * pageSize);

  const toggleFav = (id) => {
    setFavs((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      try {
        localStorage.setItem(FAV_KEY, JSON.stringify([...next]));
      } catch {}
      return next;
    });
  };

  return (
    <div className="ms-modal-backdrop" onClick={onClose}>
      <div className="ms-modal" onClick={(e) => e.stopPropagation()}>
        <div className="ms-modal-head">
          <h2><BookOpen size={18} /> 动漫词条 & 画面风格库（{entries.length || 954} 条）</h2>
          <div className="ms-row">
            {canUndo && (
              <button type="button" className="ms-btn ms-btn-sm" onClick={onUndo}>
                <Undo2 size={14} /> 撤销上次插入
              </button>
            )}
            <button type="button" className="ms-btn ms-btn-ghost ms-btn-sm" aria-label="关闭" onClick={onClose}><X size={16} /></button>
          </div>
        </div>

        <div className="ms-modal-body ms-stack">
          <div className="ms-grid-3">
            <div style={{ position: 'relative' }}>
              <input
                className="ms-input"
                value={query}
                onChange={(e) => { setQuery(e.target.value); setPage(1); }}
                placeholder="搜索中文、英文词条或分类…"
              />
            </div>
            <select className="ms-select" value={packId} onChange={(e) => { setPackId(e.target.value); setCategory('all'); setPage(1); }}>
              <option value="all">全部词库（{entries.length}）</option>
              {packs.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
            </select>
            <select className="ms-select" value={category} onChange={(e) => { setCategory(e.target.value); setPage(1); }}>
              <option value="all">全部分类</option>
              {categories.map((c) => <option key={c} value={c}>{c}</option>)}
            </select>
          </div>

          <div className="ms-row" style={{ justifyContent: 'space-between' }}>
            <label className="ms-row" style={{ fontSize: '0.82rem', cursor: 'pointer' }}>
              <input type="checkbox" checked={onlyFav} onChange={(e) => { setOnlyFav(e.target.checked); setPage(1); }} />
              只看收藏（{favs.size}）
            </label>
            <span className="ms-hint" style={{ margin: 0 }}>
              命中 {filtered.length} 条 · 第 {safePage} / {maxPage} 页
            </span>
          </div>

          {loading && <p className="ms-hint">正在读取离线词库…</p>}
          {error && <div className="ms-alert error">{error}</div>}

          <div className="ms-grid-3">
            {slice.map((entry) => {
              const isStyle = entry.kind === 'style' || (entry.prompt || '').includes('{prompt}');
              const isFav = favs.has(entry.id);
              return (
                <div key={entry.id} className="ms-card" style={{ padding: 11, display: 'flex', flexDirection: 'column', gap: 6 }}>
                  <div className="ms-row" style={{ justifyContent: 'space-between', flexWrap: 'nowrap' }}>
                    <strong style={{ fontSize: '0.85rem', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {entry.name}
                    </strong>
                    <button
                      type="button"
                      className="ms-btn ms-btn-ghost ms-btn-sm"
                      style={{ padding: 4, color: isFav ? 'var(--ms-amber)' : 'var(--ms-ink-3)' }}
                      onClick={() => toggleFav(entry.id)}
                      aria-label="收藏"
                    >
                      <Star size={14} fill={isFav ? 'currentColor' : 'none'} />
                    </button>
                  </div>
                  <div className="ms-row" style={{ gap: 4 }}>
                    {entry.category && <span className="ms-tag">{entry.category}</span>}
                    {isStyle && <span className="ms-tag accent">风格模板</span>}
                  </div>
                  <p className="ms-mono" style={{ fontSize: '0.73rem', color: 'var(--ms-ink-2)', margin: 0, lineHeight: 1.35, wordBreak: 'break-word' }}>
                    {entry.prompt || entry.negative_prompt}
                  </p>
                  <div className="ms-row" style={{ marginTop: 'auto', paddingTop: 4 }}>
                    {isStyle ? (
                      <button type="button" className="ms-btn ms-btn-primary ms-btn-sm" onClick={() => onApplyStyle(entry)}>
                        应用风格
                      </button>
                    ) : (
                      <>
                        {entry.prompt && (
                          <button type="button" className="ms-btn ms-btn-sm" onClick={() => onInsertPositive(entry.prompt)}>
                            + 正向
                          </button>
                        )}
                        {entry.negative_prompt && (
                          <button type="button" className="ms-btn ms-btn-sm" onClick={() => onInsertNegative(entry.negative_prompt)}>
                            + 负向
                          </button>
                        )}
                      </>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </div>

        <div className="ms-modal-foot">
          <div className="ms-row">
            <button type="button" className="ms-btn ms-btn-sm" disabled={safePage <= 1} onClick={() => setPage((p) => p - 1)}>
              上一页
            </button>
            <button type="button" className="ms-btn ms-btn-sm" disabled={safePage >= maxPage} onClick={() => setPage((p) => p + 1)}>
              下一页
            </button>
          </div>
          <button type="button" className="ms-btn" onClick={onClose}>完成</button>
        </div>
      </div>
    </div>
  );
}
