import React from 'react';
import {
  Activity, Aperture, ChevronRight, FileCode2, Images, Layers, ListOrdered, PanelsTopLeft, Settings2,
} from 'lucide-react';
import { providerLabels } from '../notebookChannels.js';

const navigation = [
  { id: 'draw', label: '创作台', icon: PanelsTopLeft },
  { id: 'queue', label: '任务队列', icon: ListOrdered },
  { id: 'gallery', label: '作品图库', icon: Images },
  { id: 'workflows', label: '工作流', icon: Layers },
  { id: 'templates', label: '模板库', icon: FileCode2, desktopOnly: true },
  { id: 'probe', label: '负载探针', icon: Activity, desktopOnly: true },
  { id: 'settings', label: '设置中心', icon: Settings2 },
];

function Brand() {
  return <div className="ms-brand"><Aperture size={25} strokeWidth={2.25} />Koma Studio</div>;
}

export default function StudioNavigation({ tab, onNavigate, currentProvider, phase, phaseShort, status, onlineNodes, queueCount }) {
  const online = onlineNodes.length + Number(phase === 'ready');
  const platform = providerLabels[currentProvider] || currentProvider;
  const statusLabel = online > 1 ? `${online} 台引擎` : onlineNodes[0]?.name || platform;
  const statusDetail = online > 0 ? '在线' : phaseShort;
  const engine = (
    <button type="button" className="ms-engine-link" onClick={() => onNavigate('engine')}
      aria-label="GPU 引擎" title={[platform, status.detail, ...onlineNodes.map(node => node.name)].filter(Boolean).join(' · ')}>
      <span className={`ms-dot ${online ? 'ready' : phase}`} />
      <strong>{statusLabel}</strong>
      <span>{statusDetail}</span>
      <ChevronRight size={14} />
    </button>
  );

  const links = mobile => navigation.filter(item => !mobile || !item.desktopOnly).map(({ id, label, icon: Icon }) => {
    const selected = tab === id || (id === 'settings' && tab === 'engine');
    return (
      <button key={id} type="button" className={`ms-nav-btn${selected ? ' active' : ''}`}
        aria-current={selected ? 'page' : undefined} onClick={() => onNavigate(id)}>
        <Icon size={mobile ? 20 : 18} strokeWidth={selected ? 2.2 : 1.8} />
        <span>{label}</span>
        {id === 'queue' && queueCount > 0 && <span className="ms-nav-badge">{queueCount}</span>}
      </button>
    );
  });

  return (
    <>
      <aside className="ms-sidebar">
        <Brand />
        <nav className="ms-nav" aria-label="主导航">{links(false)}</nav>
        {window.KOMA_DEMO_MODE && <small className="ms-demo-note">离线演示 · 仅本机保存</small>}
        {engine}
      </aside>
      <header className="ms-mobile-header"><Brand />{window.KOMA_DEMO_MODE && <small className="ms-demo-note">离线演示</small>}{engine}</header>
      <nav className="ms-mobile-nav" aria-label="主导航">{links(true)}</nav>
    </>
  );
}
