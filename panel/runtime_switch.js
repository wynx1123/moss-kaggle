(() => {
  'use strict';
  fetch('api/status').then(r => r.json()).then(s => {
    if (!s.provider_links?.kaggle || !s.provider_links?.colab) return;
    const nav = document.createElement('nav');
    nav.setAttribute('aria-label', 'GPU 平台');
    nav.style.cssText='display:flex;gap:8px;padding:12px 24px;justify-content:center;align-items:center';
    for (const [provider, label] of [['kaggle','Kaggle'],['colab','Colab']]) {
      const url = s.provider_links[provider];
      if (!url.startsWith('/') || url.startsWith('//')) continue;
      const a = document.createElement('a'); a.href=url; a.textContent=label;
      a.className='btn btn-sm';
      if (provider === s.runtime_provider) a.setAttribute('aria-current','page');
      else a.classList.add('btn-ghost');
      nav.append(a);
    }
    const note=document.createElement('small'); note.textContent='分别开关机，切换不会关闭另一平台';
    nav.append(note);
    document.querySelector('header')?.after(nav);
  }).catch(() => {});
})();
