import React, { useEffect, useRef, useState } from 'react';
import { StudioApi, resolveGalleryImageUrl } from '../api.js';
import { imagePayload, imageResult, services } from '../externalApi.js';
import { createImageQueue } from '../externalQueue.js';

const labels = { queued: '等待中', running: '生成中', saving: '保存中', cancelled: '已取消', failed: '失败', done: '已生成' };

async function asPng(file) {
  if (file.type === 'image/png') return file;
  const image = await createImageBitmap(file);
  try {
    const canvas = document.createElement('canvas');
    canvas.width = image.width;
    canvas.height = image.height;
    canvas.getContext('2d').drawImage(image, 0, 0);
    const png = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
    if (!png) throw new Error('图片转换失败');
    return new File([png], 'external.png', { type: 'image/png' });
  } finally { image.close(); }
}

export async function generateExternal(job, signal, saving) {
  const { config, options } = job;
  const response = await fetch('api/studio/external/image', {
    method: 'POST', signal, credentials: 'same-origin', cache: 'no-store', headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ revision: config.revision, payload: imagePayload(config, options) }),
  });
  const { file, url } = await imageResult(response, signal);
  if (url) return { url, warning: '无法读取跨域图片，请打开临时链接保存' };
  saving();
  try {
    const { item } = await StudioApi.importGalleryImage(await asPng(file), { external: true, prompt: options.prompt, negative: options.negative, tags: [config.protocol] });
    return { item, url: resolveGalleryImageUrl(item), warning: item.cloud_sync_failed ? '云同步失败，可从图库重试' : '' };
  } catch (error) {
    return { url: URL.createObjectURL(file), warning: `入库失败，请下载原图。${error.message}` };
  }
}

export default function ExternalImages({ config, visible, form, setForm, onSaved, onOpen, onCount, onCloud, cloud }) {
  const [jobs, setJobs] = useState([]);
  const [limit, setLimit] = useState(2);
  const [count, setCount] = useState(1);
  const [size, setSize] = useState('1024x1024');
  const [steps, setSteps] = useState(28);
  const [scale, setScale] = useState(5);
  const [seed, setSeed] = useState('');
  const saved = useRef(onSaved);
  saved.current = onSaved;
  const [queue] = useState(() => createImageQueue(async (...args) => {
    const result = await generateExternal(...args);
    if (result.item) saved.current(result.item);
    return result;
  }, setJobs));
  const pending = jobs.filter(job => ['queued', 'running', 'saving'].includes(job.status)).length;
  useEffect(() => {
    onCount(pending);
    if (!pending) return;
    const warn = event => { event.preventDefault(); event.returnValue = ''; };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [pending, onCount]);
  if (!visible || !config) return null;
  const nai = config.protocol === 'nai';
  const sizes = nai ? ['1024x1024', '832x1216', '1216x832'] : ['1024x1024', '1024x1536', '1536x1024', 'auto'];
  const selectedSize = sizes.includes(size) ? size : sizes[0];
  const submit = event => {
    event.preventDefault();
    queue.add(config, { prompt: form.prompt.trim(), size: selectedSize, steps, scale, seed,
      negative: nai ? form.negative_prompt.trim() : '' }, count);
  };
  return <div className="ms-external-columns ms-external-draw">
    <form className="ms-stack ms-card" onSubmit={submit}>
      <div className="ms-card-head"><h2>{services.image[config.protocol][0]}</h2><span className="ms-tag">{config.model}</span></div>
      <label>提示词<textarea className="ms-textarea" rows={6} value={form.prompt} required onChange={event => setForm({ ...form, prompt: event.target.value })}/></label>
      {nai && <><label>负向提示词<textarea className="ms-textarea" value={form.negative_prompt} onChange={event => setForm({ ...form, negative_prompt: event.target.value })}/></label>
        <div className="ms-external-fields">
          <label>步数<input className="ms-input" required type="number" min="1" max="50" value={steps} onChange={event => setSteps(Number(event.target.value))}/></label>
          <label>引导强度<input className="ms-input" required type="number" min="0" max="20" step="0.1" value={scale} onChange={event => setScale(Number(event.target.value))}/></label>
          <label>种子<input className="ms-input" type="number" min="0" max="4294967295" placeholder="随机" value={seed} onChange={event => setSeed(event.target.value)}/></label>
        </div></>}
      <div className="ms-external-fields">
        <label>尺寸<select className="ms-select" value={selectedSize} onChange={event => setSize(event.target.value)}>{sizes.map(value => <option key={value}>{value}</option>)}</select></label>
        <label>张数<select className="ms-select" value={count} onChange={event => setCount(Number(event.target.value))}>{[1,2,3,4,6,8].map(value => <option key={value}>{value}</option>)}</select></label>
        <label>并发<select className="ms-select" value={limit} onChange={event => { setLimit(Number(event.target.value)); queue.setLimit(event.target.value); }}>{[1,2,3,4].map(value => <option key={value}>{value}</option>)}</select></label>
      </div>
      <button className="ms-btn ms-btn-primary" disabled={!form.prompt.trim() || pending + count > 32}>加入队列 · {count} 张</button>
      <p className="ms-hint">每张单独计费。仅文生图，不使用节点工作流和 LoRA。最多 32 张待完成。可切换页面，刷新或关闭会中断任务，取消后服务商仍可能计费。</p>
      <button type="button" className="ms-btn ms-btn-sm" onClick={onCloud}>云端图库 · {cloud?.enabled && cloud.auto_sync ? '已开启自动同步' : '配置自动同步'}</button>
    </form>
    <section className="ms-card ms-stack"><div className="ms-card-head"><h2>外部生图队列 · {pending} 待完成</h2>
      <button className="ms-btn ms-btn-sm" disabled={jobs.length === pending} onClick={() => {
        for (const job of jobs) if (job.result?.url.startsWith('blob:')) URL.revokeObjectURL(job.result.url);
        queue.clear();
      }}>清理记录</button></div>
      {!jobs.length && <p className="ms-hint">生成后自动保存到项目图库。开启云端同步后，每张图都会显示同步结果。</p>}
      <div className="ms-external-results">{[...jobs].reverse().map(({ id, status, options, result, error }) =>
        <article className="ms-stack" key={id}>
          <div className="ms-row"><strong>#{id} · {labels[status]}</strong>
            {['queued','running'].includes(status) && <button className="ms-btn ms-btn-sm" onClick={() => queue.cancel(id)}>取消</button>}
            {result?.item && <span className="ms-tag good">{result.item.cloud_url ? '已同步云端' : '已入库'}</span>}</div>
          {result?.item ? <button className="ms-btn" onClick={() => onOpen(result.item)}><img src={result.url} alt={options.prompt} loading="lazy"/></button>
            : result && <a href={result.url} target="_blank" rel="noreferrer" download>保存原图</a>}
          {(error || result?.warning) && <span className="ms-alert bad">{error || result.warning}</span>}
          <small title={options.prompt}>{options.prompt}</small>
        </article>)}</div>
    </section>
  </div>;
}
