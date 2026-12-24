import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { chromium, expect } from '@playwright/test';
import { build } from 'vite';
import { createDemoFetch, createDemoState } from '../src/demoMock.js';

// All requests are intercepted. No credentials, cloud instances or disk build output are needed.
const root = fileURLToPath(new URL('../', import.meta.url));
const bundle = await build({ root, logLevel: 'error', build: { write: false } });
const assets = new Map(bundle.output.map(asset => ['/' + asset.fileName, asset.code || asset.source]));
const first = { name: 'AMD 测试', provider: 'amd', instance_type: 'gpu', url: 'https://first.example',
  api_key: 'test-only-first-key', vram_gb: 48, capabilities: ['image', 'video'] };
const next = { ...first, url: 'https://next.example', api_key: 'test-only-replacement-key' };
const code = value => 'koma-node://' + Buffer.from(JSON.stringify(value)).toString('base64url');

async function exercise(browser, mobile) {
  const state = createDemoState();
  state.nodes = [];
  const demo = createDemoFetch({ state });
  const secrets = new Map();
  const errors = [];
  const checks = [];
  let online = true;
  let serial = 0;
  let revision = 0;
  const page = await browser.newPage({
    viewport: mobile ? { width: 390, height: 844 } : { width: 1440, height: 1000 },
    hasTouch: mobile, isMobile: mobile, locale: 'zh-CN', serviceWorkers: 'block',
  });
  page.setDefaultTimeout(7000);
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/*', async route => {
    const request = route.request();
    const { origin, pathname: path } = new URL(request.url());
    if (origin !== 'https://studio.test') return route.abort();
    if (path === '/') return route.fulfill({ contentType: 'text/html', body: '<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><link rel="stylesheet" href="/studio-app.css"><div id="root"></div><script type="module" src="/studio-app.js"></script>' });
    if (assets.has(path)) return route.fulfill({ contentType: path.endsWith('.js') ? 'text/javascript' : 'text/css', body: assets.get(path) });
    const json = data => route.fulfill({ json: data });
    if (path === '/api/status') return json({ phase: 'off', runtime_provider: mobile ? 'kaggle' : 'local', runtime_managed: mobile });
    if (path === '/api/studio/nodes' && request.method() === 'GET') return json({ items: state.nodes });
    if (path.startsWith('/api/studio/nodes')) {
      const [, , , , id, action] = path.split('/');
      const node = state.nodes.find(entry => entry.id === id);
      if (action === 'health') {
        const auth = [first, next].some(value => node.url === value.url && secrets.get(id) === value.api_key);
        checks.push({ id, enabled: node.enabled, auth });
        node.health = { online: auth && online, auth_status: auth ? 'verified' : 'rejected', checked_at: Date.now(), capabilities: auth && online ? node.capabilities : [] };
        node.updated_at = ++revision;
        return json({ ok: auth, item: node, health: node.health });
      }
      if (request.method() === 'DELETE') {
        state.nodes = state.nodes.filter(entry => entry.id !== id);
        secrets.delete(id);
        return json({ ok: true });
      }
      const { api_key, ...body } = request.postDataJSON();
      const item = node || { id: 'amd-' + ++serial };
      if (!node) {
        assert.equal(body.enabled, false, 'Candidate must be ineligible for scheduling');
        state.nodes.push(item);
      }
      if (api_key) secrets.set(item.id, api_key);
      Object.assign(item, body, { updated_at: ++revision });
      delete item.health;
      return json({ ok: true, item });
    }
    if (path.includes('/power') && request.method() !== 'GET') errors.push('Unexpected power command');
    const response = await demo(request.url(), { method: request.method(), body: request.postData() });
    return route.fulfill({ status: response.status, contentType: response.headers.get('content-type'), body: await response.text() });
  });

  try {
    const button = name => page.getByRole('button', { name, exact: true }).first();
    const enter = async () => {
      await button('GPU 引擎').click();
      await page.getByRole('group', { name: '选择算力平台' }).getByRole('button', { name: /AMD/ }).click();
    };
    await page.goto('https://studio.test/');
    await enter();
    const panel = page.getByRole('region', { name: 'Notebook 算力渠道' });
    const command = panel.locator('pre');
    const tasks = panel.getByRole('group', { name: '部署任务' });
    await expect(tasks.getByRole('button', { name: /对话/ })).toHaveAttribute('aria-pressed', 'true');
    await tasks.getByRole('button', { name: /生图/ }).click();
    await expect(command).toContainText('--provider amd');
    await expect(command).toContainText('--download-connections 128');
    await expect(command).toContainText('--smoke-image');
    await expect(command).not.toContainText('--tunnel');
    await expect(command).not.toContainText('--print-token');
    await panel.getByLabel(/远程接入此工作台/).check();
    await expect(command).toContainText('--tunnel');
    await expect(command).toContainText('--print-token');
    const token = panel.getByLabel('节点连接码');
    const target = panel.getByLabel('接入方式');
    const submit = async value => {
      await token.fill(code(value));
      await button('验证并接入').click();
    };
    await expect(token).toBeVisible();
    await expect(token).toHaveAttribute('type', 'password');
    await panel.locator('input[type=file]').setInputFiles({ name: 'node.json', mimeType: 'application/json', buffer: Buffer.from('private-file-must-not-appear') });
    await expect(page.getByRole('alert').filter({ hasText: '有效的' })).toBeVisible();
    await expect(page.locator('body')).not.toContainText('private-file-must-not-appear');
    await submit({ ...first, provider: 'modelscope' });
    await expect(page.getByText(/连接码与当前平台不匹配/)).toBeVisible();
    assert.equal(serial, 0);
    await submit(first);
    await expect(token).toHaveValue('');
    await expect(button('开始生图')).toBeVisible();
    await expect(button('开始生成视频')).toBeVisible();
    assert.deepEqual(checks.map(check => check.enabled), [false, true]);
    const original = state.nodes[0];
    original.name = '我的 AMD';
    original.max_concurrency = 2;
    const id = original.id;
    await submit(first);
    await expect(token).toHaveValue('');
    assert.deepEqual(state.nodes.map(node => node.id), [id]);
    await submit({ ...first, api_key: 'test-only-wrong-same-address' });
    await expect(page.getByText(/授权失败，请重新导入/)).toBeVisible();
    assert.equal(secrets.get(id), first.api_key);
    assert.equal(secrets.size, 1);
    online = false;
    await submit(next);
    await expect(page.getByText(/授权成功，服务尚未就绪/)).toBeVisible();
    assert.deepEqual(state.nodes.map(node => node.id), [id]);
    online = true;
    await target.selectOption(id);
    await submit({ ...next, api_key: 'test-only-rejected-key' });
    await expect(page.getByText(/授权失败，请重新导入/)).toBeVisible();
    assert.equal(original.url, first.url);
    assert.equal(secrets.get(id), first.api_key);
    assert.equal(secrets.size, 1);
    page.once('dialog', dialog => dialog.dismiss());
    await submit(next);
    await expect(token).toBeEnabled();
    await expect(token).toHaveValue(code(next));
    assert.equal(original.url, first.url);
    state.queue.push({ id: 'busy', createdAt: Date.now() + 60000, status: 'running', snapshot: { route_requirements: { node_id: id } } });
    page.once('dialog', dialog => dialog.accept());
    await button('验证并接入').click();
    await expect(page.getByText(/原节点可能仍有排队/)).toBeVisible();
    assert.equal(original.url, first.url);
    state.queue.length = 0;
    page.once('dialog', dialog => dialog.accept());
    await panel.locator('input[type=file]').setInputFiles({ name: 'node.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(next)) });
    await expect(token).toHaveValue('');
    assert.equal(original.url, next.url);
    assert.equal(secrets.get(id), next.api_key);
    assert.equal(original.name, '我的 AMD');
    assert.equal(original.max_concurrency, 2);
    assert.equal(secrets.size, 1);
    assert.equal(state.nodes.length, 1);
    original.enabled = false;
    await target.selectOption(id);
    page.once('dialog', dialog => dialog.accept());
    await submit(first);
    await expect(token).toHaveValue('');
    assert.equal(original.enabled, false);
    assert.equal(original.url, first.url);
    await expect(button('开始生图')).toHaveCount(0);
    await expect(button('模型下载')).toBeDisabled();
    original.enabled = true;
    original.health.checked_at = Date.now() - 60000;
    const beforeRefresh = checks.length;
    await page.reload();
    await enter();
    await expect(button('开始生图')).toBeEnabled();
    assert.ok(checks.length > beforeRefresh);
    online = false;
    await page.locator('.ms-card').filter({ hasText: '已接入节点' }).getByRole('button', { name: '刷新', exact: true }).click();
    await expect(button('开始生图')).toHaveCount(0);
    online = true;
    await button('检查健康').click();
    await expect(button('开始生图')).toBeEnabled();
    assert.ok(await panel.evaluate(el => el.scrollWidth <= el.clientWidth + 1));
    await button('开始生图').click();
    const picker = page.locator('.ms-route-picker select').first();
    await expect(picker).toHaveValue(id);
    await page.reload();
    await expect(picker).toHaveValue(id);
    await page.locator('textarea').first().fill('rainy city street');
    await button('开始生成').click();
    await expect.poll(() => state.queue.length).toBe(1);
    assert.equal(state.queue[0].snapshot.route_requirements.node_id, id);
    assert.ok(!JSON.stringify(state.queue).includes(next.api_key));
    assert.ok(!(await page.evaluate(() => JSON.stringify(localStorage))).includes(next.api_key));
    assert.deepEqual(errors, []);
    console.log('AMD connection, reconnect and queue routing passed (' + (mobile ? 'mobile' : 'desktop') + ', mocked API)');
  } finally {
    await page.close();
  }
}

const browser = await chromium.launch();
try {
  await exercise(browser, false);
  await exercise(browser, true);
} finally {
  await browser.close();
}
