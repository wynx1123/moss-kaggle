import test from 'node:test';
import assert from 'node:assert/strict';
import h3 from '../../workflows/minimax-h3-t2v.manifest.json' with { type: 'json' };
import { importVideoConfig } from './videoConfig.js';
import { videoTemplates } from './videoTemplates.js';

test('H3 deployment uses the independent AMD package and pinned INT8 weights', () => {
  const entry = videoTemplates.find(item => item.key === 'video:minimax-h3-t2v');
  assert.equal(entry.kind, 'video');
  assert.deepEqual(entry.platforms, ['amd:gpu']);
  assert.equal(entry.files.length, 4);
  assert.equal(entry.bytes, entry.files.reduce((sum, file) => sum + file.bytes, 0));
  assert.deepEqual(entry.files, h3.model_profiles.int8_convrot_candidate.files);
  assert.equal(entry.command, 'python koma-amd-h3.zip --download-connections 128 --tunnel');
  assert.equal(entry.notebook, 'koma-amd-h3.ipynb');
  if (h3.status === 'candidate-not-runtime-tested') assert.equal(entry.verified, false);
});

test('H3 catalog download is a portable VideoPage config with manifest defaults', () => {
  const entry = videoTemplates.find(item => item.key === 'video:' + h3.id);
  const { seed, ...defaults } = h3.default_parameters;
  assert.equal(entry.filename, 'koma-minimax-h3.video.json');
  assert.deepEqual(importVideoConfig(JSON.stringify(entry.config)), { ...defaults, mode: 't2v' });
  assert.doesNotMatch(JSON.stringify(entry.config), /prompt|seed|api_key|bindings|node|url|gguf/i);
});
