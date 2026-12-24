import React from 'react';
import { ChevronDown, Layers, Plus, Trash2 } from 'lucide-react';

function Slot({ slot, index, update, remove }) {
  const enabled = slot.enabled !== false;
  const title = slot.node_id ? `节点 #${slot.node_id} · ${slot.class_type || 'LoRA'}`
    : slot.civitai ? `${slot.civitai.name} · ${slot.civitai.version}` : '动态尾链 LoRA';

  return (
    <div id={`draw-lora-${index}`} tabIndex={-1} className="civ-slot draw-slot">
      <div className="draw-slot-head">
        <label className="draw-check">
          <input type="checkbox" checked={enabled} onChange={(event) => update({ enabled: event.target.checked })} />
          {title}
        </label>
        {!slot.node_id && (
          <button type="button" className="ms-btn ms-btn-ghost" onClick={remove} title="移除 LoRA" aria-label={`移除第 ${index + 1} 个 LoRA`}>
            <Trash2 size={14} />
          </button>
        )}
      </div>
      {slot.civitai ? (
        <div className="civ-weights">
          <span className="ms-hint civ-workflow-name">{slot.civitai.wf || '内置 MOSS'} · {slot.civitai.base_name}</span>
          <input className="ms-input ms-mono" aria-label="已核验文件" readOnly value={slot.lora_name} />
          {['strength_model', 'strength_clip'].map((key) => slot[key] !== null && (
            <label key={key}>
              {key === 'strength_model' ? 'MODEL' : 'CLIP'}
              <input
                type="number" className="ms-input ms-mono" min={-4} max={4} step={0.05}
                value={slot[key]} disabled={!enabled} onChange={(event) => update({ [key]: Number(event.target.value) })}
              />
            </label>
          ))}
          {slot.strength_clip === null && <span className="ms-hint">当前链路仅支持 MODEL</span>}
          {enabled && !slot.strength_model && <span className="civ-warning">请设非零权重或取消勾选</span>}
        </div>
      ) : (
        <div className="draw-slot-fields">
          <input
            className="ms-input ms-mono" value={slot.lora_name} readOnly={Boolean(slot.node_id)}
            aria-label="LoRA 文件名" placeholder="loras/ 下的相对文件名" title="loras/ 目录下的相对文件名，例如 style.safetensors"
            onChange={(event) => update({ lora_name: event.target.value })}
          />
          <input
            type="number" className="ms-input ms-mono" step={0.05} min={-4} max={4}
            value={slot.strength_model} disabled={!enabled} title="模型权重" aria-label="模型权重"
            onChange={(event) => update({ strength_model: Number(event.target.value) })}
          />
        </div>
      )}
    </div>
  );
}

export default function LoraSlots({ panelRef, slots, setSlots, onOpenLora }) {
  const append = () => {
    const extra = { id: `extra-${Date.now().toString(36)}`, lora_name: '', strength_model: 0.8, strength_clip: 0, enabled: true };
    setSlots((prev) => [...prev, extra]);
  };

  return (
    <details className="draw-section" ref={panelRef}>
      <summary>
        <Layers size={15} /> LoRA 槽位
        <span className="draw-value">{slots.length ? `已启用 ${slots.filter((slot) => slot.enabled !== false).length} / ${slots.length}` : '未添加'}</span>
        <ChevronDown className="draw-chevron" size={15} />
      </summary>
      <div className="draw-fields">
        <div className="ms-row">
          <button type="button" className="ms-btn ms-btn-sm" onClick={onOpenLora}>
            <Layers size={14} /> 找 LoRA
          </button>
          <button type="button" className="ms-btn ms-btn-sm" onClick={append}>
            <Plus size={14} /> 追加动态 LoRA
          </button>
        </div>
        {slots.map((slot, index) => (
          <Slot
            key={slot.node_id || slot.id || index} slot={slot} index={index}
            update={(patch) => setSlots((prev) => prev.map((item, i) => i === index ? { ...item, ...patch } : item))}
            remove={() => setSlots((prev) => prev.filter((_, i) => i !== index))}
          />
        ))}
      </div>
    </details>
  );
}
