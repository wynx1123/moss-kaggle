/** Pure Phase 5 preflight rules, also imported by the standalone Worker.
 * Duration always means playback duration: frame_count / fps.
 * Limits below are application guardrails, not promises that a model fits in VRAM.
 */
const MAX_DIMENSION = 8192;
const MAX_FRAMES = 4096;
const MAX_SEGMENTS = 64;
const FPS = [16, 24, 25];
const PROFILES = [
  { id: 'minimax-h3', name: 'MiniMax H3', dimension_multiple: 32, frame_base: 5, frame_step: 17, min_frames: 22, fps: [24] },
  { id: 'wan', name: 'Wan', dimension_multiple: 32, frame_base: 1, frame_step: 4, min_frames: 5, fps: FPS },
  { id: 'ltx-video', name: 'LTX-Video', dimension_multiple: 32, frame_base: 1, frame_step: 8, min_frames: 9, fps: FPS },
];
const MODES = {
  'minimax-h3': ['t2v', 'ref2v', 'storyboard', 'continuation'],
  wan: ['ref2v', 'storyboard', 'continuation'],
  'ltx-video': ['ref2v', 'storyboard', 'continuation'],
};

export function getVideoCapabilities() {
  return {
    version: 1,
    generation_available: false,
    profiles: PROFILES.map(profile => ({ ...profile, fps: [...profile.fps], max_frames: MAX_FRAMES })),
    limits: { max_dimension: MAX_DIMENSION, max_frames: MAX_FRAMES, max_segments: MAX_SEGMENTS },
    duration_convention: 'frames / fps',
    modes: Object.fromEntries(Object.entries(MODES).map(([profile, modes]) => [profile, [...modes]])),
    seedvr2: { scales: [1.5, 2, 4], color_corrections: ['lab', 'wavelet', 'wavelet_adaptive', 'hsv', 'adain', 'none'], batch_base: 1, batch_step: 4, max_batch_size: 257 },
  };
}

function profileFor(id) {
  const profile = PROFILES.find(entry => entry.id === id);
  if (!profile) throw new RangeError('不支持的视频 profile');
  return profile;
}
function finiteNumber(value) {
  return typeof value === 'number' && Number.isFinite(value);
}
function integerIn(value, min, max) {
  return Number.isSafeInteger(value) && value >= min && value <= max;
}
function rounded(value, mode) {
  if (mode === 'floor') return Math.floor(value);
  if (mode === 'ceil') return Math.ceil(value);
  if (mode === 'nearest') return Math.floor(value + 0.5);
  throw new RangeError('舍入模式仅支持 nearest、floor、ceil');
}

export function snap32(value, mode = 'nearest') {
  if (!finiteNumber(value) || value <= 0 || value > MAX_DIMENSION) throw new RangeError('尺寸应为有效正数且不超过 8192');
  return Math.max(32, rounded(value / 32, mode) * 32);
}

export function isValidFrameCount(frames, profileId) {
  const profile = profileFor(profileId);
  return integerIn(frames, profile.min_frames, MAX_FRAMES) && (frames - profile.frame_base) % profile.frame_step === 0;
}

export function snapFrameCount(value, profileId, mode = 'nearest') {
  const profile = profileFor(profileId);
  if (!finiteNumber(value) || value <= 0 || value > MAX_FRAMES) throw new RangeError('帧数应为有效正数且不超过 4096');
  const minK = (profile.min_frames - profile.frame_base) / profile.frame_step;
  const maxK = Math.floor((MAX_FRAMES - profile.frame_base) / profile.frame_step);
  const k = Math.max(minK, Math.min(maxK, rounded((value - profile.frame_base) / profile.frame_step, mode)));
  return profile.frame_base + profile.frame_step * k;
}

export function framesToSeconds(frames, fps) {
  if (!integerIn(frames, 1, MAX_FRAMES * MAX_SEGMENTS) || !FPS.includes(fps)) throw new RangeError('帧数或 fps 无效');
  return Math.round(frames / fps * 1e6) / 1e6;
}

export function secondsToFrames(seconds, fps, profileId, mode = 'nearest') {
  const profile = profileFor(profileId);
  if (!finiteNumber(seconds) || seconds <= 0 || !profile.fps.includes(fps) || seconds * fps > MAX_FRAMES) throw new RangeError('时长或 fps 无效');
  return snapFrameCount(seconds * fps, profileId, mode);
}

/** Trim only the incoming segment's duplicate head; never drop both copies. */
export function calculateStitchPlan(frameCounts, overlapFrames = 0, fps = 24) {
  if (!Array.isArray(frameCounts) || frameCounts.length < 1 || frameCounts.length > MAX_SEGMENTS ||
      !frameCounts.every(count => integerIn(count, 1, MAX_FRAMES))) throw new RangeError('分段帧数无效');
  if (!FPS.includes(fps)) throw new RangeError('fps 仅支持 16、24、25');
  const overlaps = Array.isArray(overlapFrames) ? [...overlapFrames] : Array(frameCounts.length - 1).fill(overlapFrames);
  if ((!Array.isArray(overlapFrames) && !integerIn(overlapFrames, 0, MAX_FRAMES - 1)) ||
      overlaps.length !== frameCounts.length - 1 || overlaps.some((overlap, index) =>
        !integerIn(overlap, 0, Math.min(frameCounts[index], frameCounts[index + 1]) - 1))) throw new RangeError('重叠帧数应小于相邻分段且与接缝数量一致');
  const trims = [0, ...overlaps];
  const kept = frameCounts.map((count, index) => count - trims[index]);
  const total = kept.reduce((sum, count) => sum + count, 0);
  return { frame_counts: [...frameCounts], overlap_frames: overlaps, trim_start_frames: trims, kept_frames: kept, total_frames: total, duration_sec: framesToSeconds(total, fps) };
}

export function isValidSeedVR2BatchSize(value) {
  return integerIn(value, 1, 257) && (value - 1) % 4 === 0;
}

/** Strict validation: form coercion and automatic snapping belong in the caller. */
export function validateVideoRequest(input) {
  const errors = [];
  const warnings = [];
  let jobType = null;
  const fail = (field, code, message) => errors.push({ field, code, message });
  const result = parameters => ({ ok: errors.length === 0, job_type: jobType, parameters: errors.length ? null : parameters, errors, warnings: errors.length ? [] : warnings });
  if (!input || typeof input !== 'object' || Array.isArray(input)) {
    fail('body', 'type', '请求应为对象');
    return result(null);
  }
  if (!['video', 'seedvr2'].includes(input.job_type)) {
    fail('job_type', 'choice', 'job_type 仅支持 video 或 seedvr2');
    return result(null);
  }
  jobType = input.job_type;
  const fields = jobType === 'video'
    ? ['job_type', 'profile', 'width', 'height', 'frames', 'fps', 'vram_gb', 'vae_tiling', 'offload', 'segment_frames', 'overlap_frames']
    : ['job_type', 'media_type', 'scale', 'target_short_edge', 'denoise', 'color_correction', 'tile_size', 'batch_size'];
  if (Object.keys(input).some(key => !fields.includes(key))) fail('body', 'unknown_field', '请求包含未支持的字段');
  const number = (field, min, max, { integer = false, fallback } = {}) => {
    const value = input[field] === undefined ? fallback : input[field];
    if (!finiteNumber(value) || (integer && !Number.isSafeInteger(value))) fail(field, 'type', field + ' 应为' + (integer ? '整数' : '有限数值'));
    else if (value < min || value > max) fail(field, 'range', field + ' 超出允许范围');
    return value;
  };
  const choice = (field, choices, fallback) => {
    const value = input[field] === undefined ? fallback : input[field];
    if (!choices.includes(value)) fail(field, 'choice', field + ' 不受支持');
    return value;
  };
  if (jobType === 'video') {
    const profile = PROFILES.find(entry => entry.id === input.profile);
    if (!profile) fail('profile', 'choice', '不支持的视频 profile');
    const width = number('width', 32, MAX_DIMENSION, { integer: true });
    const height = number('height', 32, MAX_DIMENSION, { integer: true });
    for (const [field, value] of [['width', width], ['height', height]]) {
      if (integerIn(value, 32, MAX_DIMENSION) && value % 32) fail(field, 'alignment', field + ' 应为 32 的倍数');
    }
    const frames = number('frames', profile?.min_frames ?? 1, MAX_FRAMES, { integer: true });
    if (profile && integerIn(frames, profile.min_frames, MAX_FRAMES) && !isValidFrameCount(frames, profile.id)) fail('frames', 'alignment', '帧数不符合 profile 规则');
    const fps = choice('fps', profile?.fps ?? FPS);
    const vaeTiling = input.vae_tiling === undefined ? false : input.vae_tiling;
    const offload = input.offload === undefined ? false : input.offload;
    for (const [field, value] of [['vae_tiling', vaeTiling], ['offload', offload]]) if (typeof value !== 'boolean') fail(field, 'type', field + ' 应为布尔值');
    const vram = input.vram_gb === undefined ? undefined : number('vram_gb', 1, 1024);
    let stitchPlan;
    if (input.segment_frames !== undefined) {
      try {
        stitchPlan = calculateStitchPlan(input.segment_frames, input.overlap_frames === undefined ? 0 : input.overlap_frames, fps);
        if (profile && !input.segment_frames.every(count => isValidFrameCount(count, profile.id))) fail('segment_frames', 'alignment', '分段帧数不符合 profile 规则');
      } catch { fail('segment_frames', 'stitch', '分段帧数或重叠帧数无效'); }
    } else if (input.overlap_frames !== undefined) fail('overlap_frames', 'required', '重叠裁剪需要 segment_frames');
    if (errors.length) return result(null);
    if (vram !== undefined && vram < 16) warnings.push({ code: 'low_vram', message: '低显存建议降低分辨率或帧数，并启用 VAE 分块与 Offload；预检不保证显存足够' });
    if (vram !== undefined && vram < 40 && (width * height > 768 * 1280 || frames > 124)) warnings.push({ code: 'high_workload', message: '高清或长视频可能需要更多显存，请先缩小任务验证' });
    const parameters = { profile: profile.id, width, height, frames, fps, duration_sec: framesToSeconds(frames, fps), vae_tiling: vaeTiling, offload };
    if (vram !== undefined) parameters.vram_gb = vram;
    if (stitchPlan) parameters.stitch_plan = stitchPlan;
    return result(parameters);
  }
  const mediaType = choice('media_type', ['image', 'video']);
  const color = choice('color_correction', ['lab', 'wavelet', 'wavelet_adaptive', 'hsv', 'adain', 'none'], 'wavelet');
  const denoise = number('denoise', 0, 1, { fallback: 0 });
  const tile = number('tile_size', 0, 2048, { integer: true, fallback: 512 });
  if (integerIn(tile, 1, 2048) && (tile < 128 || tile % 64)) fail('tile_size', 'alignment', 'tile_size 应为 0 或 128–2048 的 64 倍数');
  const batch = number('batch_size', 1, 257, { integer: true, fallback: mediaType === 'image' ? 1 : 5 });
  if (integerIn(batch, 1, 257) && !isValidSeedVR2BatchSize(batch)) fail('batch_size', 'alignment', 'batch_size 应满足 4n+1');
  if (mediaType === 'image' && integerIn(batch, 1, 257) && batch !== 1) fail('batch_size', 'conflict', '单图精修的 batch_size 应为 1');
  const parameters = { media_type: mediaType, ...Object.fromEntries(Object.entries({denoise, color_correction:color, tile_size:tile, batch_size:batch}).filter(([key])=>Object.hasOwn(input,key))) };
  if (input.target_short_edge !== undefined) {
    parameters.target_short_edge = number('target_short_edge', 128, MAX_DIMENSION, { integer: true });
    if (input.scale !== undefined) fail('scale', 'conflict', 'scale 与 target_short_edge 只能选择一个');
  } else parameters.scale = choice('scale', [1.5, 2, 4], 2);
  return result(parameters);
}
