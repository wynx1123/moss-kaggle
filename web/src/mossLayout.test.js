import test from 'node:test';
import assert from 'node:assert/strict';
import {
  MOSS_LAYOUT_PRESETS,
  boxToCenteredYxyx,
  cleanTextConflictsFromNegative,
  compileMossLayout,
  detectOutOfBounds,
  parseMossLayout,
  rescaleLayoutToCanvas,
  snap16,
} from './mossLayout.js';

test('snap16 clamps and snaps dimensions to multiples of 16', () => {
  assert.equal(snap16(1000), 1008);
  assert.equal(snap16(100), 256);
  assert.equal(snap16(4096), 2048);
  assert.equal(snap16(896), 896);
});

test('compileMossLayout and parseMossLayout roundtrip centered yxyx regions', () => {
  const preset = MOSS_LAYOUT_PRESETS[0];
  const json = compileMossLayout(preset);
  assert.ok(!json.includes('\n'));
  const parsed = JSON.parse(json);
  assert.equal(parsed.bbox_coord_space, 'abs_centralized');
  assert.equal(parsed.bbox_format, 'yxyx');
  assert.equal(parsed.regions.length, preset.regions.length);

  const restored = parseMossLayout(json);
  assert.ok(restored);
  assert.equal(restored.width, preset.width);
  assert.equal(restored.height, preset.height);
  assert.equal(restored.regions.length, preset.regions.length);
  assert.deepEqual(boxToCenteredYxyx(restored.regions[0], restored.width, restored.height), parsed.regions[0].bbox);
});

test('detectOutOfBounds and rescaleLayoutToCanvas safely fit resized canvases', () => {
  const layout = {
    width: 1024,
    height: 1024,
    mode: 'single',
    globalDescription: 'test',
    regions: [{ id: 'a', role: 'character', label: 'A', description: 'Hero', x: 512, y: 512, w: 480, h: 480 }],
  };
  assert.equal(detectOutOfBounds(layout.regions, 768, 768).length, 1);
  const rescaled = rescaleLayoutToCanvas(layout, 768, 768);
  assert.equal(detectOutOfBounds(rescaled.regions, 768, 768).length, 0);
  assert.equal(rescaled.width, 768);
});

test('cleanTextConflictsFromNegative strips text suppression tokens only', () => {
  const { cleaned, removed } = cleanTextConflictsFromNegative('blurry, text, watermark, bad hands, speech bubbles, lowres');
  assert.equal(cleaned, 'blurry, bad hands, lowres');
  assert.deepEqual(removed, ['text', 'watermark', 'speech bubbles']);
});
