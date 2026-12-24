import React, { useState } from 'react';
import { Cable, Copy, Eye, EyeOff, KeyRound } from 'lucide-react';
import { StudioApi } from '../../api.js';
import ChannelSection from './ChannelSection.jsx';

export default function ClientEndpoints({ onToast, isCloudflare = false }) {
  const base = typeof document === 'undefined' ? '' : new URL('.', document.baseURI).href.replace(/\/$/, '');
  const [clientApi, setClientApi] = useState(null);
  const [showKey, setShowKey] = useState(false);
  const [loadingKey, setLoadingKey] = useState(false);

  async function copy(label, value) {
    if (!value) return;
    try {
      await navigator.clipboard.writeText(value);
      onToast?.(`已复制 ${label}`, 'good');
    } catch {
      onToast?.('请选中内容手动复制', 'bad');
    }
  }

  async function loadKey() {
    setLoadingKey(true);
    try {
      const data = await StudioApi.getPanelClientApi();
      setClientApi(data);
    } catch (error) {
      onToast?.(error.message || '读取 API 密钥失败', 'bad');
    } finally {
      setLoadingKey(false);
    }
  }

  return (
    <ChannelSection icon={Cable} title="第三方客户端接口" summary="OpenAI / NovelAI">
      {[['OpenAI Base URL', `${base}/v1`], ['NovelAI', base]].map(([label, url]) => (
        <div className="ms-channel-endpoint" key={label}>
          <label>{label}
            <input className="ms-input ms-mono" readOnly value={url} onFocus={event => event.target.select()} />
          </label>
          <button type="button" className="ms-btn" onClick={() => void copy(label, url)} aria-label={`复制 ${label}`}>
            <Copy size={14} /> 复制
          </button>
        </div>
      ))}
      {!isCloudflare && !globalThis.KOMA_DEMO_MODE && (
        <div className="ms-channel-endpoint">
          <label>API Key（Bearer 密钥）
            <input
              className="ms-input ms-mono"
              readOnly
              type={showKey ? 'text' : 'password'}
              value={clientApi ? (clientApi.api_key_enabled ? clientApi.api_key : '') : ''}
              placeholder={clientApi ? (clientApi.api_key_enabled ? '' : '当前未配置 KOMA_API_KEY') : '点击右侧按钮读取本地 API 密钥'}
              onFocus={event => event.target.select()}
            />
          </label>
          {!clientApi ? (
            <button type="button" className="ms-btn" disabled={loadingKey} onClick={() => void loadKey()}>
              <KeyRound size={14} /> {loadingKey ? '读取中…' : '读取密钥'}
            </button>
          ) : (
            <>
              <button type="button" className="ms-btn" disabled={!clientApi.api_key} onClick={() => setShowKey(value => !value)}>
                {showKey ? <EyeOff size={14} /> : <Eye size={14} />} {showKey ? '隐藏' : '显示'}
              </button>
              <button type="button" className="ms-btn" disabled={!clientApi.api_key} onClick={() => void copy('API Key', clientApi.api_key)}>
                <Copy size={14} /> 复制密钥
              </button>
            </>
          )}
        </div>
      )}
      <p className="ms-hint">
        OpenAI 与 NovelAI 请求均需携带 Bearer 密钥；已接入的 AMD / 魔搭在线对话节点也会自动聚合到 <code>/v1/models</code> 与 <code>/v1/chat/completions</code>。
      </p>
    </ChannelSection>
  );
}
