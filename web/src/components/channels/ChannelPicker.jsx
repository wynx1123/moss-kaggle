import React from 'react';
import { Activity, Cloud, Search, Sparkles } from 'lucide-react';
import { providerLabels } from '../../notebookChannels.js';

const managedChannels = [
  ['kaggle', 'Kaggle', '托管'],
  ['colab', 'Colab', '托管'],
];
const notebookChannels = [
  ['amd', 'AMD', '托管 / SSH'],
];

export default function ChannelPicker({
  provider, direct, notebookProvider, busy,
  onSelectChannel, onSelectNotebook, onCloseNotebook, onSwitchProvider,
  onDeployModel, onOpenDrive, onOpenTemplates, onOpenProbe,
}) {
  const channels = direct
    ? [['primary', providerLabels[provider], '主引擎'], ...notebookChannels]
    : [...managedChannels, ...notebookChannels];
  const active = notebookProvider || (direct ? 'primary' : provider);

  function selectChannel(key) {
    // 重选当前平台会使父组件用仅含 provider 的对象覆盖 AMD 部署模板。
    if (key === active) return;
    if (key === 'primary') return onCloseNotebook?.();
    if (onSelectChannel) return onSelectChannel(key);
    if (key === 'modelscope' || key === 'amd') return onSelectNotebook?.({ provider: key });
    onCloseNotebook?.();
    return onSwitchProvider?.(key);
  }

  return (
    <div className="ms-channel-toolbar">
      <div className="ms-channel-picker" role="group" aria-label="选择算力平台" aria-busy={busy}>
        {channels.map(([key, label, kind]) => (
          <button key={key} type="button" aria-pressed={active === key} disabled={busy}
            onClick={() => selectChannel(key)}>
            <strong>{label}</strong>
            <span>{kind}</span>
          </button>
        ))}
      </div>
      <div className="ms-row ms-channel-tools">
        {onDeployModel && <button type="button" className="ms-btn ms-btn-primary" onClick={() => onDeployModel(notebookProvider ? { provider: notebookProvider } : { id: 'primary' })}><Search size={15} /> 搜索换模型</button>}
        {onOpenProbe && <button type="button" className="ms-btn ms-btn-ghost" onClick={onOpenProbe}><Activity size={15} /> 探测</button>}
        {!direct && onOpenDrive && <button type="button" className="ms-btn ms-btn-ghost" onClick={() => onOpenDrive()}><Cloud size={15} /> Drive</button>}
        {onOpenTemplates && <button type="button" className="ms-btn ms-btn-ghost" onClick={onOpenTemplates}><Sparkles size={15} /> 模板库</button>}
      </div>
    </div>
  );
}
