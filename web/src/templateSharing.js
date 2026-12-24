import catalog from '../../notebooks/llm_templates.json' with { type: 'json' };
import platformsCatalog from '../../notebooks/platform_templates.json' with { type: 'json' };

export const CUSTOM_TEMPLATES_KEY = 'koma.custom_templates.v1';
export const FAVORITE_TEMPLATES_KEY = 'koma.favorite_templates.v1';
const PLATFORMS = new Set(platformsCatalog.platforms.map(platform => platform.id));

const TEMPLATE_ID = /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$/;
const MODEL_NAME = /^[A-Za-z0-9_.:/-]{1,120}$/;
const REPOSITORY = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;
const REVISION = /^[A-Za-z0-9_./-]{1,120}$/;
const FILENAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$/;
const SHA256 = /^[a-fA-F0-9]{64}$/;
const SOURCES = new Set(['modelscope', 'hf-mirror', 'huggingface', 'url']);
const TEMPLATE_FIELDS = [
  'id', 'title', 'description', 'source', 'sources', 'repo', 'revision', 'revisions', 'model',
  'recommended_ram_gb', 'recommended_vram_gb', 'context_length', 'engine', 'speculative_type', 'draft_tokens',
  'gpu_layers', 'capabilities', 'platforms', 'notes', 'files', 'mmproj', 'smoke_tests',
];

function stringArray(value, label) {
  if (!Array.isArray(value) || value.length > 32 || value.some(item => typeof item !== 'string' || !item.trim() || item.length > 80)) {
    throw new Error(label + ' 必须为有效字符串数组');
  }
  return [...new Set(value.map(item => item.trim()))];
}

function safeUrl(value, filename) {
  const raw = String(value || '').trim();
  if (!raw) return '';
  let url;
  try { url = new URL(raw); } catch { throw new Error(filename + ' 的直链 URL 格式无效'); }
  if (!/^https:\/\//i.test(raw) || /[\s\\]/.test(raw) || url.port === '0' || url.username || url.password || url.search || url.hash) {
    throw new Error(filename + ' 的直链 URL 必须为不含凭据、查询参数或片段的 HTTPS 地址');
  }
  return raw;
}

function normalizeFile(entry, label) {
  if (!entry || typeof entry !== 'object' || Array.isArray(entry)) throw new Error(label + ' 必须为对象');
  const filename = String(entry.filename || '').trim();
  const parts = filename.split('/');
  if (filename.length > 1024 || parts.some(part => !FILENAME.test(part))) {
    throw new Error(label + ' 路径无效，不能包含绝对路径、空目录或上级目录');
  }
  if (!filename.toLowerCase().endsWith('.gguf')) throw new Error(label + ' 必须为有效的 .gguf 文件名');
  if (!Number.isSafeInteger(entry.size) || entry.size < 1) throw new Error(filename + ' 缺少有效的正整数字节数 size');
  const sha256 = String(entry.sha256 || '').trim().toLowerCase();
  if (sha256 && !SHA256.test(sha256)) throw new Error(filename + ' 的 sha256 必须为 64 位十六进制');
  const url = safeUrl(entry.url, filename);
  return { filename, size: entry.size, sha256, ...(url ? { url } : {}) };
}

function normalizeSource(value) {
  const source = value.trim().toLowerCase();
  return source === 'hf' ? 'huggingface' : source;
}

function normalizeOne(raw, fallbackId) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new Error('模板定义必须为 JSON 对象');
  const id = String(raw.id || fallbackId || '').trim();
  if (!TEMPLATE_ID.test(id)) throw new Error('模板 id 格式无效');

  const files = Array.isArray(raw.files) ? raw.files.map((entry, index) => normalizeFile(entry, '模型文件 ' + (index + 1))) : [];
  if (!files.length) throw new Error('模板 files 数组不能为空');
  const mmproj = raw.mmproj ? normalizeFile(raw.mmproj, '视觉投影 mmproj') : null;
  const sources = [...new Set(stringArray(raw.sources ?? [raw.source || 'hf-mirror'], 'sources').map(normalizeSource))];
  if (!sources.length || sources.some(source => !SOURCES.has(source))) throw new Error('模板包含不支持的下载来源');
  if (sources.length === 1 && sources[0] === 'url' && (files.some(file => !file.url) || (mmproj && !mmproj.url))) {
    throw new Error('使用 url 下载来源时，每个模型文件都需要 HTTPS 直链');
  }

  const repo = String(raw.repo || '').trim();
  if ((repo || sources.some(source => source !== 'url')) && !REPOSITORY.test(repo)) throw new Error('repo 必须为 owner/repository 格式');
  const revision = String(raw.revision || '').trim();
  if (revision && (!REVISION.test(revision) || revision.includes('..'))) throw new Error('revision 格式无效');
  const revisions = {};
  if (raw.revisions != null) {
    if (typeof raw.revisions !== 'object' || Array.isArray(raw.revisions)) throw new Error('revisions 必须为对象');
    for (const [key, value] of Object.entries(raw.revisions)) {
      const source = normalizeSource(key);
      const version = String(value || '').trim();
      if (!SOURCES.has(source) || (version && (!REVISION.test(version) || version.includes('..')))) throw new Error('revisions[' + key + '] 格式无效');
      if (version) revisions[source] = version;
    }
  }
  const model = String(raw.model || id).trim();
  if (!MODEL_NAME.test(model)) throw new Error('model 名称格式无效');
  const integer = (value, fallback, min, max, label) => {
    const number = value == null ? fallback : value;
    if (!Number.isSafeInteger(number) || number < min || number > max) throw new Error(label + ' 超出有效范围');
    return number;
  };
  const context = integer(raw.context_length, 8192, 512, 1048576, 'context_length');
  const gpuLayers = integer(raw.gpu_layers, 999, 0, 999, 'gpu_layers');
  const draftTokens = integer(raw.draft_tokens, 3, 1, 8, 'draft_tokens');
  const ram = integer(raw.recommended_ram_gb, 8, 0, 4096, 'recommended_ram_gb');
  const vram = integer(raw.recommended_vram_gb, 0, 0, 4096, 'recommended_vram_gb');
  const engine = raw.engine || 'llama.cpp';
  if (!['llama.cpp', 'strata'].includes(engine)) throw new Error('模板引擎仅支持 llama.cpp / strata');
  const speculativeType = raw.speculative_type || 'none';
  if (!['none', 'draft-mtp'].includes(speculativeType)) throw new Error('模板投机解码仅支持 none / draft-mtp');
  if (engine === 'strata' && speculativeType !== 'none') throw new Error('Strata 引擎不支持 llama.cpp 投机解码选项');
  const capabilities = raw.capabilities == null ? (mmproj ? ['chat', 'vision'] : ['chat']) : stringArray(raw.capabilities, 'capabilities');
  const platforms = raw.platforms == null || (Array.isArray(raw.platforms) && !raw.platforms.length)
    ? ['amd:gpu', 'local:any'] : stringArray(raw.platforms, 'platforms');
  if (platforms.some(item => !PLATFORMS.has(item))) throw new Error('模板包含不支持的目标平台');
  const smokeTests = raw.smoke_tests == null
    ? ['chinese', 'math', 'coding', ...(mmproj ? ['vision'] : [])]
    : stringArray(raw.smoke_tests, 'smoke_tests');
  if (!smokeTests.length || smokeTests.some(value => !['chinese', 'math', 'coding', 'vision'].includes(value)) || (smokeTests.includes('vision') && !mmproj)) {
    throw new Error('smoke_tests 无效，视觉自检需要 mmproj');
  }
  const title = String(raw.title || id);
  const description = String(raw.description || '');
  const notes = String(raw.notes || '');
  if (title.length > 240 || description.length > 4000 || notes.length > 4000) throw new Error('模板说明文字过长');
  if ([title, description, notes].some(text => /koma-node:\/\/|\bBearer\s+\S{12,}/i.test(text))) {
    throw new Error('模板说明不能包含节点连接码或授权令牌');
  }

  return {
    id, title, description, source: sources[0], sources, repo, revision, revisions, model,
    recommended_ram_gb: ram, recommended_vram_gb: vram, context_length: context,
    engine, speculative_type: speculativeType, draft_tokens: draftTokens, gpu_layers: gpuLayers,
    capabilities, platforms, notes, files, mmproj,
    smoke_tests: smokeTests,
  };
}

export function normalizeImportedTemplates(raw, fallbackId = 'custom-template') {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new Error('模板文件必须为 JSON 对象');
  const entries = raw.templates && typeof raw.templates === 'object' && !Array.isArray(raw.templates)
    ? Object.entries(raw.templates)
    : raw.files ? [[raw.id || fallbackId, raw]] : Object.entries(raw);
  if (!entries.length) throw new Error('找不到有效的模板定义字段');
  if (entries.length > 64) throw new Error('单次最多导入 64 个模板');
  const ids = new Set();
  return entries.map(([id, template]) => {
    const normalized = normalizeOne(template, id || fallbackId);
    // The bundled preset and a shared copy with different settings must coexist.
    if (Object.hasOwn(catalog.templates, normalized.id)) normalized.id = normalized.id.slice(0, 57) + '-custom';
    if (ids.has(normalized.id)) throw new Error('模板 ID 重复：' + normalized.id);
    ids.add(normalized.id);
    return { ...normalized, _custom: true };
  });
}

export function templateForExport(template) {
  if (!template || typeof template !== 'object') throw new Error('请选择有效的模型模板');
  const normalized = normalizeOne(template, template.id);
  return Object.fromEntries(TEMPLATE_FIELDS.map(key => [key, normalized[key]]));
}

// Validate older saved records too. A single invalid record must not hide the others.
export function loadCustomTemplates() {
  try {
    const saved = JSON.parse(localStorage.getItem(CUSTOM_TEMPLATES_KEY) || '[]');
    if (!Array.isArray(saved)) return [];
    const templates = new Map();
    for (const raw of saved) {
      try {
        const [template] = normalizeImportedTemplates(raw);
        templates.set(template.id, template);
      } catch { /* Ignore an invalid legacy template. */ }
    }
    return [...templates.values()];
  } catch {
    return [];
  }
}

export function loadFavoriteTemplates() {
  try {
    const saved = JSON.parse(localStorage.getItem(FAVORITE_TEMPLATES_KEY) || '[]');
    if (!Array.isArray(saved)) return [];
    return [...new Set(saved.filter(item => typeof item === 'string' && item.trim() && item.length <= 128).map(item => item.trim()))];
  } catch {
    return [];
  }
}

export function saveFavoriteTemplates(keys) {
  try {
    const cleaned = [...new Set((Array.isArray(keys) ? keys : []).filter(item => typeof item === 'string' && item.trim() && item.length <= 128))];
    localStorage.setItem(FAVORITE_TEMPLATES_KEY, JSON.stringify(cleaned));
    return true;
  } catch {
    return false;
  }
}

export function toggleFavoriteTemplate(keys, key) {
  const cleanedKey = String(key || '').trim();
  const list = Array.isArray(keys) ? keys : [];
  if (!cleanedKey) return list;
  return list.includes(cleanedKey) ? list.filter(item => item !== cleanedKey) : [cleanedKey, ...list];
}

export function rewriteUrlForRegion(url, domestic) {
  if (typeof url !== 'string' || !url.startsWith('https://')) return url;
  if (domestic && url.startsWith('https://huggingface.co/')) {
    return 'https://hf-mirror.com/' + url.slice('https://huggingface.co/'.length);
  }
  if (!domestic && url.startsWith('https://hf-mirror.com/')) {
    return 'https://huggingface.co/' + url.slice('https://hf-mirror.com/'.length);
  }
  return url;
}

export function buildTemplateDownloadPayloads({ entry, modelTemplate, imageTemplate, sourceOverride = '', provider = 'colab' } = {}) {
  const domestic = provider === 'amd' || provider === 'modelscope';
  if (entry?.kind === 'video' && Array.isArray(entry.files)) {
    return entry.files
      .filter(file => typeof file?.url === 'string' && file.url.startsWith('https://') && file.folder && file.filename)
      .map(file => ({
        source: 'url',
        url: rewriteUrlForRegion(file.url, domestic),
        target_dir: file.folder,
        filename: file.filename,
        ...(file.sha256 ? { sha256: file.sha256 } : {}),
        connections: 128,
      }));
  }
  if (imageTemplate && Array.isArray(imageTemplate.files)) {
    return imageTemplate.files
      .filter(file => typeof file?.url === 'string' && file.url.startsWith('https://') && file.filename?.includes('/'))
      .map(file => {
        const [targetDir, ...rest] = file.filename.split('/');
        return {
          source: 'url',
          url: rewriteUrlForRegion(file.url, domestic),
          target_dir: targetDir,
          filename: rest.join('/'),
          ...(file.sha256 ? { sha256: file.sha256 } : {}),
          connections: 128,
        };
      });
  }
  if (modelTemplate && Array.isArray(modelTemplate.files)) {
    const rawSources = Array.isArray(modelTemplate.sources) && modelTemplate.sources.length
      ? modelTemplate.sources
      : [modelTemplate.source || 'huggingface'];
    const hasHf = rawSources.includes('huggingface') || rawSources.includes('hf-mirror');
    const sources = hasHf ? [...new Set([...rawSources, 'huggingface', 'hf-mirror'])] : rawSources;
    let source = sourceOverride && sources.includes(sourceOverride) ? sourceOverride : '';
    if (!source) {
      const preferredOrder = domestic
        ? ['hf-mirror', 'modelscope', 'huggingface', 'url']
        : ['huggingface', 'hf-mirror', 'modelscope', 'url'];
      source = preferredOrder.find(item => sources.includes(item)) || sources[0];
    }
    const revision = (modelTemplate.revisions && modelTemplate.revisions[source]) || modelTemplate.revision || '';
    const allFiles = [...modelTemplate.files, ...(modelTemplate.mmproj ? [modelTemplate.mmproj] : [])];
    return allFiles
      .filter(file => file?.filename && (source === 'url' ? Boolean(file.url) : Boolean(modelTemplate.repo)))
      .map(file => (source === 'url'
        ? {
            source: 'url',
            url: file.url,
            target_dir: 'llm',
            filename: file.filename,
            ...(file.sha256 ? { sha256: file.sha256 } : {}),
            connections: 128,
          }
        : {
            source,
            repo: modelTemplate.repo,
            ...(revision ? { revision } : {}),
            target_dir: 'llm',
            filename: file.filename,
            ...(file.sha256 ? { sha256: file.sha256 } : {}),
            connections: 128,
          }));
  }
  return [];
}
