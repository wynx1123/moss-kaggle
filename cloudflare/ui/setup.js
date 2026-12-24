(() => {
  'use strict';
  const q = id => document.getElementById(id);
  if (!q('setupForm')) return;
  const pending = {};
  let activeFlowId = '';
  let lastExportedCreds = null;

  function triggerDownload(filename, jsonText) {
    const blob = new Blob([jsonText], { type: 'application/json;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function renderProviderState(info) {
    for (const provider of ['colab', 'kaggle']) {
      q(provider + 'State').textContent = info.providers[provider].configured ? '已配置' : '尚未配置';
      q(provider + 'State').classList.toggle('ready', info.providers[provider].configured);
    }
    const hasClient = Boolean(info.providers?.colab?.oauth_client_available);
    if (q('colabOAuthClientState')) {
      q('colabOAuthClientState').textContent = hasClient ? 'Client 已就绪' : '需填入 Client JSON';
      q('colabOAuthClientState').classList.toggle('ready', hasClient);
    }
    if (q('colabClientDetails') && !hasClient) {
      q('colabClientDetails').open = true;
    }
    renderColabAccounts(info.providers?.colab?.accounts || []);
  }

  function render(info) {
    renderProviderState(info);
    if (q('colabAccelerator')) q('colabAccelerator').value = info.providers?.colab?.accelerator || 'T4';
    if (q('colabMinVram')) q('colabMinVram').value = String(info.providers?.colab?.min_vram_gb || 0);
    if (q('colabHighRam')) q('colabHighRam').checked = Boolean(info.providers?.colab?.high_ram);
    if (q('colabAutoQueue')) q('colabAutoQueue').checked = Boolean(info.providers?.colab?.auto_queue);
    if (q('colabDualPort')) q('colabDualPort').checked = Boolean(info.providers?.colab?.dual_port);
    q('kaggleKernel').value = info.providers.kaggle.kernel || '';
    q('modelDataset').value = info.model_dataset === 'huggingface' ? '' : info.model_dataset;
    q('workflowModels').checked = info.model_dataset === '';
    q('modelDataset').disabled = q('workflowModels').checked;
    const ready = Object.values(info.storage).every(Boolean);
    q('storageState').textContent = ready ? '图片、图库和设置存储已就绪。GPU 关机后，已保存的作品仍可查看。' : '图片或设置存储未完成，请重新运行部署向导。';
  }

  function renderColabAccounts(accounts) {
    const box = q('colabAccountsBox');
    const list = q('colabAccountsList');
    if (!box || !list) return;
    if (!Array.isArray(accounts) || !accounts.length) {
      box.hidden = true;
      list.textContent = '';
      return;
    }
    box.hidden = false;
    if (q('colabAccountsCount')) q('colabAccountsCount').textContent = `${accounts.length} 个`;
    list.textContent = '';
    for (const acc of accounts) {
      const row = document.createElement('div');
      row.className = 'setup-btn-row';
      row.style.justifyContent = 'space-between';
      row.style.padding = '6px 0';
      const title = document.createElement('span');
      title.textContent = (acc.label || 'Colab 账号') + (acc.email ? ` (${acc.email})` : '') + (acc.active ? ' · 当前使用' : '');
      row.appendChild(title);
      const actions = document.createElement('div');
      actions.className = 'setup-btn-row';
      if (!acc.active) {
        const sw = document.createElement('button');
        sw.type = 'button';
        sw.className = 'setup-btn-secondary';
        sw.textContent = '切换使用';
        sw.addEventListener('click', async () => {
          sw.disabled = true;
          try {
            const r = await fetch(`api/colab-accounts/${encodeURIComponent(acc.id)}/activate`, { method: 'POST' });
            const d = await r.json();
            if (!r.ok) throw new Error(d.error || '切换失败');
            if (d.providers) renderProviderState(d);
          } catch (err) { q('colabOAuthMessage').textContent = err.message; }
          finally { sw.disabled = false; }
        });
        actions.appendChild(sw);
      }
      const del = document.createElement('button');
      del.type = 'button';
      del.className = 'setup-btn-secondary';
      del.textContent = '删除';
      del.addEventListener('click', async () => {
        del.disabled = true;
        try {
          const r = await fetch(`api/colab-accounts/${encodeURIComponent(acc.id)}`, { method: 'DELETE' });
          const d = await r.json();
          if (!r.ok) throw new Error(d.error || '删除失败');
          if (d.providers) renderProviderState(d);
        } catch (err) { q('colabOAuthMessage').textContent = err.message; }
        finally { del.disabled = false; }
      });
      actions.appendChild(del);
      row.appendChild(actions);
      list.appendChild(row);
    }
  }

  async function readFile(provider) {
    const file = q(provider + 'File').files[0];
    delete pending[provider];
    if (!file) { q(provider + 'FileStatus').textContent = '尚未选择文件'; return; }
    try {
      if (file.size > 16384) throw new Error('凭据文件过大，请选择原始 JSON 文件');
      const value = JSON.parse(await file.text());
      if (provider === 'colab' && (value.type !== 'authorized_user' || !value.refresh_token || !value.client_id || !value.client_secret)) throw new Error('需要含 refresh_token 的 Google authorized_user 凭据');
      if (provider === 'kaggle' && (!value.username || !value.key)) throw new Error('需要含 username 和 key 的 kaggle.json');
      pending[provider] = value;
      q(provider + 'FileStatus').textContent = file.name + ' · 待保存';
      if (provider === 'kaggle' && !q('kaggleKernel').value) q('kaggleKernel').value = value.username + '/koma-cloudflare';
    } catch (error) { q(provider + 'FileStatus').textContent = error instanceof SyntaxError ? '文件不是有效 JSON' : error.message; q(provider + 'File').value = ''; }
  }

  for (const provider of ['colab', 'kaggle']) q(provider + 'File').addEventListener('change', () => readFile(provider));
  q('workflowModels').addEventListener('change', () => { q('modelDataset').disabled = q('workflowModels').checked; });

  // Enter in an account action must not submit the deployment settings.
  for (const [field, action] of [
    ['colabOAuthCode', 'colabOAuthExchange'],
    ['colabOAuthLabel', 'colabOAuthExchange'],
    ['colabExportPassword', 'colabExportBtn'],
  ]) {
    q(field)?.addEventListener('keydown', event => {
      if (event.key !== 'Enter' || event.isComposing) return;
      event.preventDefault();
      q(action).click();
    });
  }

  if (q('colabOAuthStart')) {
    q('colabOAuthStart').addEventListener('click', async () => {
      const btn = q('colabOAuthStart');
      btn.disabled = true;
      q('colabOAuthMessage').textContent = '正在生成 PKCE 授权链接…';
      try {
        const payload = {};
        const rawClient = q('colabClientJson')?.value?.trim();
        if (rawClient) {
          payload.client_config = rawClient;
          payload.save_client = Boolean(q('colabSaveClient')?.checked);
        }
        const response = await fetch('api/colab-oauth/start', {
          method: 'POST',
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify(payload),
          signal: AbortSignal.timeout(15000),
        });
        if (response.status === 401) { location.assign(new URL('login', document.baseURI)); return; }
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || '生成授权链接失败');
        activeFlowId = data.flow_id;
        q('colabOAuthLink').href = data.auth_url;
        q('colabOAuthLink').hidden = false;
        q('colabOAuthStep2').hidden = false;
        q('colabOAuthDownload').hidden = true;
        lastExportedCreds = null;
        q('colabOAuthMessage').textContent = '授权链接已就绪（10 分钟内有效）。请打开链接完成 Google 登录，再将授权码粘贴到下方。';
      } catch (error) {
        q('colabOAuthMessage').textContent = error.message;
      } finally {
        btn.disabled = false;
      }
    });
  }

  if (q('colabOAuthExchange')) {
    q('colabOAuthExchange').addEventListener('click', async () => {
      const btn = q('colabOAuthExchange');
      const code = q('colabOAuthCode')?.value?.trim() || '';
      if (!activeFlowId) { q('colabOAuthMessage').textContent = '请先生成 Google 授权链接'; return; }
      if (!code) { q('colabOAuthMessage').textContent = '请先粘贴 Google 页面显示的授权码'; return; }
      btn.disabled = true;
      q('colabOAuthMessage').textContent = '正在向 Google 换取可刷新凭据并加密保存…';
      try {
        const response = await fetch('api/colab-oauth/exchange', {
          method: 'POST',
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify({
            flow_id: activeFlowId,
            code,
            label: q('colabOAuthLabel')?.value?.trim() || undefined,
            save: true,
            return_credentials: true,
          }),
          signal: AbortSignal.timeout(25000),
        });
        if (response.status === 401) { location.assign(new URL('login', document.baseURI)); return; }
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || '授权码换取失败');
        activeFlowId = '';
        q('colabOAuthCode').value = '';
        if (q('colabOAuthLabel')) q('colabOAuthLabel').value = '';
        if (data.providers) renderProviderState(data);
        if (data.credentials) {
          lastExportedCreds = data.credentials;
          q('colabOAuthDownload').hidden = false;
        }
        q('colabOAuthMessage').textContent = 'Colab 授权完成并已加密保存！如需同步给 VPS / Docker，可直接点击「下载便携 colab-credentials.json」。';
      } catch (error) {
        q('colabOAuthMessage').textContent = error.message;
      } finally {
        btn.disabled = false;
      }
    });
  }

  if (q('colabOAuthDownload')) {
    q('colabOAuthDownload').addEventListener('click', () => {
      if (!lastExportedCreds) return;
      triggerDownload('colab-credentials.json', JSON.stringify(lastExportedCreds, null, 2));
      q('colabOAuthMessage').textContent = '已下载便携 colab-credentials.json，请妥善保管勿上传至公开仓库。';
    });
  }

  if (q('colabExportBtn')) {
    q('colabExportBtn').addEventListener('click', async () => {
      const btn = q('colabExportBtn');
      const password = q('colabExportPassword')?.value || '';
      if (!password) { q('colabExportMessage').textContent = '请先输入面板登录密码以复验身份'; return; }
      btn.disabled = true;
      q('colabExportMessage').textContent = '正在校验密码并准备导出…';
      try {
        const response = await fetch('api/colab-oauth/export', {
          method: 'POST',
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify({ password }),
          signal: AbortSignal.timeout(15000),
        });
        if (response.status === 401) { location.assign(new URL('login', document.baseURI)); return; }
        const text = await response.text();
        if (!response.ok) {
          let errMsg = '导出失败';
          try { errMsg = JSON.parse(text).error || errMsg; } catch {}
          throw new Error(errMsg);
        }
        q('colabExportPassword').value = '';
        triggerDownload('colab-credentials.json', text);
        q('colabExportMessage').textContent = '密码验证通过，已下载便携 colab-credentials.json。';
      } catch (error) {
        q('colabExportMessage').textContent = error.message;
      } finally {
        btn.disabled = false;
      }
    });
  }

  q('setupForm').addEventListener('submit', async event => {
    event.preventDefault(); q('saveSetup').disabled = true; q('setupMessage').textContent = '正在保存…';
    try {
      const values = {
        KOMA_MODEL_DATASET: q('workflowModels').checked ? '' : q('modelDataset').value.trim() || 'huggingface',
        KOMA_COLAB_ACCELERATOR: q('colabAccelerator')?.value || 'T4',
        KOMA_COLAB_MIN_VRAM_GB: Number(q('colabMinVram')?.value || 0),
        KOMA_COLAB_HIGH_RAM: Boolean(q('colabHighRam')?.checked),
        KOMA_COLAB_AUTO_QUEUE: Boolean(q('colabAutoQueue')?.checked),
        KOMA_DUAL_PORT: Boolean(q('colabDualPort')?.checked),
      };
      if (q('kaggleKernel').value.trim()) values.KOMA_KAGGLE_KERNEL = q('kaggleKernel').value.trim();
      if (pending.colab) values.KOMA_COLAB_OAUTH = pending.colab;
      if (pending.kaggle) values.KOMA_KAGGLE_CREDENTIALS = pending.kaggle;
      const response = await fetch('api/setup', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(values), signal: AbortSignal.timeout(15000) });
      if (response.status === 401) { location.assign(new URL('login', document.baseURI)); return; }
      const info = await response.json(); if (!response.ok) throw new Error(info.error || '配置尚未保存，请重试');
      render(info);
      for (const provider of ['colab', 'kaggle']) if (pending[provider]) { delete pending[provider]; q(provider + 'File').value = ''; q(provider + 'FileStatus').textContent = '已保存，凭据不会在页面回显'; }
      q('setupMessage').textContent = '配置已保存，可以返回工作台开机。';
    } catch (error) { q('setupMessage').textContent = error.name === 'TimeoutError' ? '等待保存结果超时，请刷新检查配置状态' : error.message; }
    finally { q('saveSetup').disabled = false; }
  });
  fetch('api/setup', { cache: 'no-store' }).then(async response => { if (response.status === 401) { location.assign(new URL('login', document.baseURI)); return; } const info = await response.json(); if (!response.ok) throw new Error(info.error || '配置读取失败'); render(info); }).catch(error => { q('storageState').textContent = error.message; });
})();
