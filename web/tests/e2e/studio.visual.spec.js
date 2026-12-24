import {test,expect} from '@playwright/test';
import {createDemoState} from '../../src/demoMock.js';
import {readFileSync} from 'node:fs';
const fontData=readFileSync(new URL('../assets/visual-sans.woff2',import.meta.url)).toString('base64');
const traffic=new WeakMap();
const fixedTime=new Date('2026-12-09T04:00:00+08:00');
test.beforeEach(async({page})=>{
  const faults={external:[],failed:[],errors:[]};traffic.set(page,faults);page.on('pageerror',error=>faults.errors.push(error.message));page.on('requestfailed',request=>faults.failed.push(request.url()));await page.route('**/*',route=>{const url=route.request().url();if(/^https?:/.test(url)&&!url.startsWith('http://127.0.0.1:5189/')){faults.external.push(url);route.abort();}else route.continue();});
  const state=createDemoState();
  state.gallery.forEach((item,index)=>{item.t=fixedTime.getTime()-index*1000;});
  state.usage.forEach((item,index)=>{item.created_at=new Date(fixedTime.getTime()-index*86400000).toISOString();});
  state.conversations=[{id:'visual-conversation',title:'雨后山谷的分镜',system_prompt:'你是动漫分镜师',model:'',updated_at:fixedTime.toISOString(),messages:[{role:'user',content:'为红衣旅人写一个雨后山谷镜头。'},{role:'assistant',content:'### 分镜 1：雨后山谷\n正向：a traveller in a red coat, misty mountains, cinematic light\n负向：blurry, lowres\n\n镜头缓慢推进，保持人物与服装一致。'}]}];
  await page.clock.setFixedTime(fixedTime);
  await page.addInitScript(value=>{localStorage.setItem('koma.demo.v1',JSON.stringify(value));localStorage.removeItem('koma.studio.draft.v2');localStorage.removeItem('koma.media.draft.v1');},state);
  await page.goto('/');
  await expect(page.getByRole('tab',{name:'图像',exact:true})).toBeVisible();
  await page.addStyleTag({content:'@font-face{font-family:KomaVisual;src:url(data:font/woff2;base64,'+fontData+') format("woff2");font-weight:100 900;font-display:block}:root{--ms-font:KomaVisual,sans-serif;--ms-display:Georgia,KomaVisual,serif;--ms-mono:Consolas,KomaVisual,monospace}'});
  await page.evaluate(()=>document.fonts.ready);
});
test.afterEach(async({page})=>{const faults=traffic.get(page);expect(faults.external,'unexpected external requests including first load').toEqual([]);expect(faults.failed,'failed resources including first load').toEqual([]);expect(faults.errors,'uncaught browser errors including first load').toEqual([]);});
async function view(page,entry){const nav=page.locator('.ms-sidebar:visible, .ms-mobile-nav:visible');await nav.getByRole('button',{name:entry,exact:false}).click();}
async function stable(page){await page.evaluate(async font=>{await document.fonts.ready;for(const image of document.images){if(image.src.startsWith('data:image/svg+xml')&&!image.dataset.visualFont){let svg=decodeURIComponent(image.src.slice(image.src.indexOf(',')+1));svg=svg.replace('<defs>','<defs><style>@font-face{font-family:KomaVisual;src:url(data:font/woff2;base64,'+font+')}text{font-family:KomaVisual}</style>');image.dataset.visualFont='true';image.src='data:image/svg+xml;charset=utf-8,'+encodeURIComponent(svg);}}await Promise.all([...document.images].map(image=>image.complete?Promise.resolve():new Promise(resolve=>{image.onload=resolve;image.onerror=resolve;})));},fontData);}
async function capture(page,name){
  await page.evaluate(()=>{document.activeElement?.blur();window.scrollTo(0,0);});
  await page.mouse.move(1, 1);
  // A tap outside an open dialog would dismiss the content under test.
  if (test.info().project.use.isMobile && !(await page.locator('.ms-modal-backdrop').count())) {
    await page.touchscreen.tap(1, 1);
  }
  await stable(page);
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(page.viewportSize().width);
  if(process.env.KOMA_VISUAL_PROBE==='1')await page.addStyleTag({content:'.ms-sidebar,.ms-mobile-nav{background:#ff00aa!important}'});
  // Chromium can rasterize a fractional offscreen button twice at the viewport edge.
  // A compositor layer makes that glyph stable without masking it or loosening pixels.
  if(name==='workflow-fields')await page.addStyleTag({content:'.ms-workflow-form .ms-card-head .ms-btn{transform:translateZ(0)}'});
  if (name === 'compute-pool' || name === 'managed-node-editor') {
    await page.getByRole('button', {name: '选择可用节点', exact: true})
      .evaluate(button => { button.style.transform = 'translateZ(0)'; });
    // Let the tab transition and the new compositor layer settle. Otherwise
    // Chromium can round identical subpixel input positions differently.
    await page.evaluate(async () => {
      await Promise.allSettled(document.getAnimations().filter(a => a instanceof CSSTransition).map(a => a.finished));
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
    });
  }
  await expect(page).toHaveScreenshot(name+'.png',{fullPage:true});
}
test('image workshop',async({page})=>{await capture(page,'image-workshop');});
test('settings share appearance and queue preferences', async ({ page }) => {
  await view(page, '设置中心');
  const button = name => page.getByRole('button', { name, exact: true });
  await expect(button('单路')).toHaveAttribute('aria-pressed', 'true');
  await capture(page, 'general-settings');
  await button('浅色').click();
  await button('紧凑').click();
  await button('双路并发').click();
  await expect(button('双路并发')).toHaveAttribute('aria-pressed', 'true');
  await view(page, '任务队列');
  await expect(button('双路并发')).toHaveAttribute('aria-pressed', 'true');
  await page.reload();
  await view(page, '设置中心');
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
  await expect(page.locator('html')).toHaveAttribute('data-gallery-view', 'compact');
  await expect(button('浅色')).toHaveAttribute('aria-pressed', 'true');
});
async function openPlatform(page) {
  await view(page, '设置中心');
  await page.getByRole('button', { name: '渠道设置', exact: true }).click();
  return page.getByRole('tabpanel', { name: '平台连接' });
}

test('first image checks a cached original and waits for an explicit release', async ({ page }) => {
  const button = name => page.getByRole('button', { name, exact: true });
  const state = () => page.evaluate(() => JSON.parse(localStorage.getItem('koma.demo.v1')));
  const platform = await openPlatform(page);
  const guide = platform.locator('.ms-first-image');
  await guide.locator('summary').click();
  await expect(guide).not.toContainText('原图已缓存');
  await expect(guide).not.toContainText('平台已确认释放');
  await button('填入示例草稿').click();
  await expect(button('开始生成')).toBeEnabled();
  expect((await state()).queue).toHaveLength(0);
  await button('开始生成').click();
  await expect.poll(async () => (await state()).queue.length).toBe(1);
  const [job] = (await state()).queue;
  expect(job.snapshot).toMatchObject({ width: 512, height: 512, route_requirements: { node_id: 'primary' } });
  await page.clock.setFixedTime(new Date(fixedTime.getTime() + 3000));
  await expect.poll(async () => (await state()).queue[0].status).toBe('done');
  await openPlatform(page);
  await guide.locator('summary').click();
  await expect(guide).toContainText('原图已缓存');
  await expect(guide).not.toContainText('平台已确认释放');
  await button('释放 GPU').click();
  await expect(guide).toContainText('平台已确认释放');
  await expect(guide).toContainText('原图已缓存');
  await button('查看图库').click();
  await expect(page.locator('.ms-gallery-grid img')).toHaveCount(5);
  await page.getByRole('button', {name: '一键复现'}).first().click();
  const dialog = page.getByRole('dialog', { name: '复现检查' });
  await expect(dialog).toContainText('512 × 512');
  await expect(dialog).toContainText('种子 ' + (fixedTime.getTime() + 3000));
  await expect(dialog).toContainText('主引擎 · kaggle');
  await dialog.getByRole('button', { name: '载入草稿' }).click();
  await expect(dialog).not.toBeVisible();
  expect((await state()).queue).toHaveLength(1);
  expect((await state()).phase).toBe('off');
});

test('diagnostic download matches the local preview and excludes user content', async ({ page }) => {
  const platform = await openPlatform(page);
  await platform.getByRole('button', { name: '探测', exact: true }).click();
  await expect(page.getByText('主引擎 · 离线演示', { exact: true }).first()).toBeVisible();
  await page.getByRole('button', {name: '脱敏诊断'}).click();
  const dialog = page.getByRole('dialog', { name: '脱敏诊断预览' });
  const preview = await dialog.locator('pre').innerText();
  expect(JSON.parse(preview)).toMatchObject({ deployment: 'demo', primary: { phase: 'ready', latency_ms: 12 } });
  expect(preview).not.toMatch(/localhost|demo-node|主引擎|红衣旅人|https?:|\.png|demo-account/);
  const pending = page.waitForEvent('download');
  await dialog.getByRole('button', { name: '下载 JSON' }).click();
  const result = await pending;
  expect(result.suggestedFilename()).toBe('koma-diagnostics.json');
  expect(readFileSync(await result.path(), 'utf8')).toBe(preview);
});

test('demo switches providers and releases each GPU independently', async ({ page }) => {
  await view(page, '设置中心');
  await page.getByRole('button', {name: '渠道设置', exact: true}).click();
  const picker = page.getByRole('group', {name: '选择算力平台'});
  const runtime = page.getByRole('region', {name: '运行状态'});
  const select = async name => {
    await picker.getByRole('button', {name}).click();
    await expect(runtime.getByRole('heading')).toContainText(name);
  };
  await select('Colab');
  await runtime.getByRole('button', {name: '释放 GPU'}).click();
  await expect(runtime.getByRole('status')).toHaveText('已关机');
  await select('Kaggle');
  await expect(runtime.getByRole('status')).toHaveText('已就绪');
  await select('Colab');
  await expect(runtime.getByRole('status')).toHaveText('已关机');
  await runtime.getByRole('button', {name: '启动 Colab 并部署'}).click();
  await expect(runtime.getByRole('status')).toHaveText('已就绪');
});
test('channel settings and AMD video template handoff', async ({ page }) => {
  const button = name => page.getByRole('button', { name, exact: true });
  await view(page, '设置中心');
  await button('渠道设置').click();
  await expect(page.getByRole('group', { name: '选择算力平台' })).toBeVisible();
  await capture(page, 'channel-settings');
  const openTemplate = async () => {
    await page.getByRole('tabpanel', { name: '平台连接' }).getByRole('button', { name: '模板库' }).click();
    await button('视频生成').click();
  };
  await openTemplate();
  await button('接入 AMD 视频节点').click();
  const notebook = page.getByRole('region', { name: 'Notebook 算力渠道' });
  await expect(notebook).toContainText('koma-amd-h3.ipynb');
  await expect(notebook.getByLabel('节点连接码')).toBeVisible();
  await openTemplate();
  await button('进入文生视频').click();
  await expect(button('纯文生视频')).toHaveAttribute('aria-pressed', 'true');
  await expect(button('默认画质')).toHaveAttribute('aria-pressed', 'true');
  await button('快速预览').click();
  await view(page, '任务队列');
  await view(page, '创作台');
  await expect(button('快速预览')).toHaveAttribute('aria-pressed', 'true');
});
test('video workshop',async({page})=>{await page.getByRole('tab',{name:'视频',exact:true}).click();await expect(page.getByRole('heading',{name:'视频工坊',exact:true})).toBeVisible();await capture(page,'video-workshop');});
test('SeedVR2 workshop',async({page})=>{await page.getByRole('tab',{name:'精修',exact:true}).click();await expect(page.getByRole('heading',{name:'SeedVR2 精修',exact:true})).toBeVisible();await capture(page,'seedvr2-workshop');});
test('persistent chat and safe Markdown',async({page})=>{await page.getByRole('tab',{name:'对话',exact:true}).click();await page.getByRole('button',{name:/雨后山谷的分镜/}).click();await expect(page.locator('.ms-chat-message')).toHaveCount(2);await capture(page,'chat');await page.getByRole('button',{name:'解析分镜队列',exact:true}).click();await expect(page.getByRole('button',{name:/一键入队 1 条分镜/})).toBeVisible();await capture(page,'storyboard-parser');});
test('workflow dynamic fields',async({page})=>{await view(page,'工作流');await expect(page.getByRole('spinbutton',{name:'采样步数',exact:true})).toHaveValue('8');await capture(page,'workflow-fields');await page.getByRole('spinbutton',{name:'采样步数',exact:true}).fill('12');await page.getByRole('button',{name:'保存节点参数',exact:true}).click();await page.getByRole('button',{name:'重新读取',exact:true}).click();await expect(page.getByRole('spinbutton',{name:'采样步数',exact:true})).toHaveValue('12');});
test('gallery and image lineage comparison',async({page})=>{await view(page,'作品图库');await expect(page.locator('.ms-gallery-grid img')).toHaveCount(4);await capture(page,'gallery');await page.locator('.ms-gallery-grid > div:nth-child(2) img').click();await page.getByRole('button',{name:'Before / After',exact:true}).click();await expect(page.locator('.ms-ab-stage img')).toHaveCount(2);await capture(page,'lineage-ab');});
test('character card editor',async({page})=>{await page.getByRole('combobox',{name:'角色卡',exact:true}).selectOption('demo-character');await page.getByRole('button',{name:'编辑角色卡',exact:true}).click();await expect(page.getByRole('heading',{name:'角色与风格卡',exact:true})).toBeVisible();await capture(page,'character-card');});
test('managed Colab node lifecycle waits for confirmation',async({page})=>{await view(page,'设置中心');await page.getByRole('button',{name:'渠道设置',exact:true}).click();await page.getByRole('tab',{name:'算力池',exact:true}).click();await page.getByRole('button',{name:'新增节点',exact:true}).click();await page.getByRole('textbox',{name:'节点名称',exact:true}).fill('分镜 Colab 节点');await page.getByRole('combobox',{name:'平台',exact:true}).selectOption('colab');await page.getByRole('checkbox',{name:'由工作台管理 Colab 生命周期',exact:true}).check();await page.getByRole('combobox',{name:'Colab 账户',exact:true}).selectOption('demo-account');await capture(page,'managed-node-editor');await page.getByRole('button',{name:'保存节点',exact:true}).click();await page.getByRole('button',{name:'启动节点',exact:true}).click();await expect(page.getByText(/image.*已就绪/)).toBeVisible();await page.getByRole('button',{name:'释放节点',exact:true}).click();await expect(page.getByText(/已确认释放/)).toBeVisible();});
test('ZIP and JSON backups export and restore locally', async ({ page }) => {
  await view(page, '设置中心');
  await page.getByRole('tab', { name: '备份迁移', exact: true }).click();
  const backup = page.getByRole('tabpanel', { name: '备份迁移' });
  const event = page.waitForEvent('download');
  await backup.getByRole('button', { name: '导出整站 ZIP', exact: true }).click();
  const download = await event;
  const buffer = readFileSync(await download.path());
  expect(download.suggestedFilename()).toMatch(/\.zip$/);
  expect(buffer.subarray(0, 2).toString()).toBe('PK');
  await backup.locator('input[type=file]').setInputFiles({ name: download.suggestedFilename(), mimeType: 'application/zip', buffer });
  await expect(backup.getByText(/已读取 ZIP 整站备份/)).toBeVisible();
  await backup.getByRole('button', { name: '导入此备份', exact: true }).click();
  await expect(page.getByText('迁移完成，请刷新工作台读取新数据', { exact: true })).toBeVisible();
  const jsonEvent = page.waitForEvent('download');
  await backup.getByRole('button', { name: '导出 JSON 元数据', exact: true }).click();
  const jsonDownload = await jsonEvent;
  expect(JSON.parse(readFileSync(await jsonDownload.path(), 'utf8')).version).toBe(1);
});
for(const [entry,name,ready] of [['模型与预算','engine-settings','私有大模型'],['CU 账本','cu-ledger','按账户汇总'],['算力池','compute-pool','路由预检'],['通知','notifications','尚未配置通知渠道。'],['备份迁移','backup','工作台快照'],['服务器','servers','保存常用控制台地址。登录状态由目标服务器管理。']])test(name,async({page})=>{
  await view(page,'设置中心');
  if (['模型与预算','CU 账本','算力池'].includes(entry)) {
    await page.getByRole('button',{name:'渠道设置',exact:true}).click();
  }
  await page.getByRole('tab',{name:entry,exact:true}).click();
  await expect(page.getByText(ready,{exact:true})).toBeVisible();
  if (name === 'compute-pool') {
    await expect(page.getByRole('button', {name: 'API 与密钥', exact: true})).toBeEnabled();
  }
  await capture(page,name);
});
test('offline API and media never contact an external service',async({page})=>{const failures=[],external=[],errors=[];page.on('requestfailed',request=>failures.push(request.url()));page.on('pageerror',error=>errors.push(error.message));await page.route('**/*',route=>{const url=route.request().url();if(/^https?:/.test(url)&&!url.startsWith('http://127.0.0.1:5189')){external.push(url);route.abort();}else route.continue();});await page.getByRole('tab',{name:'对话',exact:true}).click();await page.getByRole('textbox',{name:'对话内容',exact:true}).fill('生成一个山谷镜头');await page.getByRole('button',{name:'发送',exact:true}).click();await expect(page.locator('.ms-chat-actions').last()).toBeVisible();await view(page,'作品图库');await page.getByRole('button',{name:'视频',exact:true}).click();await page.locator('.ms-gallery-grid img').click();await expect(page.locator('video')).toBeVisible();await expect.poll(()=>page.locator('video').evaluate(video=>video.readyState)).toBeGreaterThanOrEqual(2);expect(external).toEqual([]);expect(failures).toEqual([]);expect(errors).toEqual([]);expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);});


test('character reference follows storyboard snapshots',async({page})=>{
  await page.getByRole('combobox',{name:'角色卡',exact:true}).selectOption('demo-character');
  await page.getByRole('button',{name:'挂载角色',exact:true}).click();
  await expect(page.getByText('已挂载角色卡「红衣旅人」',{exact:true})).toBeVisible();
  await page.getByRole('button',{name:'分镜解析',exact:true}).click();
  await page.getByRole('button',{name:'填入示例',exact:true}).click();
  await page.getByRole('button',{name:/一键入队 2 条分镜/}).click();
  await expect.poll(()=>page.evaluate(()=>JSON.parse(localStorage.getItem('koma.demo.v1')).queue.length)).toBe(2);
  const snapshots=await page.evaluate(()=>JSON.parse(localStorage.getItem('koma.demo.v1')).queue.map(item=>item.snapshot));
  for(const snapshot of snapshots){expect(snapshot.mode).toBe('img2img');expect(snapshot.init_image).toMatch(/^data:image\//);expect(snapshot.parent_id).toBe('imported:koma_1000_aaaaaaaa.png');expect(snapshot.prompt).toContain('a traveller in a red coat');expect(snapshot.negative_prompt).toContain('inconsistent outfit');}
  // The demo finishes each shot on the next queue poll after 1.8 seconds.
  await page.clock.setFixedTime(new Date(fixedTime.getTime() + 3000));
  await expect(page.getByRole('button', {name: '查看作品', exact: true})).toHaveCount(2);
  await view(page, '作品图库');
  await expect(page.locator('.ms-gallery-grid img')).toHaveCount(6);
});
