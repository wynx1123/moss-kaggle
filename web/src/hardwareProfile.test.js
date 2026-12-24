import test from 'node:test';
import assert from 'node:assert/strict';
import {
  analyzeNodeHardware,
  evaluateTemplateFit,
  HARDWARE_PRESETS,
} from './hardwareProfile.js';
import { imageTemplates, llmTemplates } from './notebookChannels.js';

test('analyzeNodeHardware identifies Colab T4 architecture, precision gaps, and 12.7 GB RAM warning', () => {
  const analysis = analyzeNodeHardware({
    id: 'primary',
    name: '主引擎 · Colab',
    provider: 'colab',
    health: {
      online: true,
      gpu_name: 'cuda:0 Tesla T4 : cudaMallocAsync',
      vram_total_gb: 14.56,
      vram_used_gb: 0.4,
      ram_total_gb: 12.67,
      ram_used_gb: 1.9,
      disk_total_gb: 112.6,
      disk_free_gb: 78.4,
      cpu_cores: 2,
    },
  });

  assert.equal(analysis.gpuName, 'Tesla T4');
  assert.equal(analysis.gpuArch, 'Turing (sm_75)');
  assert.equal(analysis.fp16Supported, true);
  assert.equal(analysis.int8Supported, true);
  assert.equal(analysis.bf16Supported, false);
  assert.equal(analysis.fp8Supported, false);
  assert.equal(analysis.region, 'overseas');
  assert.equal(analysis.recommendedSource, 'huggingface');
  assert.ok(analysis.warnings.some(line => line.includes('12.7 GB')));
  assert.ok(analysis.warnings.some(line => line.includes('BF16')));
  assert.ok(analysis.recommendedImage.some(name => name.includes('Illustrious-XL')));
  assert.ok(analysis.recommendedLlm.some(name => name.includes('千问3.5 9B')));
});

test('evaluateTemplateFit scores models accurately for T4 15G vs AMD 48G', () => {
  const t4 = HARDWARE_PRESETS.find(p => p.id === 't4-16g');
  const amd = HARDWARE_PRESETS.find(p => p.id === 'amd-48g');

  const illustrious = imageTemplates.find(t => t.id === 'illustrious-xl-v2');
  const moss = imageTemplates.find(t => t.id === 'moss-image-int8');
  const qwen9b = llmTemplates.find(t => t.id === 'qwen3.5-9b-vision-q4');
  const qwen27b = llmTemplates.find(t => t.id === 'qwen3.5-27b-vision-q4');
  const qwenNext = llmTemplates.find(t => t.id === 'qwen3-next-80b-a3b-q3');

  assert.ok(illustrious && moss && qwen9b && qwen27b && qwenNext);

  assert.equal(evaluateTemplateFit({ imageTemplate: illustrious, totalBytes: illustrious.total_bytes }, t4).level, 'recommended');
  assert.equal(evaluateTemplateFit({ imageTemplate: moss, totalBytes: moss.total_bytes }, t4).level, 'caution');
  assert.equal(evaluateTemplateFit({ template: qwen9b, totalBytes: 6.9e9 }, t4).level, 'recommended');
  assert.equal(evaluateTemplateFit({ template: qwen27b, totalBytes: 18.5e9 }, t4).level, 'incompatible');

  assert.equal(evaluateTemplateFit({ template: qwen27b, totalBytes: 18.5e9 }, amd).level, 'recommended');
  assert.equal(evaluateTemplateFit({ template: qwenNext, totalBytes: 35.6e9 }, amd).level, 'recommended');
  assert.equal(evaluateTemplateFit({ imageTemplate: moss, totalBytes: moss.total_bytes }, amd).level, 'recommended');
});

test('catalog removes Gemma 4 and includes popular Qwen & multi-preset image models', () => {
  assert.equal(llmTemplates.some(t => t.id.includes('gemma4')), false);
  for (const id of ['qwen3.5-9b-vision-q4', 'qwen3.5-27b-vision-q4', 'qwen3.5-35b-a3b-vision-q4', 'qwen3-next-80b-a3b-q3', 'qwen3-coder-next-q3', 'qwen4-amd-verified']) {
    assert.ok(llmTemplates.some(t => t.id === id), `missing llm preset ${id}`);
  }
  for (const id of ['illustrious-xl-v2', 'noobai-xl-v1.1', 'flux1-schnell-q4', 'flux1-dev-q4', 'moss-image-int8']) {
    const img = imageTemplates.find(t => t.id === id);
    assert.ok(img && img.files.length > 0 && img.total_bytes > 0, `invalid image preset ${id}`);
  }
});
