import React, { useState } from 'react';
import { Palette, Plus, Upload, Download, Trash2, X, Check } from 'lucide-react';
import { parseArtistImportText } from '../promptTools.js';

export default function ArtistLibraryModal({
  open,
  entries,
  selectedId,
  syncNote,
  onClose,
  onSelect,
  onSaveEntries,
  onToast,
}) {
  const [editingId, setEditingId] = useState(selectedId || entries[0]?.id || null);
  const current = entries.find((e) => e.id === editingId) || null;
  const [name, setName] = useState(current?.name || '');
  const [prompt, setPrompt] = useState(current?.prompt || '');
  const [pasteOpen, setPasteOpen] = useState(false);
  const [pasteText, setPasteText] = useState('');
  const [error, setError] = useState('');

  if (!open) return null;

  const pickEdit = (item) => {
    setEditingId(item?.id || null);
    setName(item?.name || '');
    setPrompt(item?.prompt || '');
    setError('');
  };

  const handleSaveOne = async (e) => {
    e.preventDefault();
    const cleanName = name.trim();
    const cleanPrompt = prompt.trim();
    if (!cleanName || !cleanPrompt) {
      setError('名称与画师串内容不能为空');
      return;
    }
    if (entries.some((x) => x.name === cleanName && x.id !== editingId)) {
      setError('名称已存在，请换一个名称');
      return;
    }
    const id = editingId || `artist:${Date.now().toString(36)}`;
    const next = editingId
      ? entries.map((x) => (x.id === editingId ? { id, name: cleanName, prompt: cleanPrompt } : x))
      : [...entries, { id, name: cleanName, prompt: cleanPrompt }];
    try {
      await onSaveEntries(next, id);
      setEditingId(id);
      setError('');
      onToast?.(`已保存并启用画师串「${cleanName}」`, 'good');
    } catch (err) {
      setError(err.message);
    }
  };

  const handleDelete = async () => {
    if (!editingId) return;
    const next = entries.filter((x) => x.id !== editingId);
    const nextSel = selectedId === editingId ? null : selectedId;
    try {
      await onSaveEntries(next, nextSel);
      pickEdit(next[0] || null);
      onToast?.('已删除画师串');
    } catch (err) {
      setError(err.message);
    }
  };

  const handleImportText = async (text, filename = '') => {
    try {
      const incoming = parseArtistImportText(text, filename);
      const map = new Map(entries.map((x) => [x.name, x]));
      for (const item of incoming) map.set(item.name, item);
      const merged = [...map.values()];
      const firstId = merged.find((x) => x.name === incoming[0].name)?.id || null;
      await onSaveEntries(merged, firstId);
      setPasteText('');
      setPasteOpen(false);
      setError('');
      onToast?.(`已导入 ${incoming.length} 条画师串`, 'good');
    } catch (err) {
      setError(err.message);
    }
  };

  const handleExport = () => {
    const blob = new Blob([JSON.stringify({ format: 'koma-artists/v1', entries }, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'koma-artists.json';
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  return (
    <div className="ms-modal-backdrop" onClick={onClose}>
      <div className="ms-modal" onClick={(e) => e.stopPropagation()}>
        <div className="ms-modal-head">
          <h2><Palette size={18} /> 画师串库（Kaggle & Colab 共用）</h2>
          <button type="button" className="ms-btn ms-btn-ghost ms-btn-sm" onClick={onClose}><X size={16} /></button>
        </div>

        <div className="ms-modal-body ms-stack">
          <div className="ms-row" style={{ justifyContent: 'space-between' }}>
            <div className="ms-row">
              <button type="button" className="ms-btn ms-btn-sm" onClick={() => pickEdit(null)}><Plus size={14} /> 新建</button>
              <label className="ms-btn ms-btn-sm" style={{ cursor: 'pointer' }}>
                <Upload size={14} /> 导入 TXT/JSON
                <input
                  type="file"
                  accept=".txt,.json,text/plain,application/json"
                  hidden
                  onChange={async (e) => {
                    const file = e.target.files?.[0];
                    if (file) await handleImportText(await file.text(), file.name);
                    e.target.value = '';
                  }}
                />
              </label>
              <button type="button" className="ms-btn ms-btn-sm" onClick={() => setPasteOpen((v) => !v)}>粘贴导入</button>
              <button type="button" className="ms-btn ms-btn-ghost ms-btn-sm" disabled={!entries.length} onClick={handleExport}>
                <Download size={14} /> 导出
              </button>
            </div>
            <span className="ms-hint" style={{ margin: 0 }}>{syncNote}</span>
          </div>

          {pasteOpen && (
            <div className="ms-card" style={{ padding: 12 }}>
              <textarea
                className="ms-textarea ms-mono"
                style={{ minHeight: 80 }}
                value={pasteText}
                onChange={(e) => setPasteText(e.target.value)}
                placeholder={'每行一串（支持 名称<Tab>画师串），或粘贴 JSON 数组'}
              />
              <div className="ms-row" style={{ marginTop: 8 }}>
                <button type="button" className="ms-btn ms-btn-primary ms-btn-sm" onClick={() => handleImportText(pasteText)}>
                  导入内容
                </button>
              </div>
            </div>
          )}

          {error && <div className="ms-alert error">{error}</div>}

          <div className="ms-draw-grid" style={{ gridTemplateColumns: 'minmax(200px, 0.8fr) minmax(0, 1.2fr)' }}>
            <div className="ms-stack" style={{ maxHeight: 360, overflowY: 'auto', gap: 6 }}>
              {entries.length === 0 && <p className="ms-hint">暂无画师串，可在右侧新建或导入。</p>}
              {entries.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  className="ms-card"
                  style={{
                    padding: 10,
                    textAlign: 'left',
                    cursor: 'pointer',
                    borderColor: editingId === item.id ? 'var(--ms-accent)' : undefined,
                  }}
                  onClick={() => pickEdit(item)}
                >
                  <div className="ms-row" style={{ justifyContent: 'space-between' }}>
                    <strong style={{ fontSize: '0.84rem' }}>{item.name}</strong>
                    {selectedId === item.id && <span className="ms-tag good">已启用</span>}
                  </div>
                  <p className="ms-mono" style={{ margin: '4px 0 0', fontSize: '0.73rem', color: 'var(--ms-ink-3)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {item.prompt}
                  </p>
                </button>
              ))}
            </div>

            <form className="ms-stack" onSubmit={handleSaveOne}>
              <div>
                <label className="ms-label">名称</label>
                <input className="ms-input" value={name} onChange={(e) => setName(e.target.value)} placeholder="例如：柔和水彩" maxLength={120} />
              </div>
              <div>
                <label className="ms-label">画师串 / 风格权重</label>
                <textarea
                  className="ms-textarea ms-mono"
                  style={{ minHeight: 140 }}
                  value={prompt}
                  onChange={(e) => setPrompt(e.target.value)}
                  placeholder="artist:a, artist:b, (artist:c:1.2)"
                />
              </div>
              <div className="ms-row">
                <button type="submit" className="ms-btn ms-btn-primary"><Check size={14} /> 保存并启用</button>
                {editingId && (
                  <>
                    <button type="button" className="ms-btn" onClick={() => { onSelect(selectedId === editingId ? null : editingId); }}>
                      {selectedId === editingId ? '停用' : '仅启用'}
                    </button>
                    <button type="button" className="ms-btn ms-btn-danger" onClick={handleDelete}>
                      <Trash2 size={14} /> 删除
                    </button>
                  </>
                )}
              </div>
            </form>
          </div>
        </div>
      </div>
    </div>
  );
}
