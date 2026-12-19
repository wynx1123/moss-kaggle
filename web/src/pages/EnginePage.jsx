import React, { useEffect, useRef, useState } from 'react';
import {
  Power, Cpu, ExternalLink, ShieldCheck, Copy, Sliders, Cloud,
  KeyRound, Upload, CheckCircle2, AlertTriangle, Link2, Trash2, Download, Lock,
  Users, Sparkles, Terminal, Search,
} from 'lucide-react';
import { StudioApi } from '../api.js';
import { providerLabels } from '../notebookChannels.js';
import StudioEngine from '../components/StudioEngine.jsx';
import NodePool from '../components/NodePool.jsx';

const PHASE_NAMES = {
  off: '已关机',
  checking: '正在核对平台状态',
  booting: '开机申请 GPU 中',
  deploying: '部署运行环境与模型',
  ready: '已就绪',
  stopping: '正在等待平台确认释放',
  error: '运行异常',
};

export default function EnginePage({
  onExternalSettings,
  onCreate,
  notebookEntry,
  onCloseNotebook,
  onSelectNotebook,
  onSelectChannel,
  onOpenProbe,
  onOpenDownload,
  onDeployModel,
  onOpenDrive,
  onOpenTemplates,
  prefillLlmTemplate = null,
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
  const view = typeof window !== 'undefined' && window.KomaRuntimeStatus
    ? window.KomaRuntimeStatus.presentation(status || {}, edgeConfig || {})
    : {
        provider: status?.runtime_provider || edgeConfig?.currentProvider || 'kaggle',
        label: (status?.runtime_provider || edgeConfig?.currentProvider) === 'colab' ? 'Colab' : 'Kaggle',
        error: status?.last_error || '',
        showStopLink: false,
        stopLink: '',
        stopLabel: '',
        stopHint: '',
        powerSummary: '',
        policyHint: '',
      };

  const [policy, setPolicy] = useState({
    auto_start: true,
    idle_minutes: 30,
    startup_minutes: 25,
    max_runtime_minutes: 180,
  });
  const [saving, setSaving] = useState(false);

  // Single-panel credential & engine setup state
  const [kaggleUsername, setKaggleUsername] = useState('');
  const [kaggleKey, setKaggleKey] = useState('');
  const [kernel, setKernel] = useState('');
  const [modelDataset, setModelDataset] = useState('');
  const [publicUrl, setPublicUrl] = useState('');
  const [colabJson, setColabJson] = useState('');
  const [colabAccel, setColabAccel] = useState('T4');
  const [colabHighRam, setColabHighRam] = useState(false);
  const [colabAutoQueue, setColabAutoQueue] = useState(false);
  const [colabMinVramGb, setColabMinVramGb] = useState(0);
  const [colabDualPort, setColabDualPort] = useState(false);
  const [forceUrl, setForceUrl] = useState('');
  const [savingSetup, setSavingSetup] = useState(false);

  // Web-native Colab OAuth2 PKCE wizard + multi-account vault + password-gated portable export
  const [oauthFlow, setOauthFlow] = useState(null);
  const [oauthCode, setOauthCode] = useState('');
  const [oauthLabel, setOauthLabel] = useState('');
  const [oauthCustomClient, setOauthCustomClient] = useState('');
  const [oauthBusy, setOauthBusy] = useState(false);
  const [freshCreds, setFreshCreds] = useState(null);
  const [exportPassword, setExportPassword] = useState('');
  const [exportAccountId, setExportAccountId] = useState('');
  const [exportBusy, setExportBusy] = useState(false);
  const [accountBusyId, setAccountBusyId] = useState('');

  const kaggleFileRef = useRef(null);
  const colabFileRef = useRef(null);

  const downloadJsonText = (filename, jsonText) => {
    const blob = new Blob([jsonText], { type: 'application/json;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  const handleStartColabOAuth = async () => {
    setOauthBusy(true);
    try {
      const payload = oauthCustomClient.trim() ? { client_config: oauthCustomClient.trim() } : {};
      const res = await StudioApi.startColabOAuth(payload);
      setOauthFlow(res);
      setOauthCode('');
      setFreshCreds(null);
      onToast?.('Google OAuth2 授权链接已生成（10 分钟内有效）', 'good');
    } catch (err) {
      onToast?.(err.message, 'bad');
    } finally {
      setOauthBusy(false);
    }
  };

  const handleExchangeColabOAuth = async () => {
    if (!oauthFlow?.flow_id) {
      onToast?.('请先点击「生成 Google 授权链接」', 'bad');
      return;
    }
    if (!oauthCode.trim()) {
      onToast?.('请先粘贴 Google 页面显示的授权码', 'bad');
      return;
    }
    setOauthBusy(true);
    try {
      const res = await StudioApi.exchangeColabOAuth({
        flow_id: oauthFlow.flow_id,
        code: oauthCode.trim(),
        label: oauthLabel.trim() || undefined,
        save: true,
        return_credentials: true,
      });
      setOauthFlow(null);
      setOauthCode('');
      setOauthLabel('');
      if (res?.credentials) setFreshCreds(res.credentials);
      await onRefreshEngine?.();
      if (res?.warnings?.length) {
        onToast?.(res.warnings[0], 'normal');
      } else {
        onToast?.('Colab OAuth2 授权成功并已加入账号库，可直接下载便携凭据用于 VPS / Cloudflare', 'good');
      }
    } catch (err) {
      onToast?.(err.message, 'bad');
    } finally {
      setOauthBusy(false);
    }
  };

  const handleExportColabCreds = async () => {
    if (!exportPassword) {
      onToast?.('请输入当前控制台登录密码以复验身份', 'bad');
      return;
    }
    setExportBusy(true);
    try {
      const jsonText = await StudioApi.exportColabCredentials(exportPassword, exportAccountId);
      setExportPassword('');
      downloadJsonText('colab-credentials.json', jsonText);
      onToast?.('身份验证通过，已下载便携 colab-credentials.json', 'good');
    } catch (err) {
      onToast?.(err.message, 'bad');
    } finally {
      setExportBusy(false);
    }
  };

  const handleActivateColabAccount = async (accountId) => {
    setAccountBusyId(accountId);
    try {
      await StudioApi.activateColabAccount(accountId);
      await onRefreshEngine?.();
      onToast?.('已切换当前使用的 Colab 账号', 'good');
    } catch (err) {
      onToast?.(err.message, 'bad');
    } finally {
      setAccountBusyId('');
    }
  };

  const handleRenameColabAccount = async (acc) => {
    const next = typeof window !== 'undefined' ? window.prompt('请输入新的账号备注名称：', acc.label || '') : '';
    if (!next || !next.trim() || next.trim() === acc.label) return;
    setAccountBusyId(acc.id);
    try {
      await StudioApi.renameColabAccount(acc.id, next.trim());
      await onRefreshEngine?.();
      onToast?.('账号备注已更新', 'good');
    } catch (err) {
      onToast?.(err.message, 'bad');
    } finally {
      setAccountBusyId('');
    }
  };

  const handleDeleteColabAccount = async (acc) => {
    if (typeof window !== 'undefined' && !window.confirm(`确认移除 Colab 账号「${acc.label}」？`)) return;
    setAccountBusyId(acc.id);
    try {
      await StudioApi.deleteColabAccount(acc.id);
      await onRefreshEngine?.();
      onToast?.(`已移除 Colab 账号「${acc.label}」`, 'good');
    } catch (err) {
      onToast?.(err.message, 'bad');
    } finally {
      setAccountBusyId('');
    }
  };

  useEffect(() => {
    if (powerData?.settings) {
      setPolicy({
        auto_start: Boolean(powerData.settings.auto_start),
        idle_minutes: Number(powerData.settings.idle_minutes ?? 30),
        startup_minutes: Number(powerData.settings.startup_minutes ?? 25),
        max_runtime_minutes: Number(powerData.settings.max_runtime_minutes ?? 180),
      });
    }
  }, [powerData?.settings]);

  useEffect(() => {
    if (!engineSetup) return;
    setKaggleUsername(engineSetup.kaggle?.username || '');
    setKernel(engineSetup.kaggle?.kernel || '');
    setModelDataset(engineSetup.kaggle?.model_dataset || 'huggingface');
    setPublicUrl(engineSetup.kaggle?.public_url || '');
    setColabAccel(engineSetup.colab?.accelerator || 'T4');
    setColabHighRam(Boolean(engineSetup.colab?.high_ram));
    setColabAutoQueue(Boolean(engineSetup.colab?.auto_queue));
    setColabMinVramGb(Number(engineSetup.colab?.min_vram_gb || 0));
    setColabDualPort(Boolean(engineSetup.colab?.dual_port));
    setForceUrl(engineSetup.force_url || '');
  }, [engineSetup]);

  const baseHref = typeof document !== 'undefined' ? new URL('.', document.baseURI).href.replace(/\/$/, '') : '';
  const isCloudflare = edgeConfig?.deployment === 'cloudflare';
  const managed = status?.runtime_managed !== false;
  const provider = status?.runtime_provider || edgeConfig?.currentProvider || 'kaggle';
  const isColab = provider === 'colab';
  const phase = status?.phase || 'checking';
  const activity = powerData?.activity;
  const startup = powerData?.startup || {};
  const editableSetup = Boolean(engineSetup?.editable && !isCloudflare);

  const idleLabel = (typeof window !== 'undefined' && window.KomaRuntimeStatus?.powerBadge && powerData)
    ? window.KomaRuntimeStatus.powerBadge(powerData, edgeConfig)
    : (activity?.pending > 0
      ? `${activity.pending} 项任务运行中 · 暂停空闲计时`
      : activity?.ready
        ? policy.idle_minutes
          ? `空闲关机剩余 ${Math.max(0, Math.ceil((policy.idle_minutes * 60 - (activity.idle_seconds || 0)) / 60))} 分钟`
          : '空闲关机已关闭'
        : PHASE_NAMES[phase] || phase);
  const phaseBadgeText = view.queued && view.phaseLabel ? view.phaseLabel : (PHASE_NAMES[phase] || phase);

  const handleSave = async (e) => {
    e.preventDefault();
    setSaving(true);
    try {
      await onSavePolicy(policy);
      onToast?.('自动开关机策略已保存', 'good');
    } catch (err) {
      onToast?.(err.message, 'bad');
    } finally {
      setSaving(false);
    }
  };

  const handleImportKaggleFile = async (e) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    try {
      const text = await file.text();
      const parsed = JSON.parse(text);
      if (!parsed.username || !parsed.key) {
        throw new Error('文件中缺少 username 或 key 字段');
      }
      setKaggleUsername(String(parsed.username));
      setKaggleKey(String(parsed.key));
      if (!kernel || kernel === kaggleUsername + '/koma-studio') {
        setKernel(`${parsed.username}/koma-studio`);
      }
      onToast?.(`已读取 kaggle.json（账户：${parsed.username}），请点击「保存配置」生效`, 'good');
    } catch (err) {
      onToast?.(`读取 kaggle.json 失败：${err.message}`, 'bad');
    }
  };

  const handleImportColabFile = async (e) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    try {
      const text = await file.text();
      const parsed = JSON.parse(text);
      if (parsed.type !== 'authorized_user' || !parsed.refresh_token) {
        throw new Error('请选择 authorized_user 格式的 colab-credentials.json');
      }
      setColabJson(text);
      onToast?.('已读取 Colab OAuth 凭据文件，请点击「保存配置」生效', 'good');
    } catch (err) {
      onToast?.(`读取 Colab 凭据失败：${err.message}`, 'bad');
    }
  };

  const handleSubmitSetup = async (e) => {
    e.preventDefault();
    if (!onSaveEngineSetup) return;
    setSavingSetup(true);
    try {
      const payload = {
        runtime_provider: provider,
        force_url: forceUrl.trim(),
      };
      if (!isColab) {
        if (kaggleUsername.trim() && kaggleKey.trim()) {
          payload.kaggle_username = kaggleUsername.trim();
          payload.kaggle_key = kaggleKey.trim();
        }
        if (kernel.trim() || kaggleUsername.trim()) payload.kernel = kernel.trim() || kaggleUsername.trim() + '/koma-studio';
        if (modelDataset.trim()) payload.model_dataset = modelDataset.trim();
        payload.public_url = publicUrl.trim();
      } else {
        if (colabJson.trim()) payload.colab_json = colabJson.trim();
        payload.colab_accelerator = colabAccel;
        payload.colab_high_ram = colabHighRam;
        payload.colab_auto_queue = colabAutoQueue;
        payload.colab_min_vram_gb = Number(colabMinVramGb) || 0;
        payload.colab_dual_port = colabDualPort;
      }
      await onSaveEngineSetup(payload);
      setKaggleKey('');
      setColabJson('');
    } catch (err) {
      onToast?.(err.message, 'bad');
    } finally {
      setSavingSetup(false);
    }
  };

  const handleClearCreds = async (which) => {
    if (!onSaveEngineSetup) return;
    setSavingSetup(true);
    try {
      await onSaveEngineSetup(which === 'colab' ? { clear_colab_creds: true } : { clear_kaggle_creds: true });
    } catch (err) {
      onToast?.(err.message, 'bad');
    } finally {
      setSavingSetup(false);
    }
  };

  const direct = !managed && ['local', 'amd', 'modelscope'].includes(provider);
  const active = notebookEntry?.provider || provider;
  const canStart = managed && (!editableSetup || (isColab ? engineSetup?.colab?.managed_ready
    : engineSetup?.kaggle?.configured && engineSetup?.kaggle?.batch_ready));
  const channelButtons = [
    ['kaggle', 'Kaggle', '托管'], ['colab', 'Colab', '托管'],
    ['modelscope', '魔搭', 'Notebook'], ['amd', 'AMD', 'Notebook'],
  ];

  const handlePickChannel = (key) => {
    if (onSelectChannel) {
      onSelectChannel(key);
      return;
    }
    if (key === 'modelscope' || key === 'amd') {
      onSelectNotebook?.({ provider: key });
    } else {
      onCloseNotebook?.();
      void onSwitchProvider?.(key);
    }
  };

  const header = (
    <>
      <div className="ms-page-head">
        <div>
          <span className="ms-eyebrow">KOMA / COMPUTE</span>
          <h1>{direct && !notebookEntry ? providerLabels[provider] : '模型部署'}</h1>
        </div>
        <div className="ms-row">
          {onDeployModel && <button type="button" className="ms-btn ms-btn-primary" onClick={() => onDeployModel(notebookEntry ? { provider: active } : { id: 'primary' })}>
            <Search size={15} /> 搜索换模型
          </button>}
          {onOpenDrive && !direct && <button className="ms-btn ms-btn-ghost ms-btn-sm" type="button" onClick={() => onOpenDrive()}><Cloud size={14} /> Drive</button>}
          {onOpenTemplates && <button className="ms-btn ms-btn-sm" type="button" onClick={onOpenTemplates}><Sparkles size={14} /> 模板库</button>}
        </div>
      </div>
      {direct && (provider === 'local' || notebookEntry) && (
        <div className="ms-platforms" role="group" aria-label="选择算力平台" style={{ gridTemplateColumns: 'repeat(2, minmax(0, 1fr))' }}>
          <button type="button" aria-pressed={!notebookEntry} onClick={onCloseNotebook}>
            <strong>{providerLabels[provider]}</strong><span>主引擎</span>
          </button>
          <button type="button" aria-pressed={Boolean(notebookEntry)} onClick={() => handlePickChannel(notebookEntry?.provider || 'amd')}>
            <strong>{notebookEntry?.provider === 'modelscope' ? '魔搭' : 'AMD'}</strong><span>远程接入</span>
          </button>
        </div>
      )}
      {!direct && <div className="ms-platforms" role="group" aria-label="选择算力平台">
        {channelButtons.map(([key, label, kind]) => (
          <button type="button" key={key} aria-pressed={active === key} disabled={switchingProvider} onClick={() => handlePickChannel(key)}>
            <strong>{label}</strong><span>{kind}</span>
          </button>
        ))}
      </div>}
    </>
  );
  const operations = <StudioEngine key={active} initialTab="" notebookProvider={notebookEntry?.provider}
    onExternalSettings={onExternalSettings}
    prefillLlmTemplate={prefillLlmTemplate} onToast={onToast} onOpenDownload={onOpenDownload}
    onOpenProbe={onOpenProbe} onOpenTemplates={onOpenTemplates} />;
  if (direct && !notebookEntry) return (
    <div className="ms-stack ms-deploy">
      {header}
      <section className="ms-card ms-stack">
        <div className="ms-card-head">
          <h3><Cpu size={17} /> 实例内运行</h3>
          <span role="status" className="ms-tag"><span className={'ms-dot ' + phase} />{phaseBadgeText}</span>
        </div>
        <p>{status?.detail}</p>
        <div className="ms-row">
          {status?.comfy_ready && <button className="ms-btn ms-btn-primary" onClick={() => onCreate('image', 'primary')}>开始生图</button>}
          {status?.llm_ready && <button className="ms-btn ms-btn-primary" onClick={() => onCreate('chat', 'primary')}>开始对话</button>}
        </div>
        <p className="ms-hint">已直连本机网关。请在{provider === 'local' ? '本机终端停止服务' : '平台控制台管理和释放实例'}。</p>
      </section>
      {operations}
    </div>
  );
  if (notebookEntry) return (
    <div className="ms-stack ms-deploy">
      {header}
      <NodePool key={active} notebookProvider={active} deployment={notebookEntry} onToast={onToast} onCreate={onCreate} onDeployModel={onDeployModel}
        onOpenDownload={onOpenDownload} onOpenProbe={onOpenProbe} onOpenTemplates={onOpenTemplates} />
      {operations}
    </div>
  );

  return (
    <div className="ms-stack ms-deploy">
      {header}
      {isCloudflare && <a className="ms-btn" href="setup"><Sliders size={14} /> 配置平台授权</a>}
      <div className="ms-stack">
        {/* Power Control Card */}
        <div className="ms-card ms-stack">
          <div className="ms-card-head">
            <h3><Cpu size={17} /> {view.label} 运行时状态</h3>
            <span className={`ms-tag ${phase === 'ready' ? 'good' : phase === 'error' ? 'bad' : 'warn'}`}>
              <span className={`ms-dot ${phase}`} style={{ width: 6, height: 6 }} />
              {phaseBadgeText}
            </span>
          </div>

          <p style={{ margin: 0, fontSize: '0.9rem', lineHeight: 1.5 }}>
            {status?.detail || view.phaseHint || view.powerSummary}
          </p>

          {view.error && <div className="ms-alert error">最近错误：{view.error}</div>}
          {!isColab && status?.quota && Number.isFinite(Number(status.quota.total_time_allowed)) && (
            <div className="ms-alert info ms-mono" style={{ fontSize: '0.8rem', justifyContent: 'space-between', flexWrap: 'wrap', gap: 6 }}>
              <span>
                Kaggle GPU 额度：本周已用 {Math.round(Number(status.quota.time_used || 0) / 60)} 分钟 ·
                当前预留 {Math.round(Number(status.quota.time_reserved || 0) / 60)} 分钟
                {Number(status.quota.time_reserved || 0) === 0 ? '（未占用 GPU）' : '（GPU 运行/预留中）'}
              </span>
              <span>
                剩余约 {((Math.max(0, Number(status.quota.total_time_allowed) - Number(status.quota.time_used || 0) - Number(status.quota.time_reserved || 0))) / 3600).toFixed(1)} 小时
              </span>
            </div>
          )}
          {view.showStopLink && (
            <div className="ms-alert warn" style={{ flexDirection: 'column', alignItems: 'flex-start', gap: 8 }}>
              <span>{view.stopHint}</span>
              <div className="ms-row" style={{ flexWrap: 'wrap', gap: 8 }}>
                {!isColab && !isCloudflare && status?.kaggle === 'QUEUED' && !status?.url && (
                  <button
                    type="button"
                    className="ms-btn ms-btn-primary ms-btn-sm"
                    disabled={Boolean(status?.queue_cancel_active)}
                    onClick={() => onPowerAction('cancel-queue')}
                  >
                    {status?.queue_cancel_active ? '正在撤销排队（约 15–30 秒）…' : '一键撤销排队（0 GPU 占位）'}
                  </button>
                )}
                <a href={view.stopLink} target="_blank" rel="noreferrer" className="ms-btn ms-btn-sm">
                  {view.stopLabel} <ExternalLink size={12} />
                </a>
              </div>
            </div>
          )}

          {editableSetup && !isColab && (!engineSetup?.kaggle?.configured || !engineSetup?.kaggle?.batch_ready) && (
            <div className="ms-alert warn" style={{ fontSize: '0.84rem' }}>
              <AlertTriangle size={15} style={{ flexShrink: 0 }} />
              <span>
                {!engineSetup?.kaggle?.configured
                  ? '尚未配置 Kaggle API 凭据（kaggle.json），请先在下方「凭据与连接配置」填写或导入后再启动 Kaggle GPU。'
                  : '已读取 Kaggle 凭据，但尚未填写公网回连地址（https://...）生成自动开机 Notebook；或可直接在下方填写已有 GPU 网关 URL 直连。'}
              </span>
            </div>
          )}

          {editableSetup && !isColab && /^https?:\/\/(127\.0\.0\.1|localhost|\[::1\])(?::\d+)?(?:\/|$)/i.test(engineSetup?.kaggle?.public_url || '') && (
            <div className="ms-alert warn" style={{ fontSize: '0.84rem' }}>
              <AlertTriangle size={15} style={{ flexShrink: 0 }} />
              <span>
                当前公网回连地址为本机地址（<span className="ms-mono">{engineSetup.kaggle.public_url}</span>），Kaggle 云端 GPU 无法访问 127.0.0.1。自动开机前请改为公网域名或 <span className="ms-mono">cloudflared tunnel --url http://127.0.0.1:8765</span> 临时公网地址。
              </span>
            </div>
          )}

          {editableSetup && isColab && !engineSetup?.colab?.managed_ready && !engineSetup?.force_url && (
            <div className="ms-alert info" style={{ fontSize: '0.84rem' }}>
              <AlertTriangle size={15} style={{ flexShrink: 0 }} />
              <span>
                {!engineSetup?.colab?.configured
                  ? '尚未导入 Colab OAuth 凭据（colab-credentials.json）。导入后即可一键申请并托管 Colab GPU，也可在下方填写已有网关 URL 直连。'
                  : '已保存 Colab 凭据，但本机未检测到 google-colab-cli，请执行 pip install google-colab-cli==0.8.0。'}
              </span>
            </div>
          )}

          <div className="ms-row" style={{ flexWrap: 'wrap', gap: 8 }}>
            <button
              type="button"
              className="ms-btn ms-btn-primary"
              disabled={!canStart || !['off', 'error'].includes(phase)}
              onClick={() => onPowerAction('on')}
            >
              <Power size={15} /> 启动 {view.label} 并部署
            </button>
            <button
              type="button"
              className="ms-btn ms-btn-danger"
              disabled={!managed || ['off','stopping','checking'].includes(phase)}
              onClick={() => onPowerAction('off')}
            >
              <Power size={15} /> 释放 GPU
            </button>
            {(phase === 'ready' || status?.comfy_proxy_available) && (
              <a
                href="comfy/"
                target="_blank"
                rel="noreferrer"
                className="ms-btn"
                title="通过已登录会话安全反向代理直达当前 GPU 上的 ComfyUI 控制台（拒绝匿名与 Bearer 访问）"
              >
                <Terminal size={14} /> 打开 ComfyUI 控制台 <ExternalLink size={12} />
              </a>
            )}
          </div>

          {(status?.gpu_accelerator || status?.gpu_vram_gb || Number(status?.queue_attempt || 0) > 0 || Number(status?.max_concurrency || 1) >= 2) && (
            <div className="ms-row" style={{ flexWrap: 'wrap', gap: 6 }}>
              {status?.gpu_accelerator && (
                <span className="ms-tag good ms-mono">GPU: {status.gpu_accelerator}</span>
              )}
              {status?.gpu_vram_gb != null && (
                <span className="ms-tag ms-mono">显存: {status.gpu_vram_gb} GB</span>
              )}
              {Number(status?.max_concurrency || 1) >= 2 && (
                <span className="ms-tag good ms-mono">双端口 2× 并发就绪</span>
              )}
              {Number(status?.queue_attempt || 0) > 0 && phase === 'booting' && (
                <span className="ms-tag warn ms-mono">自动抢卡第 {status.queue_attempt} 次重试</span>
              )}
            </div>
          )}

          {Number.isFinite(startup.mount_link_seconds) && (
            <div className="ms-alert info ms-mono" style={{ fontSize: '0.78rem' }}>
              挂载链接 {startup.mount_link_seconds.toFixed(2)}s
              {Number.isFinite(startup.sample_read_mib_s) ? ` · 实读 ${startup.sample_read_mib_s.toFixed(1)} MiB/s` : ''}
              {Number.isFinite(startup.service_ready_seconds) ? ` · 服务就绪 ${startup.service_ready_seconds.toFixed(1)}s` : ''}
            </div>
          )}

          {phase === 'ready' && <div className="ms-row">
            <button type="button" className="ms-btn ms-btn-primary" onClick={() => onCreate('image', 'primary')}>开始生图</button>
            <button type="button" className="ms-btn" onClick={() => onCreate('chat', 'primary')}>打开对话</button>
          </div>}
          <details className="ms-fold"><summary>第三方客户端接口</summary>
          <div className="ms-stack" style={{ paddingTop: 10, borderTop: '1px solid var(--ms-border)', gap: 8 }}>

            <div className="ms-row">
              <input className="ms-input ms-mono" readOnly value={`${baseHref}/v1`} style={{ flex: 1 }} />
              <button
                type="button"
                className="ms-btn ms-btn-sm"
                onClick={() => {
                  navigator.clipboard?.writeText(`${baseHref}/v1`);
                  onToast?.('已复制 OpenAI Base URL');
                }}
              >
                <Copy size={13} /> 复制 OpenAI
              </button>
            </div>
            <p className="ms-hint" style={{ margin: 0 }}>
              NovelAI 协议地址：<span className="ms-mono">{baseHref}</span>（携带 Bearer 密钥）
            </p>
          </div>
          </details>
        </div>

      </div>

      {/* Single-Panel Credential & Connection Setup Card */}
      {editableSetup && (
        <details className="ms-card ms-fold" key={provider} open={!canStart && !engineSetup.force_url}>
        <summary>{isColab ? 'Colab' : 'Kaggle'} 授权与连接</summary>
        <form className="ms-stack" onSubmit={handleSubmitSetup}>
          <div className="ms-card-head">
            <h3><KeyRound size={17} /> {isColab ? 'Colab 凭据与连接配置' : 'Kaggle 凭据与连接配置'}</h3>
            <div className="ms-row" style={{ gap: 6 }}>
              {!isColab ? (
                <>
                  <span className={`ms-tag ${engineSetup.kaggle?.configured ? 'good' : 'warn'}`}>
                    {engineSetup.kaggle?.configured ? <CheckCircle2 size={12} /> : <AlertTriangle size={12} />}
                    {engineSetup.kaggle?.configured ? `kaggle.json (${engineSetup.kaggle.username || '已就绪'})` : '未配置 kaggle.json'}
                  </span>
                  <span className={`ms-tag ${engineSetup.kaggle?.batch_ready ? 'good' : 'warn'}`}>
                    {engineSetup.kaggle?.batch_ready ? '启动包已就绪' : '未生成启动包'}
                  </span>
                </>
              ) : (
                <>
                  <span className={`ms-tag ${engineSetup.colab?.configured ? 'good' : 'warn'}`}>
                    {engineSetup.colab?.configured ? <CheckCircle2 size={12} /> : <AlertTriangle size={12} />}
                    {engineSetup.colab?.configured ? 'Colab OAuth 已配置' : '未配置 Colab OAuth'}
                  </span>
                  <span className={`ms-tag ${engineSetup.colab?.cli_available ? 'good' : 'warn'}`}>
                    {engineSetup.colab?.cli_available ? 'colab CLI 已安装' : '未安装 colab CLI'}
                  </span>
                </>
              )}
            </div>
          </div>

          {!isColab ? (
            <div className="ms-stack" style={{ gap: 12 }}>
              <div className="ms-row" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                <span className="ms-hint" style={{ margin: 0 }}>
                  在 Kaggle 官网「Settings → API」创建 <span className="ms-mono">API Token（KGAT_...）</span> 或下载 <span className="ms-mono">kaggle.json</span>，导入或手填下方字段（凭据以 0600 权限保存在本地，绝不会回传给前端）。
                </span>
                <div className="ms-row" style={{ gap: 6 }}>
                  <input ref={kaggleFileRef} type="file" accept=".json,application/json" style={{ display: 'none' }} onChange={handleImportKaggleFile} />
                  <button type="button" className="ms-btn ms-btn-sm" onClick={() => kaggleFileRef.current?.click()}>
                    <Upload size={13} /> 导入 kaggle.json
                  </button>
                  {engineSetup.kaggle?.configured && (
                    <button type="button" className="ms-btn ms-btn-danger ms-btn-sm" disabled={savingSetup} onClick={() => void handleClearCreds('kaggle')}>
                      <Trash2 size={13} /> 清除凭据
                    </button>
                  )}
                </div>
              </div>

              <div className="ms-grid-2">
                <div>
                  <label className="ms-label">Kaggle 用户名</label>
                  <input
                    className="ms-input ms-mono"
                    value={kaggleUsername}
                    onChange={(e) => setKaggleUsername(e.target.value)}
                    placeholder="例如：yourname"
                  />
                </div>
                <div>
                  <label className="ms-label">Kaggle API Token / Key{engineSetup.kaggle?.configured ? '（留空保持现有密钥）' : ''}</label>
                  <input
                    type="password"
                    className="ms-input ms-mono"
                    value={kaggleKey}
                    onChange={(e) => setKaggleKey(e.target.value)}
                    placeholder={engineSetup.kaggle?.configured ? '已配置（如需替换请重新输入）' : '支持新版 KGAT_... Token 或旧版 kaggle.json key'}
                  />
                </div>
              </div>

              <div className="ms-grid-3">
                <div>
                  <label className="ms-label">Kaggle Kernel ID（用户名/名称）</label>
                  <input
                    className="ms-input ms-mono"
                    value={kernel}
                    onChange={(e) => setKernel(e.target.value)}
                    placeholder="yourname/koma-studio"
                  />
                </div>
                <div>
                  <label className="ms-label">公网回连地址（自动开机必填，不可填 127.0.0.1）</label>
                  <input
                    className="ms-input ms-mono"
                    value={publicUrl}
                    onChange={(e) => setPublicUrl(e.target.value)}
                    placeholder="https://你的域名 或 cloudflared 公网隧道"
                  />
                </div>
                <div>
                  <label className="ms-label">权重来源（huggingface 或 用户名/数据集）</label>
                  <input
                    className="ms-input ms-mono"
                    value={modelDataset}
                    onChange={(e) => setModelDataset(e.target.value)}
                    placeholder="huggingface"
                  />
                </div>
              </div>
            </div>
          ) : (
            <div className="ms-stack" style={{ gap: 14 }}>
              {/* Unified Web-Native OAuth2 PKCE Wizard */}
              <div
                className="ms-stack"
                style={{
                  gap: 10,
                  padding: 14,
                  borderRadius: 12,
                  border: '1px solid var(--ms-border)',
                  background: 'var(--ms-surface-2, rgba(0,0,0,0.02))',
                }}
              >
                <div className="ms-row" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                  <strong style={{ fontSize: '0.88rem', display: 'flex', alignItems: 'center', gap: 6 }}>
                    <KeyRound size={15} /> 网页端一键授权 Colab（OAuth2 PKCE · 零 CLI · 本地/VPS/CF 通用）
                  </strong>
                  <span className={`ms-tag ${engineSetup.colab?.oauth_client_available ? 'good' : 'warn'}`}>
                    {engineSetup.colab?.oauth_client_available
                      ? `OAuth Client 已就绪 (${engineSetup.colab.oauth_client_source || 'auto'})`
                      : '需粘贴自定义 Client JSON'}
                  </span>
                </div>

                <p className="ms-hint" style={{ margin: 0 }}>
                  采用 Google 官方远程授权码模式（无需 localhost 回调、无需 OS keyring）：生成链接 → 任意浏览器登录 Google 复制授权码 → 粘贴换取可刷新凭据并自动保存，同时可下载便携 <span className="ms-mono">colab-credentials.json</span> 同步到 VPS / Docker / Cloudflare。
                </p>

                {!engineSetup.colab?.oauth_client_available && (
                  <div>
                    <label className="ms-label">自定义 Google OAuth Client JSON（高级选项）</label>
                    <textarea
                      className="ms-textarea ms-mono"
                      rows={2}
                      value={oauthCustomClient}
                      onChange={(e) => setOauthCustomClient(e.target.value)}
                      placeholder='粘贴 oauth_config.json（{"installed":{"client_id":"...","client_secret":"..."}}）'
                    />
                  </div>
                )}

                <div className="ms-row" style={{ flexWrap: 'wrap', gap: 8 }}>
                  <button
                    type="button"
                    className="ms-btn ms-btn-primary ms-btn-sm"
                    disabled={oauthBusy}
                    onClick={() => void handleStartColabOAuth()}
                  >
                    {oauthBusy && !oauthFlow ? '生成中…' : '1. 生成 Google 授权链接'}
                  </button>
                  {oauthFlow?.auth_url && (
                    <>
                      <a
                        href={oauthFlow.auth_url}
                        target="_blank"
                        rel="noreferrer"
                        className="ms-btn ms-btn-sm"
                      >
                        打开 Google 授权页 <ExternalLink size={12} />
                      </a>
                      <button
                        type="button"
                        className="ms-btn ms-btn-ghost ms-btn-sm"
                        onClick={() => {
                          navigator.clipboard?.writeText(oauthFlow.auth_url);
                          onToast?.('已复制 Google 授权链接');
                        }}
                      >
                        <Copy size={12} /> 复制链接
                      </button>
                    </>
                  )}
                </div>

                {oauthFlow?.flow_id && (
                  <div className="ms-stack" style={{ gap: 8 }}>
                    <label className="ms-label">2. 粘贴 Google 页面显示的授权码（支持裸 Code 或完整跳转链接）</label>
                    <div className="ms-row" style={{ flexWrap: 'wrap', gap: 8 }}>
                      <input
                        className="ms-input"
                        style={{ width: 170 }}
                        value={oauthLabel}
                        onChange={(e) => setOauthLabel(e.target.value)}
                        placeholder="账号备注（可选，如 Pro号）"
                      />
                      <input
                        className="ms-input ms-mono"
                        style={{ flex: 1, minWidth: 220 }}
                        value={oauthCode}
                        onChange={(e) => setOauthCode(e.target.value)}
                        placeholder="粘贴 4/0A... 或 https://sdk.cloud.google.com/applicationdefaultauthcode.html?code=..."
                      />
                      <button
                        type="button"
                        className="ms-btn ms-btn-primary ms-btn-sm"
                        disabled={oauthBusy}
                        onClick={() => void handleExchangeColabOAuth()}
                      >
                        {oauthBusy ? '换取中…' : '完成授权并启用 Colab'}
                      </button>
                    </div>
                  </div>
                )}

                {freshCreds && (
                  <div className="ms-alert info" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                    <span style={{ fontSize: '0.84rem' }}>授权成功！可立即下载统一便携凭据，用于同步导入至 VPS / Docker / Cloudflare。</span>
                    <button
                      type="button"
                      className="ms-btn ms-btn-sm"
                      onClick={() => {
                        downloadJsonText('colab-credentials.json', JSON.stringify(freshCreds, null, 2));
                        onToast?.('已下载便携 colab-credentials.json，请妥善保管', 'good');
                      }}
                    >
                      <Download size={13} /> 下载 colab-credentials.json
                    </button>
                  </div>
                )}
              </div>

              {/* Multi-Account Colab Vault Switcher */}
              {Array.isArray(engineSetup.colab?.accounts) && engineSetup.colab.accounts.length > 0 && (
                <div
                  className="ms-stack"
                  style={{
                    gap: 8,
                    padding: 12,
                    borderRadius: 10,
                    border: '1px solid var(--ms-border)',
                    background: 'var(--ms-surface-2, rgba(0,0,0,0.02))',
                  }}
                >
                  <div className="ms-row" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 6 }}>
                    <strong style={{ fontSize: '0.84rem', display: 'flex', alignItems: 'center', gap: 6 }}>
                      <Users size={14} /> Colab 多账号切换（已保存 {engineSetup.colab.accounts.length} 个账号）
                    </strong>
                    <span className="ms-hint" style={{ margin: 0 }}>额度耗尽或需切 Pro 号时，关机后可一键切换账号继续开机</span>
                  </div>
                  <div className="ms-stack" style={{ gap: 6 }}>
                    {engineSetup.colab.accounts.map((acc) => (
                      <div
                        key={acc.id}
                        className="ms-row"
                        style={{
                          justifyContent: 'space-between',
                          flexWrap: 'wrap',
                          gap: 8,
                          padding: '8px 10px',
                          borderRadius: 8,
                          border: acc.active ? '1px solid var(--ms-accent)' : '1px solid var(--ms-border)',
                          background: 'var(--ms-surface-solid)',
                        }}
                      >
                        <div className="ms-row" style={{ gap: 8, flexWrap: 'wrap' }}>
                          <strong style={{ fontSize: '0.84rem' }}>{acc.label}</strong>
                          {acc.email && <span className="ms-tag ms-mono">{acc.email}</span>}
                          {acc.active && <span className="ms-tag good">当前使用</span>}
                        </div>
                        <div className="ms-row" style={{ gap: 6 }}>
                          {!acc.active && (
                            <button
                              type="button"
                              className="ms-btn ms-btn-primary ms-btn-sm"
                              disabled={accountBusyId === acc.id}
                              onClick={() => void handleActivateColabAccount(acc.id)}
                            >
                              {accountBusyId === acc.id ? '切换中…' : '切换使用'}
                            </button>
                          )}
                          <button
                            type="button"
                            className="ms-btn ms-btn-ghost ms-btn-sm"
                            disabled={accountBusyId === acc.id}
                            onClick={() => void handleRenameColabAccount(acc)}
                          >
                            改名
                          </button>
                          <button
                            type="button"
                            className="ms-btn ms-btn-danger ms-btn-sm"
                            disabled={accountBusyId === acc.id}
                            onClick={() => void handleDeleteColabAccount(acc)}
                          >
                            <Trash2 size={12} />
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Password-Gated Unified Portable Export (when already configured) */}
              {engineSetup.colab?.configured && (
                <div
                  className="ms-stack"
                  style={{
                    gap: 8,
                    padding: 12,
                    borderRadius: 10,
                    border: '1px solid var(--ms-border)',
                  }}
                >
                  <strong style={{ fontSize: '0.84rem', display: 'flex', alignItems: 'center', gap: 6 }}>
                    <Lock size={14} /> 导出便携凭据（同步到 VPS / Docker / Cloudflare，需验证面板密码）
                  </strong>
                  <div className="ms-row" style={{ flexWrap: 'wrap', gap: 8 }}>
                    {Array.isArray(engineSetup.colab?.accounts) && engineSetup.colab.accounts.length > 1 && (
                      <select
                        className="ms-select"
                        style={{ width: 190 }}
                        value={exportAccountId}
                        onChange={(e) => setExportAccountId(e.target.value)}
                      >
                        <option value="">当前活动账号</option>
                        {engineSetup.colab.accounts.map((acc) => (
                          <option key={acc.id} value={acc.id}>
                            {acc.label}{acc.email ? ` (${acc.email})` : ''}
                          </option>
                        ))}
                      </select>
                    )}
                    <input
                      type="password"
                      className="ms-input ms-mono"
                      style={{ flex: 1, minWidth: 180 }}
                      value={exportPassword}
                      onChange={(e) => setExportPassword(e.target.value)}
                      placeholder="输入当前面板登录密码复验"
                      autoComplete="current-password"
                    />
                    <button
                      type="button"
                      className="ms-btn ms-btn-sm"
                      disabled={exportBusy}
                      onClick={() => void handleExportColabCreds()}
                    >
                      <Download size={13} /> {exportBusy ? '验证中…' : '验证并下载 JSON'}
                    </button>
                  </div>
                </div>
              )}

              {/* Manual Import / Migration Fallback */}
              <div className="ms-row" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
                <span className="ms-hint" style={{ margin: 0 }}>
                  或直接导入从其他部署导出的 <span className="ms-mono">colab-credentials.json</span>（命令行备用：<span className="ms-mono">python scripts/authorize_colab.py --no-keyring</span>）。
                </span>
                <div className="ms-row" style={{ gap: 6 }}>
                  <input ref={colabFileRef} type="file" accept=".json,application/json" style={{ display: 'none' }} onChange={handleImportColabFile} />
                  <button type="button" className="ms-btn ms-btn-sm" onClick={() => colabFileRef.current?.click()}>
                    <Upload size={13} /> 导入 colab-credentials.json
                  </button>
                  {engineSetup.colab?.configured && (
                    <button type="button" className="ms-btn ms-btn-danger ms-btn-sm" disabled={savingSetup} onClick={() => void handleClearCreds('colab')}>
                      <Trash2 size={13} /> 清除凭据
                    </button>
                  )}
                </div>
              </div>

              <div className="ms-grid-2">
                <div>
                  <label className="ms-label">手动粘贴 Colab OAuth 凭据（authorized_user JSON）</label>
                  <textarea
                    className="ms-textarea ms-mono"
                    rows={4}
                    value={colabJson}
                    onChange={(e) => setColabJson(e.target.value)}
                    placeholder={engineSetup.colab?.configured
                      ? '已配置 Colab OAuth 凭据（留空保持不变，或粘贴新 JSON 覆盖）'
                      : '{"type":"authorized_user","client_id":"...","client_secret":"...","refresh_token":"..."}'}
                  />
                </div>
                <div className="ms-stack" style={{ gap: 10 }}>
                  <div className="ms-grid-2">
                    <div>
                      <label className="ms-label">Colab GPU 加速卡型</label>
                      <select className="ms-select" value={colabAccel} onChange={(e) => setColabAccel(e.target.value)}>
                        <option value="T4">NVIDIA T4（15 GB · 免费默认）</option>
                        <option value="L4">NVIDIA L4（22.5 GB · Pro 推荐）</option>
                        <option value="G4">NVIDIA G4（24 GB）</option>
                        <option value="V100">NVIDIA V100（16 GB）</option>
                        <option value="A100">NVIDIA A100（40 GB · Pro+）</option>
                        <option value="H100">NVIDIA H100（80 GB · 旗舰）</option>
                      </select>
                    </div>
                    <div>
                      <label className="ms-label">显存下限防降级（GB）</label>
                      <select
                        className="ms-select"
                        value={String(colabMinVramGb)}
                        onChange={(e) => setColabMinVramGb(Number(e.target.value) || 0)}
                      >
                        <option value="0">不限（接受平台分配任意卡）</option>
                        <option value="15">≥ 15 GB（至少 T4）</option>
                        <option value="20">≥ 20 GB（防止降级为 T4）</option>
                        <option value="36">≥ 36 GB（确保 A100+）</option>
                        <option value="70">≥ 70 GB（确保 H100）</option>
                      </select>
                    </div>
                  </div>
                  <div className="ms-stack" style={{ gap: 6 }}>
                    <label className="ms-row" style={{ cursor: 'pointer', fontSize: '0.84rem' }}>
                      <input type="checkbox" checked={colabHighRam} onChange={(e) => setColabHighRam(e.target.checked)} />
                      <span><strong>High-RAM 高内存实例</strong>（发送 <code>shape=hm</code>；L4 默认即为高内存）</span>
                    </label>
                    <label className="ms-row" style={{ cursor: 'pointer', fontSize: '0.84rem' }}>
                      <input type="checkbox" checked={colabAutoQueue} onChange={(e) => setColabAutoQueue(e.target.checked)} />
                      <span><strong>自动排队抢卡</strong>（无卡或被降级释放后按 20–60s 退避自动重试，直到开机超时）</span>
                    </label>
                    <label className="ms-row" style={{ cursor: 'pointer', fontSize: '0.84rem' }}>
                      <input type="checkbox" checked={colabDualPort} onChange={(e) => setColabDualPort(e.target.checked)} />
                      <span><strong>双端口并发（8188 + 8189）</strong>（大显存 A100/H100 或双卡可同时并发跑 2 路任务）</span>
                    </label>
                  </div>
                </div>
              </div>
            </div>
          )}

          {/* Universal Direct Gateway Override */}
          <div className="ms-stack" style={{ paddingTop: 10, borderTop: '1px solid var(--ms-border)', gap: 6 }}>
            <label className="ms-label" style={{ display: 'flex', alignItems: 'center', justifyContent: 'flex-start', gap: 6 }}>
              <Link2 size={13} /> <span>直连已有 GPU 网关 URL（可选，适合手动运行的 Kaggle / Colab / 本地 ComfyUI 网关）</span>
            </label>
            <input
              className="ms-input ms-mono"
              value={forceUrl}
              onChange={(e) => setForceUrl(e.target.value)}
              placeholder="例如：https://xxxx.trycloudflare.com 或 http://127.0.0.1:8000（留空为自动发现）"
            />
          </div>

          <div className="ms-row" style={{ justifyContent: 'flex-end' }}>
            <button type="submit" className="ms-btn ms-btn-primary" disabled={savingSetup}>
              {savingSetup ? '保存并应用配置…' : (isColab ? '保存 Colab 配置' : '保存 Kaggle 配置')}
            </button>
          </div>
        </form>
        </details>
      )}
        <details className="ms-card ms-fold"><summary>自动开关机策略</summary>
        <form className="ms-stack" onSubmit={handleSave}>
          <div className="ms-card-head">
            <h3>自动开关机策略</h3>
            <span className="ms-tag accent">{idleLabel}</span>
          </div>

          {!managed ? (
            <p className="ms-hint">
              {isColab
                ? '当前 Colab 处于观察 / 未托管状态；导入 Colab OAuth 凭据并启用管理器后即可配置自动开关机策略。'
                : '当前为观察模式（observer），不控制远程运行时开关机。'}
            </p>
          ) : (
            <>
              <label className="ms-row" style={{ cursor: 'pointer', fontWeight: 600, fontSize: '0.88rem' }}>
                <input
                  type="checkbox"
                  checked={policy.auto_start}
                  onChange={(e) => setPolicy((prev) => ({ ...prev, auto_start: e.target.checked }))}
                />
                点击生成时自动开机
              </label>

              <div className="ms-grid-3">
                <div>
                  <label className="ms-label">空闲关机（分钟）</label>
                  <input
                    type="number"
                    min={0}
                    max={1440}
                    className="ms-input ms-mono"
                    value={policy.idle_minutes}
                    onChange={(e) => setPolicy((prev) => ({ ...prev, idle_minutes: Number(e.target.value) }))}
                  />
                </div>
                <div>
                  <label className="ms-label">启动超时（分钟）</label>
                  <input
                    type="number"
                    min={1}
                    max={720}
                    className="ms-input ms-mono"
                    value={policy.startup_minutes}
                    onChange={(e) => setPolicy((prev) => ({ ...prev, startup_minutes: Number(e.target.value) }))}
                  />
                </div>
                <div>
                  <label className="ms-label">总时长上限（分钟）</label>
                  <input
                    type="number"
                    min={1}
                    max={720}
                    className="ms-input ms-mono"
                    value={policy.max_runtime_minutes}
                    onChange={(e) => setPolicy((prev) => ({ ...prev, max_runtime_minutes: Number(e.target.value) }))}
                  />
                </div>
              </div>

              <p className="ms-hint">{view.policyHint || '0 表示关闭空闲关机；正在生成和排队的任务不计入空闲时间。'}</p>

              <div className="ms-row">
                <button type="submit" className="ms-btn ms-btn-primary" disabled={saving}>
                  {saving ? '保存中…' : '保存电源策略'}
                </button>
              </div>
            </>
          )}
        </form>
        </details>
      {operations}
    </div>
  );
}
