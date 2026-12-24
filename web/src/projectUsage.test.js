import { test } from 'node:test';
import assert from 'node:assert/strict';
import { formatDownloadBytes, formatUsageCost, formatUsageTime } from './projectUsage.js';

test('usage distinguishes missing measurements from recorded zeros', () => {
  for (const input of [null, undefined, NaN, Infinity, -1, false, '0']) {
    for (const format of [formatDownloadBytes, formatUsageCost, formatUsageTime]) {
      assert.equal(format(input), '未知');
    }
  }
  assert.equal(formatDownloadBytes(0), '0 B');
  assert.equal(formatUsageTime(0), '0 秒');
  assert.equal(formatUsageCost(0), '0.000');
  assert.equal(formatUsageCost(0.00015), '<0.001');
});

test('download totals use binary units and times do not wrap after a day', () => {
  assert.equal(formatDownloadBytes(1023), '1023 B');
  assert.equal(formatDownloadBytes(1536), '1.5 KiB');
  assert.equal(formatDownloadBytes(3 * 1024 ** 3), '3 GiB');
  assert.equal(formatUsageTime(32), '<1 秒');
  assert.equal(formatUsageTime(92000), '1 分 32 秒');
  assert.equal(formatUsageTime(90060000), '25 小时 1 分');
});
