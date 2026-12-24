import React, { useEffect, useState } from 'react';
import { AlertTriangle, Trash2, X, Loader2 } from 'lucide-react';

export default function GlassConfirmModal({
  open,
  title = '确认操作',
  description = '',
  details = '',
  confirmLabel = '确认',
  cancelLabel = '取消',
  tone = 'danger',
  checkboxLabel = '',
  checkboxHint = '',
  defaultChecked = false,
  busy = false,
  onCancel,
  onConfirm,
}) {
  const [checked, setChecked] = useState(Boolean(defaultChecked));
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (open) {
      setChecked(Boolean(defaultChecked));
      setSubmitting(false);
    }
  }, [open, defaultChecked]);

  useEffect(() => {
    if (!open) return undefined;
    const onKeyDown = (e) => {
      if (e.key === 'Escape' && !busy && !submitting) {
        onCancel?.();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, busy, submitting, onCancel]);

  if (!open) return null;

  const isBusy = busy || submitting;

  const handleConfirm = async () => {
    if (isBusy) return;
    setSubmitting(true);
    try {
      await onConfirm?.({ checked });
    } finally {
      setSubmitting(false);
    }
  };

  const confirmBtnClass =
    tone === 'danger'
      ? 'ms-btn ms-btn-danger'
      : tone === 'primary'
        ? 'ms-btn ms-btn-primary'
        : 'ms-btn';

  return (
    <div
      className="ms-modal-backdrop ms-glass-backdrop"
      style={{ zIndex: 110 }}
      role="dialog"
      aria-modal="true"
      aria-label={title}
      onClick={() => {
        if (!isBusy) onCancel?.();
      }}
    >
      <div className="ms-glass-modal" onClick={(e) => e.stopPropagation()}>
        <div className="ms-glass-modal-head">
          <div className="ms-row" style={{ gap: 10 }}>
            <span className={`ms-glass-confirm-icon ${tone}`}>
              {tone === 'danger' ? <Trash2 size={17} /> : <AlertTriangle size={17} />}
            </span>
            <h3>{title}</h3>
          </div>
          <button
            type="button"
            className="ms-btn ms-btn-ghost ms-btn-sm"
            disabled={isBusy}
            onClick={onCancel}
            aria-label="关闭"
          >
            <X size={16} />
          </button>
        </div>

        <div className="ms-glass-modal-body ms-stack">
          {description && <p className="ms-glass-confirm-desc">{description}</p>}
          {details && <div className="ms-alert warn">{details}</div>}

          {checkboxLabel && (
            <label className="ms-check-box">
              <input
                type="checkbox"
                checked={checked}
                disabled={isBusy}
                onChange={(e) => setChecked(e.target.checked)}
              />
              <div className="ms-check-box-copy">
                <strong>{checkboxLabel}</strong>
                {checkboxHint && <span>{checkboxHint}</span>}
              </div>
            </label>
          )}
        </div>

        <div className="ms-glass-modal-foot">
          <button type="button" className="ms-btn" disabled={isBusy} onClick={onCancel}>
            {cancelLabel}
          </button>
          <button type="button" className={confirmBtnClass} disabled={isBusy} onClick={handleConfirm}>
            {isBusy ? <Loader2 size={14} className="ms-spin" /> : null}
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
