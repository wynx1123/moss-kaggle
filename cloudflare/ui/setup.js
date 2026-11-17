(() => {
  'use strict';
  const q = id => document.getElementById(id);
  if (!q('setupForm')) return;
  const pending = {};
  function render(info) {
    for (const provider of ['colab', 'kaggle']) {
      q(provider + 'State').textContent = info.providers[provider].configured ? '已配置' : '尚未配置';
      q(provider + 'State').classList.toggle('ready', info.providers[provider].configured);
    }
    q('kaggleKernel').value = info.providers.kaggle.kernel || '';
    q('modelDataset').value = info.model_dataset;
    q('workflowModels').checked = info.model_dataset === '';
    q('modelDataset').disabled = q('workflowModels').checked;
    const ready = Object.values(info.storage).every(Boolean);
    q('storageState').textContent = ready ? '图片、图库和设置存储已就绪。GPU 关机后，已保存的作品仍可查看。' : '图片或设置存储未完成，请重新运行部署向导。';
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
      if (provider === 'kaggle' && !q('kaggleKernel').value) q('kaggleKernel').value = value.username + '/moss-cloudflare';
    } catch (error) { q(provider + 'FileStatus').textContent = error instanceof SyntaxError ? '文件不是有效 JSON' : error.message; q(provider + 'File').value = ''; }
  }
  for (const provider of ['colab', 'kaggle']) q(provider + 'File').addEventListener('change', () => readFile(provider));
  q('workflowModels').addEventListener('change', () => { q('modelDataset').disabled = q('workflowModels').checked; });
  q('setupForm').addEventListener('submit', async event => {
    event.preventDefault(); q('saveSetup').disabled = true; q('setupMessage').textContent = '正在保存…';
    try {
      const values = { MOSS_MODEL_DATASET: q('workflowModels').checked ? '' : q('modelDataset').value.trim() };
      if (!q('workflowModels').checked && !values.MOSS_MODEL_DATASET) throw new Error('请填写模型数据集，或选择只下载当前工作流依赖');
      if (q('kaggleKernel').value.trim()) values.MOSS_KAGGLE_KERNEL = q('kaggleKernel').value.trim();
      if (pending.colab) values.MOSS_COLAB_OAUTH = pending.colab;
      if (pending.kaggle) values.MOSS_KAGGLE_CREDENTIALS = pending.kaggle;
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
