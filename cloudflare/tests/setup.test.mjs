import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { deploymentConfig, mergeDeploymentConfig, prepareSecrets, parseWhoami, ensureWranglerAuth, recoverProvisionedConfig } from '../scripts/setup.mjs';

const template = { name: 'default', main: 'src/index.js', compatibility_date: '2026-11-17', workers_dev: true,
  assets: { directory: './dist', binding: 'ASSETS', run_worker_first: true }, vars: { KOMA_PUBLIC_BASE_PATH: '/koma', KOMA_COLAB_PUBLIC_BASE_PATH: '/koma-colab' },
  d1_databases: [{ binding: 'KOMA_DB' }], r2_buckets: [{ binding: 'KOMA_IMAGES' }], kv_namespaces: [{ binding: 'KOMA_CONFIG' }],
  durable_objects: { bindings: [{ name: 'KOMA_RUNTIMES', class_name: 'KomaRuntime' }] }, migrations: [{ tag: 'v1', new_sqlite_classes: ['KomaRuntime'] }] };

test('updates apply current source/assets/runtime while preserving deployment name, routes, resource IDs and settings', () => {
  const previous = { name: 'personal-studio', main: 'old-entry.js', account_id: 'test-account', routes: [{ pattern: 'studio.example.com', custom_domain: true }], workers_dev: false,
    vars: { KOMA_PUBLIC_BASE_PATH: '/my-kaggle', CUSTOM_SETTING: 'retained' }, d1_databases: [{ binding: 'KOMA_DB', database_id: 'existing-db' }],
    kv_namespaces: [{ binding: 'KOMA_CONFIG', id: 'existing-kv' }], r2_buckets: [{ binding: 'KOMA_IMAGES', bucket_name: 'existing-images' }, { binding: 'EXTRA_BUCKET', bucket_name: 'custom-images' }] };
  const merged = mergeDeploymentConfig(template, previous);
  assert.equal(merged.main, template.main); assert.deepEqual(merged.assets, template.assets); assert.deepEqual(merged.durable_objects, template.durable_objects);
  assert.equal(merged.name, previous.name); assert.equal(merged.account_id, previous.account_id); assert.deepEqual(merged.routes, previous.routes); assert.equal(merged.workers_dev, false);
  assert.equal(merged.vars.KOMA_PUBLIC_BASE_PATH, '/my-kaggle'); assert.equal(merged.vars.KOMA_COLAB_PUBLIC_BASE_PATH, '/koma-colab'); assert.equal(merged.vars.CUSTOM_SETTING, 'retained');
  assert.equal(merged.d1_databases[0].database_id, 'existing-db'); assert.equal(merged.kv_namespaces[0].id, 'existing-kv'); assert.equal(merged.r2_buckets[0].bucket_name, 'existing-images'); assert.equal(merged.r2_buckets[1].bucket_name, 'custom-images');
  assert.deepEqual(merged.migrations, template.migrations); assert.equal(previous.main, 'old-entry.js');
  assert.equal(deploymentConfig(template, 'personal-studio').workers_dev, true);
  assert.throws(() => deploymentConfig(template, 'bad/name'));
  assert.throws(() => deploymentConfig(template, 'personal-studio', 'https://example.com/path'));
});

test('a missing API key is generated once while existing password, signing secret and other secrets survive updates', () => {
  const previous = { KOMA_PANEL_PASSWORD: 'old-password', KOMA_SECRET: 'old-session-secret', EXTRA_SECRET: 'preserved' };
  const ready = prepareSecrets(previous);
  assert.equal(ready.KOMA_PANEL_PASSWORD, previous.KOMA_PANEL_PASSWORD); assert.equal(ready.KOMA_SECRET, previous.KOMA_SECRET); assert.equal(ready.EXTRA_SECRET, previous.EXTRA_SECRET);
  assert.match(ready.KOMA_API_KEY, /^[A-Za-z0-9_-]{43}$/); assert.deepEqual(prepareSecrets(ready), ready); assert.equal('KOMA_API_KEY' in previous, false);
  for (const invalid of [null, [], {}, { ...previous, KOMA_SECRET: 123 }, { ...previous, KOMA_API_KEY: '' }]) assert.throws(() => prepareSecrets(invalid));
});

test('structured whoami retries login only on an explicit unauthenticated result and verifies success', async () => {
  assert.equal(parseWhoami('{"loggedIn":true}'), true); assert.throws(() => parseWhoami('network failure'));
  let checks = 0; const calls = [];
  await ensureWranglerAuth(async args => {
    calls.push(args);
    if (args[0] === 'login') return '';
    if (++checks === 1) { const error = new Error('nonzero whoami exit'); error.output = '{"loggedIn":false}'; throw error; }
    return '{"loggedIn":true}';
  });
  assert.deepEqual(calls, [['whoami', '--json'], ['login'], ['whoami', '--json']]);
  const failure = new Error('network unavailable'); let requests = 0;
  await assert.rejects(ensureWranglerAuth(async () => { requests++; throw failure; }), error => error === failure);
  assert.equal(requests, 1);
});

test('non-TTY provisioning restores actual active bindings, persists them and skips recovery once identifiers exist', async () => {
  const workspace = await mkdtemp(path.join(tmpdir(), 'koma-setup-test-')), filename = path.join(workspace, 'wrangler.deploy.jsonc');
  try {
    const config = deploymentConfig(template, 'personal-studio'); const calls = [];
    const deployed = { resources: { bindings: [
      { name: 'KOMA_DB', type: 'd1', id: 'actual-db-id' }, { name: 'KOMA_CONFIG', type: 'kv_namespace', namespace_id: 'actual-kv-id' },
      { name: 'KOMA_IMAGES', type: 'r2_bucket', bucket_name: 'actual-images-bucket' }, { name: 'KOMA_PANEL_PASSWORD', type: 'secret_text' },
    ] } };
    const restored = await recoverProvisionedConfig(config, filename, async args => {
      calls.push(args);
      if (args[0] === 'deployments') return JSON.stringify([{ created_on: '2026-11-17T12:00:00Z', versions: [{ version_id: 'active-version', percentage: 100 }] }, { created_on: '2026-11-16T12:00:00Z', versions: [{ version_id: 'old-version', percentage: 100 }] }]);
      return JSON.stringify(deployed);
    });
    assert.equal(calls[1][2], 'active-version'); assert.equal(restored.d1_databases[0].database_id, 'actual-db-id'); assert.equal(restored.kv_namespaces[0].id, 'actual-kv-id'); assert.equal(restored.r2_buckets[0].bucket_name, 'actual-images-bucket');
    assert.deepEqual(JSON.parse(await readFile(filename, 'utf8')), restored); assert.equal(config.r2_buckets[0].bucket_name, undefined);
    assert.deepEqual(await recoverProvisionedConfig(restored, filename, () => { throw new Error('no command should run'); }), restored);
    await assert.rejects(recoverProvisionedConfig(config, filename, async () => '[]'), /未能确认/);
    await assert.rejects(recoverProvisionedConfig(config, filename, async args => args[0] === 'deployments' ? JSON.stringify([{ created_on: '2026-11-17', versions: [{ version_id: 'active', percentage: 100 }] }]) : JSON.stringify({ resources: { bindings: [] } })), /资源尚未确认/);
  } finally {
    assert.equal(path.dirname(path.resolve(workspace)), path.resolve(tmpdir())); assert.match(path.basename(workspace), /^koma-setup-test-/);
    await rm(workspace, { recursive: true, force: true });
  }
});
