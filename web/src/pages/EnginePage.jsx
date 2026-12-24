import React, { useState } from 'react';
import { Sliders } from 'lucide-react';
import NodePool from '../components/NodePool.jsx';
import ChannelPicker from '../components/channels/ChannelPicker.jsx';
import ClientEndpoints from '../components/channels/ClientEndpoints.jsx';
import ConnectionSettings from '../components/channels/ConnectionSettings.jsx';
import PowerPolicy from '../components/channels/PowerPolicy.jsx';
import RuntimeStatus from '../components/channels/RuntimeStatus.jsx';
import FirstImageGuide from '../components/channels/FirstImageGuide.jsx';
import '../styles/channels.css';

export default function EnginePage({
  onCreate,
  onSample,
  onGallery,
  jobs = [],
  notebookEntry,
  onCloseNotebook,
  onSelectNotebook,
  onSelectChannel,
  onOpenProbe,
  onOpenDownload,
  onDeployModel,
  onOpenDrive,
  onOpenTemplates,
  status,
  powerData,
  edgeConfig,
  engineSetup,
  switchingProvider = false,
  onSwitchProvider,
  onSaveEngineSetup,
  onRefreshEngine,
  onPowerAction,
  onSavePolicy,
  onToast,
}) {
  const [saving, setSaving] = useState('');
  const busy = switchingProvider || Boolean(saving);
  const provider = status?.runtime_provider || edgeConfig?.currentProvider || 'kaggle';
  const currentPower = powerData?.runtime_provider && powerData.runtime_provider !== provider ? null : powerData;
  const managed = status?.runtime_managed !== false;
  const direct = !managed && ['local', 'amd', 'modelscope'].includes(provider);
  const isCloudflare = edgeConfig?.deployment === 'cloudflare';
  const editable = engineSetup?.editable && !isCloudflare;
  const configured = provider === 'colab'
    ? engineSetup?.colab?.managed_ready
    : engineSetup?.kaggle?.configured && (engineSetup?.kaggle?.batch_ready || Boolean(engineSetup?.kaggle?.auto_tunnel_ready));
  const canStart = managed && (!editable || Boolean(configured));
  const runtime = typeof window !== 'undefined' && window.KomaRuntimeStatus;
  const view = runtime?.presentation?.(status || {}, edgeConfig || {}) || { error: status?.last_error || '' };

  function selectChannel(target) {
    const managedTarget = target === 'kaggle' || target === 'colab';
    const link = status?.provider_links?.[target] ?? edgeConfig?.providerBases?.[target];
    if (managedTarget && target !== provider && !link && !status?.single_panel_switch && !editable) {
      onToast?.(`当前部署未启用 ${target === 'colab' ? 'Colab' : 'Kaggle'}，请先配置平台授权。`, 'bad');
      return;
    }
    onSelectChannel(target);
  }

  return (
    <div className="ms-deploy ms-channels">
      <ChannelPicker
        provider={provider} direct={direct} notebookProvider={notebookEntry?.provider}
        busy={busy} onSwitchProvider={onSwitchProvider}
        onSelectChannel={onSelectChannel && selectChannel} onSelectNotebook={onSelectNotebook} onCloseNotebook={onCloseNotebook}
        onDeployModel={onDeployModel} onOpenProbe={onOpenProbe} onOpenDrive={onOpenDrive} onOpenTemplates={onOpenTemplates}
      />
      {notebookEntry ? (
        <>
          <NodePool key={notebookEntry.provider} notebookProvider={notebookEntry.provider} deployment={notebookEntry}
            onToast={onToast} onCreate={onCreate} onDeployModel={onDeployModel} onOpenDownload={onOpenDownload}
            onOpenProbe={onOpenProbe} onOpenTemplates={onOpenTemplates} />
          <ClientEndpoints onToast={onToast} isCloudflare={isCloudflare} />
        </>
      ) : (
        <>
          {managed && ['kaggle', 'colab'].includes(provider) && !engineSetup?.force_url && (
            <FirstImageGuide key={provider + Boolean(engineSetup)} provider={provider} status={status || {}}
              power={currentPower} setup={engineSetup} cloud={isCloudflare} jobs={jobs} onSample={onSample}
              onCreate={onCreate} onGallery={onGallery} onOpenTemplates={onOpenTemplates} />
          )}
          <RuntimeStatus status={status || {}} view={view} provider={provider} direct={direct} managed={managed}
            canStart={canStart} isCloudflare={isCloudflare} startup={currentPower?.startup} busy={busy}
            onPowerAction={onPowerAction} onCreate={onCreate} />
          {!direct && (
            <>
              {isCloudflare && (
                <div className="ms-channel-setup-link">
                  <a className="ms-btn" href="setup"><Sliders size={15} /> 配置平台授权</a>
                </div>
              )}
              {editable && (
                <ConnectionSettings key={`connection-${provider}`} provider={provider} engineSetup={engineSetup} canStart={canStart}
                  disabled={busy} saving={saving === 'connection'} onSaving={setSaving}
                  onSaveEngineSetup={onSaveEngineSetup} onRefreshEngine={onRefreshEngine} onToast={onToast} />
              )}
              <PowerPolicy key={`policy-${provider}`} managed={managed} powerData={currentPower} statusPolicy={status?.power_policy}
                disabled={busy} saving={saving === 'policy'} onSaving={setSaving}
                edgeConfig={edgeConfig} policyHint={view.policyHint} onSavePolicy={onSavePolicy} onToast={onToast} />
              <ClientEndpoints onToast={onToast} isCloudflare={isCloudflare} />
            </>
          )}
        </>
      )}
    </div>
  );
}
