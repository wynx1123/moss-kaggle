import React from 'react';
import { Cable, Film, Image, MessageSquare, ScanSearch, Search } from 'lucide-react';
import { services } from '../externalApi.js';
import { providerLabels } from '../notebookChannels.js';

const modes = [
  ['image', '图像', Image],
  ['video', '视频', Film],
  ['seedvr2', '精修', ScanSearch],
  ['chat', '对话', MessageSquare],
];

export default function CreationToolbar({
  mode, onMode, external, routes, onRoute, onOpenExternal, externalCount, onDeployModel,
  nodes, selectedNode, onSelectNode, currentProvider, phase, children,
}) {
  const canUseExternal = mode === 'image' || mode === 'chat';
  const service = canUseExternal && external?.[mode];
  const usingExternal = Boolean(service && routes[mode]);
  const sourceLabel = mode === 'chat' ? '对话来源' : '生图来源';
  const currentNode = nodes.find(node => node.id === selectedNode);
  const showNode = !usingExternal && (nodes.length > 0 || selectedNode);
  return (
    <div className="ms-creation-bar">
      <div className="ms-creation-tabs" role="tablist" aria-label="创作工坊">
        {modes.map(([id, label, Icon]) => (
          <button key={id} type="button" role="tab" aria-selected={mode === id} onClick={() => onMode(id)}>
            <Icon size={16} />{label}
          </button>
        ))}
      </div>
      {(canUseExternal || showNode) && (
        <div className="ms-route-bar">
          {mode === 'chat' && !usingExternal && onDeployModel && (
            <button type="button" className="ms-btn ms-btn-sm ms-btn-primary" onClick={() => onDeployModel({ id: selectedNode })}>
              <Search size={14} /> 搜索换模型
            </button>
          )}
          {service && (
            <label className="ms-route-picker">
              <span>{sourceLabel}</span>
              <select className="ms-select" value={usingExternal ? 'external' : 'node'}
                onChange={event => onRoute(mode, event.target.value === 'external')}>
                <option value="node">平台节点</option>
                <option value="external">{services[mode][service.protocol]?.[0] || service.protocol} · {service.model}</option>
              </select>
            </label>
          )}
          {showNode && (
            <label className="ms-route-picker">
              <span>{mode === 'chat' ? '对话节点' : '算力节点'}</span>
              <select className="ms-select" value={selectedNode} onChange={event => onSelectNode(event.target.value)}>
                <option value="">自动调度</option>
                <option value="primary">主引擎 · {providerLabels[currentProvider] || currentProvider}{phase === 'ready' ? '（在线）' : ''}</option>
                {selectedNode && selectedNode !== 'primary' && !currentNode && (
                  <option value={selectedNode} disabled>已选节点不可用</option>
                )}
                {nodes.map(node => (
                  <option key={node.id} value={node.id}>
                    {node.name}{node.health?.online ? `（在线 · ${node.health.vram_total_gb ?? node.health.vram_gb ?? node.vram_gb ?? 0}G）` : '（离线）'}
                  </option>
                ))}
              </select>
            </label>
          )}
          {canUseExternal && (
            <button type="button" className="ms-btn ms-btn-ghost" onClick={onOpenExternal}>
              <Cable size={15} />外部 API{externalCount > 0 && ` · ${externalCount} 张处理中`}
            </button>
          )}
        </div>
      )}
      {children}
    </div>
  );
}
