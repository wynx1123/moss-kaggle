import React, { useMemo } from 'react';
import { AlertTriangle, Play, Square, Wand2 } from 'lucide-react';
import { evaluateParamWarnings, fitWithinMaxPixels } from '../../mossPresets.js';
import { cleanTextConflictsFromNegative } from '../../mossLayout.js';

const fixable = ['area-limit', 'dim-align', 'dim-range', 'layout-neg-conflict'];

export default function GenerateControls({
  form, updateForm, profileId, initImage, maskImage, readingImage, modelSwitcherBusy,
  activeJob, status, onSubmitGenerate, onCancelActive, onToast,
}) {
  const warnings = useMemo(() => evaluateParamWarnings(form, profileId), [form, profileId]);
  const disabled = !form.prompt.trim() || readingImage || modelSwitcherBusy || warnings.some((item) => item.level === 'error')
    || (form.mode !== 'txt2img' && !initImage) || (form.mode === 'inpaint' && !maskImage);
  const submitLabel = form.count > 1 ? `加入队列（连续 ${form.count} 张）`
    : activeJob ? '追加到生成队列' : '开始生成';

  const fixWarning = (code) => {
    if (code === 'layout-neg-conflict') {
      const { cleaned, removed } = cleanTextConflictsFromNegative(form.negative_prompt);
      updateForm({ negative_prompt: cleaned });
      onToast?.(`已移除负向冲突词：${removed.join(', ')}`, 'good');
      return;
    }
    const fitted = fitWithinMaxPixels(form.width, form.height);
    updateForm(fitted);
    onToast?.(`画布已自动对齐至 ${fitted.width}×${fitted.height}`, 'good');
  };

  return (
    <>
      <div className="draw-submit">
        <label className="draw-check">
          <input
            type="checkbox" checked={form.upscale}
            onChange={(event) => updateForm({ upscale: event.target.checked })}
          />
          2× 放大
        </label>
        <select
          className="ms-select" aria-label="连续生成张数" value={form.count}
          onChange={(event) => updateForm({ count: Number(event.target.value) })}
        >
          {[1, 2, 3, 4].map((count) => <option key={count} value={count}>{count} 张</option>)}
        </select>
        <button
          type="button" className="ms-btn ms-btn-primary ms-btn-lg draw-generate"
          disabled={disabled} onClick={onSubmitGenerate}
        >
          <Play size={15} fill="currentColor" /> {submitLabel}
        </button>
        {activeJob && (
          <button type="button" className="ms-btn ms-btn-danger" onClick={onCancelActive}>
            <Square size={13} /> 取消当前
          </button>
        )}
      </div>
      {(modelSwitcherBusy || status?.phase !== 'ready') && (
        <div className="draw-notice" role="status">
          {modelSwitcherBusy ? '模型操作进行中…' : status?.phase === 'off'
            ? '引擎已关机，开启自动开机后可在提交时唤醒 GPU。'
            : `当前引擎状态：${status?.phase || '检查中'}`}
        </div>
      )}
      {warnings.map(({ code, level, text }) => (
        <div key={code} role={level === 'error' ? 'alert' : 'status'} className={`ms-alert ${level}`}>
          <AlertTriangle size={15} />
          <span>{text}</span>
          {fixable.includes(code) && (
            <button type="button" className="ms-btn ms-btn-sm" onClick={() => fixWarning(code)}>
              <Wand2 size={13} /> 一键修复
            </button>
          )}
        </div>
      ))}
    </>
  );
}
