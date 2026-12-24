import { validateMediaLoras } from './loraSlots.js';
import { validateVideoRequest } from './videoUtils.js';
import { mediaReference, isVideoMedia } from './mediaUtils.js';
import { parseAndExpandSeeds } from './mossPresets.js';
import { H3_INPUTS } from './videoConfig.js';

export function parseMediaBindings(text) {
  if (!String(text || '').trim()) return {};
  let bindings;
  try { bindings = JSON.parse(text); } catch { throw new Error('节点绑定必须是合法 JSON'); }
  if (!bindings || typeof bindings !== 'object' || Array.isArray(bindings)) throw new Error('节点绑定应为 JSON 对象');
  for (const value of Object.values(bindings)) {
    const entries = Array.isArray(value) ? value : [value];
    if (!entries.length || entries.some(entry => !entry || typeof entry !== 'object' || Array.isArray(entry) || !String(entry.node_id || '').trim() || !String(entry.input || '').trim())) throw new Error('每项绑定须包含 node_id 和 input');
  }
  return bindings;
}

export function buildMediaSnapshot(form, { references = [], source = null, workflowNames = [], automaticBindings = {}, supportedParameters } = {}) {
  if (!form.wf || !workflowNames.includes(form.wf)) throw new Error('请选择已导入的 ComfyUI 工作流');
  const textToVideo = form.job_type === 'video' && form.mode === 't2v';
  const bindings = !textToVideo && String(form.bindings || '').trim() ? parseMediaBindings(form.bindings) : automaticBindings;
  if (!bindings || typeof bindings !== 'object' || Array.isArray(bindings)) throw new Error('未识别出可用节点绑定，请检查工作流');
  let parameters;
  if (form.job_type === 'seedvr2') {
    if (!source) throw new Error('请选择需要精修的图库作品');
    parameters = { job_type: 'seedvr2', media_type: isVideoMedia(source) ? 'video' : 'image', denoise: Number(form.denoise), color_correction: form.color_correction, tile_size: Number(form.tile_size), batch_size: isVideoMedia(source) ? Number(form.batch_size) : 1 };
    if (form.target_mode === 'short-edge') parameters.target_short_edge = Number(form.target_short_edge);
    else parameters.scale = Number(form.scale);
  } else {
    if (!['t2v', 'ref2v', 'storyboard', 'continuation'].includes(form.mode)) throw new Error('不支持的视频创作模式');
    if (textToVideo) {
      if (form.profile !== 'minimax-h3') throw new Error('纯文生视频仅支持 MiniMax H3');
      if (!String(form.prompt || '').trim()) throw new Error('请输入文生视频提示词');
      if (Number(form.frames) > 3600) throw new Error('MiniMax H3 文生视频最多支持 3600 帧');
      if (references.length || source) throw new Error('纯文生视频不能带入参考素材');
      const missing = H3_INPUTS.filter(key => !bindings[key] || (Array.isArray(supportedParameters) && !supportedParameters.includes(key)));
      if (missing.length) throw new Error('H3 工作流缺少参数绑定 ' + missing.join('、'));
    } else {
      if (form.mode === 'ref2v' && references.length !== 1) throw new Error('单图生视频需要 1 张参考图');
      if (form.mode === 'storyboard' && (references.length < 2 || references.length > 6)) throw new Error('关键帧模式需要 2–6 张有序图片');
      if (references.some(isVideoMedia)) throw new Error('参考关键帧必须为图片');
      if (form.mode === 'continuation' && (!source || !isVideoMedia(source))) throw new Error('续写模式需要已有视频');
      const tail = Number(form.tail_frames);
      if (form.mode === 'continuation' && (!Number.isInteger(tail) || tail < 5 || tail > 9)) throw new Error('尾部条件帧须为 5–9');
      const overlap = Number(form.overlap_frames);
      if (!Number.isInteger(overlap) || overlap < 0 || overlap >= Number(form.frames)) throw new Error('重叠帧须为非负整数且小于单段帧数');
      if (!Number.isFinite(Number(form.motion_strength)) || Number(form.motion_strength) < 0 || Number(form.motion_strength) > 1) throw new Error('运动强度须为 0–1');
    }
    parameters = { job_type: 'video', profile: form.profile, width: Number(form.width), height: Number(form.height), frames: Number(form.frames), fps: Number(form.fps) };
    if (!textToVideo) {
      parameters.vae_tiling = Boolean(form.vae_tiling);
      parameters.offload = Boolean(form.offload);
      if (form.vram_gb !== '' && form.vram_gb != null) parameters.vram_gb = Number(form.vram_gb);
    }
    // Segment plans are preflight calculations; runtime snapshots use ordered keyframes.
  }
  const checked = validateVideoRequest(parameters);
  if (!checked.ok) throw new Error(checked.errors.map(error => error.message).join('；'));
  const common = { ...parameters, wf: form.wf, bindings, prompt: String(form.prompt || '').trim(), seed: parseAndExpandSeeds(form.seed, 1)[0], steps: Number(form.steps) };
  if (!Number.isInteger(common.steps) || common.steps < 1 || common.steps > 150) throw new Error('步数须为 1–150');
  if (textToVideo) {
    if (!common.seed) common.seed = globalThis.crypto.getRandomValues(new BigUint64Array(1))[0].toString();
    common.bindings = Object.fromEntries(H3_INPUTS.map(key => [key, bindings[key]]));
    return { ...common, title: '纯文生视频 · MiniMax H3', mode: 't2v', reference_images: [], operation: 't2v' };
  }
  common.negative_prompt = String(form.negative_prompt || '').trim();
  common.cfg_scale = Number(form.cfg_scale);
  if (Array.isArray(form.loras) && form.loras.length) common.loras = validateMediaLoras(form.loras);
  if (form.job_type === 'seedvr2' && Array.isArray(supportedParameters)) for (const key of ['denoise','color_correction','tile_size','batch_size']) if (!supportedParameters.includes(key)) delete common[key];
  if (!Number.isFinite(common.cfg_scale) || common.cfg_scale < 0 || common.cfg_scale > 30) throw new Error('CFG 须为 0–30');
  if (form.job_type === 'seedvr2') return { ...common, title: `SeedVR2 · ${source.name}`, source_media: mediaReference(source), parent_id: `${source.provider}:${source.name}`, operation: 'seedvr2' };
  return { ...common, title: `${{ref2v:'单图生视频',storyboard:'关键帧成片',continuation:'尾段续写'}[form.mode]} · ${form.profile}`, mode: form.mode, reference_images: form.mode === 'continuation' ? [] : references.map(mediaReference), ...(form.mode === 'continuation' ? { source_media: mediaReference(source), tail_frames: Number(form.tail_frames) } : {}), keyframe_prompts: form.mode === 'storyboard' ? references.slice(1).map((_, index) => String(form.keyframe_prompts?.[index] || '')) : [], overlap_frames: Number(form.overlap_frames), motion_strength: Number(form.motion_strength), parent_id: form.mode === 'continuation' ? `${source.provider}:${source.name}` : `${references[0].provider}:${references[0].name}`, operation: form.mode };
}
