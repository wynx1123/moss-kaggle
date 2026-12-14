import h3 from '../../workflows/minimax-h3-t2v.manifest.json' with { type: 'json' };
import { exportVideoConfig } from './videoConfig.js';

// Match the profile installed by notebooks/amd_h3.py. Keep verification tied
// to the deployed precision, independent of other candidate weight sets.
const weights = h3.model_profiles.int8_convrot_candidate;
const { preview_render, default_render } = weights.runtime_check;
// Keep the user's seed, workflow and prompt intact when switching quality.
function renderPreset(label, { width, height, frames, fps, steps }, benchmark) {
  return { label, settings: { width, height, frames, fps, steps }, measuredSeconds: benchmark.comfyui_seconds };
}

export const h3RenderPresets = [
  renderPreset('快速预览', preview_render, preview_render),
  renderPreset('默认画质', h3.default_parameters, default_render),
];

export const videoTemplates = [{
  key: 'video:' + h3.id,
  kind: 'video',
  title: 'MiniMax H3 FL2VA · 文生视频',
  subtitle: h3.derived_from.model_repository + ' · AMD ROCm',
  summary: '输入一段文字，同时生成视频和声音。自托管开放权重，使用 ComfyUI 原生工作流。',
  platforms: ['amd:gpu'],
  capabilities: ['video', 'audio'],
  verified: weights.verified_platforms?.includes('amd:gpu') === true,
  files: weights.files,
  bytes: weights.weight_bytes_total,
  precision: 'INT8 ConvRot',
  filename: 'koma-minimax-h3.video.json',
  config: exportVideoConfig({ ...h3.default_parameters, mode: 't2v' }),
  notebook: 'koma-amd-h3.ipynb',
  command: 'python koma-amd-h3.zip --download-connections 128 --tunnel',
}];
