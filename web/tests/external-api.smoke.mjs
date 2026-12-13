import { chromium, expect } from '@playwright/test';
import { readFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { zipSync } from 'fflate';
import { createDemoFetch, createDemoState } from '../src/demoMock.js';

const require = createRequire(new URL('../../cloudflare/package.json', import.meta.url));
const { Miniflare, convertV4MiniflareOptions } = require('miniflare');
const { build } = require('esbuild');
const hash = bytes => createHash('sha256').update(bytes).digest('hex');
const fixtures = process.argv.slice(2);
if (fixtures.length !== 4) throw new Error('请提供四张用于离线回放的 PNG 图片路径');
const images = await Promise.all(fixtures.map(file => readFile(file)));
const script = (await build({ entryPoints: [fileURLToPath(new URL('../../cloudflare/src/standalone/router.js', import.meta.url))],
  write: false, bundle: true, format: 'esm', platform: 'browser', target: 'es2022', external: ['cloudflare:workers'] })).outputFiles[0].text;
const origin = 'https://studio.test';
const password = crypto.randomUUID();
const key = crypto.randomUUID();
const uploaded = new Map();
let active = 0, peak = 0, serial = 0;
const worker = new Miniflare(convertV4MiniflareOptions({
  name: 'external-studio-test', modules: true, script, compatibilityDate: '2026-11-17',
  d1Databases: ['KOMA_DB'], r2Buckets: ['KOMA_IMAGES'], kvNamespaces: ['KOMA_CONFIG'],
  bindings: { KOMA_PANEL_PASSWORD: password, KOMA_SECRET: crypto.randomUUID(), KOMA_API_KEY: crypto.randomUUID(), KOMA_PUBLIC_BASE_PATH: '/koma', KOMA_COLAB_PUBLIC_BASE_PATH: '/koma-colab' },
  outboundService: async request => {
    const url = new URL(request.url);
    if (url.hostname === 'cloud.example' && url.pathname === '/upload') {
      const file = (await request.formData()).get('file');
      uploaded.set(file.name, hash(new Uint8Array(await file.arrayBuffer())));
      return Response.json({ data: url.origin + '/file/' + file.name });
    }
    if (url.hostname === 'api.anthropic.com' && request.headers.get('x-api-key') === key) {
      return new Response('data: {"type":"content_block_delta","delta":{"text":"雨后山谷"}}\n\ndata: {"type":"message_stop"}\n\n', { headers: { 'content-type': 'text/event-stream' } });
    }
    if (url.hostname !== 'image.novelai.net' || request.headers.get('authorization') !== 'Bearer ' + key) return new Response(null, { status: 403 });
    const index = serial++;
    peak = Math.max(peak, ++active);
    await new Promise(resolve => setTimeout(resolve, 350));
    active--;
    return new Response(zipSync({ 'image_0.png': images[index] }, { level: 0 }), { status: 201, headers: { 'content-type': 'application/zip' } });
  },
}));
const browser = await chromium.launch();
try {
  const login = await worker.dispatchFetch(origin + '/koma/login', { method: 'POST', redirect: 'manual', headers: { origin, 'content-type': 'application/x-www-form-urlencoded' }, body: new URLSearchParams({ password }) });
  const cookie = login.headers.get('set-cookie').split(';')[0];
  const cloud = await worker.dispatchFetch(origin + '/koma/api/cloud-gallery/config', { method: 'PUT', headers: { origin, cookie, 'content-type': 'application/json' }, body: JSON.stringify({ enabled: true, auto_sync: true, endpoint: 'https://cloud.example' }) });
  expect(cloud.status).toBe(200);
  const mobile = process.env.KOMA_TEST_MOBILE === '1';
  const page = await browser.newPage({ viewport: mobile ? { width: 390, height: 844 } : { width: 1440, height: 980 }, isMobile: mobile, hasTouch: mobile });
  page.setDefaultTimeout(6000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const demo = createDemoFetch({ state: createDemoState() });
  await page.route('**/*', async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    const path = url.pathname.replace(/^\/koma/, '');
    if (path === '/') return route.fulfill({ contentType: 'text/html', body: '<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="studio-app.css"><div id="root"></div><script type="module" src="studio-app.js"></script>' });
    if (/^\/studio-app\.(js|css)$/.test(path)) return route.fulfill({ path: fileURLToPath(new URL('../../panel' + path, import.meta.url)) });
    const init = { method: request.method(), body: request.postDataBuffer() ?? undefined, headers: { ...request.headers(), origin, cookie } };
    const response = /^\/(api\/(studio\/(external|conversations)|gallery|cloud-gallery)|files)/.test(path)
      ? await worker.dispatchFetch(url.href, init) : await demo(path, { ...init, body: request.postData() });
    return route.fulfill({ status: response.status, contentType: response.headers.get('content-type') || 'application/json', body: Buffer.from(await response.arrayBuffer()) });
  });
  await page.goto(origin + '/koma/');
  await page.getByRole('button', { name: '外部 API', exact: true }).click();
  const dialog = page.getByRole('dialog');
  expect(await dialog.evaluate(element => element.scrollWidth <= element.clientWidth)).toBe(true);
  for (const [index, protocol] of ['claude', 'nai'].entries()) {
    const form = dialog.locator('form').nth(index);
    await form.locator('select').selectOption(protocol);
    await form.getByLabel('API Key').fill(key);
    await form.getByRole('button', { name: /保存/ }).click();
    await expect(form.getByText('已配置')).toBeVisible();
  }
  await dialog.getByRole('button', { name: '关闭' }).click();
  await page.getByLabel('生图来源').selectOption('external');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.getByLabel('提示词', { exact: true }).fill('rain');
  await page.getByRole('combobox', { name: '张数' }).selectOption('4');
  await page.getByRole('combobox', { name: '并发' }).selectOption('4');
  await page.getByRole('button', { name: /加入队列 · 4/ }).click();
  await page.getByRole('tab', { name: /对话/ }).click();
  await page.getByLabel('对话来源').selectOption('external');
  await page.getByLabel('对话内容').fill('写分镜');
  await page.getByRole('button', { name: '发送', exact: true }).click();
  await expect(page.getByText('雨后山谷', { exact: true })).toBeVisible();
  await page.getByRole('tab', { name: /图像/ }).click();
  await expect(page.getByText('已同步云端', { exact: true })).toHaveCount(4, { timeout: 12000 });
  expect(peak).toBe(4);
  expect([...uploaded.values()].sort()).toEqual(images.map(hash).sort());
  for (const [name, digest] of uploaded) {
    const response = await worker.dispatchFetch(origin + '/koma/files/' + name, { headers: { cookie } });
    expect(hash(new Uint8Array(await response.arrayBuffer()))).toBe(digest);
  }
  expect(await page.evaluate(() => JSON.stringify(localStorage))).not.toContain(key);
  await page.reload();
  await expect(page.getByLabel('生图来源')).toHaveValue('node');
  await page.getByRole('button', { name: '外部 API', exact: true }).click();
  await expect(dialog.getByText('已配置')).toHaveCount(2);
  await expect(dialog.getByLabel('API Key').first()).toHaveValue('');
  expect(errors).toEqual([]);
  console.log({ mobile, peak, synchronized: uploaded.size, sha256: [...uploaded.values()] });
} finally {
  await browser.close();
  await worker.dispose();
}
