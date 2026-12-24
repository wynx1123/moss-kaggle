const limit = 20;
const defaultName = '我的工作台';

function parseAddress(value) {
  const url = value.trim().replace(/^https:\/\//i, 'https://').replace(/\/+$/, '');
  if (!/^https:\/\/[^/]/.test(url) || /[\s\\?#]/.test(url) || url.split('/')[2].includes('@')) {
    throw new Error('请输入 HTTPS 地址，不含账号、密码、查询参数或片段');
  }
  try {
    new URL(url);
  } catch {
    throw new Error('请检查服务器域名和端口');
  }
  return url;
}

export function initServers(native, run) {
  const manage = document.querySelector('#manage');
  const add = document.querySelector('#add');
  const retry = document.querySelector('#retry');
  const manager = document.querySelector('#manager');
  const editor = document.querySelector('#editor');
  const confirm = document.querySelector('#confirm');
  const list = document.querySelector('#servers');
  const template = document.querySelector('#server-row');
  const addAnother = document.querySelector('#add-another');
  const form = editor.querySelector('form');
  const urlInput = form.querySelector('#url');
  let servers = [];
  let current;
  let removing;

  function render(error) {
    document.querySelector('#workspace-name').textContent = error
      ? '无法读取服务器' : current?.name || '连接工作台';
    document.querySelector('#address').textContent = error || current?.url || '添加你的 Koma Studio HTTPS 地址';
    document.querySelector('#current-label').hidden = !current;
    document.querySelector('#login').hidden = !current;
    document.querySelector('#open').hidden = !current;
    document.querySelector('#share').disabled = !current;
    document.querySelector('#notify').disabled = !current;
    manage.hidden = !current;
    add.hidden = Boolean(current || error);
    retry.hidden = !error;
  }

  async function refresh() {
    try {
      const result = await native.servers();
      servers = result.items || [];
      current = servers.find(item => item.url === result.selected) || servers[0];
      if (current && current.url !== result.selected) await native.select({ url: current.url });
      render();
    } catch (error) {
      servers = [];
      current = undefined;
      manager.close();
      render(error.code === 'UNIMPLEMENTED' ? '' : error.message || '请重试');
    }
  }

  function showDialog(dialog) {
    dialog.querySelector('[role="alert"]').textContent = '';
    dialog.showModal();
  }

  function renderList() {
    document.querySelector('#count').textContent = `${servers.length} / ${limit}`;
    addAnother.disabled = servers.length >= limit;
    list.replaceChildren(...servers.map(item => {
      const row = template.content.firstElementChild.cloneNode(true);
      row.querySelector('strong').textContent = item.name || defaultName;
      row.querySelector('[dir]').textContent = item.url;
      const choose = row.querySelector('.choose');
      choose.setAttribute('aria-current', String(item === current));
      choose.addEventListener('click', () => run(async () => {
        if (item !== current) await native.select({ url: item.url });
        current = item;
        render();
        manager.close();
      }, manager));

      const remove = row.querySelector('.remove');
      remove.setAttribute('aria-label', `移除 ${item.name} ${item.url}`);
      remove.addEventListener('click', () => {
        removing = item;
        document.querySelector('#remove-name').textContent = item.name || defaultName;
        document.querySelector('#remove-address').textContent = item.url;
        showDialog(confirm);
      });
      return row;
    }));
  }

  manage.addEventListener('click', () => {
    renderList();
    showDialog(manager);
    list.querySelector('[aria-current="true"]')?.focus();
  });

  function showEditor() {
    form.reset();
    showDialog(editor);
  }

  add.addEventListener('click', showEditor);
  addAnother.addEventListener('click', showEditor);
  form.addEventListener('submit', event => {
    event.preventDefault();
    run(async () => {
      const url = parseAddress(urlInput.value);
      const name = form.querySelector('#name').value.trim() || defaultName;
      if (servers.some(item => item.url === url)) {
        throw new Error('此地址已保存，请在列表中选择');
      }
      await native.add({ url, name });
      editor.close();
      manager.close();
      await refresh();
    }, editor);
  });

  document.querySelector('#remove').addEventListener('click', () => run(async () => {
    await native.remove({ url: removing.url });
    confirm.close();
    try {
      // Android selects the first entry after every removal.
      if (removing !== current) await native.select({ url: current.url });
    } finally {
      await refresh();
      if (current) renderList();
      else manager.close();
    }
  }, confirm));

  for (const dialog of [manager, editor, confirm]) {
    dialog.querySelector('[data-close]').addEventListener('click', () => dialog.close());
    dialog.addEventListener('cancel', event => {
      if (dialog.hasAttribute('aria-busy')) event.preventDefault();
    });
  }
  retry.addEventListener('click', () => run(refresh));
  run(refresh);
}
