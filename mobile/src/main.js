import { Capacitor, registerPlugin } from '@capacitor/core';
import { initAppearance } from './appearance.js';
import { initServers } from './servers.js';

const native = registerPlugin('KomaMobile');
const status = document.querySelector('#status');
const shareInfo = document.querySelector('#share-info');
const formats = shareInfo.textContent;
let busy = false;

function report(message, error = false) {
  status.textContent = message;
  status.classList.toggle('error', error);
}

// All three native actions use the selected URL at call time. Keep it stable
// while a request or an Android permission prompt is in progress.
async function run(action, dialog) {
  if (busy) return;
  busy = true;
  const container = dialog || document.querySelector('main');
  const alert = dialog?.querySelector('[role="alert"]');
  container.setAttribute('aria-busy', 'true');
  if (alert) alert.textContent = '';
  report('');
  try {
    await action();
  } catch (error) {
    const message = error.code === 'UNIMPLEMENTED'
      ? '请在 Koma Studio Android 客户端中操作'
      : error.message || '操作失败，请重试';
    if (dialog?.open) alert.textContent = message;
    else report(message, true);
  } finally {
    container.removeAttribute('aria-busy');
    busy = false;
  }
}

initAppearance(report);
initServers(native, run);

document.querySelector('#open').addEventListener('click', () => run(() => native.open()));

if (Capacitor.isNativePlatform()) {
  native.addListener('sharedImage', () => {
    shareInfo.textContent = '已收到图片，登录工作台后即可导入';
    shareInfo.classList.add('pending');
  }).catch(() => report('无法接收分享提醒，请手动导入图片', true));
}

document.querySelector('#share').addEventListener('click', () => run(async () => {
  report('正在导入图片…');
  const result = await native.importShared();
  shareInfo.textContent = formats;
  shareInfo.classList.remove('pending');
  report(`已导入 ${result.name}，请刷新图库`);
}));

document.querySelector('#notify').addEventListener('click', () => run(async () => {
  await native.queueNotifications();
  report('队列通知已开启，可在 Android 通知栏停止');
}));
