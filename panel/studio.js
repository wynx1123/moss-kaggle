/* No image leaves this browser. Only built-in artwork is served by the panel. */
(() => {
  'use strict';
  const KEY = 'koma.appearance.v1';
  const assetBase = new URL('.', document.currentScript.src);
  const defaults = {theme:'auto',wallpaper:'none',opacity:88,overlay:30,blur:0,glass:18,position:50,gallery_view:'standard'};
  const builtins = [
    {id:'none',name:'纯色 · 专注',src:''},
    {id:'anime',name:'动漫 · 日落天台',src:new URL('wallpapers/anime.webp',assetBase).href},
    {id:'mist',name:'山岚 · 苔绿',src:new URL('wallpapers/mist.svg',assetBase).href},
    {id:'dusk',name:'暮色 · 粉蓝',src:new URL('wallpapers/dusk.svg',assetBase).href}
  ];
  function normalize(raw) {
    const s = Object.assign({}, defaults, raw && typeof raw === 'object' ? raw : {});
    if (!['light','dark','auto'].includes(s.theme)) s.theme = defaults.theme;
    if (!['standard','compact'].includes(s.gallery_view)) s.gallery_view = defaults.gallery_view;
    if (typeof s.wallpaper !== 'string' || !/^(none|anime|mist|dusk|custom-[a-z0-9-]+)$/.test(s.wallpaper)) s.wallpaper = defaults.wallpaper;
    for (const [key,min,max] of [['opacity',45,100],['overlay',0,80],['blur',0,20],['glass',0,30],['position',0,100]]) {
      s[key] = Number.isFinite(Number(s[key])) ? Math.min(max,Math.max(min,Number(s[key]))) : defaults[key];
    }
    return s;
  }
  let settings;
  try { settings = normalize(JSON.parse(localStorage.getItem(KEY))); } catch { settings = {...defaults}; }
  const root = document.documentElement;
  const media = matchMedia('(prefers-color-scheme: dark)');
  let library = [], urls = new Map(), dialog, selectionVersion = 0, busy = false;
  let resolveReady;
  const ready = new Promise(resolve => { resolveReady = resolve; });
  function message(text, error = false) {
    const el = dialog?.querySelector('#appearanceStatus');
    if (el) { el.textContent = text; el.classList.toggle('error',error); }
  }
  function save() {
    try { localStorage.setItem(KEY,JSON.stringify(settings)); return true; }
    catch { message('当前浏览器无法保存设置；本次调整仍然有效。',true); return false; }
  }
  function applyTheme() {
    const theme = settings.theme === 'auto' ? (media.matches ? 'dark' : 'light') : settings.theme;
    root.dataset.theme = theme;
    root.dataset.galleryView = settings.gallery_view;
    document.querySelector('meta[name="theme-color"]')?.setAttribute('content',theme === 'dark' ? '#121a19' : '#f3f4f1');
    root.style.setProperty('--surface-opacity',settings.opacity / 100);
    root.style.setProperty('--wall-overlay',settings.overlay / 100);
    root.style.setProperty('--wall-blur',settings.blur + 'px');
    root.style.setProperty('--glass-blur',settings.glass + 'px');
    root.style.setProperty('--wall-position',settings.position + '%');
    window.dispatchEvent(new Event('koma:appearance'));
  }
  function wallpaperSource() { return builtins.find(w => w.id === settings.wallpaper)?.src || urls.get(settings.wallpaper) || ''; }
  function applyWallpaper() {
    const src = wallpaperSource();
    root.style.setProperty('--wall-image',src ? `url(${JSON.stringify(src)})` : 'none');
    if (src) root.dataset.wallpaper = settings.wallpaper; else delete root.dataset.wallpaper;
  }
  applyTheme(); applyWallpaper();
  media.addEventListener('change',applyTheme);
  function database() {
    return new Promise((resolve,reject) => {
      if (!window.indexedDB) return reject(new Error('浏览器不支持本地图片存储，请使用内置壁纸。'));
      const request = indexedDB.open('koma-wallpapers',1);
      request.onupgradeneeded = () => request.result.createObjectStore('images',{keyPath:'id'});
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(new Error('无法打开本地图片库，请检查浏览器存储权限。'));
      request.onblocked = () => reject(new Error('图片库被其他页面占用，请关闭旧页面后重试。'));
    });
  }
  async function storage(action,value) {
    const db = await database();
    return new Promise((resolve,reject) => {
      let result;
      const tx = db.transaction('images',action === 'getAll' ? 'readonly' : 'readwrite');
      const request = tx.objectStore('images')[action](value);
      request.onsuccess = () => { result = request.result; };
      tx.oncomplete = () => { db.close(); resolve(result); };
      tx.onerror = tx.onabort = () => { db.close(); reject(new Error('图片未能保存，浏览器空间可能不足。请删除旧壁纸后重试。')); };
    });
  }
  async function reloadLibrary() {
    const images = await storage('getAll');
    for (const src of urls.values()) URL.revokeObjectURL(src);
    library = images.sort((a,b) => b.created - a.created);
    urls = new Map(library.map(it => [it.id,URL.createObjectURL(it.blob)]));
    applyWallpaper(); renderChoices();
  }
  function renderChoices() {
    if (!dialog) return;
    const grid = dialog.querySelector('#wallpaperGrid'); grid.replaceChildren();
    for (const item of [...builtins,...library]) {
      const row = document.createElement('div'); row.className = 'wallpaper-choice';
      const button = document.createElement('button'); button.type = 'button'; button.dataset.wallpaper = item.id;
      button.setAttribute('aria-pressed',String(settings.wallpaper === item.id)); button.setAttribute('aria-label','使用壁纸：' + item.name);
      const thumb = document.createElement('span'); thumb.className = 'wallpaper-thumb';
      const src = item.src || urls.get(item.id); if (src) thumb.style.backgroundImage = `url(${JSON.stringify(src)})`;
      const label = document.createElement('span'); label.className = 'name'; label.textContent = item.name;
      button.append(thumb,label); button.onclick = () => { settings.wallpaper = item.id; applyWallpaper(); renderChoices(); if (save()) message('已切换为「' + item.name + '」'); };
      row.append(button);
      if (item.blob) {
        const remove = document.createElement('button'); remove.type = 'button'; remove.className = 'wallpaper-delete'; remove.textContent = '×'; remove.setAttribute('aria-label','删除壁纸：' + item.name);
        remove.onclick = async () => {
          if (busy) return;
          if (remove.dataset.confirm !== 'yes') { remove.dataset.confirm = 'yes'; remove.textContent = '✓'; message('再次点击这张壁纸的删除按钮，确认删除。'); setTimeout(() => {remove.dataset.confirm = ''; remove.textContent = '×';},4000); return; }
          try { await storage('delete',item.id); if (settings.wallpaper === item.id) { settings.wallpaper = 'none'; save(); } await reloadLibrary(); message('已删除本地壁纸。'); }
          catch (e) { message(e.message,true); }
        };
        row.append(remove);
      }
      grid.append(row);
    }
  }
  function syncControls() {
    for (const button of dialog.querySelectorAll('[data-theme-choice]')) button.setAttribute('aria-pressed',String(button.dataset.themeChoice === settings.theme));
    for (const input of dialog.querySelectorAll('[data-appearance-range]')) {
      input.value = settings[input.dataset.appearanceRange];
      input.nextElementSibling.value = input.value + (['blur','glass'].includes(input.dataset.appearanceRange) ? 'px' : '%');
    }
  }
  function open() { if (!dialog.open) { dialog.showModal(); root.classList.add('appearance-open'); } }
  function close() { dialog.close(); }
  async function compress(blob) {
    if (blob.size > 15 * 1024 * 1024) throw new Error('请选择小于 15 MB 的图片。');
    if (!['image/jpeg','image/png','image/webp','image/avif'].includes(blob.type)) throw new Error('支持 JPG、PNG、WebP 和 AVIF 图片。');
    const src = URL.createObjectURL(blob);
    try {
      const img = new Image(); img.src = src; await img.decode();
      if (!img.naturalWidth || !img.naturalHeight || img.naturalWidth * img.naturalHeight > 80000000) throw new Error('图片尺寸过大，请缩小后再上传。');
      const scale = Math.min(1,2560 / Math.max(img.naturalWidth,img.naturalHeight));
      const canvas = document.createElement('canvas'); canvas.width = Math.max(1,Math.round(img.naturalWidth * scale)); canvas.height = Math.max(1,Math.round(img.naturalHeight * scale));
      canvas.getContext('2d').drawImage(img,0,0,canvas.width,canvas.height);
      return await new Promise((resolve,reject) => canvas.toBlob(blob => blob ? resolve(blob) : reject(new Error('图片处理失败，请换一张图片。')),'image/webp',.88));
    } catch (e) { throw new Error(e.message.includes('图片') ? e.message : '无法读取图片，请选择有效的 JPG、PNG 或 WebP 文件。'); }
    finally { URL.revokeObjectURL(src); }
  }
  async function addImage(blob,name) {
    await ready;
    if (library.length >= 12) throw new Error('最多保存 12 张自定义壁纸，请先删除一张。');
    const compressed = await compress(blob);
    const item = {id:'custom-' + crypto.randomUUID(),name:String(name || '我的壁纸').slice(0,60),blob:compressed,created:Date.now()};
    await storage('put',item); settings.wallpaper = item.id; await reloadLibrary(); save(); return item;
  }
  async function useGenerated(src) {
    await ready; open();
    if (busy) { message('图片正在处理中，请稍候。'); return; }
    busy = true; message('正在保存生成图片为壁纸…');
    try { const response = await fetch(src); if (!response.ok) throw new Error('图片链接已失效，请选择其他图片。'); await addImage(await response.blob(),'作品 · ' + new Date().toLocaleDateString('zh-CN')); message('已设为壁纸，并保存到本地图片库。'); }
    catch(e) { message(e instanceof TypeError ? '无法直接读取原图，请先保存图片，再从这里上传。' : e.message,true); }
    finally { busy = false; }
  }
  function updatePreferences(patch) {
    const next = { ...settings };
    if (['light', 'dark', 'auto'].includes(patch.theme)) next.theme = patch.theme;
    if (['standard', 'compact'].includes(patch.gallery_view)) next.gallery_view = patch.gallery_view;
    if (builtins.some(item => item.id === patch.wallpaper)) next.wallpaper = patch.wallpaper;
    if (Number.isFinite(patch.wall_blur)) next.blur = patch.wall_blur;
    if (Number.isFinite(patch.wall_overlay)) next.overlay = patch.wall_overlay;
    settings = normalize(next);
    applyTheme();
    applyWallpaper();
    if (dialog) { syncControls(); renderChoices(); }
    return save();
  }
  window.KomaAppearance = {
    open: () => ready.then(open), useGenerated, updatePreferences,
    preferences: () => ({
      theme: settings.theme, gallery_view: settings.gallery_view,
      wall_overlay: settings.overlay, wall_blur: settings.blur,
      ...(settings.wallpaper.startsWith('custom-') ? {} : {wallpaper: settings.wallpaper}),
    }),
  };
  function init() {
    dialog = document.createElement('dialog'); dialog.className = 'appearance-dialog'; dialog.id = 'appearanceDialog'; dialog.setAttribute('aria-labelledby','appearanceTitle');
    dialog.innerHTML = `
      <div class="appearance-header"><h2 id="appearanceTitle">壁纸与外观</h2><button type="button" class="appearance-button" id="appearanceClose" aria-label="关闭外观设置">完成</button></div>
      <div class="appearance-body">
        <section class="appearance-section"><h3 class="appearance-label">界面主题<span class="appearance-note">随时换一种心情</span></h3><div class="appearance-modes"><button class="appearance-button" type="button" data-theme-choice="light">☀ 浅色</button><button class="appearance-button" type="button" data-theme-choice="dark">☾ 深色</button><button class="appearance-button" type="button" data-theme-choice="auto">◐ 跟随系统</button></div></section>
        <section class="appearance-section"><h3 class="appearance-label">选择壁纸<span class="appearance-note">内置背景 / 我的图片</span></h3><div class="wallpaper-grid" id="wallpaperGrid"></div>
          <div class="appearance-upload"><button class="appearance-button" type="button" id="appearanceUpload">＋ 上传图片</button><span class="appearance-note">JPG / PNG / WebP / AVIF · 单张 ≤ 15 MB</span><input type="file" id="appearanceFile" accept="image/jpeg,image/png,image/webp,image/avif" multiple hidden aria-label="上传本地壁纸"></div></section>
        <section class="appearance-section"><h3 class="appearance-label">调整显示<span class="appearance-note">即时预览</span></h3>
          <label class="appearance-range">卡片不透明度<input aria-label="卡片不透明度" type="range" min="45" max="100" data-appearance-range="opacity"><output></output></label>
          <label class="appearance-range">背景遮罩<input aria-label="背景遮罩" type="range" min="0" max="80" data-appearance-range="overlay"><output></output></label>
          <label class="appearance-range">背景模糊<input aria-label="背景模糊" type="range" min="0" max="20" data-appearance-range="blur"><output></output></label>
          <label class="appearance-range">毛玻璃强度<input aria-label="毛玻璃强度" type="range" min="0" max="30" data-appearance-range="glass"><output></output></label>
          <label class="appearance-range">图片水平位置<input aria-label="图片水平位置" type="range" min="0" max="100" data-appearance-range="position"><output></output></label>
        </section>
        <p class="appearance-status" id="appearanceStatus" role="status" aria-live="polite"></p>
        <div class="appearance-bottom"><p>设置和上传图片仅保存在当前浏览器。</p><button type="button" class="appearance-button" id="appearanceReset">恢复默认外观</button></div>
      </div>`;
    document.body.append(dialog);
    const trigger = document.createElement('button'); trigger.type = 'button'; trigger.className = 'appearance-trigger'; trigger.id = 'btnAppearance'; trigger.setAttribute('aria-label','壁纸与外观'); trigger.setAttribute('aria-haspopup','dialog');
    trigger.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="4"/><circle cx="8" cy="8" r="1.5"/><path d="m3 17 5-5 4 4 4-6 5 7"/></svg><span>壁纸与外观</span>';
    const container = document.querySelector('.nav-in .nav-sp') || document.querySelector('.admin-page .actions');
    if (container?.classList.contains('nav-sp')) container.after(trigger); else if (container) container.prepend(trigger); else document.body.append(trigger);
    trigger.onclick = open; dialog.querySelector('#appearanceClose').onclick = close;
    dialog.addEventListener('close',() => { root.classList.remove('appearance-open'); trigger.focus({preventScroll:true}); });
    dialog.addEventListener('click',e => { if (e.target === dialog) { const rect = dialog.getBoundingClientRect(); if (e.clientX < rect.left || e.clientX > rect.right || e.clientY < rect.top || e.clientY > rect.bottom) close(); } });
    for (const button of dialog.querySelectorAll('[data-theme-choice]')) button.onclick = () => { settings.theme = button.dataset.themeChoice; applyTheme(); syncControls(); if (save()) message('主题已保存。'); };
    for (const input of dialog.querySelectorAll('[data-appearance-range]')) input.oninput = () => { settings[input.dataset.appearanceRange] = Number(input.value); applyTheme(); syncControls(); save(); };
    dialog.querySelector('#appearanceReset').onclick = () => { selectionVersion++; settings = {...defaults,gallery_view:settings.gallery_view}; applyTheme(); applyWallpaper(); syncControls(); renderChoices(); if (save()) message('已恢复默认外观；上传的图片仍保留。'); };
    const upload = dialog.querySelector('#appearanceUpload'), file = dialog.querySelector('#appearanceFile');
    upload.onclick = () => file.click();
    file.onchange = async () => {
      const files = [...file.files]; file.value = ''; if (!files.length || busy) return;
      busy = true; upload.disabled = true;
      let count = 0;
      try { for (const f of files) { message('正在处理「' + f.name + '」…'); await addImage(f,f.name.replace(/\.[^.]+$/,'')); count++; } message('已保存 ' + count + ' 张图片，点击缩略图即可切换。'); }
      catch(e) { message((count ? '已保存 ' + count + ' 张。' : '') + e.message,true); }
      finally { busy = false; upload.disabled = false; }
    };
    syncControls(); renderChoices();
    const version = selectionVersion;
    reloadLibrary().then(() => {
      if (version === selectionVersion && settings.wallpaper.startsWith('custom-') && !urls.has(settings.wallpaper)) { settings.wallpaper = 'none'; applyWallpaper(); renderChoices(); save(); message('原壁纸已被浏览器清理，请重新上传。',true); }
    }).catch(e => { message(e.message,true); }).finally(resolveReady);
  }
  window.addEventListener('storage',event => { if (event.key === KEY) { try { settings = normalize(JSON.parse(event.newValue)); applyTheme(); applyWallpaper(); syncControls(); renderChoices(); if (settings.wallpaper.startsWith('custom-')) reloadLibrary().catch(e => message(e.message,true)); } catch {} } });
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded',init,{once:true}); else init();
})();
