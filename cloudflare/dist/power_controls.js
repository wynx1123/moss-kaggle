(function(root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.KomaRuntimeStatus = api;
})(typeof window === 'undefined' ? null : window, () => {
  'use strict';
  function edgeConfig() {
    if (typeof document === 'undefined') return {};
    try { return JSON.parse(document.getElementById('koma-edge-config')?.textContent || '{}'); }
    catch { return {}; }
  }
  function providerOf(state = {}, config = edgeConfig()) {
    for (const value of [state.runtime_provider, state.provider, config.currentProvider]) {
      if (value === 'colab' || value === 'kaggle') return value;
    }
    return typeof state.kernel === 'string' && state.kernel.startsWith('colab:') ? 'colab' : 'kaggle';
  }
  function errorMessage(value, depth = 0) {
    if (value == null || value === false) return '';
    if (typeof value === 'string') return value;
    if (depth > 4) return '操作失败，请刷新状态后重试';
    if (Array.isArray(value)) return value.map(item => errorMessage(item, depth + 1)).filter(Boolean).join('；');
    if (typeof value === 'object') {
      for (const key of ['message', 'detail', 'error', 'msg']) {
        if (value[key] && value[key] !== value) return errorMessage(value[key], depth + 1);
      }
      const labels = {RuntimeApiError:'平台接口请求失败', ModelDatasetAccessError:'模型数据集不可访问',
                      RuntimeError:'运行时操作失败', TypeError:'请求处理失败'};
      const type = typeof value.type === 'string' ? value.type : typeof value.name === 'string' ? value.name : '';
      const status = Number(value.status);
      return (labels[type] || type || '操作失败，请刷新状态后重试') + (status >= 100 && status <= 599 ? `（HTTP ${status}）` : '');
    }
    return '操作失败，请刷新状态后重试';
  }
  function platformLink(state, provider) {
    for (const candidate of [state.runtime_url, provider === 'kaggle' ? state.kaggle_url : state.colab_url]) {
      if (typeof candidate !== 'string') continue;
      try {
        const url = new URL(candidate);
        if (url.protocol !== 'https:' || url.username || url.password) continue;
        if (provider === 'colab' && url.hostname === 'colab.research.google.com') return url.origin + url.pathname;
        if (provider === 'kaggle' && url.hostname === 'www.kaggle.com' && url.pathname.startsWith('/code/')) return url.origin + url.pathname;
      } catch {}
    }
    return provider === 'colab' ? 'https://colab.research.google.com/' : 'https://www.kaggle.com/code/';
  }
  // Kaggle 排队不是独立 phase：面板保持 booting（或旧实例仍可用时 ready），
  // Cloudflare 独立版保持 deploying；两端都通过 kaggle=QUEUED 表示排队。
  function isQueued(state = {}, config = edgeConfig()) {
    return providerOf(state, config) === 'kaggle' && state.kaggle === 'QUEUED' &&
      ['booting', 'deploying', 'ready'].includes(state.phase);
  }
  const PHASE_LABELS = {checking:'检查状态中', off:'已关机', booting:'开机中', deploying:'部署中', ready:'就绪',
    stopping:'等待平台确认停止', error:'引擎异常'};
  function phaseLabel(state = {}, config = edgeConfig()) {
    if (isQueued(state, config)) return state.phase === 'ready' ? '就绪 · 新实例排队中' : '排队中';
    return PHASE_LABELS[state.phase] || '等待引擎状态';
  }
  function powerBadge(data = {}, config = edgeConfig()) {
    const settings = data.settings || {}, info = data.activity, phase = data.phase;
    // 停止 / 已关机优先，过期的任务数不能盖住它们
    if (phase === 'off' || phase === 'stopping') return PHASE_LABELS[phase];
    const tasks = info?.pending > 0 ? `${info.pending} 项任务` : '';
    if (phase === 'ready') {
      const queued = isQueued(data, config) ? ' · 新实例排队中' : '';
      if (tasks) return `${tasks} · 暂停空闲计时${queued}`;
      if (info?.ready) return (settings.idle_minutes ? `空闲关机剩余 ${Math.max(0, Math.ceil((settings.idle_minutes * 60 - info.idle_seconds) / 60))} 分钟` : '空闲关机已关闭') + queued;
      return phaseLabel(data, config);
    }
    const label = phaseLabel(data, config);
    return tasks ? `${label} · ${tasks}` : label;
  }
  function presentation(state = {}, config = edgeConfig()) {
    const provider = providerOf(state, config), colab = provider === 'colab', queued = isQueued(state, config);
    return { provider, label: colab ? 'Colab' : 'Kaggle', error: errorMessage(state.last_error), queued,
      phaseLabel: phaseLabel(state, config),
      stopLink: platformLink(state, provider), showStopLink: state.phase !== 'off' && (state.stop_requested || state.phase === 'stopping'),
      stopLabel: colab ? '到 Colab 确认运行时 ↗' : '到 Kaggle 确认 / Cancel Run ↗',
      stopHint: colab ? '停止请求已保存。只有 Google 确认当前 Colab 运行时已释放，才显示已关机；可到 Colab 核实运行时。'
        : '停止请求已保存。只有 Kaggle 返回结束状态且 GPU 预留额度归零才确认关机；Kaggle 主页默认展示上一个成功版本，正在排队的新任务在页面右侧「版本 X/Y」里。',
      phaseHint: state.phase === 'checking' ? `正在获取 ${colab ? 'Colab' : 'Kaggle'} 的实际状态`
        : queued ? (state.phase === 'ready' ? '新实例在 Kaggle 排队，当前实例仍可出图' : 'Kaggle 队列中，等待分配 GPU')
        : state.phase === 'booting' ? (colab ? '正在申请 Colab GPU 并准备运行环境' : '正在提交 Kaggle 任务') : '',
      queueStopHint: colab ? '保存停止请求，取消本部署的 Colab 申请；以 Google 确认运行时已释放为准。'
        : '保存停机请求，阻止新版实例继续运行；队列是否撤销以 Kaggle 确认为准。',
      powerSummary: colab ? '开机申请 Colab 运行时并准备模型。关机保存停止请求；Google 确认所属运行时已释放后才显示已关机。'
        : '开机提交 Kaggle notebook，由平台分配 GPU 并挂载模型。关机持久化停止请求并通知实例退出；收到 Kaggle 结束状态后才确认停止。',
      policyHint: colab ? '总时长保护到点会释放本部署的 Colab 运行时；以 Google 运行时列表确认 GPU 停止。'
        : '总时长保护到点会停止本部署的任务；以 Kaggle 结束状态确认 GPU 停止。'
    };
  }
  return {providerOf, errorMessage, presentation, isQueued, phaseLabel, powerBadge};
});

(() => {
  if (typeof document === 'undefined') return;
  const initialize = () => {
  'use strict';
  const anchor = document.querySelector('#mHint') || document.querySelector('#stError');
  if (!anchor) return;
  const box = document.createElement('details'); box.className = 'power-policy';
  box.innerHTML = `<summary>自动开关机 <span id="powerPolicyBadge">加载中</span></summary>
    <form id="powerPolicyForm">
      <label class="power-check"><input id="powerAutoStart" type="checkbox"> 点击生成时自动开机</label>
      <label>连续无生图任务 <span><input id="powerIdle" type="number" min="0" max="1440" required inputmode="numeric"> 分钟后关机</span></label>
      <p>默认 30 分钟；0 表示关闭空闲关机。计时从引擎就绪或最后一项任务结束开始，正在生成和排队的任务不会被算作空闲。</p>
      <label>开机 / 排队等待上限 <span><input id="powerStartup" type="number" min="1" max="720" required inputmode="numeric"> 分钟</span></label>
      <label>本次运行总时长上限 <span><input id="powerMax" type="number" min="1" max="720" required inputmode="numeric"> 分钟</span></label>
      <p>总时长保护到点会停止本部署的任务，以当前 GPU 平台确认释放为准。</p>
      <div class="power-policy-actions"><button type="submit">保存设置</button><span id="powerPolicyMessage" role="status" aria-live="polite"></span></div>
      <div id="powerStartupMetrics"></div>
    </form>`;
  anchor.after(box);
  const q = s => box.querySelector(s);
  let dirty = false, pending = false, settings;
  const render = data => {
    const view = window.KomaRuntimeStatus.presentation(data);
    if (view.provider === 'colab' && !data.runtime_managed) {
      box.hidden = true;
      window.KomaPowerPolicy = {auto_start:false,idle_minutes:0};
      return;
    }
    settings = data.settings;
    if (!settings) return;
    box.querySelectorAll('p')[1].textContent = view.policyHint;
    window.KomaPowerPolicy = settings;
    if (!dirty) {
      q('#powerAutoStart').checked = settings.auto_start;
      q('#powerIdle').value = settings.idle_minutes;
      q('#powerStartup').value = settings.startup_minutes;
      q('#powerMax').value = settings.max_runtime_minutes;
    }
    q('#powerPolicyBadge').textContent = window.KomaRuntimeStatus.powerBadge(data);
    const m = data.startup || {};
    q('#powerStartupMetrics').textContent = Number.isFinite(m.mount_link_seconds) ? `本次挂载链接 ${m.mount_link_seconds.toFixed(2)} 秒${Number.isFinite(m.sample_read_mib_s) ? ` · 实读 ${m.sample_read_mib_s.toFixed(1)} MiB/s（${m.sample_read_mib} MiB 样本）` : ''}${Number.isFinite(m.service_ready_seconds) ? ` · 服务启动 ${m.service_ready_seconds.toFixed(1)} 秒（不含平台排队、首图加载）` : ''}` : '';
  };
  const refresh = async () => {
    if (pending) return;
    pending = true;
    try { const r = await fetch('api/power-settings', {signal: AbortSignal.timeout(8000)}); if (r.ok) render(await r.json()); }
    catch { q('#powerPolicyBadge').textContent = '状态暂不可达'; }
    finally { pending = false; }
  };
  q('#powerPolicyForm').addEventListener('input', () => { dirty = true; });
  q('#powerPolicyForm').onsubmit = async e => {
    e.preventDefault();
    const button = q('button'); button.disabled = true;
    try {
      const r = await fetch('api/power-settings', {method:'POST',headers:{'content-type':'application/json'},signal:AbortSignal.timeout(10000),body:JSON.stringify({idle_minutes:Number(q('#powerIdle').value),auto_start:q('#powerAutoStart').checked,startup_minutes:Number(q('#powerStartup').value),max_runtime_minutes:Number(q('#powerMax').value)})});
      const data = await r.json(); if (!r.ok) throw new Error(window.KomaRuntimeStatus.errorMessage(data.detail || data.error) || '保存失败');
      dirty = false; render(data); q('#powerPolicyMessage').textContent = '已保存，关闭网页后仍然生效';
    } catch(e) { q('#powerPolicyMessage').textContent = e.message; }
    finally { button.disabled = false; }
  };
  refresh(); setInterval(refresh, 5000);
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', initialize, {once:true});
  else initialize();
})();
