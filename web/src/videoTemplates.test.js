import test from 'node:test';
import assert from 'node:assert/strict';
import h3 from '../../workflows/minimax-h3-t2v.manifest.json' with { type: 'json' };
import { exportVideoConfig, importVideoConfig } from './videoConfig.js';
import { h3RenderPresets, videoTemplates } from './videoTemplates.js';

test('H3 deployment uses the independent AMD package and pinned INT8 weights', () => {
  const entry = videoTemplates.find(item => item.key === 'video:minimax-h3-t2v');
  assert.equal(entry.kind, 'video');
  assert.deepEqual(entry.platforms, ['amd:gpu']);
  assert.equal(entry.files.length, 4);
  assert.equal(entry.bytes, entry.files.reduce((sum, file) => sum + file.bytes, 0));
  assert.deepEqual(entry.files, h3.model_profiles.int8_convrot_candidate.files);
  assert.equal(entry.command, 'python koma-amd-h3.zip --download-connections 128 --tunnel');
  assert.equal(entry.notebook, 'koma-amd-h3.ipynb');
  assert.equal(entry.verified, true);
  const { int8_convrot_candidate: int8, bf16_precision_candidate: bf16 } = h3.model_profiles;
  assert.equal(int8.status, h3.status);
  assert.deepEqual(int8.verified_platforms, ['amd:gpu']);
  assert.equal(bf16.verified_platforms?.includes('amd:gpu') ?? false, false);
  const render = int8.runtime_check.default_render;
  for (const field of ['width', 'height', 'frames', 'fps', 'steps']) {
    assert.equal(render[field], entry.config.settings[field]);
  }
  assert.equal(render.video_codec, 'h264');
  assert.equal(render.audio_codec, 'aac');
});

test('H3 catalog download is a portable VideoPage config with manifest defaults', () => {
  const entry = videoTemplates.find(item => item.key === 'video:' + h3.id);
  const { seed, ...defaults } = h3.default_parameters;
  assert.equal(entry.filename, 'koma-minimax-h3.video.json');
  assert.deepEqual(importVideoConfig(JSON.stringify(entry.config)), { ...defaults, mode: 't2v' });
  assert.doesNotMatch(JSON.stringify(entry.config), /prompt|seed|api_key|bindings|node|url|gguf/i);
});

test('H3 quality presets only replace five portable render fields and keep the active draft', () => {
  const runtime = h3.model_profiles.int8_convrot_candidate.runtime_check;
  const draft = { profile:'minimax-h3', mode:'t2v', seed:'18446744073709551615', prompt:'rain', wf:'custom-h3' };
  assert.deepEqual(h3RenderPresets.map(item => item.label), ['快速预览', '默认画质']);
  let form = draft;
  for (const [index, { settings, measuredSeconds }] of h3RenderPresets.entries()) {
    const source = index === 0 ? runtime.preview_render : h3.default_parameters;
    const { width, height, frames, fps, steps } = source;
    form = { ...form, ...settings };
    assert.deepEqual(form, { ...draft, width, height, frames, fps, steps });
    assert.deepEqual(importVideoConfig(exportVideoConfig(form)), { profile:draft.profile, mode:draft.mode, ...settings });
    assert.equal(measuredSeconds, (index === 0 ? runtime.preview_render : runtime.default_render).comfyui_seconds);
  }
});
