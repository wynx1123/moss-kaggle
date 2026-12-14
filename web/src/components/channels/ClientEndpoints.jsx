import React from 'react';
import { Cable, Copy } from 'lucide-react';
import ChannelSection from './ChannelSection.jsx';

export default function ClientEndpoints({ onToast }) {
  const base = typeof document === 'undefined' ? '' : new URL('.', document.baseURI).href.replace(/\/$/, '');

  async function copy(label, url) {
    try {
      await navigator.clipboard.writeText(url);
      onToast?.(`已复制 ${label} 地址`, 'good');
    } catch {
      onToast?.('请选中地址手动复制', 'bad');
    }
  }

  return (
    <ChannelSection icon={Cable} title="第三方客户端接口" summary="OpenAI / NovelAI">
      {[['OpenAI', `${base}/v1`], ['NovelAI', base]].map(([label, url]) => (
        <div className="ms-channel-endpoint" key={label}>
          <label>{label}
            <input className="ms-input ms-mono" readOnly value={url} onFocus={event => event.target.select()} />
          </label>
          <button type="button" className="ms-btn" onClick={() => copy(label, url)} aria-label={`复制 ${label}`}>
            <Copy size={14} /> 复制
          </button>
        </div>
      ))}
      <p className="ms-hint">NovelAI 请求需携带 Bearer 密钥。</p>
    </ChannelSection>
  );
}
