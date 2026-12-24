import test from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { normalizeWorkflow, workflowHash, inspectWorkflow, applyMappings, safeName, KNOWN_SOURCES, convertUiToApi, extractLoraSlots } from '../src/standalone/workflows.js';

const graph = {
  '2': { class_type: 'LoraLoaderModelOnly', inputs: { lora_name: 'artist/style.safetensors', strength_model: 1 } },
  '10': { class_type: 'SaveImage', inputs: { filename_prefix: '测试' } },
};
const info = {
  LoraLoaderModelOnly: { input: { required: { lora_name: [['artist/style.safetensors', 'alternate/style.safetensors']], strength_model: ['FLOAT'] } } },
  SaveImage: { input: { required: { filename_prefix: ['STRING'] } } },
};

test('portable workflows retain original graph and GPU-compatible canonical hash', async () => {
  const bundle = normalizeWorkflow({ prompt: graph });
  assert.deepEqual(bundle.workflow, graph);
  const python = spawnSync(process.env.KOMA_TEST_PYTHON || 'python', ['-c', 'import sys,json,hashlib; print(hashlib.sha256(json.dumps(json.load(sys.stdin),sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest())'], { input: JSON.stringify(graph), encoding: 'utf8', env: { ...process.env, PYTHONUTF8: '1' }, windowsHide: true });
  assert.equal(python.status, 0, python.stderr);
  assert.equal(await workflowHash(bundle), python.stdout.trim());
  assert.equal(await workflowHash({ ...bundle, sources: { models: { 'loras/artist/style.safetensors': 'https://example.com/style' }, nodes: {} } }), await workflowHash(bundle));
});

test('reports distinguish offline, missing and actually available dependencies', async () => {
  const bundle = normalizeWorkflow(graph);
  const offline = await inspectWorkflow(bundle);
  assert.equal(offline.verified, false); assert.equal(offline.ok, false);
  assert.equal(offline.dependencies[0].status, 'unknown');
  const ready = await inspectWorkflow(bundle, info);
  assert.equal(ready.verified, true); assert.equal(ready.ok, true);
  const unavailable = structuredClone(info);
  unavailable.LoraLoaderModelOnly.input.required.lora_name = [['alternate/style.safetensors']];
  const report = await inspectWorkflow(bundle, unavailable);
  assert.equal(report.ok, false); assert.deepEqual(report.dependencies[0].candidates, ['alternate/style.safetensors']);
  assert.deepEqual(report.missing_models, ['lora_name=artist/style.safetensors']);
  const missingNode = await inspectWorkflow(bundle, { SaveImage: info.SaveImage });
  assert.deepEqual(missingNode.missing_nodes, ['LoraLoaderModelOnly']);
});

test('model mappings preserve download source and reject paths outside models', () => {
  const bundle = normalizeWorkflow(graph, { models: { 'loras/artist/style.safetensors': 'https://example.com/style' }, nodes: {} });
  const mapped = applyMappings(bundle, [{ node_id: '2', input: 'lora_name', filename: 'alternate/style.safetensors' }]);
  assert.equal(mapped.workflow['2'].inputs.lora_name, 'alternate/style.safetensors');
  assert.equal(mapped.sources.models['loras/alternate/style.safetensors'], 'https://example.com/style');
  assert.equal(bundle.workflow['2'].inputs.lora_name, 'artist/style.safetensors');
  assert.throws(() => applyMappings(bundle, [{ node_id: '2', input: 'lora_name', filename: '../private.safetensors' }]));
  assert.throws(() => applyMappings(bundle, [{ node_id: '10', input: 'filename_prefix', filename: 'private' }]));
});

test('invalid graphs, links and download credentials never pass local validation', () => {
  assert.throws(() => normalizeWorkflow({ nodes: [] }));
  assert.throws(() => normalizeWorkflow({ '1': { class_type: 'SaveImage', inputs: { images: ['missing', 0] } } }));
  assert.throws(() => normalizeWorkflow(graph, { models: { style: 'https://user:password@example.com/model' } }));
  assert.equal(safeName('foo/../../ 工作流'), 'foo_.._.._工作流');
});

test('six-LoRA dependency graphs retain nodes and known download sources offline', async () => {
  const names = Object.keys(KNOWN_SOURCES).filter(name => name.startsWith('loras/') && !name.startsWith('loras/moss/') && name !== 'loras/MOSS-Image-Anime-LoRA-ComfyUI.safetensors');
  assert.equal(names.length, 6);
  const original = Object.fromEntries(names.map((name, index) => [String(index), { class_type: 'LoraLoaderModelOnly', inputs: { lora_name: name.slice('loras/'.length), strength_model: 1 } }]));
  const bundle = normalizeWorkflow(original);
  assert.deepEqual(bundle.workflow, original);
  const report = await inspectWorkflow(bundle);
  assert.equal(report.ok, false);
  assert.equal(report.dependencies.filter(item => item.folder === 'loras').length, 6);
  assert.ok(report.dependencies.every(item => item.source_url));
  assert.ok(Object.values(KNOWN_SOURCES).some(url => url.includes('3422966')));
});

test('convertUiToApi resolves Reroute, control_after_generate, and exposes lora_slots', async () => {
  const ui = {
    nodes: [
      { id: 1, type: 'UNETLoader', widgets_values: ['moss.safetensors', 'default'], inputs: [], outputs: [{ name: 'MODEL', links: [1] }] },
      { id: 2, type: 'Reroute', inputs: [{ name: '', link: 1 }], outputs: [{ name: 'MODEL', links: [2] }] },
      { id: 3, type: 'LoraLoaderModelOnly', inputs: [{ name: 'model', link: 2 }], widgets_values: ['artist/style.safetensors', 0.8], outputs: [{ name: 'MODEL', links: [3] }] },
      { id: 4, type: 'KSampler', inputs: [{ name: 'model', link: 3 }], widgets_values: [999, 'randomize', 8, 1.5, 'er_sde', 'simple', 0.7] },
      { id: 5, type: 'Note', widgets_values: ['ignore me'] },
    ],
    links: [[1, 1, 0, 2, 0, 'MODEL'], [2, 2, 0, 3, 0, 'MODEL'], [3, 3, 0, 4, 0, 'MODEL']],
  };
  const uiInfo = {
    UNETLoader: { input: { required: { unet_name: [['moss.safetensors']], weight_dtype: [['default']] } } },
    LoraLoaderModelOnly: info.LoraLoaderModelOnly,
    KSampler: { input: { required: { model: ['MODEL'], seed: ['INT', { control_after_generate: true }], steps: ['INT'], cfg: ['FLOAT'], sampler_name: [['er_sde']], scheduler: [['simple']], denoise: ['FLOAT'] } } },
  };
  const bundle = convertUiToApi(ui, uiInfo);
  assert.deepEqual(Object.keys(bundle.workflow).sort(), ['1', '3', '4']);
  assert.deepEqual(bundle.workflow['3'].inputs.model, ['1', 0]);
  assert.equal(bundle.workflow['4'].inputs.seed, 999);
  assert.equal(bundle.workflow['4'].inputs.steps, 8);
  assert.equal(bundle.workflow['4'].inputs.denoise, 0.7);
  const slots = extractLoraSlots(bundle);
  assert.equal(slots.length, 1);
  assert.equal(slots[0].lora_name, 'artist/style.safetensors');
  assert.equal(slots[0].strength_model, 0.8);
  const report = await inspectWorkflow(bundle, uiInfo);
  assert.deepEqual(report.lora_slots, slots);
});
