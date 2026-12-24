import test from 'node:test';
import assert from 'node:assert/strict';
import { MAX_PIXELS, evaluateParamWarnings, fitWithinMaxPixels, parseAndExpandSeeds } from './mossPresets.js';

test('parseAndExpandSeeds preserves uint64 precision and rejects invalid or overflowing seeds', () => {
  assert.deepEqual(parseAndExpandSeeds('18446744073709551614', 2), ['18446744073709551614', '18446744073709551615']);
  assert.deepEqual(parseAndExpandSeeds('', 2), ['', '']);
  for (const bad of ['12xyz', '1.5', '-2', '18446744073709551615']) {
    assert.throws(() => parseAndExpandSeeds(bad, 2));
  }
});

test('fitWithinMaxPixels enforces 16px alignment and 1536x1536 pixel ceiling', () => {
  const fitted = fitWithinMaxPixels(2048, 2048);
  assert.equal(fitted.width % 16, 0);
  assert.equal(fitted.height % 16, 0);
  assert.ok(fitted.width * fitted.height <= MAX_PIXELS);
});

test('evaluateParamWarnings flags MOSS Base/SFT and layout negative conflicts', () => {
  const baseWarnings = evaluateParamWarnings({ width: 1024, height: 1024, steps: 12, cfg_scale: 1.5, shift: 3.0 }, 'base');
  const codes = baseWarnings.map((w) => w.code);
  assert.ok(codes.includes('base-shift'));
  assert.ok(codes.includes('base-steps'));
  assert.ok(codes.includes('base-cfg'));

  const layoutWarnings = evaluateParamWarnings(
    {
      width: 1024,
      height: 1024,
      steps: 28,
      cfg_scale: 3.2,
      shift: 3.5,
      prompt: '{"bbox_coord_space":"abs_centralized"}',
      negative_prompt: 'blurry, text, watermark',
    },
    'sft',
  );
  assert.ok(layoutWarnings.some((w) => w.code === 'layout-neg-conflict'));
});
