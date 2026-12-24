import React, { useEffect, useState } from 'react';
import { Cable, Settings2, Unplug } from 'lucide-react';
import EnginePage from './EnginePage.jsx';
import NodePool from '../components/NodePool.jsx';
import BackupPanel from '../components/BackupPanel.jsx';
import GeneralSettings from '../components/settings/GeneralSettings.jsx';
import DownloadCredentials from '../components/settings/DownloadCredentials.jsx';
import ModelSettings from '../components/settings/ModelSettings.jsx';
import Notifications from '../components/settings/Notifications.jsx';
import ServerAddresses from '../components/settings/ServerAddresses.jsx';
import Usage from '../components/settings/Usage.jsx';

const generalTabs = [
  ['general', '工作台'], ['notifications', '通知'], ['backup', '备份迁移'], ['servers', '服务器'],
];
const channelTabs = [
  ['platform', '平台连接'], ['nodes', '算力池'], ['models', '模型与预算'], ['usage', 'CU 账本'], ['credentials', '下载权限'],
];

export default function SettingsCenter({
  channels, onNavigate, prefillLlmTemplate, onConsumeTemplate, cloudConfig, onOpenCloudConfig,
  durable, concurrency, maxConcurrency, onChangeConcurrency, ...engine
}) {
  const [template] = useState(prefillLlmTemplate);
  const [view, setView] = useState(template ? 'models' : channels ? 'platform' : 'general');
  const { edgeConfig, notebookEntry, onToast, onOpenProbe, onOpenDownload, onOpenTemplates, onExternalSettings } = engine;
  const isCloudflare = edgeConfig.deployment === 'cloudflare';
  const tabs = channels ? channelTabs : generalTabs;

  useEffect(() => {
    if (prefillLlmTemplate) onConsumeTemplate();
  }, [prefillLlmTemplate, onConsumeTemplate]);

  return (
    <div className="ms-settings">
      <div className="ms-settings-head">
        <h1>设置中心</h1>
        <div className="ms-seg" role="group" aria-label="设置分类">
          <button type="button" className={`ms-seg-btn${!channels ? ' active' : ''}`} aria-pressed={!channels}
            onClick={() => onNavigate('settings')}><Settings2 size={16} />通用设置</button>
          <button type="button" className={`ms-seg-btn${channels ? ' active' : ''}`} aria-pressed={channels}
            onClick={() => onNavigate('engine')}><Cable size={16} />渠道设置</button>
        </div>
        {channels && (
          <button type="button" className="ms-btn ms-api-link" onClick={onExternalSettings}>
            <Unplug size={15} />外部 API
          </button>
        )}
      </div>
      <div className="ms-settings-tabs" role="tablist" aria-label={channels ? '渠道设置' : '通用设置'}>
        {tabs.map(([id, name]) => (
          <button key={id} type="button" role="tab" aria-selected={view === id} onClick={() => setView(id)}>{name}</button>
        ))}
      </div>
      <div className="ms-settings-content" role="tabpanel" aria-label={tabs.find(([id]) => id === view)?.[1]}>
        {view === 'general' && (
          <GeneralSettings deployment={edgeConfig.deployment} cloudConfig={cloudConfig} onOpenCloudConfig={onOpenCloudConfig}
            durable={durable} concurrency={concurrency} maxConcurrency={maxConcurrency}
            onChangeConcurrency={onChangeConcurrency} onToast={onToast} onNavigate={onNavigate} />
        )}
        {view === 'notifications' && <Notifications onToast={onToast} />}
        {view === 'backup' && <BackupPanel onToast={onToast} />}
        {view === 'servers' && <ServerAddresses />}
        {view === 'platform' && <EnginePage {...engine} />}
        {view === 'nodes' && <NodePool onToast={onToast} onOpenDownload={onOpenDownload} onOpenProbe={onOpenProbe}
          onCreate={engine.onCreate} onDeployModel={engine.onDeployModel} onOpenTemplates={onOpenTemplates} />}
        {view === 'models' && <ModelSettings notebookProvider={notebookEntry?.provider} isCloudflare={isCloudflare}
          prefillLlmTemplate={template} onOpenTemplates={onOpenTemplates} onToast={onToast} />}
        {view === 'usage' && <Usage onToast={onToast} />}
        {view === 'credentials' && <DownloadCredentials onToast={onToast} />}
      </div>
    </div>
  );
}
