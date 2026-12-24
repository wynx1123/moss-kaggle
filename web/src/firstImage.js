import { imageTemplates } from './notebookChannels.js';

const DEFAULT_BYTES = imageTemplates.find(t => t.id === 'moss-image-int8')?.total_bytes;
const gib = bytes => (bytes / 1024 ** 3).toFixed(2) + ' GiB';

export function firstImageConnection(provider, config, ready, demo, cloud) {
  if (demo) return { account: '离线演示，无需账号', callback: '本机模拟回连', authorized: true, linked: true };
  if (cloud) return {
    account: ready ? '当前运行时已授权' : '在部署配置页核对平台授权',
    callback: '由 Worker 提供回连地址', authorized: ready, linked: true,
  };
  if (provider === 'colab') return {
    account: config?.managed_ready ? '托管授权已配置' : config?.configured ? '检查 Colab CLI 和授权' : '添加 Google 账号并完成授权',
    authorized: Boolean(config?.managed_ready), linked: Boolean(config?.managed_ready),
    callback: '由 Colab 管理器建立连接，无需填写公网地址',
  };
  const url = config?.public_url?.trim();
  const auto = !url && config?.auto_tunnel_ready;
  let valid = false;
  if (url) {
    try {
      const { protocol, hostname, username, password, search, hash, pathname } = new URL(url);
      valid = ['http:', 'https:'].includes(protocol) && !username && !password && !search && !hash && pathname === '/'
        && !/^(?:localhost\.?|127\.|0\.0\.0\.0|\[::1\]|10\.|192\.168\.|172\.(?:1[6-9]|2\d|3[01])\.)/i.test(hostname);
    } catch { /* Let the connection form explain the invalid address. */ }
  }
  return {
    authorized: Boolean(config?.configured),
    account: config?.configured ? '已配置 Kaggle 凭据' : '填写 Kaggle 用户名和 API Token',
    linked: Boolean(auto || (valid && config?.batch_ready)),
    callback: auto ? '启动时自动开启临时隧道' : !valid ? '填写公网地址，支持自动隧道时可留空'
      : config?.batch_ready ? '已配置公网地址，启动后验证连通性' : '请保存连接设置，生成启动包',
  };
}

export function modelSpace(provider, config, free, demo) {
  if (demo) return '使用本地样片，无需下载模型';
  const space = Number.isFinite(free) && free >= 0 ? '节点可用 ' + gib(free) : '节点剩余空间未知';
  if (provider === 'colab' && config?.skip_default_models !== false) return '按需加载，请核对所选模板大小。' + space;
  if (provider === 'kaggle' && config?.model_dataset !== 'huggingface') return '请核对所选权重或挂载数据集的大小。' + space;
  return '默认权重约 ' + gib(DEFAULT_BYTES) + '，另需运行空间。' + space
    + (Number.isFinite(free) && free >= 0 && free < DEFAULT_BYTES ? '，不足以重新下载全部权重' : '');
}

export function firstImageProgress(jobs, provider, status, power, cloud) {
  const runtime = cloud ? status : power;
  const matching = runtime?.runtime_provider === provider;
  const boot = matching ? Number(runtime.boot_at) * 1000 : 0;
  const job = jobs.filter(entry => {
    const result = entry.result;
    const snap = entry.snapshot;
    const node = result?.node_id || snap?.assigned_node_id || snap?.route_requirements?.node_id;
    return entry.status === 'done' && result?.provider === provider
      && (node === 'primary' || (cloud && !node))
      && (!result.media_type || result.media_type === 'image')
      && !['video', 'seedvr2'].includes(snap?.job_type)
      && /^koma_[0-9]{1,13}_[0-9a-f]{8}\.png$/.test(result.name)
      && Number(entry.completed_at) > 0 && !(boot > entry.completed_at);
  }).sort((a, b) => b.completed_at - a.completed_at)[0];
  const released = Boolean(job && matching && status?.phase === 'off' && runtime.phase === 'off'
    && runtime.confirmed === true && !runtime.forced && runtime.desired !== 'on'
    && Number(runtime.confirmed_at) * 1000 >= job.completed_at);
  return { name: job?.result.name, released };
}
