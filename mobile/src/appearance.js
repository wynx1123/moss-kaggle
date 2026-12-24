const storageKey = 'koma.mobile.theme';

export function initAppearance(report) {
  const options = document.querySelectorAll('input[name="theme"]');
  const system = window.matchMedia('(prefers-color-scheme: dark)');
  let preference = 'system';
  try {
    const saved = localStorage.getItem(storageKey);
    if (saved === 'light' || saved === 'dark') preference = saved;
  } catch {
    // The selector still works when WebView storage is unavailable.
  }

  function apply() {
    const deviceTheme = system.matches ? 'dark' : 'light';
    document.documentElement.dataset.theme = preference === 'system' ? deviceTheme : preference;
  }

  apply();
  system.addEventListener('change', apply);
  for (const option of options) {
    option.checked = option.value === preference;
    option.addEventListener('change', () => {
      preference = option.value;
      apply();
      try {
        localStorage.setItem(storageKey, preference);
      } catch {
        report('无法保存外观设置，仅本次生效', true);
      }
    });
  }
}
