(() => {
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
      <p>总时长保护到点会停止任务。服务器与 notebook 独立检查，失联超过 2 分钟也会退出；以 Kaggle 结束状态确认停止。</p>
      <div class="power-policy-actions"><button type="submit">保存设置</button><span id="powerPolicyMessage" role="status" aria-live="polite"></span></div>
      <div id="powerStartupMetrics"></div>
    </form>`;
  anchor.after(box);
  const q = s => box.querySelector(s);
  let dirty = false, pending = false, settings;
  const render = data => {
    if (data.runtime_provider === 'colab' && !data.runtime_managed) {
      box.hidden = true;
      window.MossPowerPolicy = {auto_start:false,idle_minutes:0};
      return;
    }
    settings = data.settings;
    if(data.runtime_provider === 'colab') box.querySelectorAll('p')[1].textContent = '总时长保护到点会释放 Colab 运行时；以 Colab 分配列表确认 GPU 停止。';
    window.MossPowerPolicy = settings;
    if (!dirty) {
      q('#powerAutoStart').checked = settings.auto_start;
      q('#powerIdle').value = settings.idle_minutes;
      q('#powerStartup').value = settings.startup_minutes;
      q('#powerMax').value = settings.max_runtime_minutes;
    }
    const info = data.activity;
    let label = data.phase === 'off' ? '已关机' : data.phase === 'stopping' ? '等待平台确认停止' : '等待引擎状态';
    if (info?.pending > 0) label = `${info.pending} 项任务 · 暂停空闲计时`;
    else if (info?.ready) label = settings.idle_minutes ? `空闲关机剩余 ${Math.max(0, Math.ceil((settings.idle_minutes * 60 - info.idle_seconds) / 60))} 分钟` : '空闲关机已关闭';
    q('#powerPolicyBadge').textContent = label;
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
      const data = await r.json(); if (!r.ok) throw new Error(data.detail || data.error || '保存失败');
      dirty = false; render(data); q('#powerPolicyMessage').textContent = '已保存，关闭网页后仍然生效';
    } catch(e) { q('#powerPolicyMessage').textContent = e.message; }
    finally { button.disabled = false; }
  };
  refresh(); setInterval(refresh, 5000);
})();
