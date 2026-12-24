import React, { useEffect, useState } from 'react';
import { StudioApi } from '../../api.js';
import ProjectUsage from './ProjectUsage.jsx';

export default function Usage({ onToast }) {
  const [period, setPeriod] = useState('week');
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(true);
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    let current = true;
    setBusy(true);
    setError('');
    StudioApi.getUsage(period)
      .then(result => { if (current) setData(result); })
      .catch(failure => { if (current) setError(failure.message); })
      .finally(() => { if (current) setBusy(false); });
    return () => { current = false; };
  }, [period, revision]);

  const values = (data?.items || []).map(item => Number(item.consumed ?? item.cu_consumed ?? item.delta_cu ?? item.amount ?? 0));
  const max = values.reduce((peak, value) => Math.max(peak, value), 1);
  const points = values.map((value, index) => (values.length === 1 ? 300 : 20 + index * 560 / (values.length - 1)) + ',' + (145 - value / max * 120)).join(' ');
  const summary = data?.summary || {};
  const breakdown = value => Array.isArray(value) ? value : Object.entries(value || {}).map(([name, consumed]) => ({ name, consumed }));

  return (
    <div className="ms-stack">
      <div className="ms-row">
        {[['day', '日'], ['week', '周'], ['month', '月']].map(([key, label]) => (
          <button key={key} aria-pressed={period === key} className={'ms-btn ' + (period === key ? 'ms-btn-primary' : '')}
            onClick={() => { if (key !== period) { setData(null); setPeriod(key); } }}>{label}</button>
        ))}
        <button className="ms-btn" disabled={busy} onClick={async () => {
          setBusy(true);
          try { await StudioApi.sampleUsage(); setRevision(value => value + 1); onToast?.('消费数据已采样', 'good'); }
          catch (failure) { setError(failure.message); setBusy(false); }
        }}>{busy ? '读取中…' : '立即采样'}</button>
      </div>
      {error && <div role="alert" className="ms-alert bad">{error}</div>}
      <div className="ms-usage-summary">
        {[['已消耗 CU', summary.consumed], ['剩余 CU', summary.remaining], ['CU / 小时', summary.burn_rate]].map(([label, value]) => (
          <div key={label}><small>{label}</small><strong>{value == null ? '—' : Number(value).toFixed(2)}</strong></div>
        ))}
      </div>
      <div className="ms-cu-chart">
        <svg viewBox="0 0 600 170" role="img" aria-label="CU 消耗采样曲线">
          <path d="M20 25V145H580" fill="none" stroke="var(--ms-border)" />
          {values.length > 0 && (
            <>
              <polyline points={points} fill="none" stroke="var(--ms-signal)" strokeWidth="2" />
              {values.map((value, index) => (
                <circle key={index} cx={values.length === 1 ? 300 : 20 + index * 560 / (values.length - 1)} cy={145 - value / max * 120} r="3" fill="var(--ms-signal)">
                  <title>{value.toFixed(3)} CU</title>
                </circle>
              ))}
            </>
          )}
        </svg>
        {!values.length && <p className="ms-hint">暂无采样。连接 Colab 后可采集真实 CU 消费。</p>}
      </div>
      <ProjectUsage usage={data?.project_usage} />
      <div className="ms-media-fields">
        {[['运行模式', summary.by_mode], ['账户', summary.by_account]].map(([label, rows]) => (
          <div key={label}>
            <h3>按{label}汇总</h3>
            {breakdown(rows).map((row, index) => (
              <div className="ms-managed-row" key={row.name || row.account_id || row.mode || index}>
                <span>{row.name || row.account_id || row.mode || '未知'}</span>
                <strong className="ms-mono">{Number(row.consumed ?? row.total ?? row.cu ?? 0).toFixed(3)} CU</strong>
              </div>
            ))}
          </div>
        ))}
      </div>
    </div>
  );
}
