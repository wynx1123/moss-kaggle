import React, { useEffect, useState } from 'react';
import { Check, ChevronDown, ListChecks } from 'lucide-react';
import { StudioApi } from '../../api.js';
import { firstImageConnection, firstImageProgress, modelSpace } from '../../firstImage.js';

function Step({ index, done, title, detail, children }) {
  return (
    <li>
      <span className={done ? 'is-done' : ''} aria-label={done ? '已完成' : undefined}>
        {done ? <Check size={14} aria-hidden="true" /> : index}
      </span>
      <div><strong>{title}</strong><p className="ms-hint">{detail}</p></div>
      {children}
    </li>
  );
}

function locate(id) {
  const section = document.getElementById(id);
  if (!section) return;
  if (section.tagName === 'DETAILS') section.open = true;
  section.scrollIntoView({ block: 'center' });
  (section.querySelector('summary') || section).focus({ preventScroll: true });
}

function DiskSpace({ ready, provider, config, demo, onOpenTemplates }) {
  const [reading, setReading] = useState(false);
  const [free, setFree] = useState();
  async function check() {
    setReading(true);
    try {
      const data = await StudioApi.getCacheStatus('primary');
      setFree(data?.free_bytes ?? null);
    } catch { setFree(null); }
    finally { setReading(false); }
  }
  return (
    <Step index="03" title="模型与磁盘" done={demo}
      detail={modelSpace(provider, config, free, demo) + (free === null ? '，请在负载探针复查' : '')}>
      {ready && !demo
        ? <button type="button" className="ms-btn" disabled={reading} onClick={check}>{reading ? '读取中…' : '读取磁盘'}</button>
        : <button type="button" className="ms-btn" onClick={onOpenTemplates}>查看模型</button>}
    </Step>
  );
}

export default function FirstImageGuide({
  provider, status, power, setup, cloud, jobs, onCreate, onSample, onGallery, onOpenTemplates,
}) {
  const ready = status.phase === 'ready';
  const demo = Boolean(setup?.demo);
  const config = setup?.[provider];
  const { account, authorized, linked, callback } = firstImageConnection(provider, config, ready, demo, cloud);
  const { name, released } = firstImageProgress(jobs, provider, status, power, cloud);
  const [expanded, setExpanded] = useState(() => Boolean(setup?.editable && (!authorized || !linked)));
  const [cache, setCache] = useState(null);
  useEffect(() => {
    let current = true;
    setCache(null);
    if (expanded && name) {
      StudioApi.checkOriginal(provider, name).then(result => {
        if (current) setCache({ name, cached: result.cached });
      }).catch(() => { if (current) setCache({ name }); });
    }
    return () => { current = false; };
  }, [expanded, name, provider, status.phase]);
  const cached = Boolean(name && cache?.name === name && cache.cached === true);
  const summary = demo ? '离线演示' : !authorized || !linked ? '检查连接' : name ? (released ? '核对原图' : '核对释放状态') : '从连接到释放 GPU';
  const configure = cloud ? <a className="ms-btn" href="setup">配置授权</a>
    : setup?.editable ? <button type="button" className="ms-btn" onClick={() => locate('channel-connection')}>连接设置</button> : null;
  const runtime = <button type="button" className="ms-btn" onClick={() => locate('channel-runtime')}>运行状态</button>;
  const original = !name ? '用主节点生成一张图，建议先试 512 × 512。'
    : cache?.name !== name ? '正在核验原图…' : cached ? '原图已缓存' : '未能确认原图已缓存，请在释放前打开图库保存原图。';
  const stop = released ? '平台已确认释放' : status.phase === 'stopping' ? '等待平台确认，请勿仅凭断开连接判断。'
    : status.phase === 'off' ? '没有本次生图的释放回执，请到平台核实。' : '确认原图已保存后释放 GPU，并等待平台回执。';
  return (
    <details className="ms-channel-section ms-first-image" open={expanded} onToggle={e => setExpanded(e.currentTarget.open)}>
      <summary><ListChecks size={17} /><span>首次生图清单</span><span className="ms-channel-summary">{summary}</span>
        <ChevronDown size={16} className="ms-channel-chevron" /></summary>
      <div className="ms-channel-body">
        <p className="ms-hint">{demo ? '下列状态均为模拟，不连接云端。' : '查看清单不会申请 GPU。启动或提交任务可能消耗平台额度。'}</p>
        <ol>
          <Step index="01" done={authorized} title="平台账号" detail={account}>{!authorized && configure}</Step>
          <Step index="02" done={linked} title="回连方式" detail={callback}>{!cloud && !demo && configure}</Step>
          <DiskSpace key={String(ready)} {...{ ready, provider, config, demo, onOpenTemplates }} />
          <Step index="04" done={cached} title="生成与保存" detail={original}>
            {name ? <button type="button" className="ms-btn" onClick={onGallery}>查看图库</button>
              : ready && status.comfy_ready !== false
                ? <button type="button" className="ms-btn" onClick={() => { onSample?.(); onCreate('image', 'primary'); }}>
                  {onSample ? '填入示例草稿' : '前往生图'}</button> : runtime}
          </Step>
          <Step index="05" done={released} title="释放算力" detail={stop}>{!released && runtime}</Step>
        </ol>
      </div>
    </details>
  );
}
