import React, { useEffect, useRef, useState } from 'react';
import { Brush, Eraser, Undo2, Trash2, Contrast, Check, X } from 'lucide-react';

/**
 * Interactive Inpaint Mask Editor.
 * Paints translucent coral strokes over the reference image and exports a clean
 * black/white PNG mask (white = repaint region, black = preserved region).
 */
export default function MaskEditorModal({ open, imageSrc, initialMask, growMaskBy, onGrowMaskChange, onClose, onApply }) {
  const [tool, setTool] = useState('brush');
  const [brushSize, setBrushSize] = useState(44);
  const [imgDims, setImgDims] = useState({ w: 768, h: 768 });
  const [historyLen, setHistoryLen] = useState(0);

  const maskCanvasRef = useRef(null);
  const viewCanvasRef = useRef(null);
  const bgImgRef = useRef(null);
  const drawingRef = useRef(false);
  const lastPtRef = useRef(null);
  const historyRef = useRef([]);

  const renderComposite = () => {
    const view = viewCanvasRef.current;
    const mask = maskCanvasRef.current;
    const img = bgImgRef.current;
    if (!view || !mask) return;
    const ctx = view.getContext('2d');
    ctx.clearRect(0, 0, view.width, view.height);
    if (img) ctx.drawImage(img, 0, 0, view.width, view.height);
    // Tint white mask pixels into vivid translucent rose for clear visual contrast
    const temp = document.createElement('canvas');
    temp.width = mask.width;
    temp.height = mask.height;
    const tctx = temp.getContext('2d');
    tctx.drawImage(mask, 0, 0);
    tctx.globalCompositeOperation = 'source-in';
    tctx.fillStyle = 'rgba(244, 63, 94, 0.56)';
    tctx.fillRect(0, 0, temp.width, temp.height);
    ctx.drawImage(temp, 0, 0, view.width, view.height);
  };

  const pushSnapshot = () => {
    const mask = maskCanvasRef.current;
    if (!mask) return;
    const ctx = mask.getContext('2d');
    historyRef.current.push(ctx.getImageData(0, 0, mask.width, mask.height));
    if (historyRef.current.length > 20) historyRef.current.shift();
    setHistoryLen(historyRef.current.length);
  };

  useEffect(() => {
    if (!open || !imageSrc) return;
    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.onload = () => {
      const scale = Math.min(1, 1024 / Math.max(img.naturalWidth || 768, img.naturalHeight || 768));
      const w = Math.max(64, Math.round((img.naturalWidth || 768) * scale));
      const h = Math.max(64, Math.round((img.naturalHeight || 768) * scale));
      bgImgRef.current = img;
      setImgDims({ w, h });
      const mask = maskCanvasRef.current;
      const view = viewCanvasRef.current;
      if (mask && view) {
        mask.width = w;
        mask.height = h;
        view.width = w;
        view.height = h;
        const mctx = mask.getContext('2d');
        mctx.clearRect(0, 0, w, h);
        historyRef.current = [];
        setHistoryLen(0);
        if (initialMask) {
          const mImg = new Image();
          mImg.onload = () => {
            // Convert black/white exported mask back into transparent + white working mask
            const tmp = document.createElement('canvas');
            tmp.width = w;
            tmp.height = h;
            const tc = tmp.getContext('2d');
            tc.drawImage(mImg, 0, 0, w, h);
            const idata = tc.getImageData(0, 0, w, h);
            const d = idata.data;
            for (let i = 0; i < d.length; i += 4) {
              const on = d[i] > 127;
              d[i] = 255;
              d[i + 1] = 255;
              d[i + 2] = 255;
              d[i + 3] = on ? 255 : 0;
            }
            mctx.putImageData(idata, 0, 0);
            renderComposite();
          };
          mImg.src = initialMask;
        } else {
          renderComposite();
        }
      }
    };
    img.src = imageSrc;
  }, [open, imageSrc]);

  if (!open) return null;

  const getPoint = (e) => {
    const view = viewCanvasRef.current;
    const rect = view.getBoundingClientRect();
    return {
      x: ((e.clientX - rect.left) / rect.width) * view.width,
      y: ((e.clientY - rect.top) / rect.height) * view.height,
    };
  };

  const paintStroke = (from, to) => {
    const mask = maskCanvasRef.current;
    if (!mask) return;
    const ctx = mask.getContext('2d');
    ctx.save();
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    ctx.lineWidth = brushSize;
    if (tool === 'eraser') {
      ctx.globalCompositeOperation = 'destination-out';
      ctx.strokeStyle = 'rgba(0,0,0,1)';
    } else {
      ctx.globalCompositeOperation = 'source-over';
      ctx.strokeStyle = '#ffffff';
    }
    ctx.beginPath();
    ctx.moveTo(from.x, from.y);
    ctx.lineTo(to.x, to.y);
    ctx.stroke();
    ctx.restore();
    renderComposite();
  };

  const onPointerDown = (e) => {
    e.currentTarget.setPointerCapture(e.pointerId);
    pushSnapshot();
    const pt = getPoint(e);
    drawingRef.current = true;
    lastPtRef.current = pt;
    paintStroke(pt, { x: pt.x + 0.1, y: pt.y + 0.1 });
  };

  const onPointerMove = (e) => {
    if (!drawingRef.current || !lastPtRef.current) return;
    const pt = getPoint(e);
    paintStroke(lastPtRef.current, pt);
    lastPtRef.current = pt;
  };

  const onPointerUp = () => {
    drawingRef.current = false;
    lastPtRef.current = null;
  };

  const handleUndo = () => {
    const mask = maskCanvasRef.current;
    if (!mask || !historyRef.current.length) return;
    const prev = historyRef.current.pop();
    mask.getContext('2d').putImageData(prev, 0, 0);
    setHistoryLen(historyRef.current.length);
    renderComposite();
  };

  const handleClear = () => {
    const mask = maskCanvasRef.current;
    if (!mask) return;
    pushSnapshot();
    mask.getContext('2d').clearRect(0, 0, mask.width, mask.height);
    renderComposite();
  };

  const handleInvert = () => {
    const mask = maskCanvasRef.current;
    if (!mask) return;
    pushSnapshot();
    const ctx = mask.getContext('2d');
    const idata = ctx.getImageData(0, 0, mask.width, mask.height);
    const d = idata.data;
    for (let i = 0; i < d.length; i += 4) {
      const painted = d[i + 3] > 127;
      d[i] = 255;
      d[i + 1] = 255;
      d[i + 2] = 255;
      d[i + 3] = painted ? 0 : 255;
    }
    ctx.putImageData(idata, 0, 0);
    renderComposite();
  };

  const handleSave = () => {
    const mask = maskCanvasRef.current;
    if (!mask) return;
    // Export opaque black background + white repaint mask for ComfyUI ImageToMask(channel='red')
    const out = document.createElement('canvas');
    out.width = mask.width;
    out.height = mask.height;
    const octx = out.getContext('2d');
    octx.fillStyle = '#000000';
    octx.fillRect(0, 0, out.width, out.height);
    octx.drawImage(mask, 0, 0);
    onApply(out.toDataURL('image/png'));
    onClose();
  };

  return (
    <div className="ms-modal-backdrop" onClick={onClose}>
      <div className="ms-modal" onClick={(e) => e.stopPropagation()}>
        <div className="ms-modal-head">
          <h2><Brush size={18} /> 在线涂鸦蒙版编辑器（局部重绘）</h2>
          <div className="ms-row">
            <span className="ms-tag ms-mono">{imgDims.w}×{imgDims.h}</span>
            <button type="button" className="ms-btn ms-btn-ghost ms-btn-sm" onClick={onClose}><X size={16} /></button>
          </div>
        </div>

        <div className="ms-modal-body ms-stack">
          <div className="ms-row" style={{ justifyContent: 'space-between' }}>
            <div className="ms-row">
              <button type="button" className={`ms-btn ms-btn-sm ${tool === 'brush' ? 'ms-btn-primary' : ''}`} onClick={() => setTool('brush')}>
                <Brush size={13} /> 涂抹重绘区
              </button>
              <button type="button" className={`ms-btn ms-btn-sm ${tool === 'eraser' ? 'ms-btn-primary' : ''}`} onClick={() => setTool('eraser')}>
                <Eraser size={13} /> 橡皮擦
              </button>
              <button type="button" className="ms-btn ms-btn-sm" disabled={!historyLen} onClick={handleUndo}>
                <Undo2 size={13} /> 撤销
              </button>
              <button type="button" className="ms-btn ms-btn-sm" onClick={handleInvert}>
                <Contrast size={13} /> 反选
              </button>
              <button type="button" className="ms-btn ms-btn-sm" onClick={handleClear}>
                <Trash2 size={13} /> 清空
              </button>
            </div>

            <div className="ms-row">
              <label className="ms-row" style={{ fontSize: '0.8rem' }}>
                笔刷 {brushSize}px
                <input type="range" min={8} max={120} value={brushSize} onChange={(e) => setBrushSize(Number(e.target.value))} />
              </label>
              <label className="ms-row" style={{ fontSize: '0.8rem' }}>
                边缘扩张 {growMaskBy}px
                <input type="range" min={0} max={48} value={growMaskBy} onChange={(e) => onGrowMaskChange?.(Number(e.target.value))} />
              </label>
            </div>
          </div>

          <div className="ms-stage" style={{ minHeight: 360, padding: 10 }}>
            <canvas ref={maskCanvasRef} style={{ display: 'none' }} />
            <canvas
              ref={viewCanvasRef}
              onPointerDown={onPointerDown}
              onPointerMove={onPointerMove}
              onPointerUp={onPointerUp}
              onPointerLeave={onPointerUp}
              style={{
                maxWidth: '100%',
                maxHeight: '58vh',
                borderRadius: 10,
                touchAction: 'none',
                cursor: 'crosshair',
                boxShadow: 'var(--ms-shadow-lg)',
              }}
            />
          </div>
          <p className="ms-hint" style={{ margin: 0 }}>
            红色半透明覆盖区域为需要重绘的区域；保存后将导出黑白蒙版 PNG，配合工作台「重绘幅度（Denoise）」局部修复细节。
          </p>
        </div>

        <div className="ms-modal-foot">
          <span className="ms-hint" style={{ margin: 0 }}>支持鼠标与触屏直接涂抹。</span>
          <div className="ms-row">
            <button type="button" className="ms-btn" onClick={onClose}>取消</button>
            <button type="button" className="ms-btn ms-btn-primary" onClick={handleSave}>
              <Check size={15} /> 保存蒙版并返回
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
