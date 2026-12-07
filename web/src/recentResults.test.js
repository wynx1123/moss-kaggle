import test from 'node:test';
import assert from 'node:assert/strict';
import {
  createRecentResultsController,
  extractRecentFilename,
  mergeRecentItemsIntoHistory,
  mergeSingleResultIntoHistory,
} from './recentResults.js';

test('extractRecentFilename parses both explicit name and moss image URL', () => {
  assert.equal(extractRecentFilename({ name: 'koma_1700000000_aaaaaaaa.png' }), 'koma_1700000000_aaaaaaaa.png');
  assert.equal(
    extractRecentFilename({ url: 'https://panel.example/koma/files/koma_1700000001_bbbbbbbb.png?x=1' }),
    'koma_1700000001_bbbbbbbb.png',
  );
  assert.equal(extractRecentFilename({ url: '/other/foo.png' }), '');
});

test('mergeRecentItemsIntoHistory respects skipJob and deletedIds', () => {
  const a = 'koma_1700000000_aaaaaaaa.png';
  const b = 'koma_1700000001_bbbbbbbb.png';
  const c = 'koma_1700000002_cccccccc.png';
  const deletedIds = new Set(['kaggle:' + b]);
  const res = mergeRecentItemsIntoHistory(
    [],
    [
      { job_id: 'j1', status: 'complete', provider: 'kaggle', name: a, url: '/files/' + a, t: 1000 },
      { job_id: 'j2', status: 'complete', provider: 'kaggle', name: b, url: '/files/' + b, t: 2000 },
      { job_id: 'j3', status: 'complete', provider: 'kaggle', name: c, url: '/files/' + c, t: 3000 },
    ],
    { skipJob: 'j3', deletedIds },
  );
  assert.equal(res.addedCount, 1);
  assert.deepEqual(res.history.map((h) => h.name), [a]);
});

test('mergeSingleResultIntoHistory upgrades existing entry in place without duplicating', () => {
  const name = 'koma_1700000004_eeeeeeee.png';
  const prev = [{ name, url: '/files/' + name, galleryOnly: true, prompt: 'raw' }];
  const next = mergeSingleResultIntoHistory(prev, { name, url: '/files/' + name, basePrompt: 'base', wf: 'wf1' });
  assert.equal(next.length, 1);
  assert.equal(next[0].basePrompt, 'base');
  assert.equal(next[0].prompt, 'raw');
  assert.equal(next[0].galleryOnly, false);
});

test('waitForJob aborts immediately when signal is cancelled', async () => {
  const ac = new AbortController();
  const ctrl = createRecentResultsController({
    fetchRecent: async () => ({ ok: true, available: true, items: [] }),
    pollIntervalMs: 5000,
  });
  setTimeout(() => ac.abort(), 15);
  await assert.rejects(ctrl.waitForJob('job-x', ac.signal), (err) => err.name === 'AbortError');
});
