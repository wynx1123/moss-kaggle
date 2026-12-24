import React, { useRef, useState } from 'react';
import { AlertTriangle, ExternalLink, Globe, KeyRound, Save, Square, Trash2, Upload } from 'lucide-react';
import { StudioApi } from '../../api.js';
import ChannelSection from './ChannelSection.jsx';
import ColabAccounts from './ColabAccounts.jsx';
import ColabOptions from './ColabOptions.jsx';

const KAGGLE_SLUG_RE = /^[A-Za-z0-9_-]+\/[A-Za-z0-9_-]+$/;

function connectionSummary(isColab, config, forceUrl) {
  if (forceUrl) return '网关直连';
  if (!config.configured) return isColab ? '待授权' : '待配置 kaggle.json';
  if (isColab) return config.cli_available ? 'OAuth 已授权 · CLI 已安装' : 'OAuth 已授权 · 缺少 CLI';
  if (config.callback_tunnel?.active) return `${config.username || '已授权'} · 回连隧道运行中`;
  if (config.batch_ready) return `${config.username || '已授权'} · 启动包已就绪`;
  return `${config.username || '已授权'} · ${config.auto_tunnel_ready ? '开机自动开隧道' : '待生成启动包'}`;
}

function connectionWarning(isColab, config, forceUrl) {
  if (forceUrl) return '';
  if (isColab) {
    if (config.configured && !config.managed_ready) return '托管 Colab 需安装 google-colab-cli，执行 pip install google-colab-cli==0.8.0。';
    return '';
  }
  if (/^https?:\/\/(127\.0\.0\.1|localhost|\[::1\])(?::\d+)?(?:\/|$)/i.test(config.public_url || '')) {
    return 'Kaggle 无法访问本机地址，请留空自动开启临时隧道，或改用公网域名。';
  }
  if (config.configured && !config.batch_ready && !config.auto_tunnel_ready) {
    return '填写公网回连地址并保存，即可生成自动开机 Notebook。';
  }
  return '';
}

function kagglePayload(config, key) {
  const username = config.username?.trim();
  const payload = { public_url: config.public_url?.trim() || '' };
  if (username && key) {
    payload.kaggle_username = username;
    payload.kaggle_key = key;
  }
  if (config.kernel?.trim() || username) payload.kernel = config.kernel?.trim() || `${username}/koma-studio`;
  if (config.model_dataset?.trim()) payload.model_dataset = config.model_dataset.trim();
  return payload;
}

function colabPayload(config, json) {
  return {
    ...(json && { colab_json: json }),
    colab_accelerator: config.accelerator || 'T4',
    colab_high_ram: Boolean(config.high_ram),
    colab_auto_queue: Boolean(config.auto_queue),
    colab_min_vram_gb: Number(config.min_vram_gb) || 0,
    colab_dual_port: Boolean(config.dual_port),
    colab_skip_default_models: config.skip_default_models !== false,
  };
}

function KaggleFields({ config, update, tunnelBusy, onToggleTunnel }) {
  const tunnel = config.callback_tunnel || {};
  const autoReady = Boolean(config.auto_tunnel_ready);
  return (
    <div className="ms-channel-fields">
      <label>Kaggle 用户名
        <input className="ms-input ms-mono" value={config.username || ''} autoComplete="off"
          placeholder="yourname" onChange={event => update({ username: event.target.value })} />
      </label>
      <label>API Token / Key
        <input className="ms-input ms-mono" type="password" value={config.credential} autoComplete="new-password"
          placeholder={config.configured ? '留空沿用现有密钥' : 'KGAT_… 或 kaggle.json 中的 key'}
          onChange={event => update({ credential: event.target.value })} />
      </label>
      <label>Kernel ID
        <input className="ms-input ms-mono" value={config.kernel || ''} placeholder={`${config.username || 'yourname'}/koma-studio`}
          onChange={event => update({ kernel: event.target.value })} />
      </label>
      <label>权重来源
        <input className="ms-input ms-mono" value={config.model_dataset} placeholder="huggingface 或 用户名/数据集"
          onChange={event => update({ model_dataset: event.target.value })} />
      </label>
      <div className="ms-channel-wide ms-channel-tunnel-field">
        <label>
          <span>公网回连地址{autoReady ? '（留空则开机自动开启临时隧道）' : '（自动开机必填）'}</span>
          <div className="ms-channel-input-row">
            <input className="ms-input ms-mono" value={config.public_url || ''} placeholder="留空自动开启临时公网隧道，或填写自有域名"
              onChange={event => update({ public_url: event.target.value })} />
            {autoReady && (
              tunnel.active ? (
                <button type="button" className="ms-btn ms-btn-danger" disabled={tunnelBusy} onClick={() => onToggleTunnel('stop')}>
                  <Square size={14} /> {tunnelBusy ? '关闭中…' : '停止隧道'}
                </button>
              ) : (
                <button type="button" className="ms-btn" disabled={tunnelBusy} onClick={() => onToggleTunnel('start')}>
                  <Globe size={14} /> {tunnelBusy ? '开启中…' : '一键开启回连隧道'}
                </button>
              )
            )}
          </div>
        </label>
        {autoReady && (
          <p className="ms-hint">
            {tunnel.active
              ? `临时公网回连隧道运行中（${tunnel.provider ? `${tunnel.provider} · ` : ''}${tunnel.url}），已自动写入回连地址。`
              : '本机运行无需手动配置域名：可直接点击上方「启动 Kaggle 并部署」自动开启回连隧道，或先点右侧按钮立即开启。'}
          </p>
        )}
      </div>
    </div>
  );
}

export default function ConnectionSettings({ provider, engineSetup, canStart, disabled, saving, onSaving, onSaveEngineSetup, onRefreshEngine, onToast }) {
  const [edits, setEdits] = useState({});
  const [tunnelBusy, setTunnelBusy] = useState(false);
  const fileInput = useRef(null);
  const isColab = provider === 'colab';
  const label = isColab ? 'Colab' : 'Kaggle';
  const fileName = isColab ? 'colab-credentials.json' : 'kaggle.json';
  const saved = engineSetup[provider] || {};
  const warning = connectionWarning(isColab, saved, engineSetup.force_url);
  const config = {
    ...saved,
    skip_default_models: saved.skip_default_models ?? true,
    model_dataset: saved.model_dataset || 'huggingface',
    force_url: engineSetup.force_url || '',
    credential: '',
    ...edits,
  };
  const update = patch => setEdits(previous => ({ ...previous, ...patch }));
  const validKernel = !isColab && KAGGLE_SLUG_RE.test((config.kernel || '').trim()) ? config.kernel.trim() : '';

  async function toggleTunnel(action) {
    if (disabled || tunnelBusy) return;
    setTunnelBusy(true);
    try {
      const result = await StudioApi.callbackTunnel(action);
      if (action === 'start') {
        const url = result?.tunnel?.url || result?.setup?.kaggle?.public_url || '';
        setEdits(previous => ({ ...previous, public_url: url }));
        onToast?.(result?.batch_rebuilt ? `回连隧道已开启并生成启动包：${url}` : `回连隧道已开启：${url}`, 'good');
      } else {
        setEdits(previous => {
          const next = { ...previous };
          delete next.public_url;
          return next;
        });
        onToast?.('临时回连隧道已停止', 'good');
      }
      await onRefreshEngine?.();
    } catch (error) {
      onToast?.(error.message, 'bad');
    } finally {
      setTunnelBusy(false);
    }
  }

  async function importFile(event) {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file) return;
    try {
      const text = await file.text();
      const parsed = JSON.parse(text);
      if (isColab) {
        if (parsed.type !== 'authorized_user' || !parsed.refresh_token) throw new Error('需要 authorized_user 格式的 JSON');
        update({ credential: text });
      } else {
        if (!parsed.username || !parsed.key) throw new Error('文件缺少 username 或 key');
        const patch = { username: String(parsed.username), credential: String(parsed.key) };
        if (!config.kernel || config.kernel === `${config.username}/koma-studio`) patch.kernel = `${parsed.username}/koma-studio`;
        update(patch);
      }
      onToast?.(`已读取 ${fileName}，保存后生效`, 'good');
    } catch (error) {
      onToast?.(`读取 ${fileName} 失败：${error.message}`, 'bad');
    }
  }

  async function save(clear = false) {
    if (disabled || !onSaveEngineSetup) return;
    onSaving('connection');
    try {
      if (clear) {
        await onSaveEngineSetup(isColab ? { clear_colab_creds: true } : { clear_kaggle_creds: true });
        update({ credential: '' });
      } else {
        const credential = config.credential.trim();
        await onSaveEngineSetup({
          runtime_provider: provider,
          force_url: config.force_url.trim(),
          ...(isColab ? colabPayload(config, credential) : kagglePayload(config, credential)),
        });
        setEdits({});
      }
    } catch (error) {
      onToast?.(error.message, 'bad');
    } finally {
      onSaving('');
    }
  }

  return (
    <ChannelSection id="channel-connection" icon={KeyRound} title={`${label} 授权与连接`} open={!canStart && !engineSetup.force_url}
      summary={connectionSummary(isColab, saved, engineSetup.force_url)}>
      {warning && <div className="ms-channel-warning"><AlertTriangle size={15} />{warning}</div>}
      {isColab && (
        <fieldset className="ms-channel-form" disabled={disabled}>
          <ColabAccounts config={saved} onRefreshEngine={onRefreshEngine} onToast={onToast} />
        </fieldset>
      )}
      <form onSubmit={event => { event.preventDefault(); void save(); }}>
        <fieldset className="ms-channel-form" disabled={disabled}>
          <div className="ms-channel-actions">
            <span className="ms-hint">{isColab ? '已有 Colab 凭据可直接导入' : '在 Kaggle → Settings → API 获取凭据'}</span>
            <div className="ms-row">
              {!isColab && (
                <a className="ms-btn" href="https://www.kaggle.com/settings" target="_blank" rel="noreferrer">
                  获取 API Token <ExternalLink size={13} />
                </a>
              )}
              {validKernel && (
                <a className="ms-btn" href={`https://www.kaggle.com/code/${validKernel}`} target="_blank" rel="noreferrer">
                  打开 Kernel <ExternalLink size={13} />
                </a>
              )}
              <input ref={fileInput} type="file" hidden accept=".json,application/json" onChange={importFile} />
              <button type="button" className="ms-btn" onClick={() => fileInput.current?.click()}>
                <Upload size={14} /> 导入 {fileName}
              </button>
              {saved.configured && (
                <button type="button" className="ms-btn ms-btn-danger" onClick={() => save(true)}>
                  <Trash2 size={14} /> 清除凭据
                </button>
              )}
            </div>
          </div>
          {isColab ? <ColabOptions config={config} update={update} /> : (
            <KaggleFields config={config} update={update} tunnelBusy={tunnelBusy} onToggleTunnel={toggleTunnel} />
          )}
          <label>直连 GPU 网关 URL（可选）
            <input className="ms-input ms-mono" value={config.force_url} onChange={event => update({ force_url: event.target.value })}
              placeholder="留空自动发现，如 http://127.0.0.1:8000" />
          </label>
          <button type="submit" className="ms-btn ms-btn-primary">
            <Save size={15} /> {saving ? '保存中…' : `保存 ${label} 配置`}
          </button>
        </fieldset>
      </form>
    </ChannelSection>
  );
}
