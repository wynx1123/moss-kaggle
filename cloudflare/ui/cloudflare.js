(() => {
  'use strict';
  const $ = selector => document.querySelector(selector);
  function addNavigation() {
    if ($('.login-page')) {
      const label = document.createElement('p');
      label.className = 'edge-login-label';
      label.textContent = 'Koma Studio · Cloudflare';
      $('.login-page .wrap')?.append(label);
      return;
    }
    if ($('#edgeDashboard')) return;
    const target = $('.nav-in #lnkAdmin') ?? $('.top .actions a');
    if (!target) return;
    const link = document.createElement('a');
    link.href = 'cloudflare';
    link.className = 'edge-nav-link';
    link.setAttribute('aria-label', 'Cloudflare 连接状态');
    link.innerHTML = '<span aria-hidden="true">☁</span><b class="edge-link-text">连接状态</b>';
    target.before(link);
    const setup = document.createElement('a'); setup.href = 'setup'; setup.className = 'edge-nav-link'; setup.textContent = '配置引擎'; target.before(setup);
  }
  addNavigation();
  if (!$('#edgeDashboard')) return;

  const phaseNames = { off: '已关机', checking: '检查中', booting: '启动中', deploying: '部署中', ready: '已就绪', stopping: '停止中', error: '引擎异常' };
  const text = (id, value) => { const element = $(id); if (element) element.textContent = value ?? '—'; };
  const state = (id, value, mood) => { text(id, value); $(id).className = 'edge-route-state ' + mood; };
  const displayTime = value => new Date(value).toLocaleString('zh-CN', { hour12: false });
  const base = new URL('.', document.baseURI).href.replace(/\/$/, '');
  text('#edgePublicUrl', base);
  $('#edgeApiBase').value = base + '/v1';
  let busy = false;
  let timer;

  function render(info) {
    const { backend, frontend, edge, status, links } = info;
    // Kaggle 排队期间 phase 仍是 booting/deploying，用 kaggle=QUEUED 区分显示
    const queued = status.runtime_provider !== 'colab' && status.kaggle === 'QUEUED' && ['booting', 'deploying'].includes(status.phase);
    const phase = queued ? '排队中' : phaseNames[status.phase] ?? status.phase ?? '未知';
    const provider = status.runtime_provider === 'colab' ? 'Colab' : 'Kaggle';
    text('#edgeConnection', '连接正常');
    text('#edgeChecked', '检查于 ' + new Date().toLocaleTimeString('zh-CN', { hour12: false }));
    text('#edgeLatency', backend.latency_ms);
    text('#edgeColo', edge.colo);
    text('#edgeCountry', edge.country ? `请求来源 · ${edge.country}` : '本地开发环境');
    text('#edgePhase', phase);
    text('#edgeProvider', provider + ' · 独立运行');
    text('#edgeRevision', '界面版本 · ' + frontend.revision);
    text('#edgeBackend', '图片和设置直接保存在 Cloudflare');
    state('#edgeBackendState', '已连接', 'good');
    text('#edgeGpuTitle', provider + ' GPU 创作引擎');
    text('#edgeGpuDetail', status.detail || (status.phase === 'off' ? '打开工作台或引擎管理页，启动创作引擎。' : '当前状态由 GPU 平台确认。'));
    text('#edgeKernel', status.kernel);
    state('#edgeGpuState', phase, status.phase === 'ready' ? 'good' : status.phase === 'error' ? 'bad' : ['booting', 'deploying', 'stopping'].includes(status.phase) ? 'wait' : '');
    text('#edgeBuildRevision', frontend.revision);
    text('#edgeBuildTime', displayTime(frontend.built_at));
    text('#edgeFileCount', frontend.files.length + ' 个文件');
    const list = $('#edgeFiles');
    list.replaceChildren();
    for (const file of frontend.files) {
      const li = document.createElement('li');
      const name = document.createElement('span'); name.textContent = file.path;
      const size = document.createElement('span'); size.textContent = (file.bytes / 1024).toFixed(1) + ' KB';
      li.append(name, size); list.append(li);
    }
    const platforms = $('#edgePlatforms');
    platforms.replaceChildren();
    for (const panel of links.panels ?? []) {
      if (!panel.href.startsWith('/') || panel.href.startsWith('//')) continue;
      const link = document.createElement('a');
      link.href = panel.href;
      link.textContent = panel.key === 'colab' ? 'Colab 工作台 ↗' : '主工作台 ↗';
      platforms.append(link);
    }
    platforms.hidden = platforms.children.length < 2;
    $('#edgeError').hidden = true;
  }

  function unavailable(message) {
    text('#edgeConnection', '连接异常');
    text('#edgeLatency', '—');
    text('#edgePhase', '状态未知');
    text('#edgeChecked', '上次检查失败 · ' + new Date().toLocaleTimeString('zh-CN', { hour12: false }));
    state('#edgeBackendState', '不可达', 'bad');
    state('#edgeGpuState', '未确认', 'wait');
    text('#edgeGpuDetail', '无法读取控制台，GPU 是否运行尚未确认。');
    text('#edgeError', message);
    $('#edgeError').hidden = false;
  }

  async function refresh() {
    if (busy || document.hidden) return;
    busy = true;
    $('#edgeRefresh').disabled = true;
    try {
      const response = await fetch('api/edge/info', { credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(20000) });
      if (response.status === 401) { location.assign(new URL('login', document.baseURI)); return; }
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || `控制台返回 HTTP ${response.status}`);
      render(data);
    } catch (error) {
      unavailable(error.name === 'TimeoutError' ? '连接检查超时，请稍后重试。' : error.message);
    } finally {
      busy = false;
      $('#edgeRefresh').disabled = false;
      clearTimeout(timer);
      timer = setTimeout(refresh, 30000);
    }
  }

  $('#edgeRefresh').addEventListener('click', refresh);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
  window.addEventListener('pagehide', () => clearTimeout(timer));
  $('#edgeCopy').addEventListener('click', async () => {
    try {
      if (!navigator.clipboard?.writeText) throw new Error('clipboard unavailable');
      await navigator.clipboard.writeText($('#edgeApiBase').value);
      text('#edgeCopyStatus', '已复制');
    } catch {
      $('#edgeApiBase').focus(); $('#edgeApiBase').select();
      text('#edgeCopyStatus', '地址已选中，按 Ctrl / Cmd + C 复制。');
    }
  });
  refresh();
})();
