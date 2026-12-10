import test from 'node:test';
import assert from 'node:assert/strict';
import {
  buildBaseModelCacheTarget,
  findBaseModelOption,
  getBaseModelFields,
  supportsBaseModelFile,
} from './workflowModelSwitcher.js';
import { normalizeWorkflowForm } from './studioUtils.js';

test('base model fields retain runtime choices and recognize both loader types', () => {
  const fields = getBaseModelFields({
    groups: [
      { node_id: '12', title: 'UNETLoader', class_type: 'UNETLoader', fields: [
        { id: '12.unet_name', input: 'unet_name', type: 'select', options: ['base.safetensors'], value: 'base.safetensors' },
      ] },
      { node_id: '20', title: 'CheckpointLoaderSimple', class_type: 'CheckpointLoaderSimple', fields: [
        { id: '20.ckpt_name', input: 'ckpt_name', type: 'select', options: ['photo.ckpt'], value: 'photo.ckpt' },
      ] },
      { node_id: '3', title: 'KSampler', class_type: 'KSampler', fields: [
        { id: '3.steps', input: 'steps', type: 'number', value: 20 },
      ] },
    ],
    values: { '12.unet_name': 'override.safetensors' },
    locked: ['20.ckpt_name'],
  });

  assert.deepEqual(fields.map((field) => [field.key, field.loaderKind]), [
    ['12.unet_name', 'unet'],
    ['20.ckpt_name', 'checkpoint'],
  ]);
  assert.equal(fields[0].value, 'override.safetensors');
  assert.equal(fields[0].options[0], 'base.safetensors');
  assert.equal(fields[1].locked, true);
});

test('base model fields can be read from flat forms and reject mismatched node classes', () => {
  const fields = getBaseModelFields({
    fields: [
      { id: '1.unet_name', input: 'unet_name', class_type: 'UNETLoader', options: ['moss.safetensors'] },
      { id: '2.unet_name', input: 'unet_name', class_type: 'SomeOtherNode', options: ['ignored.safetensors'] },
    ],
  });
  assert.deepEqual(fields.map((field) => field.key), ['1.unet_name']);
});

test('normalized workflow forms still expose loader fields when group titles are custom', () => {
  const form = normalizeWorkflowForm({
    groups: [{
      title: '底座权重',
      class_type: 'UNETLoader',
      fields: [{ id: '12.unet_name', input: 'unet_name', type: 'select', options: ['base.safetensors'], value: 'base.safetensors' }],
    }],
  });
  assert.deepEqual(getBaseModelFields(form).map((field) => field.key), ['12.unet_name']);
});

test('download targets use the loader model directory and keep HF files unique by repo', () => {
  const unet = buildBaseModelCacheTarget({ repo: 'studio/moss', filename: 'v2/model.safetensors' }, { loaderKind: 'unet' });
  assert.deepEqual(unet, {
    filename: 'v2/model.safetensors',
    modelName: 'hf-c3R1ZGlvL21vc3M/v2/model.safetensors',
    name: 'hf-c3R1ZGlvL21vc3M/v2/model.safetensors',
    target: 'diffusion_models/hf-c3R1ZGlvL21vc3M/v2/model.safetensors',
  });

  const checkpoint = buildBaseModelCacheTarget({ filename: 'photo.safetensors' }, { loaderKind: 'checkpoint' });
  assert.equal(checkpoint.target, 'checkpoints/photo.safetensors');
});

test('repository encoding keeps similarly named HF repositories distinct', () => {
  const first = buildBaseModelCacheTarget({ repo: 'owner/repo-name', filename: 'model.safetensors' }, { loaderKind: 'unet' });
  const second = buildBaseModelCacheTarget({ repo: 'owner-repo/name', filename: 'model.safetensors' }, { loaderKind: 'unet' });
  assert.notEqual(first.modelName, second.modelName);
  assert.notEqual(first.target, second.target);
});

test('downloaded models match runtime options without guessing among duplicate basenames', () => {
  const field = { options: ['repo-a/model.safetensors', 'repo-b/model.safetensors'] };
  assert.equal(findBaseModelOption(field, { modelName: 'repo-a/model.safetensors', filename: 'model.safetensors' }), 'repo-a/model.safetensors');
  assert.equal(findBaseModelOption(field, { modelName: 'new/model.safetensors', filename: 'model.safetensors' }), '');
  assert.equal(findBaseModelOption({ options: ['model.safetensors'] }, { modelName: 'new/model.safetensors', filename: 'model.safetensors' }), '');
});

test('base model downloads are limited to cache-supported ComfyUI weights', () => {
  for (const filename of ['model.safetensors', 'model.pt', 'model.pth', 'model.bin', 'model.onnx']) {
    assert.equal(supportsBaseModelFile(filename), true);
  }
  for (const filename of ['model.gguf', 'model.ckpt', 'notes.txt']) {
    assert.equal(supportsBaseModelFile(filename), false);
  }
});
