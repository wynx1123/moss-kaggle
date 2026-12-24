import { parseAndExpandSeeds } from './mossPresets.js';
import { resolveArtistReuse } from './promptTools.js';
import { mergeWorkflowLoraSlots, validateMediaLoras } from './loraSlots.js';
import { getBaseModelFields } from './workflowModelSwitcher.js';
import { normalizeWorkflowForm } from './studioUtils.js';

const list = value => Array.isArray(value) ? value : [];
const text = (value, max = 20000) => typeof value === 'string' && value.length <= max && !value.includes('\0') ? value : '';
const digest = value => /^[a-f0-9]{64}$/i.test(text(value, 64)) ? value.toLowerCase() : '';
function filename(value) {
  const name = text(value, 260).trim().replaceAll('\\', '/');
  return !name || /[:?#\x00-\x1f]/.test(name) || name.startsWith('/') || name.split('/').includes('..') ? '' : name;
}

// Only known model fields belong in the queue. Never copy the node configuration,
// workflow sources, Civitai object or another copy of the input images.
function modelSummary(workflow, form, deployed = {}) {
  if (!workflow) return {
    base: filename(deployed?.unet), clip: filename(deployed?.clip),
    vae: filename(deployed?.vae), lora: filename(deployed?.lora),
  };
  return { base: filename(getBaseModelFields(form || {})[0]?.value) };
}

export function reproductionTarget(selected, nodes, poolKnown, status) {
  const pool = nodes.filter(n => n.enabled !== false && n.capabilities?.includes('image'));
  const id = selected || (poolKnown && !pool.length ? 'primary' : '');
  const node = pool.find(n => n.id === id);
  if (id === 'primary') return {
    id, name: '主引擎 · ' + (status.runtime_provider || 'kaggle'), online: status.phase === 'ready',
    models: status.phase === 'ready' ? status.deployed_models : null,
  };
  return {
    id, name: node?.name || id || '自动调度', online: Boolean(node?.health?.online),
    models: node?.health?.online ? node.health.deployed_models || node.health : null,
  };
}

export function freezeReproduction(snapshot, workflow, form, slots, target) {
  if (snapshot.reproduction) return snapshot;
  const context = snapshot.lora_context;
  const models = modelSummary(snapshot.wf, form, target.models);
  if (context?.base_name) models.base = filename(context.base_name);
  const files = slots.filter(slot => slot.enabled && slot.civitai).map(({ civitai }) => ({
    sha256: civitai.sha256, filename: civitai.filename, size: civitai.size,
  }));
  return {
    ...snapshot,
    reproduction: {
      node_id: snapshot.route_requirements?.node_id || target.id,
      workflow_hash: digest(context?.workflow_hash || workflow.workflow_hash),
      models, files,
    },
  };
}

export function findWorkSnapshot(item, jobs) {
  if (!item?.provider || !item.name) return null;
  const job = jobs.find(job => job.status === 'done' && job.result?.name === item.name &&
    job.result.provider === item.provider && job.snapshot);
  if (!job) return null;
  return {
    ...job.snapshot,
    ...(job.result.seed != null && job.result.seed !== '' ? { seed: job.result.seed } : {}),
    ...(job.result.node_id ? { assigned_node_id: job.result.node_id } : {}),
  };
}

function imageData(value) {
  return typeof value === 'string' && value.length <= 16 * 1024 * 1024 + 64 &&
    /^data:image\/(?:png|jpeg|webp);base64,[a-z0-9+/]+={0,2}$/i.test(value) ? value : '';
}

function validFile(file) {
  return digest(file?.sha256) && filename(file.filename) && /\.safetensors$/i.test(file.filename) &&
    Number.isSafeInteger(file.size) && file.size > 0 && file.size <= 500 * 1024 ** 3;
}

export function reproductionSource(item, snapshot, artists) {
  const warnings = [];
  const saved = snapshot || item;
  const meta = snapshot?.reproduction;
  const context = snapshot?.lora_context;
  const artist = typeof saved.artist === 'string' ? text(saved.artist) :
    { id: text(saved.artist?.id, 160), prompt: text(saved.artist?.prompt) };
  const { prompt, artistId } = resolveArtistReuse({
    prompt: text(saved.prompt), basePrompt: text(saved.basePrompt), artist,
  }, artists);
  const mode = ['img2img', 'inpaint'].includes(saved.mode || item.operation) ? saved.mode || item.operation : 'txt2img';
  const form = {
    prompt: text(prompt), negative_prompt: text(saved.negative_prompt ?? saved.neg),
    mode, upscale: saved.upscale === true, count: 1, seed: '',
  };
  const [width, height] = text(item.size, 32).split(/[x×]/);
  const missing = [];
  function number(key, label, input, min, max, integer = false) {
    const value = typeof input === 'string' && /^-?\d+(\.\d+)?$/.test(input) ? Number(input) : input;
    if (Number.isFinite(value) && value >= min && value <= max && (!integer || Number.isInteger(value))) form[key] = value;
    else missing.push(label);
  }
  number('width', '宽度', saved.width ?? width, 256, 2048, true);
  number('height', '高度', saved.height ?? height, 256, 2048, true);
  number('steps', '步数', saved.steps, 1, 50, true);
  number('cfg_scale', 'CFG', saved.cfg_scale ?? saved.cfg, 0, 12);
  number('lora_strength', 'LoRA 总权重', saved.lora_strength, -4, 4);
  if (mode !== 'txt2img') number('denoise', '重绘幅度', saved.denoise, 0.05, 1);
  if (mode === 'inpaint') number('grow_mask_by', '蒙版扩展', saved.grow_mask_by, 0, 64, true);
  const seed = item.seed === '' || item.seed == null ? saved.seed : item.seed;
  if (typeof seed === 'string' || Number.isSafeInteger(seed)) {
    try { [form.seed] = parseAndExpandSeeds(seed); } catch { /* Invalid seeds stay random. */ }
  }
  if (!snapshot) warnings.push('未找到对应的已完成任务，只能复用图库中保留的参数。');
  if (!form.prompt) warnings.push('缺少正向提示词，请在创作台补充。');
  if (!form.seed) warnings.push('没有有效种子，生成时将使用随机种子。');
  if (missing.length) warnings.push(missing.join('、') + '缺失或无效，将使用默认值。');
  const initImage = mode !== 'txt2img' ? imageData(snapshot?.init_image) : '';
  const maskImage = mode === 'inpaint' && initImage ? imageData(snapshot?.mask_image) : '';
  if (mode !== 'txt2img' && !initImage) warnings.push('缺少参考图，请重新选择原图。');
  if (mode === 'inpaint' && !maskImage) warnings.push('缺少重绘蒙版，请重新绘制。');
  let loras = [];
  try {
    loras = validateMediaLoras(saved.loras ?? []);
    if (loras.length > 16 || loras.some(slot => !filename(slot.lora_name))) throw new Error();
  } catch {
    loras = [];
    warnings.push('原 LoRA 槽位记录无效，已跳过。');
  }
  const workflow = text(saved.wf, 160);
  const graph = snapshot?.workflow_bundle?.workflow || {};
  const loader = Object.entries(graph).find(([, node]) => node?.inputs?.unet_name || node?.inputs?.ckpt_name);
  const base = loader && (['unet_name', 'ckpt_name'].map(key =>
    snapshot.workflow_values?.[loader[0] + '.' + key] ?? loader[1].inputs[key]).find(Boolean));
  const models = { base: filename(context?.base_name || base || meta?.models?.base) };
  for (const key of ['clip', 'vae', 'lora']) models[key] = filename(meta?.models?.[key]);
  const parentId = text(snapshot?.parent_id, 200);
  return {
    form, artistId, initImage, maskImage,
    parentId: initImage && /^(?:imported|colab|kaggle):koma_\d{1,13}_[\da-f]{8}\.png$/.test(parentId) ? parentId : null,
    warnings, models, loras, workflow, knownWorkflow: Boolean(snapshot || workflow || saved.wf === null),
    node: text(snapshot?.assigned_node_id || snapshot?.route_requirements?.node_id || meta?.node_id, 100),
    hash: digest(context?.workflow_hash || meta?.workflow_hash || saved.workflow_hash || item.workflow_hash),
    provider: text(item.provider, 60), hasSnapshot: Boolean(snapshot),
    files: list(meta?.files).filter(validFile).slice(0, 16).map(({ filename, size, sha256 }) => ({ filename, size, sha256 })),
    managed: list(context?.files), values: snapshot?.workflow_values || {},
  };
}

function compareSlots(source, current, report, nodeReport, compatible, warnings) {
  const native = current.slots.filter(slot => slot.node_id);
  const extras = [];
  const matched = [];
  if (!source.hasSnapshot && !source.loras.length) {
    if (native.length) warnings.push('没有 LoRA 快照，保留当前工作流槽位。');
    return native;
  }
  for (const slot of source.loras) {
    const name = slot.lora_name;
    if (!compatible) {
      warnings.push('工作流或底模不同，跳过 LoRA · ' + name);
      continue;
    }
    if (slot.node_id) {
      if (native.some(n => String(n.node_id) === slot.node_id && filename(n.lora_name) === name)) matched.push(slot);
      else warnings.push('当前工作流缺少匹配的 LoRA 槽位 · ' + name);
      continue;
    }
    const managed = source.managed.find(entry => entry?.lora_name === name);
    if (managed) {
      const file = source.files.find(f => f.sha256 === managed.sha256);
      const entry = list(nodeReport?.items).find(f => f?.sha256 === managed.sha256);
      if (!file || !entry?.available || !nodeReport.can_append || !nodeReport.workflow_ready ||
          !nodeReport.instance || !filename(entry.lora_name) || (!nodeReport.can_clip && slot.strength_clip)) {
        warnings.push((entry?.available === false ? '目标节点缺少 LoRA · ' : '请重新核验并添加 LoRA · ') + name);
        continue;
      }
      extras.push({ ...slot, lora_name: entry.lora_name, strength_clip: slot.strength_clip ?? null, civitai: {
        ...file, name, versionId: managed.versionId, fileId: managed.fileId, node_id: current.target.id,
        wf: current.workflow.active || null, base_name: nodeReport.base_name,
        workflow_hash: nodeReport.workflow_hash || '', instance: nodeReport.instance,
      } });
    } else {
      const verified = current.target.id === 'primary' && list(report?.dependencies)
        .some(d => d?.folder === 'loras' && filename(d.filename) === name && d.status === 'available');
      if (!verified) warnings.push('追加的 LoRA 仅恢复文件名和权重，请确认节点已安装 · ' + name);
      extras.push(slot);
    }
  }
  for (const slot of native) {
    if (!matched.some(s => s.node_id === String(slot.node_id))) warnings.push('保留当前 LoRA 槽位 · ' + slot.lora_name);
  }
  const restored = mergeWorkflowLoraSlots(native, matched);
  return [...native.map((slot, index) => matched.some(s => s.node_id === String(slot.node_id)) ? restored[index] : slot), ...extras];
}

export function compareReproduction(source, current, { report, nodeReport, form } = {}) {
  const { target, workflow } = current;
  const warnings = [...source.warnings];
  if (current.external) warnings.push('载入后生图来源将切回平台节点。');
  if (current.temporary) warnings.push('将退出临时 LoRA 工作流，使用当前已启用的工作流。');
  if (!target.id) warnings.push('自动调度尚未分配节点，无法核实模型和 LoRA。可选择具体节点重新检查。');
  else if (!target.online) warnings.push('当前节点离线或不可用，无法核实已安装的模型和 LoRA。');
  else if (!nodeReport) warnings.push('节点未返回核验结果，请在生成前检查模型和 LoRA。');
  if (source.node && target.id && (source.node !== target.id ||
      (source.node === 'primary' && source.provider !== current.provider))) warnings.push('算力节点已变更，请检查模型和 LoRA 是否齐全。');
  if (source.hasSnapshot && !source.node) warnings.push('作品未记录原算力节点。');
  if (nodeReport?.workflow_ready === false) warnings.push(text(nodeReport.workflow_reason, 240) || '节点上的工作流依赖未就绪。');

  const active = workflow.active || '';
  const hash = digest(nodeReport?.workflow_hash || report?.workflow_hash || workflow.workflow_hash);
  const sameName = source.knownWorkflow && source.workflow === active;
  const changed = Boolean(source.hash && hash && source.hash !== hash);
  if (!source.knownWorkflow) warnings.push('原工作流未知，将使用当前工作流。');
  else if (!sameName) warnings.push('当前工作流不同。若要使用原工作流，请先在工作流页启用它。');
  else if (changed) warnings.push('同名工作流的指纹已改变，原槽位不会覆盖当前设置。');
  else if (active && (!hash || !source.hash)) warnings.push('工作流指纹不完整，无法确认版本一致。');
  if (active && !report) warnings.push('无法读取完整工作流依赖。');
  if (active && source.hasSnapshot) {
    if (!form) warnings.push('工作流表单未能核验。');
    else {
      const keys = new Set([...Object.keys(source.values), ...Object.keys(form.values)]);
      if ([...keys].some(key => source.values[key] !== form.values[key])) warnings.push('工作流表单已变更，生成时将沿用当前已保存的值。');
    }
  }
  const models = modelSummary(active, form, target.models);
  if (nodeReport?.base_name) models.base = filename(nodeReport.base_name);
  if (source.hasSnapshot && (!source.models.base || !models.base)) warnings.push('底模记录不完整，请核对模型文件。');
  for (const [key, label] of Object.entries({ base: '底模', clip: 'CLIP', vae: 'VAE', lora: '内置 LoRA' })) {
    if (source.models[key] && source.models[key] !== models[key]) {
      warnings.push(label + ' · ' + source.models[key] + ' → ' + (models[key] || '无法核验'));
    }
  }
  // The workflow report inventories only the primary engine. Never attribute
  // missing files from that engine to a different pool node.
  if (target.id === 'primary' && target.online) {
    for (const value of list(report?.missing_nodes)) warnings.push('缺少工作流节点 · ' + text(value, 260));
    for (const dep of list(report?.dependencies)) {
      if (!dep || dep.status === 'available') continue;
      const type = dep.folder === 'loras' ? ' LoRA' : '模型';
      const field = dep.node_id + '.' + dep.input;
      if (form?.values[field] && form.values[field] !== dep.filename) continue;
      warnings.push((dep.status === 'missing' ? '缺少' : '无法核验') + type + ' · ' + filename(dep.filename));
    }
    if (!list(report?.dependencies).length) {
      for (const value of list(report?.missing_models)) warnings.push('缺少模型 · ' + text(value, 300));
    }
  }
  const sameBase = !source.models.base || !models.base || source.models.base === models.base;
  const slots = compareSlots(source, current, report, nodeReport, sameName && !changed && sameBase, warnings);
  return { warnings: [...new Set(warnings)], models, hash, slots };
}

// Only read-only endpoints are passed in. No old prompts, workflow values or
// image bytes are sent to the target during a check.
export async function inspectReproduction(source, current, { checkWorkflow, getWorkflowForm, checkNode }) {
  const wf = current.workflow.active || null;
  const { target } = current;
  async function read(request) {
    let timer;
    try {
      return await Promise.race([request(), new Promise(resolve => { timer = setTimeout(resolve, 12000); })]);
    } catch { return null; }
    finally { clearTimeout(timer); }
  }
  const [response, inputs, nodeReport] = await Promise.all([
    wf && read(() => checkWorkflow({ name: wf })),
    wf && read(() => getWorkflowForm(wf)),
    target.id && target.online && !current.demo && read(() => checkNode({
      node_id: target.id, wf, steps: source.form.steps ?? 8, files: source.files,
    })),
  ]);
  return compareReproduction(source, current, {
    report: response?.report || response, nodeReport, form: inputs ? normalizeWorkflowForm(inputs) : null,
  });
}
