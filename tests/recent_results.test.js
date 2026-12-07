'use strict';
// M1: 断线后从「最近结果」补回历史，按文件名去重。直接测试 React 前端的 recentResults.js 实现。
const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

const modUrl = pathToFileURL(path.join(__dirname, '..', 'web', 'src', 'recentResults.js')).href;

const item = (job, name, extra = {}) => ({
  job_id: job,
  status: 'complete',
  provider: 'kaggle',
  name,
  id: 'kaggle:' + name,
  url: '/moss/files/' + name,
  prompt: 'p',
  seed: '1',
  t: 1000,
  ...extra,
});

test('recent results are added to history once, deduplicated by file name', async () => {
  const { createRecentResultsController, mergeRecentItemsIntoHistory } = await import(modUrl);
  const a = 'moss_1700000000_aaaaaaaa.png';
  const b = 'moss_1700000001_bbbbbbbb.png';
  const responses = [
    { ok: true, available: true, items: [item('j2', b, { t: 2000 }), item('j1', a)] },
    { ok: true, available: true, items: [item('j2', b), item('j1', a)] },
  ];
  let history = [{ url: 'https://panel.example/moss/files/' + a, prompt: 'p', t: 1000 }];
  const ctrl = createRecentResultsController({
    fetchRecent: async () => responses.shift() || { ok: true, available: true, items: [] },
    onSyncItems: (items, skipJob) => {
      history = mergeRecentItemsIntoHistory(history, items, { skipJob }).history;
    },
    sleep: async () => {},
  });
  await ctrl.sync();
  await ctrl.sync();
  assert.deepEqual(
    history.map((h) => h.url),
    ['/moss/files/' + b, 'https://panel.example/moss/files/' + a],
  );
});

test('waiting for a disconnected job returns its result; mergeSingleResultIntoHistory merges instead of duplicating', async () => {
  const { createRecentResultsController, mergeSingleResultIntoHistory } = await import(modUrl);
  const name = 'moss_1700000002_cccccccc.png';
  const responses = [
    { ok: true, available: true, items: [] },
    { ok: true, available: true, items: [item('job', name)] },
  ];
  const ctrl = createRecentResultsController({
    fetchRecent: async () => responses.shift() || { ok: true, available: true, items: [] },
    sleep: async () => {},
  });
  const found = await ctrl.waitForJob('job', undefined);
  assert.equal(found.job_id, 'job');
  assert.equal(found.name, name);
  // 另一处同步先把同一张图放进了历史
  const initial = [{ url: found.url, name, gallerySaved: true, galleryOnly: true }];
  const merged = mergeSingleResultIntoHistory(initial, {
    url: found.url,
    name,
    provider: 'kaggle',
    prompt: 'p',
    basePrompt: 'base',
    wf: 'flow',
    t: 5,
  });
  assert.equal(merged.length, 1);
  assert.equal(merged[0].basePrompt, 'base');
  assert.equal(merged[0].galleryOnly, false);
});

test('waiting stops when the panel has no recent-results endpoint (e.g. Cloudflare build)', async () => {
  const { createRecentResultsController } = await import(modUrl);
  let calls = 0;
  const ctrl = createRecentResultsController({
    fetchRecent: async () => {
      calls += 1;
      return { ok: false, status: 404, available: false, items: null };
    },
    sleep: async () => {},
  });
  assert.equal(await ctrl.waitForJob('job', undefined), null);
  assert.equal(calls, 6);
});

test('network outages while waiting do not give up early', async () => {
  const { createRecentResultsController } = await import(modUrl);
  const name = 'moss_1700000003_dddddddd.png';
  let n = 0;
  const ctrl = createRecentResultsController({
    fetchRecent: async () => {
      n += 1;
      if (n <= 8) throw new TypeError('offline');
      return { ok: true, available: true, items: [item('job', name)] };
    },
    sleep: async () => {},
  });
  const found = await ctrl.waitForJob('job', undefined);
  assert.equal(found && found.name, name);
  assert.equal(n, 9);
});
