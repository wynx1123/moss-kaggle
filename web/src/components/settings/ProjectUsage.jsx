import React from 'react';
import { formatDownloadBytes, formatUsageCost, formatUsageTime } from '../../projectUsage.js';
import './projectUsage.css';

export default function ProjectUsage({ usage }) {
  if (!Array.isArray(usage?.rows)) return null;
  const idleCU = Number.isFinite(usage.idle_cu) ? formatUsageCost(usage.idle_cu) + ' CU' : '未知';
  const nearLimit = usage.daily_limit > 0 && usage.daily_consumed >= usage.daily_limit * 0.8;

  return (
    <section className="ms-project-usage" aria-labelledby="project-usage-title">
      <div className="ms-row">
        <h3 id="project-usage-title">项目用量</h3>
        <span>账户空闲合计 <strong>{formatUsageTime(usage.idle_ms)}</strong> · <strong>{idleCU}</strong></span>
      </div>
      {nearLimit && (
        <div className="ms-alert" role="status">
          {usage.daily_consumed >= usage.daily_limit ? '已达到' : '已使用至少 80% 的'}每日预算，
          今日已用 {formatUsageCost(usage.daily_consumed)} / {formatUsageCost(usage.daily_limit)} CU（UTC）。
        </div>
      )}
      {usage.rows.length ? (
        <table aria-label="项目用量明细">
          <thead><tr>
            <th scope="col">项目</th><th scope="col">模型下载</th>
            <th scope="col">推理耗时</th><th scope="col">推理参考成本</th>
          </tr></thead>
          <tbody>
            {usage.rows.map(row => (
              <tr key={row.project}>
                <th scope="row">{row.project || '共享 / 未分项目'}{row.jobs > 0 && <small>{row.jobs} 次</small>}</th>
                <td data-label="模型下载" title={Number.isSafeInteger(row.download_bytes) ? row.download_bytes + ' B' : undefined}>
                  {formatDownloadBytes(row.download_bytes)}
                </td>
                <td data-label="推理耗时">{formatUsageTime(row.inference_ms)}</td>
                <td data-label="推理参考成本">{formatUsageCost(row.inference_cost)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p className="ms-hint">本期暂无记录。完成队列任务后，可在图库把作品移入项目。下载模型时也可指定项目。</p>
      )}
      <div className="ms-hint">
        {usage.budget_enabled
          ? '每日或单次 CU 预算用到 80% 时，通过「余量不足」事件提醒。'
          : '在「模型与预算」启用每日或单次 CU 上限，可在用到 80% 时收到提醒。'}
      </div>
      <details className="ms-hint">
        <summary>用量如何统计</summary>
        <p>按首件作品当前的图库项目汇总成功任务。推理耗时从请求网关到返回结果，含网络和节点排队时间。参考成本按当时的节点小时单价计算，缺少单价时显示未知。并发任务分别计时，实际扣费以平台账单为准。</p>
        <p>模型下载按下发时选择的项目归集，扣除续传前已有的字节，计入最后一次观察到进度的时段。未记录的下载显示未知。</p>
        <p>CU 按账户记录，不分摊到项目。空闲时长仅累计间隔不超过 150 秒且有扣费的空闲采样，空闲 CU 包含更长间隔的扣费。</p>
      </details>
    </section>
  );
}
