/* Workflow persistence, runtime confirmation and shared GPU dependency downloads. */
(() => {
  'use strict';
  if (typeof WF === 'undefined' || !document.querySelector('#wfDepActions')) return;
  const actions = document.querySelector('#wfDepActions');
  const button = document.createElement('button');
  button.type = 'button'; button.className = 'btn btn-primary'; button.id = 'wfInstall';
  button.textContent = '自动补齐依赖'; actions.prepend(button);
  const credentials = document.createElement('details');
  credentials.id = 'wfCredentials'; credentials.style.marginTop = '10px';
  credentials.innerHTML = `<summary class="hint">下载访问权限（私有 / 需授权的文件）</summary>
    <label class="lbl" for="wfHfToken">Hugging Face 访问令牌</label><input class="field" id="wfHfToken" type="password" autocomplete="off" placeholder="hf_…" />
    <label class="lbl" for="wfCivitaiToken">Civitai API 令牌</label><input class="field" id="wfCivitaiToken" type="password" autocomplete="off" />
    <label class="lbl" for="wfGithubToken">GitHub 访问令牌（私有节点仓库）</label><input class="field" id="wfGithubToken" type="password" autocomplete="off" />
    <p class="hint">令牌保存在当前部署的私有配置中，供当前 GPU 下载使用；工作流导出不包含令牌。提供模型文件直链或节点仓库链接后，点击自动补齐依赖。</p>`;
  actions.after(credentials);
  const status = document.createElement('p'); status.className = 'hint'; status.id = 'wfPersistence';
  document.querySelector('#wfActive').closest('.card-h').after(status);
  const progress = document.createElement('div'); progress.className = 'vres info'; progress.hidden = true;
  progress.id = 'wfInstallStatus'; progress.setAttribute('role','status'); progress.setAttribute('aria-live','polite');
  credentials.after(progress);
  const credentialFields = [['huggingface','wfHfToken'],['civitai','wfCivitaiToken'],['github','wfGithubToken']];
  async function savePendingCredentials() {
    const values = {};
    for (const [key,id] of credentialFields) {
      const value = document.getElementById(id).value.trim(); if (value) values[key] = value;
    }
    if (!Object.keys(values).length) return false;
    const response = await api('api/workflows/credentials', {method:'PUT',headers:{'content-type':'application/json'},body:JSON.stringify(values)});
    if (!response.ok || response.j.error) throw new Error(errText(response.j.error) || '下载访问权限未保存');
    for (const [,id] of credentialFields) document.getElementById(id).value = '';
    return true;
  }
  if (WF.offlineSelection) {
    const save = document.createElement('button'); save.type='button'; save.className='btn'; save.textContent='保存下载访问权限';
    credentials.append(save);
    save.onclick = () => wfAction(async () => {
      toast(await savePendingCredentials() ? '下载访问权限已加密保存，开机时可自动下载' : '请先填写需要的下载访问令牌');
    });
  }
  let running = false, checking = null, timer = null, desiredName = null, lastRevision = null;
  const stateNames = {queued:'等待当前生图完成',installing:'正在安装依赖',restarting:'正在重新加载节点',ready:'依赖检查通过',needs_input:'部分依赖需要提供文件直链或节点仓库',error:'依赖安装失败',interrupted:'依赖安装已中断',offline:'当前 GPU 未启动'};
  const itemNames = {needs_source:'需要来源链接',installing:'安装中',installed:'节点已安装',downloading:'下载中',downloaded:'下载完成',cached:'已存在',reused:'已复用现有同名模型'};
  function showJob(job) {
    if (!job || job.state === 'idle') return;
    progress.hidden = false; progress.replaceChildren();
    const title = document.createElement('strong'); title.textContent = stateNames[job.state] || job.state;
    progress.append(title);
    if (job.error) { const p = document.createElement('p'); p.textContent = job.error; progress.append(p); }
    for (const item of job.items || []) {
      const p = document.createElement('p');
      let bytes = '';
      if (item.bytes) bytes = ' · ' + (item.bytes / 1048576).toFixed(1) + ' MB' + (item.total_bytes ? ' / ' + (item.total_bytes / 1048576).toFixed(1) + ' MB' : '');
      p.textContent = item.name + '：' + (itemNames[item.state] || item.state) + bytes;
      progress.append(p);
    }
    running = ['queued','installing','restarting'].includes(job.state);
    button.disabled = running || !WF.online || !WF.reportName;
  }
  async function pollJob() {
    try {
      const r = await api('api/workflows/install');
      if (!r.ok || r.j.error) throw new Error(errText(r.j.error) || '无法读取安装状态');
      showJob(r.j);
      if (running) { timer = setTimeout(pollJob,2000); return; }
      if (r.j.report && desiredName) wfReport(desiredName,r.j.report);
      if (r.j.state === 'ready' && desiredName) {
        const name = desiredName; desiredName = null;
        await wfAction(() => wfUseName(name));
      } else { desiredName = null; await wfRefresh(); }
    } catch(e) { running = false; button.disabled = !WF.online || !WF.reportName; progress.hidden = false; progress.textContent = errText(e); }
  }
  const originalReport = wfReport;
  wfReport = function(name, report) {
    originalReport(name,report);
    button.disabled = running || !WF.online || !name;
    button.textContent = report.ok ? '重新检查下载依赖' : '自动补齐依赖';
    const missing = (report.missing_nodes || []).length + (report.missing_models || []).length;
    if (missing) document.querySelector('#sumWf').textContent = name + ' · 缺少 ' + missing + ' 项依赖';
  };
  wfRefresh = async function() {
    try {
      const r = await api('api/workflows');
      if (!r.ok || r.j.error) throw new Error(errText(r.j.error) || '读不到工作流库');
      WF.avail = true; WF.online = !!r.j.online; WF.active = r.j.active || null; WF.names = r.j.names || [];
      wfRenderState();
      const state = r.j.sync_state;
      const label = {offline:'已保存，待开机恢复',pending:'已保存，等待确认运行状态',blocked:'已保存，依赖未就绪',active:'已保存，GPU 已确认生效',builtin:'GPU 正在使用内置流程'}[state] || '工作流已持久保存';
      status.textContent = '当前部署保存 ' + WF.names.length + ' 个工作流 · ' + label;
      document.querySelector('#wfActive').textContent = (WF.active || '内置流程') + ' · ' + label;
      document.querySelector('#wfList').querySelectorAll('.wf-item.on .tag').forEach(tag => {tag.textContent = r.j.runtime_verified ? '已生效' : '待恢复';});
      if (r.j.sync_error) vres(document.querySelector('#wfCheckOut'),'warn','恢复未完成：' + esc(r.j.sync_error));
      button.disabled = running || !WF.online || !WF.reportName;
      const name = WF.active || WF.names[0];
      const revision = (r.j.workflow_hash || '') + '|' + (WF.online ? 'on' : 'off') + '|' + name;
      if (name && !checking && revision !== lastRevision && !WF.busy) {
        checking = name; lastRevision = revision;
        try { await wfCheckName(name); } finally { checking = null; }
      }
      if (WF.online && !running && name) {
        const job = await api('api/workflows/install');
        if (job.ok && job.j.workflow_hash === WF.report?.workflow_hash && ['queued','installing','restarting'].includes(job.j.state)) {
          showJob(job.j); clearTimeout(timer); timer = setTimeout(pollJob,2000);
        }
      }
    } catch(e) { WF.avail = false; WF.online = false; wfRenderState(errText(e)); status.textContent = errText(e); }
  };
  button.onclick = () => wfAction(async () => {
    if (!WF.reportName || !WF.online) return;
    // Persist current URL edits so the server can restore them on either GPU.
    const current = await api('api/workflows/export/' + encodeURIComponent(WF.reportName));
    if (!current.ok || current.j.error) throw new Error(errText(current.j.error));
    const sources = current.j.sources || {models:{},nodes:{}};
    sources.models ||= {}; sources.nodes ||= {};
    document.querySelectorAll('#wfDependencies [data-source]').forEach(input => {
      const d = WF.report.dependencies[Number(input.dataset.source)], key = d.folder + '/' + d.filename;
      delete sources.models[d.filename]; delete sources.models[key]; if (input.value.trim()) sources.models[key] = input.value.trim();
    });
    document.querySelectorAll('#wfDependencies [data-node-source]').forEach(input => {delete sources.nodes[input.dataset.nodeSource]; if(input.value.trim()) sources.nodes[input.dataset.nodeSource] = input.value.trim();});
    const saved = await postJson('api/workflows/sources',{name:WF.reportName,sources});
    if (!saved.ok || saved.j.error) throw new Error(errText(saved.j.error));
    const access = {};
    for (const [key,id] of [['huggingface','wfHfToken'],['civitai','wfCivitaiToken'],['github','wfGithubToken']]) {
      const input = document.getElementById(id); if (input.value.trim()) access[key] = input.value.trim(); input.value = '';
    }
    const r = await postJson('api/workflows/install',{name:WF.reportName,credentials:access});
    if (!r.ok || r.j.error) throw new Error(errText(r.j.error));
    desiredName = WF.reportName; showJob(r.j); clearTimeout(timer); timer = setTimeout(pollJob,1000);
  });
  const originalUse = wfUseName;
  wfUseName = async function(name) {
    if (WF.offlineSelection) await savePendingCredentials();
    await originalUse(name);
    // A use request can automatically initiate known dependency downloads.
    const r = await api('api/workflows/install');
    if (r.ok && r.j.workflow_hash === WF.report?.workflow_hash && ['queued','installing','restarting'].includes(r.j.state)) {
      desiredName = name; showJob(r.j); clearTimeout(timer); timer = setTimeout(pollJob,1000);
    }
  };
  setTimeout(wfRefresh,100);
})();
