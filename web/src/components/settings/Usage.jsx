import React, { useEffect, useState } from 'react';
import { StudioApi } from '../../api.js';

export default function Usage({ onToast }) {
  const [period, setPeriod] = useState('week');
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const load = async () => {
    setBusy(true);
    try {
      setData(await StudioApi.getUsage(period));
      setError('');
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
    }
  };
  useEffect(() => { void load(); }, [period]);

  const values = (data?.items || []).map(item => Number(item.consumed ?? item.cu_consumed ?? item.delta_cu ?? item.amount ?? 0));
  const max = Math.max(1, ...values);
  const points = values.map((value, index) => (values.length === 1 ? 300 : 20 + index * 560 / (values.length - 1)) + ',' + (145 - value / max * 120)).join(' ');
  const summary = data?.summary || {};
  const breakdown = value => Array.isArray(value) ? value : Object.entries(value || {}).map(([name, consumed]) => ({ name, consumed }));

  return (
    <div className="ms-stack">
      <div className="ms-row">
        {[['day', '日'], ['week', '周'], ['month', '月']].map(([key, label]) => (
          <button key={key} className={'ms-btn ' + (period === key ? 'ms-btn-primary' : '')} onClick={() => setPeriod(key)}>{label}</button>
        ))}
        <button className="ms-btn" disabled={busy} onClick={async () => {
          setBusy(true);
          try { await StudioApi.sampleUsage(); await load(); onToast?.('消费数据已采样', 'good'); }
          catch (failure) { setError(failure.message); }
          finally { setBusy(false); }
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
