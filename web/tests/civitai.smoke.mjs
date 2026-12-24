import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { chromium, expect } from '@playwright/test';
import { build } from 'vite';
import { createDemoFetch, createDemoState } from '../src/demoMock.js';

const root = fileURLToPath(new URL('../', import.meta.url));
const bundle = await build({ root, logLevel: 'error', build: { write: false } });
const assets = new Map(bundle.output.map(asset => [`/${asset.fileName}`, asset.code || asset.source]));
const file = {
  name: 'MOSS_35mm_film_style_v2_000000552.safetensors', fileId: 3349094, size: 145157248,
  sha256: 'df4be87eaf369e8d10ff734e60bf2a86321f237c6efd947e1ff9a103dd0bf6fe',
};
const film = {
  name: 'MOSS 35mm', version: 'v1', creator: 'Alice', baseModel: 'MOSS Image', tags: ['film'],
  trainedWords: ['film grain'], files: [file], modelId: 3035672, versionId: 3449403,
};
const incompatible = { ...film, modelId: 123, versionId: 123, baseModel: 'SDXL 1.0', name: 'XL film' };
const markerName = 'marker_512_amd.json';
const markerWorkflow = JSON.parse(readFileSync(new URL('../../workflows/marker_512_amd.json', import.meta.url), 'utf8'));

async function exercise(browser, mobile, cached = false) {
  const state = createDemoState();
  const node = mobile ? 'demo-node' : 'primary';
  const workflow = mobile ? state.workflows.names[0] : null;
  const alternative = cached ? markerName : mobile ? null : state.workflows.names[0];
  state.workflows.active = workflow;
  const demo = createDemoFetch({ state });
  const page = await browser.newPage({
    viewport: mobile ? { width: 390, height: 844 } : { width: 1440, height: 1000 },
    isMobile: mobile, hasTouch: mobile, locale: 'zh-CN', serviceWorkers: 'block',
  });
  page.setDefaultTimeout(6000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const checked = [];
  const queries = [];
  const installed = [];
  const saves = [];
  const base = { instance: 'gpu-1', base_name: cached || mobile ? markerWorkflow[1].inputs.unet_name : 'moss_image_base.safetensors', workflow_hash: workflow ? '123abc' : '' };
  const name = cached ? 'styles/胶片.safetensors' : `civ_${film.versionId}_${file.fileId}_${file.sha256.slice(0, 12)}.safetensors`;
  let available = cached;
  let cancelled = false;
  await page.route('**/*', async route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    if (url.origin !== 'https://studio.test') return route.abort();
    if (path === '/') return route.fulfill({ contentType: 'text/html', body: '<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><link rel="stylesheet" href="/studio-app.css"><div id="root"></div><script type="module" src="/studio-app.js"></script>' });
    if (assets.has(path)) return route.fulfill({ contentType: path.endsWith('.js') ? 'text/javascript' : 'text/css', body: assets.get(path) });
    const json = data => route.fulfill({ json: data });
    if (path === '/api/workflows' && request.method() === 'POST') {
      const body = request.postDataJSON();
      saves.push(body);
      if (saves.length === 1) return route.fulfill({ status: 409, json: { error: '同名工作流已存在' } });
      state.workflows.names.push(body.name);
      return json({ ok: true, name: body.name, active: state.workflows.active });
    }
    if (path === '/api/studio/loras/library') return json({ items: [], configured: false });
    if (path.endsWith(`/library/${film.versionId}`)) return json({ item: film });
    if (path === '/api/studio/loras/check') {
      const body = request.postDataJSON();
      checked.push(body);
      const ready = [null, state.workflows.names[0]].includes(body.wf) || (body.wf === markerName && state.workflows.names.includes(markerName));
      return json({ ...base, workflow_hash: body.wf ? '123abc' : '', workflow_ready: ready, workflow_reason: ready ? '' : '缺少依赖', can_append: true, can_clip: true, active_loras: [], free_bytes: 2 ** 33,
        items: body.files.map(entry => ({ sha256: entry.sha256, available, lora_name: available ? name : '' })) });
    }
    if (path === '/api/studio/loras/search') {
      queries.push(Object.fromEntries(url.searchParams));
      return json({ items: [incompatible, film], nextCursor: '' });
    }
    if (path === '/api/studio/loras/install') {
      installed.push(request.postDataJSON());
      cancelled = false;
      return json({ task: { id: 'fetch-film' } });
    }
    if (path === '/api/studio/cache/downloads/fetch-film/cancel') {
      cancelled = request.postDataJSON().node_id === node;
      return json({ ok: true });
    }
    if (path === '/api/studio/cache/downloads' && url.searchParams.get('node_id') === node) {
      if (!installed.length) return json({ items: [] });
      available = !cancelled && installed.length === 2;
      return json({ items: [{ id: 'fetch-film', status: cancelled ? 'cancelled' : available ? 'done' : 'downloading', sha256: file.sha256 }] });
    }
    const response = await demo(request.url(), { method: request.method(), body: request.postData() });
    return route.fulfill({ status: response.status, contentType: response.headers.get('content-type'), body: await response.text() });
  });
  try {
    await page.goto('https://studio.test/');
    const prompt = page.locator('textarea').first();
    await prompt.fill('雨夜，胶片');
    if (mobile) await page.locator('.ms-route-picker select').first().selectOption(node);
    const button = name => page.getByRole('button', { name, exact: true }).first();
    await button('找 LoRA').click();
    const drawer = page.getByRole('dialog');
    await expect(drawer.getByText('匹配「胶片」')).toBeVisible();
    const addMarker = button('添加 512 测试工作流');
    await expect(addMarker).toHaveCount(cached || mobile ? 1 : 0);
    await expect(drawer.locator('article')).toHaveCount(1);
    await button('收藏版本').click();
    await expect(button('取消收藏')).toBeVisible();
    await button('film grain').click();
    await expect(prompt).toHaveValue(/film grain/);
    await button('撤销插入').click();
    await expect(prompt).toHaveValue('雨夜，胶片');
    const search = drawer.getByRole('searchbox', { name: '搜索 LoRA' });
    await search.fill('胶片');
    await search.press('Enter');
    const wrong = drawer.locator('article').filter({ hasText: 'XL film' });
    await expect(wrong.getByRole('button', { name: /加入/ })).toBeDisabled();
    await expect(wrong.getByRole('combobox', { name: '下载来源' })).toHaveCount(0);
    assert.ok(queries.some(query => query.query === '35mm' && query.baseModels === 'MOSS Image'));
    assert.ok(queries.every(query => !JSON.stringify(query).includes('雨夜')));
    expect(await drawer.evaluate(element => element.scrollWidth - element.clientWidth)).toBeLessThanOrEqual(1);
    const card = drawer.locator('article').filter({ hasText: film.name });
    const source = card.getByRole('combobox', { name: '下载来源' });
    if (!cached) {
      await expect(source).toHaveValue('civitai');
      await expect(source.locator('option')).toHaveText(['Civitai 官方', 'HF Mirror 公开归档 · 同 SHA256']);
      await card.getByRole('button', { name: '下载并加入' }).click();
      await expect(source).toBeDisabled();
      await button('取消下载').click();
      await expect(drawer.getByText('已取消下载')).toBeVisible();
      await expect(button('查看槽位')).toHaveCount(0);
      await expect(source).toHaveValue('civitai');
      await source.selectOption('hf-mirror');
      await expect(source).toHaveValue('hf-mirror');
      for (const region of [card, drawer.locator('.civ-results')]) {
        expect(await region.evaluate(element => element.scrollWidth - element.clientWidth)).toBeLessThanOrEqual(1);
      }
      await card.getByRole('button', { name: '下载并加入' }).click();
    } else {
      await expect(source).toHaveCount(0);
      await card.getByRole('button', { name: '加入', exact: true }).click();
    }
    await expect(button('查看槽位')).toBeVisible();
    await expect(source).toHaveCount(0);
    await button('查看槽位').click();
    await expect(page.getByLabel('已核验文件')).toHaveValue(name);
    const request = { node_id: node, wf: workflow, steps: 8, versionId: film.versionId, fileId: file.fileId, sha256: file.sha256, ...base };
    assert.deepEqual(installed, cached ? [] : [request, { ...request, source: 'hf-mirror' }]);
    await page.getByLabel('MODEL', { exact: true }).fill('-0.5');
    await page.getByLabel('CLIP', { exact: true }).fill('0.3');
    base.instance = 'gpu-2';
    await button('开始生成').click();
    await expect(page.getByText(/LoRA 核验失败.*重启/)).toBeVisible();
    assert.equal(state.queue.length, 0);
    base.instance = 'gpu-1';
    await button('开始生成').click();
    await expect.poll(() => state.queue.length).toBe(1);
    const snapshot = state.queue[0].snapshot;
    assert.deepEqual(snapshot.route_requirements, { node_id: node, mode: 'image' });
    assert.equal(snapshot.wf, workflow);
    assert.deepEqual(snapshot.loras, [{ enabled: true, lora_name: name, strength_model: -0.5, strength_clip: 0.3 }]);
    assert.deepEqual(snapshot.lora_context, { ...base, files: [{ versionId: film.versionId, fileId: file.fileId, lora_name: name, sha256: file.sha256 }] });
    assert.ok(checked.every(body => body.node_id === node && body.wf === workflow));
    await button('找 LoRA').click();
    await button('浏览 Civitai').click();
    await card.getByRole('button', { name: '适配工作流' }).click();
    await expect(drawer.getByText('缺少依赖')).toHaveCount(2);
    await expect(drawer.getByRole('button', { name: '切换并加入' })).toHaveCount(1);
    if (cached) {
      await addMarker.click();
      await expect(drawer.getByText('同名工作流已存在')).toBeVisible();
      await expect(drawer.getByText(markerName)).toHaveCount(0);
      assert.equal(checked.some(body => body.wf === markerName), false);
      await addMarker.click();
      await expect(addMarker).toHaveCount(0);
      const expected = { name: markerName, workflow: markerWorkflow, overwrite: false, auto_install: false };
      assert.deepEqual(saves, [expected, expected]);
      const row = drawer.locator('.civ-workflows .civ-between').filter({ hasText: markerName });
      await expect(row).toContainText('依赖已就绪');
      assert.ok(checked.some(body => body.wf === markerName && body.node_id === node && body.files[0].sha256 === file.sha256));
      assert.equal(state.workflows.active, workflow);
      await expect(prompt).toHaveValue('雨夜，胶片');
      await expect(page.getByLabel('MODEL', { exact: true })).toHaveValue('-0.5');
      await expect(page.getByLabel('CLIP', { exact: true })).toHaveValue('0.3');
      await row.getByRole('button', { name: '切换并加入' }).click();
    } else {
      await button('切换并加入').click();
    }
    await expect(drawer).toHaveCount(0);
    await page.getByRole('button', { name: /开始生成|追加到生成队列/ }).first().click();
    await expect.poll(() => state.queue.length).toBe(2);
    const second = state.queue[0].snapshot;
    assert.equal(second.wf, alternative);
    assert.equal(second.lora_context.workflow_hash, alternative ? '123abc' : '');
    assert.equal(second.route_requirements.node_id, node);
    assert.equal(second.loras[0].strength_model, 0.8);
    assert.equal(state.workflows.active, workflow);

    await button('分镜解析').click();
    await button('填入示例').click();
    const modal = page.locator('.ms-modal');
    const submit = modal.getByRole('button', { name: /一键入队 2 条分镜/ });
    const shot = modal.locator('.ms-card textarea').first();
    await shot.fill('rainy night, neon reflections');
    await page.route('**/api/studio/loras/check', route => route.abort(), { times: 1 });
    await submit.click();
    await expect(modal.getByRole('alert')).toContainText('LoRA 核验失败');
    await expect(page.locator('.ms-nav-btn.active:visible')).toContainText('创作台');
    assert.equal(state.queue.length, 2);
    base.instance = 'gpu-2';
    await submit.click();
    await expect(modal.getByRole('alert')).toContainText('重启');
    await expect(shot).toHaveValue('rainy night, neon reflections');
    assert.equal(state.queue.length, 2);
    base.instance = 'gpu-1';
    await submit.click();
    await expect(modal).toHaveCount(0);
    await expect(page.locator('.ms-nav-btn.active:visible')).toContainText('任务队列');
    assert.equal(state.queue.length, 4);
    assert.equal(state.queue[1].snapshot.basePrompt, 'rainy night, neon reflections');
    for (const job of state.queue.slice(0, 2)) {
      assert.equal(job.snapshot.wf, alternative);
      assert.deepEqual(job.snapshot.lora_context, second.lora_context);
    }
    await button('创作台').click();
    await button('恢复原工作流与槽位').click();
    assert.equal(snapshot.wf, workflow);
    assert.equal(snapshot.loras[0].strength_model, -0.5);
    if (cached) {
      await button('找 LoRA').click();
      await expect(drawer.getByText(/MOSS Image SFT/)).toBeVisible();
      await expect(addMarker).toHaveCount(0);
      await button('关闭 LoRA 抽屉').click();
    }
    await expect(page.getByLabel('MODEL', { exact: true })).toHaveValue('-0.5');
    await expect(page.getByLabel('CLIP', { exact: true })).toHaveValue('0.3');
    assert.deepEqual(errors, []);
    console.log(`${mobile ? 'Mobile' : 'Desktop'} LoRA workflow passed (${cached ? 'cached file' : 'official cancellation and archive retry'})`);
  } finally {
    await page.close();
  }
}

const browser = await chromium.launch();
try {
  await exercise(browser, false, true);
  await exercise(browser, false);
  await exercise(browser, true);
} finally {
  await browser.close();
}
