import test from 'node:test';
import assert from 'node:assert/strict';
import { firstImageConnection, firstImageProgress, modelSpace } from './firstImage.js';

test('unconfigured credentials, saved callbacks and automatic tunnel are different states', () => {
  assert.equal(firstImageConnection('kaggle', {}).authorized, false);
  for (const public_url of ['http://127.0.0.1:8000', 'https://localhost', 'http://[::1]', 'http://192.168.0.1', 'bad',
    'https://example.org/path', 'https://example.org?query=x', 'http://user@example.org']) {
    assert.equal(firstImageConnection('kaggle', { public_url, batch_ready: true, auto_tunnel_ready: true }).linked, false);
  }
  assert.equal(firstImageConnection('kaggle', { auto_tunnel_ready: true }).linked, true);
  assert.equal(firstImageConnection('kaggle', { public_url: 'https://panel.example.org', batch_ready: true }).linked, true);
  assert.equal(firstImageConnection('colab', { configured: true, managed_ready: false }).authorized, false);
  assert.equal(firstImageConnection('colab', { managed_ready: true }).linked, true);
  assert.equal(firstImageConnection('kaggle', {}, false, false, true).authorized, false);
});

test('only default weights have a known estimate and free space must come from the node', () => {
  const defaults = { model_dataset: 'huggingface' };
  assert.match(modelSpace('kaggle', defaults), /15\.83 GiB.*未知/);
  assert.match(modelSpace('kaggle', defaults, 0), /0\.00 GiB.*不足/);
  assert.doesNotMatch(modelSpace('kaggle', { model_dataset: 'x/y' }, 4), /15\.83/);
  assert.match(modelSpace('colab', { skip_default_models: true }), /按需/);
  assert.doesNotMatch(modelSpace('colab', {}, 1024, true), /GiB/);
});

const result = { provider: 'kaggle', node_id: 'primary', name: 'koma_123_aaaa0000.png' };
const job = { status: 'done', result, completed_at: 5000 };
const off = { runtime_provider: 'kaggle', phase: 'off', confirmed_at: 6, confirmed: true };
const progress = (jobs, updates) => firstImageProgress(jobs, 'kaggle', off, { ...off, ...updates });

test('only the latest completed primary image in the current runtime can be checked', () => {
  const latest = { ...job, completed_at: 5100, result: { ...result, name: 'koma_124_aaaa1111.png' } };
  assert.equal(progress([job, latest]).name, latest.result.name);
  assert.equal(progress([job], { boot_at: 5.1 }).name, undefined);
  for (const invalid of [{ provider: 'colab' }, { provider: 'imported' }, { media_type: 'video' },
    { node_id: 'pool' }, { node_id: null }, { name: 'koma_123_aaaa0000.png/other' }]) {
    assert.equal(progress([{ ...job, result: { ...result, ...invalid } }]).name, undefined);
  }
  assert.equal(progress([{ ...job, status: 'running' }]).name, undefined);
  assert.equal(progress([{ ...job, snapshot: { job_type: 'video' } }]).name, undefined);
});

test('off, old receipts, forced resets and pending releases do not imply platform confirmation', () => {
  assert.equal(progress([]).released, false);
  for (const partial of [{ confirmed: false }, { confirmed_at: 4.9 }, { phase: 'stopping' },
    { runtime_provider: 'colab' }, { forced: true }, { desired: 'on' }]) {
    assert.equal(progress([job], partial).released, false);
  }
  assert.equal(progress([job]).released, true);
  assert.equal(firstImageProgress([job], 'kaggle', { ...off, phase: 'ready' }, off).released, false);
  assert.equal(firstImageProgress([job], 'kaggle', off, null, true).released, true);
});
