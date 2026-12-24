import React from 'react';
import { ArrowLeftRight, ChevronDown, Shuffle, SlidersHorizontal } from 'lucide-react';
import { ASPECT_PRESETS, MOSS_PROFILES, RESOLUTION_TIERS } from '../../mossPresets.js';

const samplingFields = [
  { name: 'steps', label: '步数（Steps）', min: 1, max: 50, step: 1 },
  { name: 'cfg_scale', label: 'CFG', min: 0, max: 12, step: 0.1 },
  { name: 'lora_strength', label: 'LoRA 强度', min: -4, max: 4, step: 0.1 },
  { name: 'shift', label: 'Shift 参考', min: 0, max: 12, step: 0.1 },
];

function Dimension({ label, value, onChange }) {
  return (
    <label className="draw-dimension">
      {label}
      <input
        type="number" className="ms-input ms-mono" aria-label={`${label}（px）`}
        step={16} min={256} max={2048} value={value} onChange={(event) => onChange(Number(event.target.value))}
      />
      <span>px</span>
    </label>
  );
}

export default function DrawParameters({ form, updateForm, profileId, onSelectProfile, tier, setTier }) {
  // Drafts and reference images can change dimensions independently of the tier picker.
  const aspectMatch = ASPECT_PRESETS.find((aspect) => Object.values(aspect.sizes)
    .some(([width, height]) => width === form.width && height === form.height));
  const selectedTier = RESOLUTION_TIERS.find(({ id }) => {
    const size = aspectMatch?.sizes[id];
    return size && size[0] === form.width && size[1] === form.height;
  })?.id ?? tier;

  const applyTier = (nextTier) => {
    setTier(nextTier);
    if (aspectMatch) {
      const [width, height] = aspectMatch.sizes[nextTier];
      updateForm({ width, height });
    }
  };

  return (
    <>
      <div className="draw-canvas draw-fields">
        <div className="draw-setting-row">
          <span>预设</span>
          <div className="draw-choices" role="group" aria-label="模型预设">
            {Object.values(MOSS_PROFILES).map((profile) => (
              <button
                type="button" key={profile.id} title={profile.summary} aria-pressed={profileId === profile.id}
                onClick={() => onSelectProfile(profile.id)}
              >
                {profile.name}
              </button>
            ))}
          </div>
        </div>
        <div className="draw-setting-row">
          <span>画幅</span>
          <div className="draw-choices" role="group" aria-label="分辨率">
            {RESOLUTION_TIERS.map((item) => (
              <button type="button" key={item.id} aria-pressed={selectedTier === item.id} onClick={() => applyTier(item.id)}>
                {item.label}
              </button>
            ))}
          </div>
        </div>
        <div className="draw-ratios" role="group" aria-label="画幅比例">
          {ASPECT_PRESETS.map((aspect) => {
            const [width, height] = aspect.sizes[selectedTier] || aspect.sizes.std;
            return (
              <button
                key={aspect.id} type="button" aria-label={aspect.label} title={`${aspect.label} · ${width}×${height}`}
                aria-pressed={form.width === width && form.height === height}
                onClick={() => updateForm({ width, height })}
              >
                <span style={{ '--draw-ratio': width / height }} />
                {aspect.id}
              </button>
            );
          })}
        </div>
        <div className="draw-dimensions">
          <Dimension label="宽" value={form.width} onChange={(width) => updateForm({ width })} />
          <button
            type="button" className="ms-btn ms-btn-ghost" title="交换宽高" aria-label="交换宽高"
            onClick={() => updateForm({ width: form.height, height: form.width })}
          >
            <ArrowLeftRight size={16} />
          </button>
          <Dimension label="高" value={form.height} onChange={(height) => updateForm({ height })} />
        </div>
      </div>
      <details className="draw-section">
        <summary>
          <SlidersHorizontal size={15} /> 采样与种子
          <span className="draw-value">{form.steps} 步 · CFG {form.cfg_scale} · {form.seed || '随机'}</span>
          <ChevronDown className="draw-chevron" size={15} />
        </summary>
        <div className="draw-fields">
          <div className="draw-sampling">
            {samplingFields.map(({ name, label, min, max, step }) => (
              <label key={name}>
                <span className="ms-label">{label}</span>
                <input
                  type="number" className="ms-input ms-mono" min={min} max={max} step={step}
                  value={form[name]} onChange={(event) => updateForm({ [name]: Number(event.target.value) })}
                />
              </label>
            ))}
          </div>
          <div className="draw-seed">
            <input
              className="ms-input ms-mono" inputMode="numeric" value={form.seed} aria-label="随机种子（留空则每张随机）"
              onChange={(event) => updateForm({ seed: event.target.value.replace(/\D/g, '').slice(0, 20) })}
              placeholder="留空则每张随机"
            />
            <button type="button" className="ms-btn ms-btn-sm" onClick={() => updateForm({ seed: '' })}>
              <Shuffle size={14} /> 置为随机
            </button>
          </div>
        </div>
      </details>
    </>
  );
}
