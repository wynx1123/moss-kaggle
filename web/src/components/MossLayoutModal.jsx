import React, { useMemo, useRef, useState } from 'react';
import { LayoutGrid, Plus, Trash2, Sparkles, Maximize2, X, AlertTriangle, Copy } from 'lucide-react';
import {
  LAYOUT_ROLES,
  MOSS_LAYOUT_PRESETS,
  clampRegion,
  cleanTextConflictsFromNegative,
  compileMossLayout,
  detectOutOfBounds,
  hasTextRegion,
  parseMossLayout,
  rescaleLayoutToCanvas,
  snap16,
} from '../mossLayout.js';

export default function MossLayoutModal({
  open,
  width,
  height,
  currentPrompt,
  currentNegative,
  onClose,
  onApply,
  onToast,
}) {
  const initial = useMemo(() => {
    const parsed = parseMossLayout(currentPrompt);
    if (parsed) return parsed;
    const preset = MOSS_LAYOUT_PRESETS[0];
    return rescaleLayoutToCanvas(
      {
        width: preset.width,
        height: preset.height,
        mode: preset.mode,
        globalDescription: preset.globalDescription,
        regions: preset.regions.map((r) => ({ ...r })),
      },
      snap16(width),
      snap16(height),
    );
  }, [open]);

  const [layout, setLayout] = useState(initial);
  const [selectedId, setSelectedId] = useState(initial.regions[0]?.id || null);
  const [autoCleanNeg, setAutoCleanNeg] = useState(true);
  const boardRef = useRef(null);
  const dragRef = useRef(null);

  if (!open) return null;

  const targetW = snap16(width);
  const targetH = snap16(height);
  const outOfBounds = detectOutOfBounds(layout.regions, layout.width, layout.height);
  const canvasMismatch = layout.width !== targetW || layout.height !== targetH;
  const compiled = compileMossLayout(layout);
  const selected = layout.regions.find((r) => r.id === selectedId) || layout.regions[0] || null;
  const negPreview = hasTextRegion(layout.regions) ? cleanTextConflictsFromNegative(currentNegative) : { cleaned: currentNegative, removed: [] };

  const applyPreset = (preset) => {
    const scaled = rescaleLayoutToCanvas(
      {
        width: preset.width,
        height: preset.height,
        mode: preset.mode,
        globalDescription: preset.globalDescription,
        regions: preset.regions.map((r) => ({ ...r })),
      },
      targetW,
      targetH,
    );
    setLayout(scaled);
    setSelectedId(scaled.regions[0]?.id || null);
  };

  const updateRegion = (id, patch) => {
    setLayout((prev) => ({
      ...prev,
      regions: prev.regions.map((r) => (r.id === id ? clampRegion({ ...r, ...patch }, prev.width, prev.height) : r)),
    }));
  };

  const addRegion = (role) => {
    const id = `box-${Date.now().toString(36)}`;
    const box = clampRegion(
      {
        id,
        role,
        label: role === 'text' ? '新标题/气泡' : role === 'object' ? '新物体特写' : '新角色区域',
        description: role === 'text' ? 'Crisp stylized typography' : 'Detailed subject',
        text: role === 'text' ? '示例文字' : '',
        panel: layout.mode === 'multi_panel' ? Math.max(1, layout.regions.length + 1) : 1,
        x: Math.round(layout.width * 0.2),
        y: Math.round(layout.height * 0.2),
        w: Math.round(layout.width * 0.45),
        h: Math.round(layout.height * 0.35),
      },
      layout.width,
      layout.height,
    );
    setLayout((prev) => ({ ...prev, regions: [...prev.regions, box] }));
    setSelectedId(id);
  };

  const deleteRegion = (id) => {
    setLayout((prev) => {
      const next = prev.regions.filter((r) => r.id !== id);
      if (selectedId === id) setSelectedId(next[0]?.id || null);
      return { ...prev, regions: next };
    });
  };

  const startPointer = (e, region, kind) => {
    e.stopPropagation();
    setSelectedId(region.id);
    const rect = boardRef.current?.getBoundingClientRect();
    if (!rect) return;
    dragRef.current = {
      id: region.id,
      kind,
      startX: e.clientX,
      startY: e.clientY,
      orig: { ...region },
      scaleX: layout.width / rect.width,
      scaleY: layout.height / rect.height,
    };
    const onMove = (ev) => {
      const d = dragRef.current;
      if (!d) return;
      const dx = Math.round(((ev.clientX - d.startX) * d.scaleX) / 16) * 16;
      const dy = Math.round(((ev.clientY - d.startY) * d.scaleY) / 16) * 16;
      if (d.kind === 'move') {
        updateRegion(d.id, { x: d.orig.x + dx, y: d.orig.y + dy });
      } else {
        updateRegion(d.id, { w: Math.max(48, d.orig.w + dx), h: Math.max(48, d.orig.h + dy) });
      }
    };
    const onUp = () => {
      dragRef.current = null;
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
  };

  const handleApply = () => {
    onApply({
      compiledPrompt: compiled,
      width: layout.width,
      height: layout.height,
      cleanedNegative: autoCleanNeg && negPreview.removed.length ? negPreview.cleaned : null,
      removedNegTokens: autoCleanNeg ? negPreview.removed : [],
    });
    onClose();
  };

  return (
    <div className="ms-modal-backdrop" onClick={onClose}>
      <div className="ms-modal" onClick={(e) => e.stopPropagation()}>
        <div className="ms-modal-head">
          <h2><LayoutGrid size={18} /> MOSS 可视化坐标排版器</h2>
          <div className="ms-row">
            <span className="ms-tag accent ms-mono">{layout.width} × {layout.height}</span>
            <button type="button" className="ms-btn ms-btn-ghost ms-btn-sm" onClick={onClose}><X size={16} /></button>
          </div>
        </div>

        <div className="ms-modal-body ms-stack">
          <div className="ms-row">
            <span className="ms-hint" style={{ margin: 0 }}>开箱预设：</span>
            {MOSS_LAYOUT_PRESETS.map((preset) => (
              <button key={preset.id} type="button" className="ms-chip" onClick={() => applyPreset(preset)}>
                {preset.name}
              </button>
            ))}
          </div>

          {(canvasMismatch || outOfBounds.length > 0) && (
            <div className="ms-alert warn">
              <span>
                <AlertTriangle size={14} style={{ verticalAlign: '-2px', marginRight: 6 }} />
                {canvasMismatch
                  ? `当前工作台画布为 ${targetW}×${targetH}，排版画布为 ${layout.width}×${layout.height}。`
                  : `检测到 ${outOfBounds.length} 个区域超出画布边界。`}
              </span>
              <button
                type="button"
                className="ms-btn ms-btn-sm"
                onClick={() => setLayout((prev) => rescaleLayoutToCanvas(prev, targetW, targetH))}
              >
                <Maximize2 size={13} /> 等比缩放对齐
              </button>
            </div>
          )}

          <div className="ms-layout-workspace">
            <div className="ms-layout-board-wrap">
              <div
                ref={boardRef}
                className="ms-layout-board"
                style={{ aspectRatio: `${layout.width} / ${layout.height}` }}
              >
                {layout.regions.map((r) => {
                  const roleMeta = LAYOUT_ROLES.find((item) => item.id === r.role) || LAYOUT_ROLES[0];
                  const isActive = selected?.id === r.id;
                  return (
                    <div
                      key={r.id}
                      className={`ms-layout-box ${isActive ? 'active' : ''}`}
                      onPointerDown={(e) => startPointer(e, r, 'move')}
                      style={{
                        left: `${(r.x / layout.width) * 100}%`,
                        top: `${(r.y / layout.height) * 100}%`,
                        width: `${(r.w / layout.width) * 100}%`,
                        height: `${(r.h / layout.height) * 100}%`,
                        borderColor: roleMeta.color,
                        color: roleMeta.color,
                        background: `${roleMeta.color}22`,
                      }}
                    >
                      <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                        {layout.mode === 'multi_panel' ? `[格${r.panel}] ` : ''}{r.label || roleMeta.label}
                      </span>
                      <span className="ms-mono" style={{ fontSize: '0.64rem', opacity: 0.85 }}>
                        {r.w}×{r.h}
                      </span>
                      <span
                        className="ms-layout-resize"
                        title="拖拽右下角缩放"
                        onPointerDown={(e) => startPointer(e, r, 'resize')}
                      />
                    </div>
                  );
                })}
              </div>
              <div className="ms-row">
                {LAYOUT_ROLES.map((role) => (
                  <button key={role.id} type="button" className="ms-btn ms-btn-sm" onClick={() => addRegion(role.id)}>
                    <Plus size={13} /> 添加{role.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="ms-stack">
              <div className="ms-grid-2">
                <div>
                  <label className="ms-label">构图模式</label>
                  <select
                    className="ms-select"
                    value={layout.mode}
                    onChange={(e) => setLayout((prev) => ({ ...prev, mode: e.target.value }))}
                  >
                    <option value="single">单页海报 / 主视觉</option>
                    <option value="multi_panel">多格漫画 / 分镜</option>
                  </select>
                </div>
                <div>
                  <label className="ms-label">区域列表（{layout.regions.length}）</label>
                  <select
                    className="ms-select"
                    value={selected?.id || ''}
                    onChange={(e) => setSelectedId(e.target.value)}
                  >
                    {layout.regions.map((r, i) => (
                      <option key={r.id} value={r.id}>
                        #{i + 1} {r.label || r.role}
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <div>
                <label className="ms-label">全局画面基调（Scene）</label>
                <input
                  className="ms-input"
                  value={layout.globalDescription}
                  onChange={(e) => setLayout((prev) => ({ ...prev, globalDescription: e.target.value }))}
                  placeholder="例如：anime editorial poster, dramatic rim light"
                />
              </div>

              {selected && (
                <div className="ms-card" style={{ padding: 12 }}>
                  <div className="ms-card-head" style={{ marginBottom: 10 }}>
                    <h3>选中区域属性</h3>
                    <button type="button" className="ms-btn ms-btn-danger ms-btn-sm" onClick={() => deleteRegion(selected.id)}>
                      <Trash2 size={13} /> 删除
                    </button>
                  </div>
                  <div className="ms-stack" style={{ gap: 8 }}>
                    <div className="ms-grid-2">
                      <div>
                        <label className="ms-label">类型</label>
                        <select
                          className="ms-select"
                          value={selected.role}
                          onChange={(e) => updateRegion(selected.id, { role: e.target.value })}
                        >
                          {LAYOUT_ROLES.map((role) => (
                            <option key={role.id} value={role.id}>{role.label}</option>
                          ))}
                        </select>
                      </div>
                      <div>
                        <label className="ms-label">标签名称</label>
                        <input
                          className="ms-input"
                          value={selected.label}
                          onChange={(e) => updateRegion(selected.id, { label: e.target.value })}
                        />
                      </div>
                    </div>
                    {selected.role === 'text' && (
                      <div>
                        <label className="ms-label">画面文字 / 台词内容</label>
                        <input
                          className="ms-input"
                          value={selected.text}
                          onChange={(e) => updateRegion(selected.id, { text: e.target.value })}
                          placeholder="输入希望渲染的文字"
                        />
                      </div>
                    )}
                    <div>
                      <label className="ms-label">区域画面描述</label>
                      <textarea
                        className="ms-textarea"
                        style={{ minHeight: 62 }}
                        value={selected.description}
                        onChange={(e) => updateRegion(selected.id, { description: e.target.value })}
                      />
                    </div>
                    <div className="ms-grid-4">
                      {['x', 'y', 'w', 'h'].map((field) => (
                        <div key={field}>
                          <label className="ms-label">{field.toUpperCase()}</label>
                          <input
                            type="number"
                            step={16}
                            className="ms-input ms-mono"
                            value={selected[field]}
                            onChange={(e) => updateRegion(selected.id, { [field]: Number(e.target.value) })}
                          />
                        </div>
                      ))}
                    </div>
                  </div>
                </div>
              )}

              <div>
                <div className="ms-label">
                  <span>OpenMOSS 单行编译输出（abs_centralized / yxyx）</span>
                  <button
                    type="button"
                    className="ms-btn ms-btn-ghost ms-btn-sm"
                    onClick={() => {
                      navigator.clipboard?.writeText(compiled);
                      onToast?.('已复制排版 JSON');
                    }}
                  >
                    <Copy size={12} /> 复制
                  </button>
                </div>
                <textarea className="ms-textarea ms-mono" readOnly value={compiled} style={{ minHeight: 68 }} />
              </div>

              {negPreview.removed.length > 0 && (
                <label className="ms-row" style={{ fontSize: '0.8rem', color: 'var(--ms-amber)', cursor: 'pointer' }}>
                  <input type="checkbox" checked={autoCleanNeg} onChange={(e) => setAutoCleanNeg(e.target.checked)} />
                  自动从负向词移除冲突词：{negPreview.removed.join(', ')}
                </label>
              )}
            </div>
          </div>
        </div>

        <div className="ms-modal-foot">
          <span className="ms-hint" style={{ margin: 0 }}>拖拽画布方框移动，拖拽右下角缩放（自动吸附 16px）。</span>
          <div className="ms-row">
            <button type="button" className="ms-btn" onClick={onClose}>取消</button>
            <button type="button" className="ms-btn ms-btn-primary" onClick={handleApply}>
              <Sparkles size={15} /> 写入提示词并同步画布
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
