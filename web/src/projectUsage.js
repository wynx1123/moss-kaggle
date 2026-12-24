export function formatUsageTime(ms) {
  if (!Number.isFinite(ms) || ms < 0) return '未知';
  if (ms > 0 && ms < 1000) return '<1 秒';
  const seconds = Math.floor(ms / 1000);
  const minutes = Math.floor(seconds / 60);
  if (minutes >= 60) return `${Math.floor(minutes / 60)} 小时 ${minutes % 60} 分`;
  if (minutes) return `${minutes} 分 ${seconds % 60} 秒`;
  return `${seconds} 秒`;
}

export function formatDownloadBytes(bytes) {
  if (!Number.isSafeInteger(bytes) || bytes < 0) return '未知';
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB'];
  let index = 0;
  while (bytes >= 1024 && index < units.length - 1) {
    bytes /= 1024;
    index += 1;
  }
  return `${Number(bytes.toFixed(2))} ${units[index]}`;
}

export function formatUsageCost(cost) {
  if (!Number.isFinite(cost) || cost < 0) return '未知';
  return cost > 0 && cost < 0.001 ? '<0.001' : cost.toFixed(3);
}
