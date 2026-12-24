import test from 'node:test';
import assert from 'node:assert/strict';
import { buildImageTemplateWorkflow } from './imageWorkflows.js';
import { imageTemplates } from './notebookChannels.js';

test('buildImageTemplateWorkflow generates SDXL, FLUX, and built-in MOSS workflows', () => {
  const illustrious = imageTemplates.find(t => t.id === 'illustrious-xl-v2');
  const noob = imageTemplates.find(t => t.id === 'noobai-xl-v1.1');
  const schnell = imageTemplates.find(t => t.id === 'flux1-schnell-q4');
  const dev = imageTemplates.find(t => t.id === 'flux1-dev-q4');
  const moss = imageTemplates.find(t => t.id === 'moss-image-int8');

  const ilWf = buildImageTemplateWorkflow(illustrious);
  assert.equal(ilWf.builtin, false);
  assert.equal(ilWf.steps, 24);
  assert.equal(ilWf.cfg_scale, 6.5);
  assert.equal(ilWf.workflow.workflow['1'].class_type, 'CheckpointLoaderSimple');
  assert.equal(ilWf.workflow.workflow['1'].inputs.ckpt_name, 'Illustrious-XL-v2.0.safetensors');
  assert.equal(ilWf.workflow.workflow['3'].inputs.text, '%prompt%');

  const noobWf = buildImageTemplateWorkflow(noob);
  assert.equal(noobWf.workflow.workflow['1'].inputs.ckpt_name, 'NoobAI-XL-v1.1.safetensors');
  assert.equal(noobWf.steps, 28);

  const schnellWf = buildImageTemplateWorkflow(schnell);
  assert.equal(schnellWf.workflow.workflow['1'].class_type, 'UnetLoaderGGUF');
  assert.equal(schnellWf.steps, 4);
  assert.equal(schnellWf.workflow.workflow['4b'], undefined);

  const devWf = buildImageTemplateWorkflow(dev);
  assert.equal(devWf.workflow.workflow['4b'].class_type, 'FluxGuidance');
  assert.equal(devWf.steps, 20);

  const mossWf = buildImageTemplateWorkflow(moss);
  assert.equal(mossWf.builtin, true);
  assert.equal(mossWf.steps, 8);
  assert.equal(mossWf.cfg_scale, 1);
});
