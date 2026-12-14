import { getVideoCapabilities, isValidFrameCount, validateVideoRequest } from './videoUtils.js';

const FORMAT = 'koma-video-config';
const FIELDS = new Set(['profile', 'mode', 'width', 'height', 'frames', 'fps', 'steps', 'cfg_scale', 'vae_tiling', 'offload']);
const MODES = new Set(['t2v', 'ref2v', 'storyboard', 'continuation']);
export const H3_INPUTS = ['prompt', 'width', 'height', 'frames', 'fps', 'steps', 'seed'];
const H3_DEFAULTS = { width: 512, height: 896, frames: 124, fps: 24, steps: 20, seed: 1 };

export function textToVideoDefaults(workflow) {
  const defaults = workflow?.default_parameters ?? workflow?.defaults ?? {};
  return Object.fromEntries(Object.entries(H3_DEFAULTS).map(([key, fallback]) => {
    const value = defaults[key] ?? fallback;
    return [key, key === 'seed' ? String(value) : Number(value)];
  }));
}

/** Gallery results use encoded media metadata. Queue snapshots use generation
 * parameters. Restore either without persisting source URLs or node settings. */
export function reuseVideoSettings(item) {
  if (item?.operation !== 't2v' && item?.mode !== 't2v') return item;
  const [width, height] = String(item.size || '').split('x').map(Number);
  const frames = Number(item.frames ?? item.frame_count);
  const dimension = (value, fallback) => Number.isInteger(value) && value >= 32 && value <= 8192 && value % 32 === 0 ? value : fallback;
  return {
    job_type: 'video', profile: 'minimax-h3', mode: 't2v',
    prompt: String(item.prompt || item.basePrompt || ''), wf: item.wf || '',
    width: dimension(Number(item.width ?? width), H3_DEFAULTS.width),
    height: dimension(Number(item.height ?? height), H3_DEFAULTS.height),
    frames: frames <= 3600 && isValidFrameCount(frames, 'minimax-h3') ? frames : H3_DEFAULTS.frames,
    fps: H3_DEFAULTS.fps,
    steps: item.steps ?? H3_DEFAULTS.steps,
    seed: String(item.seed ?? H3_DEFAULTS.seed),
  };
}

export function matchingVideoWorkflows(workflows = [], mode, profile) {
  const matches = workflows.filter(item => item.job_types?.includes('video') && item.modes?.includes(mode) &&
    (item.profiles?.includes(profile) || (mode !== 't2v' && !item.profiles?.length)));
  const score = item => Number(Boolean(item.ready)) * 2 + Number(item.name === 'minimax-h3-t2v');
  return matches.sort((a, b) => score(b) - score(a));
}

export function onlyH3Workflow(capabilities) {
  if (!capabilities || capabilities.available === false) return null;
  const ready = (capabilities.media_workflows || []).filter(item => item.ready && item.job_types?.includes('video'));
  if (ready.length !== 1 || ready[0].modes?.length !== 1) return null;
  return matchingVideoWorkflows(ready, 't2v', 'minimax-h3')[0] || null;
}

export function videoProbeStatus(capabilities) {
  const fallback = Boolean(capabilities?.ffmpeg && capabilities?.probe_fallback && !capabilities?.ffprobe);
  const ready = Boolean(capabilities?.ffprobe || fallback);
  return {
    ready,
    label: fallback ? '已启用 FFmpeg 回退' : ready ? 'ffprobe ✓' : 'ffprobe 缺失',
    hint: capabilities?.ffmpeg && ready ? '' : capabilities?.install_hint || '',
  };
}

/** Export only portable generation settings. Prompts, seeds, bindings, node IDs,
 * credentials, local workflow names, and media references stay out of shares. */
export function exportVideoConfig(form) {
  if (!form || typeof form !== 'object' || Array.isArray(form)) throw new Error('视频配置无效');
  const settings = Object.fromEntries([...FIELDS].filter(key => form[key] !== undefined).map(key => {
    const value = ['width', 'height', 'frames', 'fps', 'steps', 'cfg_scale'].includes(key) ? Number(form[key]) : form[key];
    return [key, value];
  }));
  if (settings.profile === 'minimax-h3' && settings.mode === 't2v') {
    // H3's native t2v graph has no CFG, VAE tiling, or offload controls.
    delete settings.cfg_scale;
    delete settings.vae_tiling;
    delete settings.offload;
  }
  validateSettings(settings);
  return { format: FORMAT, version: 1, settings };
}

function validateSettings(settings) {
  const profiles = new Set(getVideoCapabilities().profiles.map(item => item.id));
  if (!profiles.has(settings.profile) || !MODES.has(settings.mode) || (settings.mode === 't2v' && settings.profile !== 'minimax-h3')) throw new Error('视频配置中的模型或模式无效');
  const request = {
    job_type: 'video', profile: settings.profile,
    width: settings.width, height: settings.height, frames: settings.frames, fps: settings.fps,
    ...(settings.vae_tiling === undefined ? {} : { vae_tiling: settings.vae_tiling }),
    ...(settings.offload === undefined ? {} : { offload: settings.offload }),
  };
  const h3TextToVideo = settings.profile === 'minimax-h3' && settings.mode === 't2v';
  if (!validateVideoRequest(request).ok || (h3TextToVideo && settings.frames > 3600) || !Number.isInteger(settings.steps) || settings.steps < 1 || settings.steps > 150 ||
      (settings.cfg_scale !== undefined && (!Number.isFinite(settings.cfg_scale) || settings.cfg_scale < 0 || settings.cfg_scale > 30)) ||
      (h3TextToVideo && ['cfg_scale', 'vae_tiling', 'offload'].some(key => settings[key] !== undefined)) ||
      (settings.vae_tiling !== undefined && typeof settings.vae_tiling !== 'boolean') ||
      (settings.offload !== undefined && typeof settings.offload !== 'boolean')) {
    throw new Error('视频配置参数不符合当前模型约束');
  }
}

export function importVideoConfig(input) {
  let value = input;
  if (typeof input === 'string') {
    try { value = JSON.parse(input); } catch { throw new Error('视频配置不是有效 JSON'); }
  }
  if (!value || typeof value !== 'object' || Array.isArray(value) || value.format !== FORMAT || value.version !== 1 ||
      !value.settings || typeof value.settings !== 'object' || Array.isArray(value.settings)) {
    throw new Error('文件不是受支持的视频配置');
  }
  if (Object.keys(value).some(key => !['format', 'version', 'settings'].includes(key)) ||
      Object.keys(value.settings).some(key => !FIELDS.has(key))) {
    throw new Error('视频配置含有不支持的字段');
  }
  validateSettings(value.settings);
  return { ...value.settings };
}
