import React, { useEffect, useRef } from 'react';
import { Brush, ImagePlus, X } from 'lucide-react';
import { fitWithinMaxPixels } from '../../mossPresets.js';

export default function ReferenceImage({
  form, updateForm, initImage, setInitImage, maskImage, setMaskImage, onOpenMaskEditor, onToast,
  readingImage, setReadingImage,
}) {
  const fileInput = useRef(null);
  const pending = useRef(null);
  const inpaint = form.mode === 'inpaint';
  const denoise = form.denoise ?? 0.72;

  useEffect(() => () => {
    pending.current = null;
    setReadingImage(false);
  }, [initImage, setReadingImage]);

  const readImage = (file) => {
    if (!file) return;
    pending.current?.abort();
    pending.current = null;
    if (file.size > 12 * 1024 * 1024) {
      setReadingImage(false);
      onToast?.('参考图不能超过 12 MB', 'bad');
      return;
    }
    const reader = new FileReader();
    pending.current = reader;
    setReadingImage(true);
    const onError = () => {
      if (pending.current !== reader) return;
      pending.current = null;
      setReadingImage(false);
      onToast?.('读取参考图失败，请重新选择图片', 'bad');
    };
    reader.onerror = onError;
    reader.onload = () => {
      if (pending.current !== reader) return;
      const image = new Image();
      image.onerror = onError;
      image.onload = () => {
        if (pending.current !== reader) return;
        pending.current = null;
        setReadingImage(false);
        setInitImage(reader.result);
        setMaskImage('');
        updateForm(fitWithinMaxPixels(image.naturalWidth, image.naturalHeight));
      };
      image.src = reader.result;
    };
    reader.readAsDataURL(file);
  };

  return (
    <div className="draw-reference" role="group" aria-label={inpaint ? '局部重绘素材' : '图生图参考图'}>
      <div className="ms-row">
        <input
          type="file" ref={fileInput} hidden accept="image/png,image/jpeg,image/webp"
          onChange={(event) => {
            readImage(event.target.files?.[0]);
            event.target.value = '';
          }}
        />
        <button type="button" className="ms-btn ms-btn-sm" onClick={() => fileInput.current.click()}>
          <ImagePlus size={14} /> 选择图片
        </button>
        {readingImage && <span className="ms-hint" role="status">读取参考图中…</span>}
        {!readingImage && !initImage && <span className="ms-hint">参考图 · PNG / JPG / WebP，最大 12 MB</span>}
        {initImage && inpaint && (
          <button type="button" className="ms-btn ms-btn-sm" disabled={readingImage} onClick={onOpenMaskEditor}>
            <Brush size={14} /> {maskImage ? '编辑涂鸦蒙版' : '绘制涂鸦蒙版'}
          </button>
        )}
        {initImage && (
          <button
            type="button" className="ms-btn ms-btn-ghost ms-btn-sm" title="清空参考图和蒙版"
            onClick={() => {
              pending.current?.abort();
              pending.current = null;
              setReadingImage(false);
              setInitImage('');
              setMaskImage('');
            }}
          >
            <X size={14} /> 清空
          </button>
        )}
      </div>
      {initImage && (
        <div className="draw-reference-images">
          <img src={initImage} alt="参考图" />
          {inpaint && maskImage && <img src={maskImage} alt="蒙版" />}
          <div className="draw-denoise">
            <div className="ms-label">
              <label htmlFor="draw-denoise" title="Denoise">重绘幅度</label>
              <span className="ms-mono">{Number(denoise).toFixed(2)}</span>
            </div>
            <input
              id="draw-denoise" type="range" min={0.05} max={1} step={0.01} value={denoise}
              onChange={(event) => updateForm({ denoise: Number(event.target.value) })}
            />
          </div>
        </div>
      )}
      {initImage && inpaint && !maskImage && <span className="draw-notice">请先绘制涂鸦蒙版，标出重绘区域。</span>}
    </div>
  );
}
