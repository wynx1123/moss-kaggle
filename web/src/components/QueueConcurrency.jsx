import React, { useState } from 'react';

export default function QueueConcurrency({ concurrency, maxConcurrency, onChange }) {
  const [saving, setSaving] = useState(false);
  async function choose(value) {
    if (saving || value === concurrency) return;
    setSaving(true);
    try { await onChange(value); }
    finally { setSaving(false); }
  }
  return (
    <div className="ms-seg" role="group" aria-label="队列并发">
      {[1, 2].map(value => (
        <button key={value} type="button" aria-pressed={concurrency === value} disabled={saving}
          className={`ms-seg-btn${concurrency === value ? ' active' : ''}`} onClick={() => choose(value)}
          title={value > maxConcurrency ? '双端口可用时生效' : undefined}>
          {value === 1 ? '单路' : '双路并发'}
        </button>
      ))}
    </div>
  );
}
