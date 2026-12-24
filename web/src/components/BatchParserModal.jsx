import React, { useEffect, useState } from 'react';
import { FileText, ListPlus, Trash2, X, Wand2 } from 'lucide-react';
import { parseBatchPrompts } from '../promptParser.js';

const SAMPLE_SCRIPT = `### 分镜 1：黄昏天台远景
> 说明：这段构图备注会被解析器自动忽略
正向：1girl standing on school rooftop at sunset, golden clouds, wind blowing hair, cinematic anime key visual
负向：blurry, lowres
size: 896x1280, steps: 8, cfg: 1.0

### 分镜 2：侧脸逆光特写
正向：close-up anime portrait, warm rim lighting, sparkling eyes, shallow depth of field
负向：bad hands, deformed
size: 1024x1024, steps: 8`;

export default function BatchParserModal({ open, defaults, initialText = '', onClose, onEnqueueBatch }) {
  const [rawText, setRawText] = useState('');
  const [items, setItems] = useState([]);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState('');
  useEffect(() => { if (open) setSubmitError(''); }, [open]);
  useEffect(() => { if (open && initialText) { setRawText(initialText); setItems(parseBatchPrompts(initialText, defaults)); } }, [open, initialText]);

  if (!open) return null;

  const handleParse = (sourceText = rawText) => {
    const parsed = parseBatchPrompts(sourceText, defaults);
    setItems(parsed);
  };

  const updateItem = (id, patch) => {
    setItems((prev) => prev.map((it) => (it.id === id ? { ...it, ...patch } : it)));
  };

  const removeItem = (id) => {
    setItems((prev) => prev.filter((it) => it.id !== id));
  };

  const enabledItems = items.filter((it) => it.enabled && it.prompt.trim());

  const handleSubmit = async () => {
    if (submitting || !enabledItems.length) return;
    setSubmitting(true);
    setSubmitError('');
    try {
      await onEnqueueBatch(enabledItems);
      onClose();
    } catch (error) {
      setSubmitError(error.message || '分镜入队失败，请稍后重试');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="ms-modal-backdrop" onClick={onClose}>
      <div className="ms-modal" onClick={(e) => e.stopPropagation()}>
        <div className="ms-modal-head">
          <h2><FileText size={18} /> 混排 Markdown 分镜批量解析器</h2>
          <button type="button" className="ms-btn ms-btn-ghost ms-btn-sm" onClick={onClose}><X size={16} /></button>
        </div>

        <div className="ms-modal-body ms-stack">
          <div>
            <div className="ms-label">
              <span>粘贴大模型分镜稿 / Markdown 表格 / WebUI 提示词块</span>
              <button
                type="button"
                className="ms-btn ms-btn-ghost ms-btn-sm"
                onClick={() => {
                  setRawText(SAMPLE_SCRIPT);
                  handleParse(SAMPLE_SCRIPT);
                }}
              >
                填入示例
              </button>
            </div>
            <textarea
              className="ms-textarea ms-mono"
              style={{ minHeight: 130 }}
              value={rawText}
              onChange={(e) => setRawText(e.target.value)}
              placeholder="支持 ### 标题分节、```代码块、Markdown 表格、正向:/负向: 以及 size/steps/cfg/seed/lora_strength 参数提取，自动过滤备注行。"
            />
            <div className="ms-row" style={{ marginTop: 8 }}>
              <button type="button" className="ms-btn ms-btn-primary ms-btn-sm" onClick={() => handleParse()}>
                <Wand2 size={14} /> 解析为分镜列表
              </button>
              <span className="ms-hint" style={{ margin: 0 }}>
                已识别 {items.length} 条分镜（启用 {enabledItems.length} 条）
              </span>
            </div>
          </div>

          {items.length > 0 && (
            <div className="ms-stack" style={{ gap: 10 }}>
              {items.map((item, idx) => (
                <div key={item.id} className="ms-card" style={{ padding: 12 }}>
                  <div className="ms-card-head" style={{ marginBottom: 8 }}>
                    <label className="ms-row" style={{ cursor: 'pointer', fontWeight: 650, fontSize: '0.88rem' }}>
                      <input
                        type="checkbox"
                        checked={item.enabled}
                        onChange={(e) => updateItem(item.id, { enabled: e.target.checked })}
                      />
                      #{idx + 1} {item.title}
                    </label>
                    <button type="button" className="ms-btn ms-btn-ghost ms-btn-sm" onClick={() => removeItem(item.id)}>
                      <Trash2 size={14} />
                    </button>
                  </div>
                  <div className="ms-stack" style={{ gap: 8 }}>
                    <textarea
                      className="ms-textarea"
                      style={{ minHeight: 54 }}
                      value={item.prompt}
                      onChange={(e) => updateItem(item.id, { prompt: e.target.value })}
                    />
                    <div className="ms-grid-4">
                      <div>
                        <label className="ms-label">宽</label>
                        <input
                          type="number"
                          className="ms-input ms-mono"
                          value={item.width}
                          onChange={(e) => updateItem(item.id, { width: Number(e.target.value) })}
                        />
                      </div>
                      <div>
                        <label className="ms-label">高</label>
                        <input
                          type="number"
                          className="ms-input ms-mono"
                          value={item.height}
                          onChange={(e) => updateItem(item.id, { height: Number(e.target.value) })}
                        />
                      </div>
                      <div>
                        <label className="ms-label">步数</label>
                        <input
                          type="number"
                          className="ms-input ms-mono"
                          value={item.steps}
                          onChange={(e) => updateItem(item.id, { steps: Number(e.target.value) })}
                        />
                      </div>
                      <div>
                        <label className="ms-label">种子</label>
                        <input
                          className="ms-input ms-mono"
                          value={item.seed}
                          placeholder="随机"
                          onChange={(e) => updateItem(item.id, { seed: e.target.value })}
                        />
                      </div>
                    </div>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="ms-modal-foot">
          {submitError
            ? <span role="alert" style={{ color: 'var(--ms-danger)', overflowWrap: 'anywhere' }}>{submitError}</span>
            : <span className="ms-hint" style={{ margin: 0 }}>每条分镜将独立冻结为任务快照，按序排队执行。</span>}
          <div className="ms-row">
            <button type="button" className="ms-btn" onClick={onClose}>关闭</button>
            <button type="button" className="ms-btn ms-btn-primary" disabled={submitting || !enabledItems.length} onClick={handleSubmit}>
              <ListPlus size={15} /> {submitting ? '正在提交分镜…' : `一键入队 ${enabledItems.length} 条分镜`}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
