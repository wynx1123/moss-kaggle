import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Check, Copy, Cpu, Sparkles, Terminal, Upload, Zap, ShieldAlert, SlidersHorizontal,
} from 'lucide-react';
import {
  notebookChannels,
  channelDraft,
  importedNode,
  notebookChannel,
  decodeConnectionInput,
  buildBootstrapCommand,
} from '../notebookChannels.js';

const BACKEND_BADGE = {
  cpu: { label: 'CPU', tone: 'neutral' },
  cuda: { label: 'CUDA', tone: 'good' },
  rocm: { label: 'ROCm', tone: 'accent' },
};

export function NotebookChannelPicker({ busy, onDraft, onQuickConnect, onError, onToast, provider }) {
  const file = useRef(null);
  const available = useMemo(
    () => notebookChannels.filter(channel => !provider || channel.provider === provider),
    [provider],
  );
  const [selectedKey, setSelectedKey] = useState(() => {
    const first = available[0];
    return first ? `${first.provider}:${first.instance_type}` : '';
  });
  const [autoSync, setAutoSync] = useState(true);
  const [tunnel, setTunnel] = useState(true);
  const [withLlm, setWithLlm] = useState(false);
  const [builtinModels, setBuiltinModels] = useState(false);
  const [copied, setCopied] = useState(false);
  const [tokenText, setTokenText] = useState('');
  const [connecting, setConnecting] = useState(false);

  useEffect(() => {
    if (!available.some(item => `${item.provider}:${item.instance_type}` === selectedKey)) {
      const first = available[0];
      setSelectedKey(first ? `${first.provider}:${first.instance_type}` : '');
    }
  }, [available, selectedKey]);

  const activeChannel = available.find(item => `${item.provider}:${item.instance_type}` === selectedKey) || available[0];
  const command = activeChannel
    ? buildBootstrapCommand(activeChannel, { autoSync, tunnel, withLlm, builtinModels, printToken: true })
    : '';

  const copyCommand = async () => {
    if (!command) return;
    try {
      await navigator.clipboard.writeText(command);
      setCopied(true);
      onToast?.('启动命令已复制，直接粘贴到 Notebook 终端运行', 'good');
      setTimeout(() => setCopied(false), 2000);
    } catch {
      onError?.('浏览器未授予剪贴板权限，请手动选中上方命令复制');
    }
  };

  const handleQuickConnect = async () => {
    onError?.('');
    let parsed;
    try {
      parsed = decodeConnectionInput(tokenText);
    } catch (error) {
      onError?.(error.message);
      return;
    }
    if (!onQuickConnect) {
      onDraft?.(parsed);
      return;
    }
    setConnecting(true);
    try {
      await onQuickConnect(parsed);
      setTokenText('');
    } catch (error) {
      onError?.(error.message);
    } finally {
      setConnecting(false);
    }
  };

  const handleFileImport = async event => {
    const selected = event.target.files?.[0];
    event.target.value = '';
    if (!selected) return;
    onError?.('');
    try {
      if (selected.size > 32768) throw new Error('node.json 文件不能超过 32 KB');
      const parsed = importedNode(JSON.parse(await selected.text()));
      if (onQuickConnect) {
        setConnecting(true);
        try {
          await onQuickConnect(parsed);
        } finally {
          setConnecting(false);
        }
      } else {
        onDraft?.(parsed);
      }
    } catch (error) {
      onError?.(error.message);
    }
  };

  const disabled = busy || connecting;

  return (
    <section className="ms-card ms-nb-wizard" aria-label="Notebook 算力渠道">
      <div className="ms-nb-header">
        <div>
          <span className="ms-eyebrow">NOTEBOOK CHANNELS · 3 步极速接入</span>
          <h3>{provider === 'amd' ? 'AMD Radeon Cloud 算力接入' : provider === 'modelscope' ? '魔搭 ModelScope 算力接入' : '魔搭与 AMD 算力接入'}</h3>
          <p className="ms-hint">无需手动改配置：选规格 → 复制一行命令在实例终端运行 → 粘贴连接码即可自动建节点并测活。</p>
        </div>
        <div className="ms-nb-header-actions">
          <input ref={file} type="file" accept=".json,application/json" hidden onChange={handleFileImport} />
          <button type="button" className="ms-btn ms-btn-sm" disabled={disabled} onClick={() => file.current?.click()}>
            <Upload size={14} /> 导入 node.json
          </button>
          {activeChannel && (
            <button type="button" className="ms-btn ms-btn-sm" disabled={disabled} onClick={() => onDraft?.(channelDraft(activeChannel))}>
              <SlidersHorizontal size={14} /> 手动填写表单
            </button>
          )}
        </div>
      </div>

      {/* Step 1: Select machine spec */}
      <div className="ms-nb-step">
        <div className="ms-nb-step-head">
          <span className="ms-nb-step-num">1</span>
          <div>
            <strong>选择实例规格</strong>
            <small className="ms-hint">按平台实际启动的机器类型点选，自动匹配 CUDA / ROCm / CPU 后端</small>
          </div>
        </div>
        <div className="ms-nb-grid">
          {available.map(channel => {
            const key = `${channel.provider}:${channel.instance_type}`;
            const isSelected = activeChannel && key === `${activeChannel.provider}:${activeChannel.instance_type}`;
            const badge = BACKEND_BADGE[channel.backend] || { label: channel.backend.toUpperCase(), tone: 'neutral' };
            return (
              <button
                key={key}
                type="button"
                className={`ms-nb-card ${isSelected ? 'active' : ''}`}
                disabled={disabled}
                onClick={() => setSelectedKey(key)}
              >
                <div className="ms-nb-card-top">
                  <strong>{channel.label}</strong>
                  <span className={`ms-nb-badge ${badge.tone}`}>{badge.label}</span>
                </div>
                <div className="ms-nb-specs">
                  <span><Cpu size={13} /> {channel.cpu_cores} 核</span>
                  <span>{channel.ram_gb} GB 内存</span>
                  <span>{channel.vram_gb > 0 ? `${channel.vram_gb} GB 显存` : channel.backend === 'cpu' ? '纯 CPU' : '连后实测显存'}</span>
                </div>
                <small className="ms-hint">{channel.description}</small>
              </button>
            );
          })}
        </div>
      </div>

      {/* Step 2: Copy one-line command */}
      {activeChannel && (
        <div className="ms-nb-step">
          <div className="ms-nb-step-head">
            <span className="ms-nb-step-num">2</span>
            <div>
              <strong>在实例终端运行一键拉取 & 启动命令</strong>
              <small className="ms-hint">全新实例打开终端直接粘贴即可（自动经国内镜像克隆/更新最新代码并启动，无需手动上传压缩包）</small>
            </div>
          </div>
          <div className="ms-nb-toggles">
            <label className="ms-nb-pill-toggle">
              <input type="checkbox" checked={autoSync} onChange={e => setAutoSync(e.target.checked)} />
              <span>自动拉取 / 更新最新源码（免上传）</span>
            </label>
            <label className="ms-nb-pill-toggle">
              <input type="checkbox" checked={tunnel} onChange={e => setTunnel(e.target.checked)} />
              <span>开启公网 HTTPS 隧道 (--tunnel)</span>
            </label>
            <label className="ms-nb-pill-toggle">
              <input type="checkbox" checked={withLlm} onChange={e => setWithLlm(e.target.checked)} />
              <span>同时启用 LLM (--with-llm)</span>
            </label>
            <label className="ms-nb-pill-toggle">
              <input type="checkbox" checked={builtinModels} onChange={e => setBuiltinModels(e.target.checked)} />
              <span>下载内置 MOSS 模型 (--builtin-models)</span>
            </label>
          </div>
          <div className="ms-nb-cmd-box">
            <div className="ms-nb-cmd-text">
              <Terminal size={15} />
              <code className="ms-mono">{command}</code>
            </div>
            <button type="button" className="ms-btn ms-btn-sm ms-btn-primary" onClick={copyCommand}>
              {copied ? <><Check size={14} /> 已复制</> : <><Copy size={14} /> 复制命令</>}
            </button>
          </div>
          {activeChannel.provider === 'modelscope' && (
            <div className="ms-nb-notice">
              <ShieldAlert size={14} />
              <span>魔搭免费 Notebook 不允许外部远程调用；远程算力池请使用平台允许外部 API 的实例，或仅在同一实例内关闭隧道使用。</span>
            </div>
          )}
        </div>
      )}

      {/* Step 3: Paste token & auto-connect */}
      <div className="ms-nb-step">
        <div className="ms-nb-step-head">
          <span className="ms-nb-step-num">3</span>
          <div>
            <strong>粘贴连接码，一键接入并测活</strong>
            <small className="ms-hint">支持终端输出的 koma-node://... 连接码或 node.json 全文，系统将自动保存节点并检查在线状态与真实显存</small>
          </div>
        </div>
        <div className="ms-nb-connect-row">
          <input
            type="text"
            className="ms-input ms-mono"
            value={tokenText}
            disabled={disabled}
            onChange={e => setTokenText(e.target.value)}
            onKeyDown={e => { if (e.key === 'Enter' && tokenText.trim()) { e.preventDefault(); void handleQuickConnect(); } }}
            placeholder="粘贴 koma-node://... 连接码（或 node.json 内容）"
          />
          <button
            type="button"
            className="ms-btn ms-btn-primary"
            disabled={disabled || !tokenText.trim()}
            onClick={() => void handleQuickConnect()}
          >
            <Zap size={14} /> {connecting ? '接入测活中…' : '一键接入'}
          </button>
        </div>
      </div>
    </section>
  );
}

export function NotebookChannelHelp({ node }) {
  const channel = notebookChannel(node);
  if (!channel) return null;
  const command = buildBootstrapCommand(channel, { autoSync: true, tunnel: true, printToken: true });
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
      <p>在实例终端进入项目目录运行：</p>
      <code className="ms-mono" style={{ overflowWrap: 'anywhere' }}>{command}</code>
      <p className="ms-hint">保存节点后系统会自动保留原有密钥（编辑时留空 API Key 即可）。实例销毁后重新运行并粘贴新连接码更新。</p>
    </div>
  );
}
