import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Check, Copy, Image, MessageSquare, Sparkles, Terminal, Upload, Zap, ShieldAlert,
} from 'lucide-react';
import {
  notebookChannels,
  llmTemplates,
  modelTemplateBytes,
  notebookLaunchDefaults,
  imageTemplates,
  notebookChannel,
  decodeConnectionInput,
  buildBootstrapCommand,
} from '../notebookChannels.js';
import { loadCustomTemplates } from '../templateSharing.js';

const gib = bytes => (Number(bytes) / 2 ** 30).toFixed(2) + ' GiB';

export function NotebookChannelPicker({ busy, onDraft, onQuickConnect, onError, onToast, provider, nodes = [], deployment }) {
  const file = useRef(null);
  const available = useMemo(
    () => notebookChannels.filter(channel => !provider || channel.provider === provider),
    [provider],
  );
  const [selectedKey, setSelectedKey] = useState(() => {
    const first = available.find(c => c.instance_type === 'gpu') || available[0];
    return first ? `${first.provider}:${first.instance_type}` : '';
  });
  const [autoSync, setAutoSync] = useState(deployment?.autoSync ?? true);
  const [tunnel, setTunnel] = useState(deployment?.tunnel === true);
  const [withPanel, setWithPanel] = useState(deployment?.withPanel ?? true);
  const defaults = notebookLaunchDefaults(provider, deployment?.template);
  const [mode, setMode] = useState(defaults.mode);
  const [llmPreset, setLlmPreset] = useState(defaults.llmPreset);
  const [smoke, setSmoke] = useState(!deployment?.noSmoke);
  const [withLlm, setWithLlm] = useState(false);
  const [showCommand, setShowCommand] = useState(false);
  const [copied, setCopied] = useState(false);
  const [tokenText, setTokenText] = useState('');
  const [targetId, setTargetId] = useState('');
  const [connecting, setConnecting] = useState(false);
  const reconnectable = nodes.filter(node => !node.managed && node.provider === provider);

  useEffect(() => {
    if (!available.some(item => `${item.provider}:${item.instance_type}` === selectedKey)) {
      const first = available.find(c => c.instance_type === 'gpu') || available[0];
      setSelectedKey(first ? `${first.provider}:${first.instance_type}` : '');
    }
  }, [available, selectedKey]);

  const activeChannel = available.find(item => `${item.provider}:${item.instance_type}` === selectedKey) || available[0];
  const availableModels = useMemo(() => {
    const items = [...llmTemplates];
    if (provider === 'amd') items.push(...loadCustomTemplates());
    const byId = new Map(items.map(template => [template.id, template]));
    if (deployment?.template) byId.set(deployment.template.id, deployment.template);
    return [...byId.values()].filter(template => template.platforms?.includes(selectedKey));
  }, [provider, selectedKey, deployment]);
  const llm = availableModels.find(t => t.id === llmPreset) || availableModels[0];
  const image = imageTemplates.find(t => t.id === 'moss-image-int8');
  const video = provider === 'amd' && deployment?.videoTemplate;
  const isChat = mode === 'chat';
  const command = video ? video.command : activeChannel && (!isChat || llm) ? buildBootstrapCommand(activeChannel, {
    autoSync, tunnel, withPanel, withLlm, builtinModels: mode === 'image',
    smokeImage: mode === 'image' && smoke, noSmoke: !smoke,
    llmPreset: isChat ? llm.id : '', printToken: tunnel,
    template: isChat ? llm : null,
    llmSource: isChat && llm.id === deployment?.template?.id ? deployment.llmSource : '',
  }) : '';
  useEffect(() => setCopied(false), [command]);

  const copyCommand = async () => {
    if (!command) return;
    try {
      await navigator.clipboard.writeText(command);
      setCopied(true);
      onToast?.('启动命令已复制，直接粘贴到 Notebook 终端运行', 'good');
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setShowCommand(true);
      onError?.('无法写入剪贴板，请手动复制展开的命令');
    }
  };

  const handleQuickConnect = async selected => {
    if (busy || connecting) return;
    onError?.('');
    setConnecting(true);
    try {
      if (selected?.size > 32768) throw new Error('node.json 文件不能超过 32 KB');
      const parsed = decodeConnectionInput(selected ? await selected.text() : tokenText);
      if (video && !parsed.capabilities.includes('video')) throw new Error('请导入声明了视频能力的 AMD 节点。');
      if (onQuickConnect) {
        if (await onQuickConnect(parsed, targetId) === false) return;
      } else onDraft?.(parsed);
      setTokenText('');
      setTargetId('');
    } catch (error) {
      onError?.(error.message);
    } finally {
      setConnecting(false);
    }
  };

  const handleFileImport = async event => {
    const selected = event.target.files?.[0];
    event.target.value = '';
    if (selected) await handleQuickConnect(selected);
  };

  const disabled = busy || connecting;

  return (
    <section className="ms-card ms-launch" aria-label="Notebook 算力渠道">
      <div className="ms-launch-line">
        <h2>部署到 {provider === 'amd' ? 'AMD Radeon Cloud' : '魔搭 ModelScope'}</h2>
        {available.length > 1 ? (
          <select className="ms-select" aria-label="实例规格" value={selectedKey} onChange={e => {
            setSelectedKey(e.target.value);
            if (e.target.value.endsWith(':cpu')) setMode('chat');
          }}>
            {available.map(c => <option key={c.instance_type} value={c.provider + ':' + c.instance_type}>{c.label} · {c.backend.toUpperCase()}</option>)}
          </select>
        ) : <span className="ms-tag ms-mono">ROCm · 1 GPU</span>}
      </div>
      {video ? <>
        <div className="ms-launch-line">
          <strong>{video.title}</strong>
          <span className="ms-tag">{video.precision} · {gib(video.bytes)}</span>
        </div>
        <p className="ms-hint">在私人 JupyterLab 目录上传独立包中的 {video.notebook} 并点击 Run All。自检通过后，在下方导入 node.json，随后点击节点的「开始生成视频」。</p>
        <details className="ms-fold">
          <summary><Terminal size={15} /> 通过终端部署</summary>
          <p className="ms-hint">将独立包中的 koma-amd-h3.zip 上传至实例后，在同一目录执行以下命令。</p>
          <pre className="ms-launch-code">{command}</pre>
          <button type="button" className="ms-btn ms-btn-sm" onClick={copyCommand}>{copied ? '已复制' : '复制部署命令'}</button>
        </details>
        <p className="ms-alert warn"><ShieldAlert size={16} /> 请勿公开 node.json、连接码或运行日志。</p>
      </> : <>
      <div className="ms-task-select" role="group" aria-label="部署任务">
        <button type="button" aria-pressed={mode === 'image'} onClick={() => setMode('image')}>
          <Image size={22} /><strong>生图</strong><span>MOSS Image INT8 · {gib(image.total_bytes)}</span>
        </button>
        <button type="button" aria-pressed={isChat} onClick={() => setMode('chat')}>
          <MessageSquare size={22} /><strong>对话</strong><span>{llm?.model || llm?.id} · {gib(modelTemplateBytes(llm))}</span>
        </button>
      </div>
      {isChat && <label className="ms-launch-line">对话模型
        <select className="ms-select" value={llm?.id || ''} onChange={e => setLlmPreset(e.target.value)}>
          {availableModels.map(t => <option key={t.id} value={t.id}>{t._custom ? '自定义 · ' : ''}{t.title || t.id} · 建议 {t.recommended_ram_gb} GB 内存</option>)}
        </select>
      </label>}
      {isChat && provider === 'amd' && llm && <p className="ms-hint">{llm.context_length.toLocaleString()} tokens 上下文 · {llm.recommended_vram_gb || 0} GB 建议显存 · 128 路并发上限 · 模型清单已嵌入命令</p>}
      {activeChannel?.backend === 'cpu' && mode === 'image' && <p className="ms-alert warn">CPU 生图耗时较长，建议选择 GPU 实例。</p>}
      <div className="ms-launch-options">
        <label><input type="checkbox" checked={tunnel} onChange={e => setTunnel(e.target.checked)} /> 远程接入此工作台（公网隧道与连接码）</label>
      </div>
      {tunnel && <p className="ms-alert warn"><ShieldAlert size={16} /> 仅在平台允许外部调用时使用。仅网关会公开到互联网。终端会显示含密钥的连接码，请勿在共享终端或录屏时运行。</p>}
      <div className="ms-launch-line ms-launch-action">
        <div><strong>在已开机的实例终端运行一次</strong>
          <p className="ms-hint">{mode === 'gateway' ? '只安装运行环境并启动网关。' : '自动安装依赖、下载并校验权重' + (smoke ? (isChat ? '，再试答一次。' : '，再生成一张测试图。') : '。')}</p>
        </div>
        <button type="button" className="ms-btn ms-btn-primary" disabled={!command} onClick={copyCommand}>
          {copied ? <><Check size={16} /> 已复制</> : <><Copy size={16} /> 复制部署命令</>}
        </button>
      </div>
      {tunnel ? <p className="ms-hint">等待终端显示就绪，复制以 koma-node:// 开头的整行到下方验证。使用结束后请在平台释放算力。</p>
        : withPanel && <p className="ms-hint">完成后在实例内预览端口 <b>8081</b>。登录信息保存在终端提示的 panel-access.json 中。使用结束后请在平台释放算力。</p>}
      <details className="ms-fold" open={showCommand} onToggle={e => setShowCommand(e.currentTarget.open)}>
        <summary><Terminal size={15} /> 启动选项与完整命令</summary>
        <div className="ms-launch-options">
          <label><input type="checkbox" checked={autoSync} onChange={e => setAutoSync(e.target.checked)} /> 自动获取项目源码</label>
          <label><input type="checkbox" checked={withPanel} onChange={e => setWithPanel(e.target.checked)} /> 实例内工作台</label>
          <label><input type="checkbox" disabled={mode === 'gateway'} checked={smoke && mode !== 'gateway'} onChange={e => setSmoke(e.target.checked)} /> 推理自检</label>
          {!isChat && <>
            <label><input type="checkbox" checked={mode === 'gateway'} onChange={e => setMode(e.target.checked ? 'gateway' : 'image')} /> 仅部署服务，不下载权重</label>
            <label><input type="checkbox" checked={withLlm} onChange={e => setWithLlm(e.target.checked)} /> 同时准备 LLM 运行环境</label>
          </>}
        </div>
        {!autoSync && <p className="ms-hint">请在已上传的项目根目录运行。</p>}
        <pre className="ms-launch-code">{command}</pre>
      </details>
      </>}
      <details className="ms-fold" open={Boolean(video) || tunnel}>
        <summary><Zap size={15} /> 接入已有网关</summary>
        <p className="ms-hint">粘贴连接码或导入实例中的 node.json。隧道地址变更后，选择原节点重新接入即可沿用原来的调度设置。</p>
        {(reconnectable.length > 0 || targetId) && <label className="ms-launch-line">接入方式
          <select className="ms-select" value={targetId} disabled={disabled} onChange={e => setTargetId(e.target.value)}>
            <option value="">新增节点或复用同一地址</option>
            {targetId && !reconnectable.some(node => node.id === targetId) && <option value={targetId} disabled>原节点已移除</option>}
            {reconnectable.map(node => <option key={node.id} value={node.id}>重新接入 · {node.name}（{node.id.slice(-6)}）</option>)}
          </select>
        </label>}
        <div className="ms-nb-connect-row">
          <input type="password" autoComplete="off" aria-label="节点连接码" className="ms-input ms-mono" value={tokenText} disabled={disabled}
            onChange={e => setTokenText(e.target.value)} onKeyDown={e => { if (e.key === 'Enter' && tokenText.trim()) { e.preventDefault(); void handleQuickConnect(); } }}
            placeholder="粘贴连接码或节点 JSON" />
          <button type="button" className="ms-btn ms-btn-primary" disabled={disabled || !tokenText.trim()} onClick={() => handleQuickConnect()}>{connecting ? '验证中…' : '验证并接入'}</button>
          <input ref={file} type="file" accept=".json,application/json" hidden onChange={handleFileImport} />
          <button type="button" className="ms-btn" disabled={disabled} onClick={() => file.current?.click()}><Upload size={14} /> 导入 node.json</button>
        </div>
      </details>
    </section>
  );
}

export function NotebookChannelHelp({ node }) {
  const channel = notebookChannel(node);
  if (!channel) return null;
  const command = buildBootstrapCommand(channel, { autoSync: true, withPanel: true, printToken: false });
  return (
    <div className="ms-alert info ms-stack">
      <div className="ms-row" style={{ justifyContent: 'space-between' }}>
        <strong><Sparkles size={14} style={{ verticalAlign: -2, marginRight: 6 }} />{channel.label} · {channel.backend.toUpperCase()}</strong>
        <span className="ms-hint">{channel.cpu_cores} 核 / {channel.ram_gb} GB 内存</span>
      </div>
      <p>{channel.description}</p>
      {channel.provider === 'modelscope' && (
        <p>魔搭免费 Notebook 页面提示不应远程调用；远程接入请使用平台明确允许提供外部 API 的实例或服务。</p>
      )}
      <p>在实例终端启动本地服务，跨机器接入请在部署页选择公网隧道。</p>
      <code className="ms-mono" style={{ overflowWrap: 'anywhere' }}>{command}</code>
      <p className="ms-hint">保存节点后系统会自动保留原有密钥（编辑时留空 API Key 即可）。实例销毁后重新运行并粘贴新连接码更新。</p>
    </div>
  );
}
