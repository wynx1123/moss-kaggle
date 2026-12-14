import React from 'react';

const accelerators = [
  ['T4', '15 GB · 免费'], ['L4', '22.5 GB · Pro'], ['G4', '24 GB'],
  ['V100', '16 GB'], ['A100', '40 GB · Pro+'], ['H100', '80 GB'],
];

const options = [
  ['high_ram', 'High-RAM 高内存'],
  ['auto_queue', '无卡或降级时自动重试'],
  ['dual_port', '双端口并发（8188 / 8189）'],
];

export default function ColabOptions({ config, update }) {
  return (
    <>
      <label>OAuth 凭据（authorized_user JSON）
        <textarea className="ms-textarea ms-mono" rows={3} value={config.credential} spellCheck={false}
          onChange={event => update({ credential: event.target.value })}
          placeholder={config.configured ? '留空沿用现有凭据' : '粘贴 colab-credentials.json 内容'} />
      </label>
      <div className="ms-channel-fields">
        <label>GPU 型号
          <select className="ms-select" value={config.accelerator || 'T4'} onChange={event => update({ accelerator: event.target.value })}>
            {accelerators.map(([model, spec]) => <option value={model} key={model}>NVIDIA {model} · {spec}</option>)}
          </select>
        </label>
        <div className="ms-channel-vram">
          <label>显存下限（GB）
            <input className="ms-input ms-mono" type="number" min={0} max={160} step={1} required
              value={config.min_vram_gb ?? 0} onChange={event => update({ min_vram_gb: event.target.value })} />
          </label>
          <div role="group" aria-label="显存下限预设">
            {[0, 15, 20, 24, 36, 70].map(value => (
              <button key={value} type="button" aria-pressed={String(config.min_vram_gb ?? 0) === String(value)}
                onClick={() => update({ min_vram_gb: value })}>{value ? `${value}` : '不限'}</button>
            ))}
          </div>
        </div>
      </div>
      <div className="ms-row ms-channel-options">
        {options.map(([key, label]) => (
          <label key={key} className="ms-channel-check">
            <input type="checkbox" checked={Boolean(config[key])} onChange={event => update({ [key]: event.target.checked })} />
            {label}
          </label>
        ))}
      </div>
    </>
  );
}
