// Portable workflow validation; execution and dependency downloads use the GPU gateway.
export const FORMAT = "koma-workflow/v1";
export const MAX_BYTES = 2097152;
export const PLACEHOLDERS = [
  "%prompt%",
  "%negative%",
  "%width%",
  "%height%",
  "%seed%",
  "%steps%",
  "%cfg%",
  "%lora_strength%",
  "%init_image%",
  "%mask_image%",
  "%denoise%"
];
export const MODEL_FIELDS = {
  "ckpt_name": "checkpoints",
  "checkpoint": "checkpoints",
  "checkpoint_name": "checkpoints",
  "unet_name": "diffusion_models",
  "diffusion_model": "diffusion_models",
  "clip_name": "text_encoders",
  "clip_name1": "text_encoders",
  "clip_name2": "text_encoders",
  "clip_name3": "text_encoders",
  "vae_name": "vae",
  "lora_name": "loras",
  "control_net_name": "controlnet",
  "controlnet_name": "controlnet",
  "style_model_name": "style_models",
  "clip_vision": "clip_vision",
  "clip_vision_name": "clip_vision"
};
export const EXTENSIONS = [
  ".safetensors",
  ".ckpt",
  ".pt",
  ".pth",
  ".bin",
  ".gguf",
  ".onnx"
];
export const KNOWN_SOURCES = {
  "text_encoders/qwen3.5_9b_int8_convrot.safetensors": "https://huggingface.co/Comfy-Org/MOSS-Image/resolve/main/text_encoders/qwen3.5_9b_int8_convrot.safetensors",
  "vae/flux2-vae_small.safetensors": "https://huggingface.co/Comfy-Org/MOSS-Image/resolve/main/vae/flux2-vae_small.safetensors",
  "loras/MOSS-Image-Anime-LoRA-ComfyUI.safetensors": "https://huggingface.co/axiomofmind/Moss-image-anime-lora/resolve/main/MOSS-Image-Anime-LoRA-ComfyUI.safetensors",
  "upscale_models/RealESRGAN_x2plus.pth": "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.1/RealESRGAN_x2plus.pth",
  "loras/MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors": "https://huggingface.co/mossloras/moss-image-lora-archive/resolve/main/2026-10-22/MOSS-Image/3015496_MOSS-DMD-8-Step---QKV-Forge-Neo-Fix/3422966/MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors",
  "loras/moss/MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors": "https://huggingface.co/mossloras/moss-image-lora-archive/resolve/main/2026-10-22/MOSS-Image/3015496_MOSS-DMD-8-Step---QKV-Forge-Neo-Fix/3422966/MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors",
  "loras/moss_anima_pure_text_slider_rank16.safetensors": "https://huggingface.co/mossloras/moss-image-lora-archive/resolve/main/2026-10-18/MOSS-Image/3008688_Moss-Quality-Enhance-Textslider/3414043/moss_anima_pure_text_slider_rank16.safetensors",
  "loras/moss/moss_anima_pure_text_slider_rank16.safetensors": "https://huggingface.co/mossloras/moss-image-lora-archive/resolve/main/2026-10-18/MOSS-Image/3008688_Moss-Quality-Enhance-Textslider/3414043/moss_anima_pure_text_slider_rank16.safetensors",
  "loras/MOSS_35mm_film_style_v2_000000552.safetensors": "https://huggingface.co/mossloras/moss-image-lora-archive/resolve/main/2026-11-03/MOSS-Image/3035672_MOSS-35mm/3449403/MOSS_35mm_film_style_v2_000000552.safetensors",
  "loras/moss/MOSS_35mm_film_style_v2_000000552.safetensors": "https://huggingface.co/mossloras/moss-image-lora-archive/resolve/main/2026-11-03/MOSS-Image/3035672_MOSS-35mm/3449403/MOSS_35mm_film_style_v2_000000552.safetensors",
  "loras/细节增强.safetensors": "https://huggingface.co/mossloras/moss-image-lora-archive/resolve/main/2026-10-18/MOSS-Image/3007815_Moss-detail-tweaker/3412961/moss_context_detaile_tweaker_20261018_rank2.safetensors",
  "loras/moss/细节增强.safetensors": "https://huggingface.co/mossloras/moss-image-lora-archive/resolve/main/2026-10-18/MOSS-Image/3007815_Moss-detail-tweaker/3412961/moss_context_detaile_tweaker_20261018_rank2.safetensors",
  "loras/moss_age_silder_rank2.safetensors": "https://huggingface.co/mossloras/moss-image-lora-archive/resolve/main/2026-10-18/MOSS-Image/3008912_Moss-base-age-slider/3414383/moss_age_silder_rank2.safetensors",
  "loras/moss/moss_age_silder_rank2.safetensors": "https://huggingface.co/mossloras/moss-image-lora-archive/resolve/main/2026-10-18/MOSS-Image/3008912_Moss-base-age-slider/3414383/moss_age_silder_rank2.safetensors",
  "loras/MOSS_Pretty_AsiaFace_Slider.safetensors": "https://huggingface.co/mossloras/moss-image-lora-archive/resolve/main/2026-11-13/MOSS-Image/3049507_MOSS_Pretty_AsiaFace_Slider/3467697/MOSS_Pretty_AsiaFace_Slider.safetensors",
  "loras/moss/MOSS_Pretty_AsiaFace_Slider.safetensors": "https://huggingface.co/mossloras/moss-image-lora-archive/resolve/main/2026-11-13/MOSS-Image/3049507_MOSS_Pretty_AsiaFace_Slider/3467697/MOSS_Pretty_AsiaFace_Slider.safetensors"
};
export const KNOWN_NODES = {
  "easy cleanGpuUsed": "https://github.com/yolain/ComfyUI-Easy-Use"
};

const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
export class WorkflowError extends Error {
  constructor(message, status = 400, report = null) { super(message); this.status = status; this.report = report; }
}
export function safeName(value) {
  if (typeof value !== 'string') throw new WorkflowError('工作流名称必须是字符串');
  return value.trim().replace(/[^0-9A-Za-z_.\-\u4e00-\u9fff]+/g, '_').slice(0, 60) || 'imported';
}
function safeUrl(value) {
  try {
    if (typeof value !== 'string' || value.length > 2048 || /\s/.test(value)) throw new Error();
    const url = new URL(value);
    if (!['http:', 'https:'].includes(url.protocol) || !url.hostname || url.username || url.password) throw new Error();
    return value;
  } catch { throw new WorkflowError('下载来源必须是完整的 HTTP/HTTPS 链接（不能包含账号密码）'); }
}
export function modelFolder(type, key, value) {
  if (Object.hasOwn(MODEL_FIELDS, key)) return MODEL_FIELDS[key];
  if (key === 'model_name' && type.includes('Upscale')) return 'upscale_models';
  if (typeof value === 'string' && EXTENSIONS.some(extension => value.toLowerCase().endsWith(extension)) && !['text', 'prompt', 'filename_prefix'].includes(key)) {
    if (/lora/i.test(type)) return 'loras';
    if (/loader/i.test(type)) return 'unknown';
  }
  return null;
}
export function normalizeWorkflow(value, sources) {
  if (!object(value) || !Object.keys(value).length) throw new WorkflowError('工作流必须是非空的 ComfyUI API 节点字典');
  if (Array.isArray(value.nodes)) throw new WorkflowError('请使用 ComfyUI Export (API) / Save (API Format) 导出，不能导入界面格式');
  if (value.format === FORMAT) { sources ??= value.sources ?? {}; value = value.workflow; }
  else if (object(value.prompt) && !value.prompt.class_type) value = value.prompt;
  if (!object(value) || !Object.keys(value).length || Object.keys(value).length > 2000) throw new WorkflowError('工作流须包含 1–2000 个 API 节点');
  if (new TextEncoder().encode(JSON.stringify(value)).length > MAX_BYTES) throw new WorkflowError('工作流不能超过 2 MB', 413);
  const graph = structuredClone(value);
  for (const [id, node] of Object.entries(graph)) {
    if (!id || !object(node) || typeof node.class_type !== 'string' || !node.class_type.trim() || !object(node.inputs)) throw new WorkflowError(`节点 ${id} 缺少 class_type 或 inputs`);
    for (const [key, input] of Object.entries(node.inputs)) {
      if (Array.isArray(input)) {
        if (input.length !== 2 || !Object.hasOwn(graph, String(input[0])) || !Number.isInteger(input[1]) || input[1] < 0) throw new WorkflowError(`节点 ${id}.${key} 的连接无效`);
        node.inputs[key] = [String(input[0]), input[1]];
      }
      if (typeof input === 'string' && modelFolder(node.class_type, key, input)) {
        const path = input.replaceAll('\\', '/');
        if (path.startsWith('/') || /^[A-Za-z]:/.test(path) || path.split('/').includes('..')) throw new WorkflowError(`节点 ${id}.${key} 应使用 models 目录内的相对文件名`);
        node.inputs[key] = path;
      }
    }
  }
  const clean = { models: {}, nodes: {} };
  if (sources !== undefined) {
    if (!object(sources) || Object.keys(sources).some(key => !['models', 'nodes'].includes(key))) throw new WorkflowError('sources 仅支持 models、nodes 两个链接字典');
    for (const kind of ['models', 'nodes']) {
      const entries = sources[kind] ?? {};
      if (!object(entries) || Object.keys(entries).length > 2000) throw new WorkflowError('下载来源必须是文件名/节点类型到 URL 的字典');
      for (const [key, url] of Object.entries(entries)) clean[kind][key.replaceAll('\\', '/')] = safeUrl(url);
    }
  }
  return { format: FORMAT, workflow: graph, sources: clean };
}
export function applyMappings(bundle, mappings) {
  const result = normalizeWorkflow(bundle);
  if (!Array.isArray(mappings) || mappings.length > 2000) throw new WorkflowError('模型映射必须是列表');
  for (const item of mappings) {
    const node = result.workflow[item?.node_id];
    if (!object(item) || typeof item.node_id !== 'string' || typeof item.input !== 'string' || typeof item.filename !== 'string' || !node || !Object.hasOwn(node.inputs, item.input) || !modelFolder(node.class_type, item.input, node.inputs[item.input])) throw new WorkflowError('只能替换已识别的模型输入');
    const old = node.inputs[item.input];
    node.inputs[item.input] = item.filename;
    for (const [key, url] of Object.entries(result.sources.models)) if (key === old || key.endsWith('/' + old)) {
      result.sources.models[key.slice(0, -old.length) + item.filename] = url;
      delete result.sources.models[key];
    }
  }
  return normalizeWorkflow(result);
}
function canonical(value) {
  if (Array.isArray(value)) return '[' + value.map(canonical).join(',') + ']';
  if (object(value)) return '{' + Object.keys(value).sort().map(key => JSON.stringify(key) + ':' + canonical(value[key])).join(',') + '}';
  return JSON.stringify(value);
}
export async function workflowHash(bundle) {
  const bytes = new TextEncoder().encode(canonical(normalizeWorkflow(bundle).workflow));
  return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)), byte => byte.toString(16).padStart(2, '0')).join('');
}
const UI_SKIP_TYPES = new Set(['Note', 'MarkdownNote', 'Reroute', 'PrimitiveNode', 'GetNode', 'SetNode']);
const WIDGET_TYPES = new Set(['INT', 'FLOAT', 'STRING', 'BOOLEAN', 'COMBO']);
const CONTROL_AFTER_VALUES = new Set(['fixed', 'increment', 'decrement', 'randomize']);

export function isUiWorkflow(value) {
  return object(value) && Array.isArray(value.nodes);
}

export function convertUiToApi(uiData, objectInfo, sources) {
  if (!isUiWorkflow(uiData)) throw new WorkflowError('输入不是 ComfyUI 界面格式（缺少 nodes 列表）');
  if (!object(objectInfo) || !Object.keys(objectInfo).length) throw new WorkflowError('转换界面工作流需要在线读取 ComfyUI /object_info');
  const nodesById = new Map();
  for (const node of uiData.nodes) if (object(node) && node.id != null) nodesById.set(String(node.id), node);
  const linksById = new Map();
  for (const link of uiData.links || []) if (Array.isArray(link) && link.length >= 5) linksById.set(link[0], [String(link[1]), Number(link[2])]);

  const resolveLink = (linkId, depth = 0) => {
    if (depth > 24 || !linksById.has(linkId)) return null;
    const [originId, originSlot] = linksById.get(linkId);
    const originNode = nodesById.get(originId);
    if (!originNode || originNode.mode === 2 || originNode.mode === 4) return null;
    if (originNode.type === 'Reroute') {
      const first = originNode.inputs?.[0];
      return first?.link != null ? resolveLink(first.link, depth + 1) : null;
    }
    if (originNode.type === 'PrimitiveNode') {
      return { kind: 'literal', value: originNode.widgets_values?.[0] ?? null };
    }
    return { kind: 'link', value: [originId, originSlot] };
  };

  const graph = {};
  for (const node of uiData.nodes) {
    if (!object(node) || node.id == null || node.mode === 2 || node.mode === 4) continue;
    const ct = node.type;
    if (typeof ct !== 'string' || !ct.trim() || UI_SKIP_TYPES.has(ct)) continue;
    const spec = objectInfo[ct];
    if (!object(spec)) throw new WorkflowError(`无法转换界面工作流：当前 ComfyUI 缺少节点 ${ct}，请先安装对应插件或使用 Export (API)`);
    const inputsOut = {};
    const wired = new Set();
    for (const inp of node.inputs || []) {
      if (!object(inp) || !inp.name || inp.link == null) continue;
      const resolved = resolveLink(inp.link);
      if (!resolved) continue;
      inputsOut[inp.name] = resolved.value;
      wired.add(inp.name);
    }
    const ordered = [];
    for (const group of ['required', 'optional']) {
      for (const [fname, fspec] of Object.entries(spec.input?.[group] || {})) {
        if (Array.isArray(fspec) && fspec.length && (Array.isArray(fspec[0]) || WIDGET_TYPES.has(fspec[0]))) {
          ordered.push([fname, fspec]);
        }
      }
    }
    const widgets = node.widgets_values;
    if (object(widgets)) {
      for (const [fname] of ordered) if (!wired.has(fname) && Object.hasOwn(widgets, fname)) inputsOut[fname] = widgets[fname];
    } else if (Array.isArray(widgets)) {
      let wi = 0;
      for (const [fname, fspec] of ordered) {
        if (wired.has(fname)) continue;
        if (wi >= widgets.length) break;
        inputsOut[fname] = widgets[wi++];
        const meta = object(fspec[1]) ? fspec[1] : {};
        if ((meta.control_after_generate || fname === 'seed' || fname === 'noise_seed') && wi < widgets.length && typeof widgets[wi] === 'string' && CONTROL_AFTER_VALUES.has(widgets[wi])) wi++;
      }
    }
    graph[String(node.id)] = { class_type: ct, inputs: inputsOut };
  }
  if (!Object.keys(graph).length) throw new WorkflowError('界面工作流中没有可转换的有效节点');
  return normalizeWorkflow(graph, sources);
}

export function extractLoraSlots(bundle) {
  const graph = bundle?.format === FORMAT ? bundle.workflow : bundle;
  if (!object(graph)) return [];
  const slots = [];
  for (const [id, node] of Object.entries(graph)) {
    const ct = String(node?.class_type || '');
    if (!/lora/i.test(ct) || !object(node?.inputs)) continue;
    const loraName = node.inputs.lora_name;
    if (typeof loraName !== 'string' || !loraName.trim()) continue;
    const sm = node.inputs.strength_model;
    const sc = node.inputs.strength_clip;
    slots.push({
      node_id: String(id),
      class_type: ct,
      lora_name: loraName,
      strength_model: typeof sm === 'number' ? sm : 1.0,
      strength_clip: typeof sc === 'number' ? sc : null,
      enabled: true,
    });
  }
  return slots;
}

export async function inspectWorkflow(value, info = null) {
  const bundle = normalizeWorkflow(value), graph = bundle.workflow, sources = bundle.sources;
  const dependencies = [], missing = new Set(), invalid = [], unknown = [];
  for (const [id, node] of Object.entries(graph)) {
    const type = node.class_type, spec = info?.[type];
    if (info !== null && !spec) missing.add(type);
    const fields = { ...(spec?.input?.required ?? {}), ...(spec?.input?.optional ?? {}) };
    for (const key of Object.keys(spec?.input?.required ?? {})) if (!Object.hasOwn(node.inputs, key)) invalid.push(`${id}.${key}: 缺少必填参数`);
    for (const [key, value] of Object.entries(node.inputs)) {
      const folder = modelFolder(type, key, value), option = fields[key];
      const choices = Array.isArray(option?.[0]) ? option[0] : null, kind = typeof option?.[0] === 'string' ? option[0] : null;
      const placeholder = typeof value === 'string' && PLACEHOLDERS.includes(value);
      if (!Array.isArray(value) && !placeholder) {
        const valid = { INT: Number.isInteger(value), FLOAT: typeof value === 'number', STRING: typeof value === 'string', BOOLEAN: typeof value === 'boolean' };
        if (Object.hasOwn(valid, kind) && !valid[kind]) invalid.push(`${id}.${key}: 参数类型应为 ${kind}`);
      }
      if (folder && typeof value === 'string' && value && !['none', 'baked vae', 'automatic'].includes(value.toLowerCase())) {
        const options = choices?.filter(item => typeof item === 'string').map(item => item.replaceAll('\\', '/')) ?? null;
        const status = options === null ? 'unknown' : options.includes(value) ? 'available' : 'missing';
        const basename = value.split('/').at(-1);
        if (status === 'unknown') unknown.push(`${id}.${key}`);
        const provided = sources.models[`${folder}/${value}`] ?? sources.models[value];
        const source = provided ?? KNOWN_SOURCES[`${folder}/${value}`] ?? null;
        dependencies.push({ node_id: id, class_type: type, input: key, filename: value, folder,
          destination: folder === 'unknown' ? '请查看该自定义节点的模型目录说明' : `ComfyUI/models/${folder}/${value}`, status,
          candidates: (options ?? []).filter(item => item.split('/').at(-1) === basename && item !== value).slice(0, 100),
          source_url: source, source_label: source ? provided ? '作者提供的来源（未在线验证）' : '项目配置来源（未在线验证）' : null,
          search_urls: [{ label: 'Hugging Face 搜索', url: 'https://huggingface.co/models?search=' + encodeURIComponent(basename) }, { label: 'Civitai 搜索', url: 'https://civitai.com/search/models?query=' + encodeURIComponent(basename) }] });
      } else if (choices && !Array.isArray(value) && !placeholder && !choices.includes(value)) invalid.push(`${id}.${key}: ${value} 不在节点的可选值中`);
    }
  }
  const missingNodes = [...missing].sort(), warnings = [];
  if (!Object.values(graph).some(node => node.class_type.includes('SaveImage') || node.class_type === 'PreviewImage')) warnings.push('未识别到图片输出节点，请确认工作流会输出图像');
  const placeholders = PLACEHOLDERS.filter(value => JSON.stringify(graph).includes(value));
  if (!placeholders.length && !Object.values(graph).some(node => node.class_type.includes('KSampler'))) warnings.push('未找到占位符或 KSampler；界面的提示词、尺寸和种子可能不会生效');
  return { ok: info !== null && !missingNodes.length && !invalid.length && !unknown.length && dependencies.every(item => item.status === 'available'), verified: info !== null,
    nodes: Object.keys(graph).length, placeholders, dependencies, missing_models: [...new Set(dependencies.filter(item => item.status === 'missing').map(item => `${item.input}=${item.filename}`))].sort(),
    missing_nodes: missingNodes, unverified_models: unknown, invalid_inputs: invalid, warnings, workflow_hash: await workflowHash(bundle), lora_slots: extractLoraSlots(bundle),
    node_dependencies: missingNodes.map(type => ({ class_type: type, source_url: sources.nodes[type] ?? KNOWN_NODES[type] ?? null, source_label: sources.nodes[type] ? '作者提供的仓库' : KNOWN_NODES[type] ? '项目识别的节点仓库' : null, search_url: 'https://github.com/search?type=repositories&q=' + encodeURIComponent('ComfyUI ' + type) })) };
}

export async function runtimeFor(context) {
  // Provider initialization also happens for direct API calls before /api/status.
  const stub = context.env.KOMA_RUNTIMES.getByName(context.provider);
  return stub.snapshot(context.provider);
}
export async function gatewayFetch(context, path, { method = 'GET', body, runtime } = {}) {
  runtime ??= context.runtime || await runtimeFor(context);
  if (runtime.phase !== 'ready' || !runtime.url || !runtime.gateway_key) throw new WorkflowError('GPU 尚未就绪，请等待部署完成', 503);
  const target = new URL(runtime.url);
  if (!['http:', 'https:'].includes(target.protocol) || target.username || target.password || target.search || target.hash || target.protocol === 'http:' && !['127.0.0.1', 'localhost', '[::1]'].includes(target.hostname)) throw new WorkflowError('GPU 网关地址无效', 503);
  const queryAt=path.indexOf('?');
  target.pathname = target.pathname.replace(/\/$/, '') + (queryAt<0?path:path.slice(0,queryAt));
  target.search=queryAt<0?'':path.slice(queryAt);
  const headers = { authorization: 'Bearer ' + runtime.gateway_key, accept: context.request?.headers.get('accept') ?? '*/*', 'x-koma-public-base': context.origin + context.base };
  if (body !== undefined) headers['content-type'] = 'application/json';
  // No retries or caller AbortSignal: a disconnect does not resubmit accepted compute.
  const response = await (context.fetcher || fetch)(target, { method, headers, ...(body === undefined ? {} : { body: JSON.stringify(body) }), redirect: 'manual' });
  if (response.status >= 300 && response.status < 400) { await response.body?.cancel(); throw new WorkflowError('GPU 网关返回了非预期跳转', 502); }
  return response;
}
async function gatewayJson(context, path, options) {
  const response = await gatewayFetch(context, path, options);
  const value = await response.json();
  if (!response.ok) throw new WorkflowError(typeof value.error === 'string' ? value.error : value.message ?? 'GPU 工作流操作失败', response.status, value.report);
  return value;
}
export async function checkWorkflow(context, bundle) { return gatewayJson(context, '/workflow/check', { method: 'POST', body: { workflow: normalizeWorkflow(bundle) } }); }
export async function convertRuntimeWorkflow(context, workflow, sources) { return gatewayJson(context, '/workflow/convert', { method: 'POST', body: { workflow, ...(sources ? { sources } : {}) } }); }
export async function installWorkflow(context, bundle, credentials = {}) { return gatewayJson(context, '/workflow/install', { method: 'POST', body: { workflow: normalizeWorkflow(bundle), credentials } }); }
export async function getInstallStatus(context) { return gatewayJson(context, '/workflow/install'); }
export async function listRuntimeWorkflows(context) { return gatewayJson(context, '/workflow'); }
export async function activateRuntimeWorkflow(context, bundle, name) { return gatewayJson(context, '/workflow', { method: 'POST', body: { name: safeName(name), workflow: normalizeWorkflow(bundle), use: true } }); }
export async function offRuntimeWorkflow(context) { return gatewayJson(context, '/workflow/off', { method: 'POST', body: {} }); }
export async function ensureWorkflowSync(context) {
  const { getActiveWorkflow, loadCredentials } = await import('./storage.js');
  const selected = await getActiveWorkflow(context.env, context.provider);
  const state = await gatewayJson(context, '/workflow');
  if (!selected) { if (state.active) await offRuntimeWorkflow(context); return; }
  const expected = selected.workflow_hash || await workflowHash(selected.bundle);
  if (state.active === selected.name && state.workflow_hash === expected) return;
  const report = await checkWorkflow(context, selected.bundle);
  if (!report.ok) {
    if (report.invalid_inputs?.length) throw new WorkflowError('工作流参数无效，尚未提交生成', 409, report);
    const unresolved = report.dependencies?.some(item => item.status !== 'available' && !item.source_url && !item.candidates?.length) || report.node_dependencies?.some(item => !item.source_url);
    if (!unresolved) await installWorkflow(context, selected.bundle, await loadCredentials(context.env));
    throw new WorkflowError('工作流依赖未就绪，请补齐依赖后再生成', 409, report);
  }
  await activateRuntimeWorkflow(context, selected.bundle, selected.name);
  const verified = await gatewayJson(context, '/workflow');
  if (verified.active !== selected.name || verified.workflow_hash !== report.workflow_hash) throw new WorkflowError('GPU 工作流内容尚未验证，未提交生成', 409);
}
