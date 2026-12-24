import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { getVideoCapabilities, snap32, isValidFrameCount, snapFrameCount, framesToSeconds, secondsToFrames, calculateStitchPlan, isValidSeedVR2BatchSize, validateVideoRequest } from './videoUtils.js';

const video = { job_type: 'video', profile: 'minimax-h3', width: 512, height: 896, frames: 124, fps: 24 };

test('profile capabilities are isolated copies with separate model frame rules', () => {
  const first = getVideoCapabilities();
  assert.equal(first.generation_available, false);
  assert.equal(first.duration_convention, 'frames / fps');
  assert.deepEqual(first.modes, {
    'minimax-h3': ['t2v', 'ref2v', 'storyboard', 'continuation'],
    wan: ['ref2v', 'storyboard', 'continuation'],
    'ltx-video': ['ref2v', 'storyboard', 'continuation'],
  });
  assert.deepEqual(first.profiles.map(p => [p.id, p.frame_base, p.frame_step, p.min_frames]), [
    ['minimax-h3', 5, 17, 22], ['wan', 1, 4, 5], ['ltx-video', 1, 8, 9],
  ]);
  first.profiles[0].fps.push(60);
  first.profiles[0].frame_step = 1;
  first.seedvr2.scales.push(8);
  first.modes['minimax-h3'].push('broken');
  assert.deepEqual(getVideoCapabilities().profiles[0].fps, [24]);
  assert.equal(getVideoCapabilities().profiles[0].frame_step, 17);
  assert.deepEqual(getVideoCapabilities().seedvr2.scales, [1.5, 2, 4]);
  assert.deepEqual(getVideoCapabilities().modes['minimax-h3'], ['t2v', 'ref2v', 'storyboard', 'continuation']);
});

test('snap32 rounds positive dimensions deterministically and rejects coercion', () => {
  for (const [value, nearest, floor, ceil] of [[1, 32, 32, 32], [512, 512, 512, 512], [528, 544, 512, 544], [895, 896, 864, 896], [8192, 8192, 8192, 8192]]) {
    assert.equal(snap32(value), nearest);
    assert.equal(snap32(value, 'floor'), floor);
    assert.equal(snap32(value, 'ceil'), ceil);
  }
  for (const value of [NaN, Infinity, -Infinity, -1, 0, 8193, '512', true, null, [], {}]) assert.throws(() => snap32(value), RangeError);
  assert.throws(() => snap32(512, 'truncate'), RangeError);
});

test('model frame count snapping obeys each profile across all allowed frame counts', () => {
  const examples = [['minimax-h3', [22, 39, 56, 73, 90, 107, 124]], ['wan', [5, 9, 13, 81]], ['ltx-video', [9, 17, 25, 97]]];
  for (const [profile, frames] of examples) for (const value of frames) assert.equal(isValidFrameCount(value, profile), true);
  assert.equal(isValidFrameCount(13, 'ltx-video'), false);
  assert.equal(isValidFrameCount(22, 'wan'), false);
  assert.equal(snapFrameCount(30.5, 'minimax-h3'), 39);
  assert.equal(snapFrameCount(30.5, 'minimax-h3', 'floor'), 22);
  assert.equal(snapFrameCount(30.5, 'minimax-h3', 'ceil'), 39);
  for (const profile of getVideoCapabilities().profiles) {
    for (let value = 1; value <= 4096; value++) {
      for (const mode of ['nearest', 'floor', 'ceil']) {
        const snapped = snapFrameCount(value, profile.id, mode);
        assert.equal(isValidFrameCount(snapped, profile.id), true);
        assert.equal(snapFrameCount(snapped, profile.id, mode), snapped);
      }
    }
  }
  for (const value of [true, '25', null, NaN, Infinity, -1, 0, 4097]) assert.throws(() => snapFrameCount(value, 'wan'), RangeError);
  for (const value of [true, '25', null, NaN, Infinity, -1, 0, 4097, 9.5]) assert.equal(isValidFrameCount(value, 'wan'), false);
  assert.throws(() => snapFrameCount(25, 'missing'), RangeError);
  assert.throws(() => isValidFrameCount(25, 'missing'), RangeError);
  assert.throws(() => snapFrameCount(25, 'wan', 'bad'), RangeError);
});

test('seconds use playback duration and snap to the selected model frame grid', () => {
  assert.equal(framesToSeconds(124, 24), 5.166667);
  assert.equal(framesToSeconds(81, 16), 5.0625);
  assert.equal(framesToSeconds(125, 25), 5);
  assert.equal(secondsToFrames(5.166667, 24, 'minimax-h3'), 124);
  assert.equal(secondsToFrames(5, 16, 'wan'), 81);
  assert.equal(secondsToFrames(5, 25, 'ltx-video'), 129);
  assert.equal(secondsToFrames(5, 25, 'ltx-video', 'floor'), 121);
  assert.equal(secondsToFrames(5, 25, 'ltx-video', 'ceil'), 129);
  for (const [frames, fps] of [[0, 24], [Infinity, 24], [true, 24], [1.5, 24], [1, 30], [262145, 24]]) assert.throws(() => framesToSeconds(frames, fps), RangeError);
  for (const [seconds, fps, profile] of [[0, 24, 'wan'], [NaN, 24, 'wan'], [Infinity, 24, 'wan'], [true, 24, 'wan'], ['5', 24, 'wan'], [200, 24, 'wan'], [5, 16, 'minimax-h3'], [5, 30, 'wan'], [5, 24, 'bad']]) assert.throws(() => secondsToFrames(seconds, fps, profile), RangeError);
});

test('stitch plans trim one copy per overlap and preserve every remaining frame', () => {
  assert.deepEqual(calculateStitchPlan([73, 73, 90], [5, 9], 24), {
    frame_counts: [73, 73, 90], overlap_frames: [5, 9], trim_start_frames: [0, 5, 9], kept_frames: [73, 68, 81], total_frames: 222, duration_sec: 9.25,
  });
  assert.equal(calculateStitchPlan([22, 39], 5, 24).total_frames, 56);
  assert.equal(calculateStitchPlan([1, 1], 0, 16).total_frames, 2);
  assert.equal(calculateStitchPlan([39]).total_frames, 39);
  assert.equal(calculateStitchPlan([22, 39]).total_frames, 61);
  assert.equal(calculateStitchPlan(Array(64).fill(4096)).total_frames, 262144);
  for (const [frames, overlaps, fps] of [[[], 0, 24], [null, 0, 24], [Array(65).fill(22), 0, 24], [[0], 0, 24], [[4097], 0, 24], [[true], 0, 24], [[2.5], 0, 24], [[5, 9], 5, 24], [[9, 5], 5, 24], [[5, 9], -1, 24], [[5, 9], 0.5, 24], [[5, 9], true, 24], [[5, 9], [], 24], [[5], [1], 24], [[5], -1, 24], [[5], NaN, 24], [[5], 0, 30]]) assert.throws(() => calculateStitchPlan(frames, overlaps, fps), RangeError);
  const frames = [22, 39], overlaps = [5];
  const plan = calculateStitchPlan(frames, overlaps);
  plan.frame_counts[0] = 0; plan.overlap_frames[0] = 0;
  assert.deepEqual(frames, [22, 39]); assert.deepEqual(overlaps, [5]);
});

test('SeedVR2 batch sizes follow 4n+1 and image refinement stays a single frame', () => {
  for (let batch = 1; batch <= 257; batch++) assert.equal(isValidSeedVR2BatchSize(batch), batch % 4 === 1);
  for (const batch of [true, '5', null, 0, 258, -3, Infinity, NaN, 5.5]) assert.equal(isValidSeedVR2BatchSize(batch), false);
  assert.equal(validateVideoRequest({ job_type: 'seedvr2', media_type: 'image', batch_size: 5 }).ok, false);
  assert.equal(validateVideoRequest({ job_type: 'seedvr2', media_type: 'video', batch_size: 9 }).ok, true);
});

test('strict request validation catches invalid dimensions, profiles, types, and unsupported fields', () => {
  const good = validateVideoRequest(video);
  assert.equal(good.ok, true);
  assert.equal(good.parameters.duration_sec, 5.166667);
  assert.equal(good.parameters.vae_tiling, false);
  for (const field of ['width', 'height', 'frames', 'fps']) for (const value of [undefined, null, true, '24', NaN, Infinity, [], {}]) {
    const bad = validateVideoRequest({ ...video, [field]: value });
    assert.equal(bad.ok, false, field + ':' + String(value));
    assert.equal(bad.parameters, null);
    assert.equal(bad.errors.some(error => error.field === field), true);
  }
  for (const input of [null, [], true, 'video', 1]) assert.equal(validateVideoRequest(input).ok, false);
  for (const patch of [{ profile: 'unknown' }, { width: 513 }, { height: 31 }, { frames: 125 }, { frames: 21 }, { frames: 4097 }, { fps: 16 }, { vram_gb: 0 }, { vram_gb: 1025 }, { vae_tiling: 1 }, { offload: 'true' }, { prompt: 'not part of preflight' }]) assert.equal(validateVideoRequest({ ...video, ...patch }).ok, false);
  const unknown = validateVideoRequest({ ...video, secret: 'private-value' });
  assert.doesNotMatch(JSON.stringify(unknown), /private-value|secret/);
  for (const job_type of [undefined, null, '', 'image', 'other', true]) assert.equal(validateVideoRequest({ ...video, job_type }).ok, false);
});

test('memory notices are advisory and only returned for valid requests', () => {
  assert.deepEqual(validateVideoRequest({ ...video, vram_gb: 15 }).warnings.map(w => w.code), ['low_vram']);
  assert.deepEqual(validateVideoRequest({ ...video, vram_gb: 22.5, width: 1280, height: 1024 }).warnings.map(w => w.code), ['high_workload']);
  assert.deepEqual(validateVideoRequest({ ...video, vram_gb: 15, frames: 141 }).warnings.map(w => w.code), ['low_vram', 'high_workload']);
  assert.deepEqual(validateVideoRequest({ ...video, vram_gb: 40, frames: 141 }).warnings, []);
  assert.deepEqual(validateVideoRequest({ ...video, vram_gb: 15, width: 513 }).warnings, []);
});

test('request stitch plans enforce frame profiles and require a segment list', () => {
  const result = validateVideoRequest({ ...video, segment_frames: [73, 73, 90], overlap_frames: [5, 9] });
  assert.equal(result.ok, true);
  assert.equal(result.parameters.stitch_plan.total_frames, 222);
  for (const patch of [{ segment_frames: [73, 74] }, { segment_frames: null }, { segment_frames: [] }, { segment_frames: [73, 73], overlap_frames: 73 }, { overlap_frames: 5 }, { segment_frames: [73, 73], fps: 30 }]) assert.equal(validateVideoRequest({ ...video, ...patch }).ok, false);
});

test('SeedVR2 request validation covers scaling, colors, denoise, and tile boundaries', () => {
  const base = { job_type: 'seedvr2', media_type: 'image' };
  assert.deepEqual(validateVideoRequest(base).parameters, { media_type: 'image', scale: 2 });
  for (const color_correction of ['lab', 'wavelet', 'wavelet_adaptive', 'hsv', 'adain', 'none']) {
    const explicit = { media_type: 'image', scale: 2, denoise: 0.5, color_correction, tile_size: 512, batch_size: 1 };
    assert.deepEqual(validateVideoRequest({job_type: 'seedvr2', ...explicit}).parameters, explicit);
  }
  for (const scale of [1.5, 2, 4]) assert.equal(validateVideoRequest({ ...base, scale }).ok, true);
  for (const tile_size of [0, 128, 512, 2048]) assert.equal(validateVideoRequest({ ...base, tile_size }).ok, true);
  for (const patch of [{ media_type: 'audio' }, { color_correction: 'other' }, { denoise: -0.1 }, { denoise: 1.1 }, { denoise: true }, { tile_size: 64 }, { tile_size: 129 }, { tile_size: 2049 }, { tile_size: 1.5 }, { batch_size: 0 }, { batch_size: 258 }, { batch_size: 4 }, { scale: 3 }, { scale: true }, { target_short_edge: 127 }, { target_short_edge: 8193 }, { target_short_edge: 512, scale: 2 }]) assert.equal(validateVideoRequest({ ...base, ...patch }).ok, false);
  assert.equal(validateVideoRequest({ ...base, target_short_edge: 2160, denoise: 1, color_correction: 'adain' }).parameters.target_short_edge, 2160);
});

test('shared golden cases preserve the Python/Worker/Web request contract', async () => {
  const fixture = JSON.parse(await readFile(new URL('../../tests/fixtures/video_preflight_cases.json', import.meta.url), 'utf8'));
  assert.deepEqual(getVideoCapabilities(), fixture.capabilities);
  for (const entry of fixture.cases) assert.deepEqual(validateVideoRequest(entry.input), entry.expected, entry.name);
});
