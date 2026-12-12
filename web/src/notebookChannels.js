import channels from '../../notebooks/channels.json' with { type: 'json' };

export const notebookChannels = channels;
export const providerLabels = {
  kaggle: 'Kaggle', colab: 'Colab', modelscope: '魔搭 ModelScope',
  amd: 'AMD Radeon Cloud', external: '外部 API',
};
export const notebookChannel = node => channels.find(channel =>
  channel.provider === node.provider && channel.instance_type === (node.instance_type || 'gpu'));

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

export const DEFAULT_REPO_URL = 'https://github.com/wynx1123/moss-kaggle.git';
export const DEFAULT_REPO_BRANCH = 'codex/phase5-video-preflight';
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
  '/panel/__init__.py',
  '/panel/video_constraints.py',
];

function resolveGithubProxies(options = {}) {
  if (options.useProxy === false) return [];
  const raw = Array.isArray(options.githubProxies)
    ? options.githubProxies
    : typeof options.githubProxy === 'string'
      ? options.githubProxy.split(',')
      : DEFAULT_GITHUB_PROXIES;
  return [...new Set(raw.map(item => String(item || '').trim().replace(/\/+$/, '')).filter(Boolean))];
}

export function buildBootstrapCommand(channel, options = {}) {
  const parts = [
    'python notebooks/bootstrap.py',
    `--provider ${channel.provider}`,
    `--instance-type ${channel.instance_type}`,
  ];
  if (options.tunnel) parts.push('--tunnel');
  if (options.withLlm) parts.push('--with-llm');
  if (options.builtinModels) parts.push('--builtin-models');
  if (options.printToken !== false) parts.push('--print-token');
  const runCmd = parts.join(' ');
  if (!options.autoSync) return runCmd;
  const repoUrl = options.repoUrl || DEFAULT_REPO_URL;
  const branch = options.branch || DEFAULT_REPO_BRANCH;
  const proxies = resolveGithubProxies(options);
  const dir = options.repoDir || 'moss-kaggle';
  const sparseArgs = RUNTIME_SPARSE_PATTERNS.map(pattern => `'${pattern}'`).join(' ');
  const sparseCheckout = `(git -C ${dir} sparse-checkout init --no-cone && git -C ${dir} sparse-checkout set ${sparseArgs} || true)`;
  const gitEnv = 'GIT_HTTP_LOW_SPEED_LIMIT=1024 GIT_HTTP_LOW_SPEED_TIME=15';
  const cloneCmd = proxies.length > 0
    ? `(for p in ${proxies.map(proxy => `${proxy}/`).join(' ')} ""; do u="\${p}${repoUrl}"; (! command -v curl >/dev/null 2>&1 || curl -fsS -o /dev/null --connect-timeout 5 --max-time 8 "\${u}/info/refs?service=git-upload-pack") || continue; rm -rf ${dir}; ${gitEnv} git clone --depth 1 --filter=blob:none --no-checkout -b ${branch} "\${u}" ${dir} && ${sparseCheckout} && ${gitEnv} git -C ${dir} checkout && break; done) && test -f ${dir}/notebooks/bootstrap.py`
    : `(rm -rf ${dir}; ${gitEnv} git clone --depth 1 --filter=blob:none --no-checkout -b ${branch} ${repoUrl} ${dir} && ${sparseCheckout} && ${gitEnv} git -C ${dir} checkout)`;
  return `if [ -f notebooks/bootstrap.py ]; then ([ -d .git ] && (${gitEnv} git pull --ff-only || true) || true); elif [ -f ${dir}/notebooks/bootstrap.py ]; then cd ${dir} && ([ -d .git ] && (${gitEnv} git pull --ff-only || true) || true); else ${cloneCmd} && cd ${dir}; fi && ${runCmd}`;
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
  return { ...channelDraft(channel), name: String(value.name || channel.label).slice(0, 120),
    url: url.href.replace(/\/$/, ''), api_key: value.api_key,
    vram_gb: Number.isFinite(value.vram_gb) && value.vram_gb >= 0 && value.vram_gb <= 2048 ? value.vram_gb : 0,
    capabilities: Array.isArray(value.capabilities) ? value.capabilities.filter(item => ['image', 'video', 'llm'].includes(item)) : ['image', 'video'],
  };
}
