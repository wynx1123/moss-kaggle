import channels from '../../notebooks/channels.json' with { type: 'json' };
import llmTemplatesCatalog from '../../notebooks/llm_templates.json' with { type: 'json' };
import platformTemplatesCatalog from '../../notebooks/platform_templates.json' with { type: 'json' };
import modelManifest from '../../colab/model-manifest.json' with { type: 'json' };
import huggingFaceModelManifest from '../../colab/model-manifest-huggingface.json' with { type: 'json' };
import { templateForExport } from './templateSharing.js';

export const notebookChannels = channels;
export const llmTemplates = Object.values(llmTemplatesCatalog?.templates || {});
export const platformTemplates = Array.isArray(platformTemplatesCatalog?.platforms)
  ? platformTemplatesCatalog.platforms
  : [];
export const imageTemplates = Object.values(platformTemplatesCatalog.image_templates || {}).map(tpl => {
  let files = [];
  if (Array.isArray(tpl.files) && tpl.files.length > 0) {
    files = tpl.files.map(file => ({
      filename: file.filename,
      size: Number(file.size) || 0,
      sha256: file.sha256 || '',
      ...(file.url ? { url: file.url } : {}),
    }));
  } else {
    const manifest = tpl.manifest === 'huggingface' ? huggingFaceModelManifest : modelManifest;
    files = (tpl.model_paths || []).map(path => {
      const file = manifest.find(item => item.path === path);
      if (!file) throw new Error(`生图模板缺少模型清单：${path}`);
      return { filename: file.path, size: file.bytes, sha256: file.sha256, ...(file.url ? { url: file.url } : {}) };
    });
  }
  return {
    ...tpl,
    source: tpl.manifest === 'kaggle' ? 'kaggle' : 'huggingface',
    files,
    total_bytes: files.reduce((sum, file) => sum + file.size, 0),
  };
});

export function platformRecipeOptions(platform, recipe) {
  const options = { ...platform?.default_options, ...recipe?.default_options };
  if (recipe?.default_preset) options.llmPreset = recipe.default_preset;
  if (recipe?.kind === 'image') {
    options.llmPreset = '';
    options.llmOnly = false;
  }
  return options;
}

export function recipeExposesGateway(platform, recipe) {
  return platform?.provider === 'amd' && recipe?.kind === 'llm' && recipe.default_options?.tunnel === true;
}

export function modelTemplateBytes(template) {
  return (template?.files || []).reduce((sum, file) => sum + file.size, template?.mmproj?.size || 0);
}

export function notebookLaunchDefaults(provider, template) {
  const amd = provider === 'amd' && platformTemplates.find(platform => platform.id === 'amd:gpu');
  return {
    mode: template || amd ? 'chat' : 'image',
    llmPreset: template?.id || amd?.default_options?.llmPreset || 'qwen3.5-9b-vision-q4',
  };
}

export const providerLabels = {
  kaggle: 'Kaggle', colab: 'Colab', modelscope: '魔搭 ModelScope',
  amd: 'AMD Radeon Cloud', local: '本地运行', external: '外部 API',
};
export const notebookChannel = node => channels.find(channel =>
  channel.provider === node.provider && channel.instance_type === (node.instance_type || 'gpu'));

export const MODELSCOPE_REPO_URL = 'https://www.modelscope.cn/wynx1123/moss-kaggle.git';
export const MODELSCOPE_COMFY_REPO = 'https://www.modelscope.cn/wynx1123/ComfyUI.git';

export function channelDraft(channel) {
  return {
    name: channel.label, provider: channel.provider, instance_type: channel.instance_type,
    managed: false, enabled: true, capabilities: ['image', 'video'], deploy_profile: 'video',
    vram_gb: channel.vram_gb, cost_per_hour: 0, max_concurrency: 1, url: '', api_key: '',
  };
}

export function decodeConnectionInput(text) {
  const trimmed = String(text || '').trim();
  if (!trimmed) throw new Error('请粘贴 koma-node:// 连接码或 node.json 内容');
  if (trimmed.startsWith('koma-node://')) {
    const encoded = trimmed.slice('koma-node://'.length).replace(/\s+/g, '');
    const normalized = encoded.replace(/-/g, '+').replace(/_/g, '/');
    const padded = normalized + '='.repeat((4 - (normalized.length % 4)) % 4);
    let jsonText = '';
    try {
      const binary = atob(padded);
      const bytes = Uint8Array.from(binary, ch => ch.charCodeAt(0));
      jsonText = new TextDecoder().decode(bytes);
    } catch {
      throw new Error('连接码格式损坏，请重新复制完整的 koma-node:// 字符串');
    }
    try {
      return importedNode(JSON.parse(jsonText));
    } catch (error) {
      if (error instanceof SyntaxError) throw new Error('连接码内容不是有效的节点 JSON');
      throw error;
    }
  }
  try {
    return importedNode(JSON.parse(trimmed));
  } catch (error) {
    if (error instanceof SyntaxError) throw new Error('请输入有效的 koma-node:// 连接码或 node.json 内容');
    throw error;
  }
}

// Forks may supply their own public repository when building the web app.
const configuredRepo = import.meta.env?.VITE_KOMA_REPO_URL?.trim();
export const DEFAULT_REPO_URL = configuredRepo || 'https://github.com/wynx1123/moss-kaggle.git';
// Follow the published default branch unless the build pins a release.
export const DEFAULT_REPO_BRANCH = import.meta.env?.VITE_KOMA_REPO_BRANCH?.trim() || '';
export const DEFAULT_GITHUB_PROXIES = ['https://ghfast.top', 'https://gh-proxy.org'];
export const DEFAULT_GITHUB_PROXY = DEFAULT_GITHUB_PROXIES[0];
export const RUNTIME_SPARSE_PATTERNS = [
  '/*',
  '!/examples/',
  '!/web/',
  '!/cloudflare/',
  '!/panel/',
  '!/tests/',
  '!/mobile/',
  '!/batch/',
  '!/docs/',
  '!/scripts/',
  '/scripts/verify_deployment.py',
  '/panel/__init__.py',
  '/panel/video_constraints.py',
];

function resolveGithubProxies(options = {}) {
  if (options.useProxy !== true) return [];
  const raw = Array.isArray(options.githubProxies)
    ? options.githubProxies
    : typeof options.githubProxy === 'string'
      ? options.githubProxy.split(',')
      : DEFAULT_GITHUB_PROXIES;
  return [...new Set(raw.map(item => String(item || '').trim().replace(/\/+$/, '')).filter(Boolean))];
}

export function templateToEngineLlm(tpl) {
  if (!tpl || !Array.isArray(tpl.files) || tpl.files.length === 0) {
    throw new Error('无效的模型模板：缺少 GGUF 文件清单');
  }
  const primary = tpl.files[0];
  const basename = name => String(name || '').split('/').pop();
  const sources = Array.isArray(tpl.sources) && tpl.sources.length ? tpl.sources : [tpl.source || 'hf-mirror'];
  const supportsHf = sources.includes('hf-mirror') || sources.includes('huggingface') || sources.includes('hf');
  const msRevision = tpl.revisions?.modelscope || tpl.revision || 'master';
  const modelscopeUrl = file => `https://modelscope.cn/models/${tpl.repo}/resolve/${msRevision}/${file}`;

  const next = {
    source: supportsHf ? 'hf' : (sources.includes('modelscope') || primary.url ? 'r2' : 'local'),
    repo: supportsHf ? (tpl.repo || '') : '',
    filename: basename(primary.filename),
    url: supportsHf ? '' : (primary.url || (sources.includes('modelscope') && tpl.repo ? modelscopeUrl(primary.filename) : '')),
    sha256: primary.sha256 || '',
    size: Number(primary.size) || undefined,
    trust_on_first_use: !primary.sha256,
    mmproj_filename: tpl.mmproj ? basename(tpl.mmproj.filename) : '',
    mmproj_sha256: tpl.mmproj ? (tpl.mmproj.sha256 || '') : '',
    mmproj_url: !tpl.mmproj
      ? ''
      : (supportsHf ? '' : (tpl.mmproj.url || (sources.includes('modelscope') && tpl.repo ? modelscopeUrl(tpl.mmproj.filename) : ''))),
    mmproj_size: tpl.mmproj?.size ? Number(tpl.mmproj.size) : undefined,
    context_length: Number(tpl.context_length) || 8192,
    speculative_type: tpl.speculative_type || 'none',
    draft_tokens: Number.isInteger(tpl.draft_tokens) ? tpl.draft_tokens : 3,
    gpu_layers: Number.isInteger(tpl.gpu_layers) ? tpl.gpu_layers : 99,
    mode: 'exclusive',
    model: tpl.model || tpl.id,
  };
  return next;
}

function validateModelArgs(id, source) {
  if (!/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$/.test(id)) throw new Error('模型 ID 格式无效');
  if (source && !['modelscope', 'hf-mirror', 'huggingface', 'url'].includes(source)) throw new Error('模型来源无效');
}

export function buildLocalRunnerCommand(tpl, options = {}) {
  const action = options.action === 'download' ? 'download' : 'run';
  validateModelArgs(typeof tpl === 'string' ? tpl : tpl.id, options.llmSource);
  const target = typeof tpl === 'string' ? tpl : tpl._custom ? './' + tpl.id + '.template.json' : tpl.id;
  const parts = ['python -m notebooks.llm_presets', action, target];
  if (options.llmSource) parts.push(`--source ${options.llmSource}`);
  if (action === 'run') {
    if (options.withPanel !== false) parts.push('--with-panel');
    if (options.backend && options.backend !== 'auto') parts.push(`--backend ${options.backend}`);
    if (options.noSmoke) parts.push('--no-smoke');
    if (options.printToken) parts.push('--print-token');
  }
  return parts.join(' ');
}

export function buildBootstrapCommand(channel, options = {}) {
  const parts = [
    'python notebooks/bootstrap.py',
    `--provider ${channel.provider}`,
    `--instance-type ${channel.instance_type}`,
  ];
  const embedded = channel.provider === 'amd' && options.template;
  const presetId = embedded?.id || options.llmPreset || (options.qwenPreset ? 'qwen4-uncensored' : '');
  const llmOnly = Boolean(options.llmOnly || presetId);
  const image = options.builtinModels && !llmOnly;
  const connections = options.downloadConnections ??
    (options.qwenPreset || channel.provider === 'amd' ? 128 : undefined);
  if (options.tunnel) parts.push('--tunnel');
  if (options.withPanel) parts.push('--with-panel');
  if (presetId) {
    validateModelArgs(presetId, options.llmSource);
    if (embedded) parts.push('--template-file "$tpl"');
    else if (options.customTemplate) parts.push('--template-file ./' + presetId + '.template.json');
    else parts.push('--llm-preset ' + presetId);
    if (options.llmSource) parts.push(`--llm-source ${options.llmSource}`);
  } else {
    if (options.llmOnly) parts.push('--llm-only');
    if (options.withLlm && !llmOnly) parts.push('--with-llm');
    if (image) {
      parts.push('--builtin-models');
      parts.push(`--model-source ${options.modelSource || 'huggingface'}`);
    }
  }
  if ((image || presetId) && connections != null) {
    const count = Number(connections);
    if (!Number.isInteger(count) || count < 1 || count > 128) throw new Error('下载并发数需要在 1 至 128 之间');
    parts.push('--download-connections ' + count);
  }
  if (image && options.smokeImage) parts.push('--smoke-image');
  if (presetId && options.noSmoke) parts.push('--no-smoke');
  if (options.printToken !== false) parts.push('--print-token');

  let runCmd = parts.join(' ');
  const useMsMirror = channel.provider === 'modelscope' && options.useModelscopeMirror !== false;
  if (useMsMirror && !llmOnly) {
    runCmd = `KOMA_COMFY_REPO=${MODELSCOPE_COMFY_REPO} ${runCmd}`;
  }
  if (embedded) {
    // Keep shared data out of the shell syntax. Older checkouts can also load a
    // new local catalog entry via --template-file, without an extra upload.
    const data = new TextEncoder().encode(JSON.stringify(templateForExport(embedded)));
    const encoded = btoa(Array.from(data, byte => String.fromCharCode(byte)).join(''));
    runCmd = '(tpl=$(mktemp) && trap \'rm -f -- "$tpl"\' EXIT && printf %s ' + encoded
      + ' | base64 -d > "$tpl" && ' + runCmd + ')';
  }
  return withProjectSource(runCmd, { ...options, customTemplate: !embedded && options.customTemplate, useMsMirror });
}

export function buildColabCommand(tpl, options = {}) {
  const tplSources = Array.isArray(tpl?.sources) ? tpl.sources : [];
  const effectiveSource = options.llmSource || ((tplSources.includes('huggingface') || tplSources.includes('hf-mirror')) ? 'huggingface' : '');
  const command = buildLocalRunnerCommand(tpl, { ...options, ...(effectiveSource ? { llmSource: effectiveSource } : {}), backend: 'cuda', action: 'run' });
  return withProjectSource('python -m pip install -r requirements.txt && ' + command + ' --build-llama',
    { ...options, withPanel: options.withPanel !== false });
}

function withProjectSource(runCmd, options) {
  if (!options.autoSync) return runCmd;
  const { useMsMirror } = options;

  const branch = options.branch || (options.repoUrl ? '' : DEFAULT_REPO_BRANCH);
  const dir = options.repoDir || 'moss-kaggle';
  const repo = options.repoUrl || DEFAULT_REPO_URL;
  const sources = [
    repo,
    ...(useMsMirror && !options.repoUrl && !configuredRepo ? [MODELSCOPE_REPO_URL] : []),
    ...resolveGithubProxies(options).map(proxy => proxy + '/' + repo),
  ];
  // Keep failed checkouts isolated and never remove an existing directory.
  const quote = value => "'" + value.replaceAll("'", "'\\''") + "'";
  const patterns = options.withPanel
    ? [...RUNTIME_SPARSE_PATTERNS.filter(pattern => pattern !== '!/panel/'), '/scripts/setup_server.py', '/panel/', '!/panel/workflow_data/']
    : RUNTIME_SPARSE_PATTERNS;
  const extra = ['/scripts/verify_deployment.py', '/panel/__init__.py', '/panel/video_constraints.py',
    ...(options.withPanel ? ['/scripts/setup_server.py', '/panel/', '!/panel/workflow_data/'] : [])];
  // Keep slash-prefixed patterns out of argv (Git Bash converts them to Windows paths).
  const sparse = (args, rules) => "printf '%s\\n' " + rules.map(quote).join(' ') + ' | git ' + args + ' --stdin';
  const required = ['notebooks/bootstrap.py', 'notebooks/llm_presets.py', ...(options.smokeImage ? ['scripts/verify_deployment.py'] : []),
    'panel/video_constraints.py', ...(options.withPanel ? ['scripts/setup_server.py', 'panel/panel.py',
      'panel/civitai.py', 'panel/civitai_archive.json', 'panel/studio-app.js'] : [])];
  const check = 'koma_check_source() { for file in ' + required.join(' ') + '; do test -f "$1/$file" || { echo "部署源码缺少 $file，请检查仓库和分支" >&2; return 1; }; done; }; ';
  const target = quote(dir);
  const custom = options.customTemplate ? quote(options.llmPreset + '.template.json') : '';
  const initial = custom ? 'tpl=$(realpath ' + custom + ') && test -f "$tpl" || { echo "请在当前目录放置导出的模板文件" >&2; exit 1; }; ' : '';
  if (custom) runCmd = runCmd.replace('./' + options.llmPreset + '.template.json', '"$tpl"');
  const checkout = [
    'tmp=$(mktemp -d .koma-sync.XXXXXXXX)',
    'git clone --depth 1 --filter=blob:none --no-checkout' + (branch ? ' -b ' + quote(branch) : '') + ' -- "$src" "$tmp"',
    sparse('-C "$tmp" sparse-checkout set --no-cone', patterns),
    'git -C "$tmp" checkout',
    'koma_check_source "$tmp"',
    'mv -Tn "$tmp" ' + target,
    'test ! -d "$tmp"',
  ].join(' && ');
  const clone = 'ok=0; for src in ' + sources.map(quote).join(' ') + '; do ' + checkout + ' && { ok=1; break; }; done; test "$ok" = 1';
  // Preserve the caller's directory even when the command is pasted twice.
  return '(' + initial + check + 'export GIT_HTTP_LOW_SPEED_LIMIT=1024 GIT_HTTP_LOW_SPEED_TIME=15; fresh=0; '
    + 'if test -f notebooks/bootstrap.py; then :; elif test -f ' + target + '/notebooks/bootstrap.py; then cd ' + target
    + '; elif test -e ' + target + '; then echo "同名目录已存在，请换到空目录后重试" >&2; exit 1; else '
    + clone + ' && cd ' + target + ' && fresh=1; fi && '
    + 'if test "$fresh" = 0 && test -d .git; then git pull --ff-only && if test "$(git config --bool core.sparseCheckout)" = true && ! koma_check_source . 2>/dev/null; then '
    + sparse('sparse-checkout add', extra) + '; fi; fi && koma_check_source . && ' + runCmd + ')';
}

export function importedNode(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value) || !notebookChannel(value)) {
    throw new Error('请选择魔搭或 AMD Radeon Cloud 启动器生成的 node.json');
  }
  if (typeof value.url !== 'string' || typeof value.api_key !== 'string' || value.api_key.length < 16) {
    throw new Error('node.json 缺少网关地址或密钥');
  }
  const url = new URL(value.url);
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) {
    throw new Error('网关地址必须为无凭据、无查询参数的 HTTP(S) 地址');
  }
  const channel = notebookChannel(value);
  const capabilities = Array.isArray(value.capabilities)
    ? [...new Set(value.capabilities.filter(item => ['image', 'video', 'llm'].includes(item)))] : ['image', 'video'];
  return { ...channelDraft(channel), name: String(value.name || channel.label).slice(0, 120),
    url: url.href.replace(/\/$/, ''), api_key: value.api_key,
    vram_gb: Number.isFinite(value.vram_gb) && value.vram_gb >= 0 && value.vram_gb <= 2048 ? value.vram_gb : 0,
    capabilities,
    deploy_profile: capabilities.includes('llm') ? (capabilities.length === 1 ? 'llm-only' : 'hybrid') : 'video',
  };
}
