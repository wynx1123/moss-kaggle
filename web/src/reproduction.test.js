import test from 'node:test';
import assert from 'node:assert/strict';
import {
  compareReproduction, findWorkSnapshot, freezeReproduction, inspectReproduction,
  reproductionSource, reproductionTarget,
} from './reproduction.js';

const item = { provider: 'kaggle', name: 'koma_1000_aaaaaaaa.png', size: '1536x2048', seed: 0 };
const hash = 'a'.repeat(64);
const wf = { active: 'portrait', workflow_hash: hash };
const native = { node_id: '4', lora_name: 'style.safetensors', enabled: true, strength_model: 1, strength_clip: 0 };
const form = { fields: [{ key: '3.unet_name', value: 'base.safetensors' }], values: {} };
const status = { phase: 'ready', runtime_provider: 'kaggle', deployed_models: { unet: 'stock.safetensors' } };
const primary = reproductionTarget('', [], true, status);
const current = { target: primary, provider: 'kaggle', workflow: wf, slots: [native] };
const snapshot = freezeReproduction({
  prompt: 'portrait, sketch', basePrompt: 'portrait', artist: { id: 'artist', prompt: 'sketch' },
  width: 768, height: 1024, steps: 8, cfg_scale: 0, lora_strength: 0, seed: '98', wf: wf.active,
  upscale: true, loras: [{ ...native, strength_model: 0, enabled: false }],
}, wf, form, [], primary);
const reports = { form, report: { workflow_hash: hash }, nodeReport: {
  workflow_ready: true, base_name: 'base.safetensors', workflow_hash: hash,
} };

test('only a completed result with the same provider and filename can supply a snapshot', () => {
  const job = { status: 'done', result: item, snapshot };
  const unrelated = [
    { ...job, status: 'running' }, { ...job, result: { ...item, provider: 'colab' } },
    { ...job, result: { ...item, name: 'other.png' } },
  ];
  assert.equal(findWorkSnapshot(item, unrelated), null);
  assert.equal(findWorkSnapshot({ name: item.name }, [job]), null);
  const source = findWorkSnapshot(item, [...unrelated, job]);
  assert.equal(source.seed, 0);
  assert.equal(source.prompt, snapshot.prompt);
  assert.equal(snapshot.seed, '98');
  const dispatched = findWorkSnapshot(item, [{ ...job, result: { ...item, node_id: 'pool-b' } }]);
  assert.equal(reproductionSource(item, dispatched, []).node, 'pool-b');
});

test('matching workflow restores the input canvas, actual zero seed, artist and disabled zero-weight slot', () => {
  const source = reproductionSource(item, snapshot, [snapshot.artist]);
  assert.equal(source.form.width, 768);
  assert.equal(source.form.height, 1024);
  assert.equal(source.form.seed, '0');
  assert.equal(source.form.cfg_scale, 0);
  assert.equal(source.form.lora_strength, 0);
  assert.equal(source.form.count, 1);
  assert.equal(source.form.prompt, 'portrait');
  assert.equal(source.artistId, 'artist');
  const compared = compareReproduction(source, current, reports);
  assert.deepEqual(compared.warnings, []);
  assert.deepEqual(compared.slots, snapshot.loras);
  assert.equal(native.enabled, true);
  const missing = reproductionSource({ ...item, seed: '18446744073709551615' }, snapshot, []);
  assert.equal(missing.form.seed, '18446744073709551615');
  assert.equal(missing.form.prompt, snapshot.prompt);
  assert.equal(missing.artistId, null);
});

test('changed workflow fingerprints and different model overrides do not overwrite active slots', () => {
  const source = reproductionSource(item, { ...snapshot, workflow_values: { '3.unet_name': 'old.safetensors' },
    workflow_bundle: { workflow: { 3: { inputs: { unet_name: 'factory.safetensors' } } } },
  }, []);
  assert.equal(source.models.base, 'old.safetensors');
  const result = compareReproduction(source, current, { ...reports,
    nodeReport: { ...reports.nodeReport, workflow_hash: 'b'.repeat(64) },
  });
  assert.match(result.warnings.join('\n'), /指纹已改变/);
  assert.match(result.warnings.join('\n'), /工作流表单已变更/);
  assert.match(result.warnings.join('\n'), /old.safetensors → base.safetensors/);
  assert.deepEqual(result.slots, current.slots);
});

test('primary inventory lists missing nodes, models and LoRAs without mislabelling unknown files', () => {
  const source = reproductionSource(item, snapshot, []);
  const report = { missing_nodes: ['CustomOutput'], dependencies: [
    { folder: 'loras', filename: 'style.safetensors', status: 'missing' },
    { folder: 'diffusion_models', filename: 'base.safetensors', status: 'missing' },
    { folder: 'vae', filename: 'vae.safetensors', status: 'unknown' },
  ] };
  const result = compareReproduction(source, current, { ...reports, report });
  assert.match(result.warnings.join('\n'), /缺少工作流节点 · CustomOutput/);
  assert.match(result.warnings.join('\n'), /缺少 LoRA · style.safetensors/);
  assert.match(result.warnings.join('\n'), /缺少模型 · base.safetensors/);
  assert.match(result.warnings.join('\n'), /无法核验模型 · vae.safetensors/);
  const remote = compareReproduction(source, { ...current, target: { id: 'other', online: true } }, { report, form });
  assert.match(remote.warnings.join('\n'), /算力节点已变更/);
  assert.doesNotMatch(remote.warnings.join('\n'), /CustomOutput|缺少 LoRA/);
});

test('old gallery records are bounded and cannot inject remote images, unsafe slots or mode flags', () => {
  const source = reproductionSource({ ...item, operation: 'inpaint', prompt: 'clouds', neg: 'rain', cfg: 4.5,
    seed: '18446744073709551616', steps: 1000, size: '0x10000', upscale: 'true',
    init_image: 'https://example.invalid/x.png', mask_image: 'data:image/svg+xml;base64,PHN2Zz4=',
    loras: [{ lora_name: '../secret.safetensors', strength_model: 9 }], submit: true,
  }, null, []);
  assert.equal(source.form.mode, 'inpaint');
  assert.equal(source.form.cfg_scale, 4.5);
  assert.equal(source.form.negative_prompt, 'rain');
  assert.equal(source.form.upscale, false);
  assert.equal(source.form.seed, '');
  assert.equal(source.form.width, undefined);
  assert.equal(source.form.steps, undefined);
  assert.equal(source.form.submit, undefined);
  assert.equal(source.initImage, '');
  assert.equal(source.maskImage, '');
  assert.deepEqual(source.loras, []);
  assert.match(source.warnings.join('\n'), /未找到对应/);
  assert.match(source.warnings.join('\n'), /缺少参考图/);
  assert.match(source.warnings.join('\n'), /缺少重绘蒙版/);
});

test('pending allocation and offline routes never check a guessed node or start one', async () => {
  const pool = [{ id: 'node-a', enabled: true, capabilities: ['image'], health: { online: false } }];
  const source = reproductionSource(item, snapshot, []);
  const calls = [];
  const checks = {
    checkWorkflow: () => { calls.push('workflow'); throw new Error('offline'); },
    getWorkflowForm: () => { calls.push('form'); return form; },
    checkNode: () => { calls.push('node'); },
  };
  const auto = await inspectReproduction(source, { ...current, target: reproductionTarget('', pool, true, status) }, checks);
  const off = await inspectReproduction(source, { ...current, target: reproductionTarget('node-a', pool, true, status) }, checks);
  assert.match(auto.warnings.join('\n'), /自动调度/);
  assert.match(off.warnings.join('\n'), /节点离线/);
  assert.deepEqual(calls, ['workflow', 'form', 'workflow', 'form']);
});

test('managed LoRAs require a matching file receipt on the new node and retain future preflight checks', async () => {
  const sha256 = 'b'.repeat(64);
  const file = { filename: 'line.safetensors', size: 8000000, sha256 };
  const slot = { lora_name: 'local.safetensors', strength_model: 0.8, enabled: true };
  const data = 'data:image/png;base64,iVBORw0KGgo=';
  const frozen = freezeReproduction({
    ...snapshot, mode: 'inpaint', init_image: data, mask_image: data, grow_mask_by: 0, denoise: 0.6,
    reproduction: undefined, loras: [slot], workflow_values: { '6.text': 'private' },
    lora_context: { base_name: 'base.safetensors', workflow_hash: hash,
      files: [{ sha256, lora_name: slot.lora_name, versionId: 2, fileId: 4 }] },
  }, wf, form, [{ ...slot, civitai: { ...file, token: 'do-not-copy' } }], primary);
  assert.doesNotMatch(JSON.stringify(frozen.reproduction), /do-not-copy|private|base64|portrait/);
  const source = reproductionSource(item, frozen, []);
  assert.equal(source.initImage, data);
  assert.equal(source.maskImage, data);
  assert.equal(source.form.grow_mask_by, 0);
  assert.equal(source.form.init_image, undefined);
  const calls = [];
  const checks = {
    checkWorkflow: async () => ({ report: reports.report }), getWorkflowForm: async () => form,
    checkNode: async payload => {
      calls.push(payload);
      return { ...reports.nodeReport, can_append: true, instance: 'new-instance',
        items: [{ sha256, available: calls.length > 1, lora_name: 'renamed.safetensors' }] };
    },
  };
  const next = { ...current, target: { id: 'node-b', online: true }, slots: [] };
  const missing = await inspectReproduction(source, next, checks);
  assert.deepEqual(calls, [{ node_id: 'node-b', wf: 'portrait', steps: 8, files: [file] }]);
  assert.match(missing.warnings.join('\n'), /目标节点缺少 LoRA/);
  assert.deepEqual(missing.slots, []);
  const ready = await inspectReproduction(source, next, checks);
  assert.equal(ready.slots[0].civitai.node_id, 'node-b');
  assert.equal(ready.slots[0].civitai.instance, 'new-instance');
  assert.equal(ready.slots[0].lora_name, 'renamed.safetensors');
});
