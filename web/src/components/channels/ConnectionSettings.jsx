import React, { useRef, useState } from 'react';
import { AlertTriangle, KeyRound, Save, Trash2, Upload } from 'lucide-react';
import ChannelSection from './ChannelSection.jsx';
import ColabAccounts from './ColabAccounts.jsx';
import ColabOptions from './ColabOptions.jsx';

function connectionSummary(isColab, config, forceUrl) {
  if (forceUrl) return '网关直连';
  if (!config.configured) return isColab ? '待授权' : '待配置 kaggle.json';
  if (isColab) return config.cli_available ? 'OAuth 已授权 · CLI 已安装' : 'OAuth 已授权 · 缺少 CLI';
  return `${config.username || '已授权'} · ${config.batch_ready ? '启动包已就绪' : '待生成启动包'}`;
}

function connectionWarning(isColab, config, forceUrl) {
  if (forceUrl) return '';
  if (isColab) {
    if (config.configured && !config.managed_ready) return '托管 Colab 需安装 google-colab-cli，执行 pip install google-colab-cli==0.8.0。';
    return '';
  }
  if (/^https?:\/\/(127\.0\.0\.1|localhost|\[::1\])(?::\d+)?(?:\/|$)/i.test(config.public_url || '')) {
    return 'Kaggle 无法访问本机地址，请改用公网域名或隧道地址。';
  }
  if (config.configured && !config.batch_ready) return '填写公网回连地址并保存，即可生成自动开机 Notebook。';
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
  };
}

function KaggleFields({ config, update }) {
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
      <label className="ms-channel-wide">公网回连地址（自动开机必填）
        <input className="ms-input ms-mono" value={config.public_url || ''} placeholder="https://studio.example.com"
          onChange={event => update({ public_url: event.target.value })} />
      </label>
    </div>
  );
}

export default function ConnectionSettings({ provider, engineSetup, canStart, disabled, saving, onSaving, onSaveEngineSetup, onRefreshEngine, onToast }) {
  const [edits, setEdits] = useState({});
  const fileInput = useRef(null);
  const isColab = provider === 'colab';
  const label = isColab ? 'Colab' : 'Kaggle';
  const fileName = isColab ? 'colab-credentials.json' : 'kaggle.json';
  const saved = engineSetup[provider] || {};
  const warning = connectionWarning(isColab, saved, engineSetup.force_url);
  const config = {
    ...saved,
    model_dataset: saved.model_dataset || 'huggingface',
    force_url: engineSetup.force_url || '',
    credential: '',
    ...edits,
  };
  const update = patch => setEdits(previous => ({ ...previous, ...patch }));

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
    <ChannelSection icon={KeyRound} title={`${label} 授权与连接`} open={!canStart && !engineSetup.force_url}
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
          {isColab ? <ColabOptions config={config} update={update} /> : <KaggleFields config={config} update={update} />}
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
