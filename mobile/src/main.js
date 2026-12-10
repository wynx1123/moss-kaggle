import { registerPlugin } from '@capacitor/core';
import './style.css';
const native = registerPlugin('KomaMobile');
const select = document.querySelector('#servers');
const status = message => { document.querySelector('#status').textContent = message; };
let servers = [];
function active() { return servers[select.selectedIndex]; }
async function refresh() {
  const result = await native.servers(); servers = result.items || [];
  select.replaceChildren(...servers.map(item => Object.assign(document.createElement('option'), {textContent:item.name, value:item.url})));
  if (servers.length) { select.value = result.selected || servers[0].url; status('请在工作台内登录；Cookie 保存在设备本地'); }
}
select.addEventListener('change', async () => { await native.select({url:active().url});  });
document.querySelector('#add').onclick=async()=>{
  const url=prompt('Koma Studio HTTPS 地址，可包含 /koma 或 /koma-colab 前缀');if(!url)return;
  const name=prompt('服务器名称','我的工作台')||'我的工作台';
  try { await native.add({url,name}); await refresh(); } catch(error) { status(error.message); }
};
document.querySelector('#remove').onclick=async()=>{if(active()&&confirm('移除这个设备上的服务器地址？')){await native.remove({url:active().url});await refresh();}};
document.querySelector('#share').onclick=async()=>{try{const result=await native.importShared();status('已导入 '+result.name+'，请刷新图库');}catch(error){status(error.message);}};
document.querySelector('#notify').onclick=async()=>{try{await native.queueNotifications();status('队列通知已启用，可在 Android 通知栏停止');}catch(error){status(error.message);}};
native.addListener('sharedImage',()=>status('收到系统分享图片，请选择服务器、登录后点击“导入分享”'));
refresh().catch(error=>status(error.message));

document.querySelector('#open').onclick=async()=>{try{await native.open();}catch(error){status(error.message);}};
