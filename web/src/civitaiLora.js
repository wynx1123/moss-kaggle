import { apiRequest } from './api.js';

const catalog = 'api/studio/loras';
const pending = new Map();

export const civitai = {
  search(params) {
    const key = new URLSearchParams(params).toString();
    if (!pending.has(key)) {
      pending.set(key, apiRequest(`${catalog}/search?${key}`).finally(() => pending.delete(key)));
    }
    return pending.get(key);
  },
  library: () => apiRequest(`${catalog}/library`),
  save: (versionId, saved) => apiRequest(`${catalog}/library/${versionId}`, { method: 'PUT', json: { saved } }),
  check: (json) => apiRequest(`${catalog}/check`, { method: 'POST', json, timeoutMs: 90000 }),
  install: (json) => apiRequest(`${catalog}/install`, { method: 'POST', json, timeoutMs: 90000 }),
};

const stock = {
  3422966: 'DMD 加速', 3414043: '文字滑块', 3449403: '35mm 胶片',
  3412961: '细节增强', 3414383: '年龄滑块', 3467697: 'AsiaFace 滑块',
};
export const mossCandidates = '3035672,3077934,3007815,3008688,3008912,3049507,3015496';
const variants = { 3412961: 'Base', 3429070: 'SFT', 3414043: 'Base', 3429014: 'SFT', 3508328: 'Base', 3414383: 'Base' };
const synonyms = {
  胶片: ['35mm', 'film'], 水彩: ['watercolor'], 细节: ['detail'], 文字: ['text'],
  动漫: ['anime'], 电影: ['cinematic', 'cine'], 写实: ['realistic'], 肖像: ['portrait'],
  赛博朋克: ['cyberpunk'], 像素: ['pixel art'], 国风: ['chinese'], 油画: ['oil painting'], 年龄: ['age'],
};

export function searchParams(input, mode = 'query') {
  const value = input.trim();
  if (!value) return {};
  if (/^(?:https?:\/\/|www\.|civitai\.com\/)/i.test(value)) {
    const url = new URL(/^https?:/i.test(value) ? value : `https://${value}`);
    const path = url.pathname.match(/^\/(models|api\/v1\/models|api\/v1\/model-versions|api\/download\/models)\/([1-9]\d*)(?:\/|$)/);
    if (!/^(www\.)?civitai\.com$/i.test(url.hostname) || url.username || url.password || url.port || !path) throw new Error('请粘贴 Civitai 模型页或版本链接');
    const version = url.searchParams.get('modelVersionId');
    if (version && !/^[1-9]\d*$/.test(version)) throw new Error('模型版本 ID 无效');
    if (['api/v1/model-versions', 'api/download/models'].includes(path[1])) return { versionId: path[2] };
    if (version) return { modelId: path[2], versionId: version };
    return { modelId: path[2] };
  }
  if (mode === 'versionId' && !/^[1-9]\d*$/.test(value)) throw new Error('请输入数字版本 ID');
  if (/^[a-z][\w+.-]*:\/\//i.test(value)) throw new Error('请粘贴 Civitai 模型页或版本链接');
  const alias = Object.hasOwn(synonyms, value) && synonyms[value][0];
  return { [mode]: mode === 'query' && alias ? alias : value };
}

export function identifyBase(filename = '') {
  const name = filename.split(/[/\\]/).pop().toLowerCase();
  if (/moss/.test(name)) {
    const variant = /sft|pornmastermoss/.test(name) ? 'SFT' : /base/.test(name) ? 'Base' : '';
    return { family: 'MOSS Image', variant };
  }
  if (/sdxl|sd[_-]?xl[_-]?base/.test(name)) return { family: 'SDXL 1.0' };
  if (/flux[._ -]?1[._ -]?dev/.test(name)) return { family: 'Flux.1 D' };
  if (/flux[._ -]?1[._ -]?schnell/.test(name)) return { family: 'Flux.1 S' };
  if (/sd[_-]?v?1[._-]?5|v1-5-pruned/.test(name)) return { family: 'SD 1.5' };
  return { family: '' };
}

// The gateway exposes filenames, including renamed civ_<version>_<file>_<hash> files.
const mossAccelerators = new Set([
  3422966, // QKV Forge fix
  3501275, 3506143, 3414934, 3490837, 3481742, 3486880, 3420002, 3478963, 3411385, 3413516, // model 3006599
]);
function isAccelerator(value = '') {
  const name = String(value).split(/[/\\]/).pop();
  const installed = /^civ_(\d+)_/i.exec(name);
  if (installed && mossAccelerators.has(Number(installed[1]))) return true;
  const title = /\.(safetensors|ckpt|pt)$/i.test(name) ? name : value;
  return /(?:^|[^a-z0-9])(?:dmd2?|distill|lightning|turbo|lcm)(?=$|[^a-z0-9])/i.test(title)
    || /^moss_(?:image_)?(?:base|sft)_[48]_?step/i.test(name);
}

function mossVariant(item) {
  if (variants[item.versionId]) return variants[item.versionId];
  if (!/^moss image$/i.test(item.baseModel)) return '';
  const base = /(?:^|[^a-z0-9]|moss)base(?=$|[^a-z0-9])/i.test(item.version);
  const sft = /(?:^|[^a-z0-9]|moss)sft(?=$|[^a-z0-9])/i.test(item.version);
  return base === sft ? '' : base ? 'Base' : 'SFT';
}

export function matchVersion(item, context, slots = []) {
  const { family, variant } = identifyBase(context?.base_name);
  const target = item.baseModel;
  const wanted = mossVariant(item);
  const selected = slots.filter(slot => slot.enabled && slot.strength_model !== 0)
    .flatMap(slot => [slot.lora_name, slot.civitai?.name, slot.civitai?.version]);
  const active = [...(context?.active_loras || []), ...selected];
  if ((mossAccelerators.has(Number(item.versionId)) || isAccelerator(item.name) || isAccelerator(item.version)) && active.some(isAccelerator)) {
    return { blocked: '已启用加速 LoRA，避免重复叠加' };
  }
  if (family && target && target !== 'Other' && family.toLowerCase() !== target.toLowerCase()) {
    return { blocked: `适用 ${target}，当前是 ${family}` };
  }
  if (wanted && variant && wanted !== variant) return { blocked: `适用 ${wanted}，当前是 ${variant}` };
  const turbo = Number(item.modelId) === 3006599;
  if (!family || !target || target === 'Other' || (wanted && !variant) || (turbo && !wanted)) {
    return { uncertain: true, label: '适配待确认' };
  }
  const steps = turbo && /(?:^|[^0-9])([48])[-_ ]?step/i.exec(item.version)?.[1];
  return { label: [family, wanted, steps && `${steps} 步`].filter(Boolean).join(' · ') };
}

export function workflowMatch(item, file, report) {
  const match = matchVersion(item, report);
  const local = report.items.find(entry => entry.available && entry.sha256 === file.sha256)?.lora_name;
  const blocked = (!report.can_append && (report.reason || '无法确认挂载位置'))
    || match.blocked || (match.uncertain && '无法确认版本兼容性')
    || (!report.workflow_ready && (report.workflow_reason || '工作流依赖未核实'))
    || (local && report.active_loras.includes(local) && '此工作流已有该 LoRA')
    || (!local && report.free_bytes < file.size && '磁盘空间不足');
  return { blocked, local, label: match.label };
}

export function rankVersions(items, { context, slots = [], prompt, favorites, available }) {
  if (!context?.can_append || !context.workflow_ready) return [];
  const text = (prompt || '').toLowerCase();
  const phrases = text.split(/[,，。\n]+/).map(part => part.trim()).filter(part => part.length >= 3);
  const themes = Object.entries(synonyms).filter(([label, terms]) => text.includes(label) || terms.some(term => text.includes(term)));
  const seen = new Set();
  const ranked = [];
  for (const item of items) {
    const match = matchVersion(item, context, slots);
    if (match.blocked || match.uncertain || !item.files.some(file => {
      const local = available.get(file.sha256);
      if (local ? context.active_loras.includes(local) : context.free_bytes < file.size) return false;
      return !slots.some(slot => slot.enabled && (slot.civitai?.sha256 === file.sha256 || (local && slot.lora_name === local)));
    })) continue;
    const words = [item.name, item.version, stock[item.versionId], ...item.tags, ...item.trainedWords].join(' ').toLowerCase();
    const topic = themes.find(([label, terms]) => words.includes(label) || terms.some(term => words.includes(term)))?.[0]
      || phrases.find(part => words.includes(part));
    const cached = item.files.some(file => available.has(file.sha256));
    const saved = favorites.has(item.versionId);
    const reasons = [topic && `匹配「${topic.slice(0, 20)}」`, saved && '已收藏', cached && '节点已有', stock[item.versionId], match.label].filter(Boolean);
    const score = (topic ? 100 : 0) + (saved ? 30 : 0) + (cached ? 15 : 0) + (mossVariant(item) ? 8 : 0)
      + (stock[item.versionId] ? 2 : 0) + Math.min(6, Math.log10(1 + (item.downloads || 0)));
    ranked.push({ ...item, reasons: reasons.slice(0, 2), score });
  }
  return ranked.sort((left, right) => right.score - left.score).filter(item => {
    if (seen.has(item.modelId) || item.files.some(file => seen.has(file.sha256))) return false;
    seen.add(item.modelId);
    for (const file of item.files) seen.add(file.sha256);
    return true;
  }).slice(0, 3);
}

export function checkFile(file) {
  return { sha256: file.sha256, filename: file.name, size: file.size };
}

export function sameContext(first, second) {
  return Boolean(first?.instance && first.instance === second?.instance && first.base_name === second.base_name
    && (first.workflow_hash || '') === (second.workflow_hash || ''));
}

export function makeLoraSlot(item, file, name, context, target) {
  return {
    id: `civitai-${file.sha256}`, lora_name: name, strength_model: 0.8, strength_clip: context.can_clip ? 0 : null, enabled: true,
    civitai: {
      name: item.name, version: item.version, versionId: item.versionId, fileId: file.fileId, ...checkFile(file),
      ...target, instance: context.instance, base_name: context.base_name, workflow_hash: context.workflow_hash || '',
    },
  };
}

export function mergeCivitaiSlot(slots, incoming) {
  const index = slots.findIndex(slot => slot.civitai?.sha256 === incoming.civitai.sha256 || slot.lora_name?.replaceAll('\\', '/') === incoming.lora_name);
  const current = slots[index];
  if (current?.node_id || current?.character_card_id) return slots;
  if (!current) return [...slots, incoming];
  const updated = { ...incoming, strength_model: current.strength_model, strength_clip: incoming.strength_clip === null ? null : current.strength_clip ?? 0 };
  return slots.map(slot => slot === current ? updated : slot);
}

export async function preflightLoras(snapshots, slots, durable, check = civitai.check) {
  if (snapshots.some(snapshot => snapshot.loras?.length > 16)) throw new Error('图像生成最多支持 16 个 LoRA 槽位，请减少后再提交');
  const managed = slots.filter(slot => slot.civitai && slot.enabled);
  if (managed.some(slot => !Number(slot.strength_model))) throw new Error('MODEL 权重不能为 0，如需停用请取消勾选该 LoRA');
  if (managed.some(slot => [slot.strength_model, slot.strength_clip].some(value => Math.abs(value) > 4))) throw new Error('LoRA 权重须在 -4 至 4 之间');
  if (!managed.length) return snapshots;
  const first = snapshots[0];
  const nodeId = first.route_requirements?.node_id || 'primary';
  if (snapshots.some(snapshot => (snapshot.route_requirements?.node_id || 'primary') !== nodeId || snapshot.wf !== first.wf)) {
    throw new Error('同一批 LoRA 任务需要使用相同的节点与工作流');
  }
  if (!durable && (nodeId !== 'primary' || first.wf)) throw new Error('请等待持久队列连接后再使用指定节点或自定义工作流的 LoRA');
  for (const { civitai: source, lora_name } of managed) {
    if (source.node_id !== nodeId || source.wf !== first.wf) throw new Error(`节点或工作流已切换，请重新加入「${source.name}」`);
    if (snapshots.some(snapshot => snapshot.loras?.filter(entry => entry.enabled && entry.lora_name === lora_name).length !== 1)) {
      throw new Error(`请检查「${source.name}」的重复或缺失槽位`);
    }
  }
  const context = await check({
    node_id: nodeId, wf: first.wf, steps: first.steps, workflow_values: first.workflow_values,
    files: managed.map(({ civitai: source }) => ({ sha256: source.sha256, filename: source.filename, size: source.size })),
  });
  if (!context.can_append) throw new Error(context.reason || '当前工作流无法追加 LoRA');
  if (!context.workflow_ready) throw new Error(context.workflow_reason || '工作流依赖未就绪');
  const files = managed.map(({ civitai: source, lora_name, strength_clip }) => {
    if (!sameContext(context, source)) throw new Error(`节点已重启或底模已更换，请重新加入「${source.name}」`);
    if (!context.items.some(entry => entry.available && entry.sha256 === source.sha256 && entry.lora_name === lora_name)) {
      throw new Error(`节点缺少「${source.name}」或文件已变化，请重新检查`);
    }
    if (!context.can_clip && strength_clip) throw new Error('当前工作流无法应用 CLIP 权重');
    return { sha256: source.sha256, lora_name, versionId: source.versionId, fileId: source.fileId };
  });
  const { instance, base_name, workflow_hash } = context;
  return snapshots.map(snapshot => ({
    ...snapshot, route_requirements: { ...snapshot.route_requirements, node_id: nodeId, mode: 'image' },
    lora_context: { instance, base_name, workflow_hash: workflow_hash || '', files },
  }));
}
