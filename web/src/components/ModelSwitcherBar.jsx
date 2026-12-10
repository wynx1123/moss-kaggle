import React, { useEffect, useState } from 'react';
import { StudioApi } from '../api.js';

const PRESET_MODELS_STORAGE = 'koma.model.presets.v1';

function loadPresets() {
  try {
    const raw = JSON.parse(localStorage.getItem(PRESET_MODELS_STORAGE) || '[]');
    return Array.isArray(raw) ? raw : [];
  } catch {
    return [];
  }
}

export default function ModelSwitcherBar({ kind = 'llm', currentModel = '', onSelectModel, onToast }) {
  const [open, setOpen] = useState(false);
  const [cache, setCache] = useState(null);
  const [llm, setLlm] = useState(null);
  const [presets, setPresets] = useState(loadPresets);
  const [repo, setRepo] = useState('');
  const [resolved, setResolved] = useState([]);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');

  const savePresets = (next) => {
    setPresets(next);
    try {
      localStorage.setItem(PRESET_MODELS_STORAGE, JSON.stringify(next));
    } catch {}
  };

  const refresh = async () => {
    setError('');
    try {
      const [cacheRes, llmRes] = await Promise.all([
        StudioApi.getCacheStatus().catch(() => null),
        kind === 'llm' ? StudioApi.getLlmStatus().catch(() => null) : Promise.resolve(null),
      ]);
      if (cacheRes) setCache(cacheRes);
      if (llmRes) setLlm(llmRes);
    } catch (failure) {
      setError(failure.message);
    }
  };

  useEffect(() => {
    if (open) void refresh();
  }, [open]);

  const resolveRepo = async () => {
    if (!repo.trim()) return;
    setBusy('resolve');
    setError('');
    try {
      const res = await StudioApi.resolveHfRepo(repo.trim());
      const files = (res.files || []).filter((item) =>
        kind === 'llm' ? item.filename.toLowerCase().endsWith('.gguf') : !item.filename.toLowerCase().endsWith('.gguf')
      );
      setResolved(files);
      if (!files.length) setError('该仓库未找到匹配的模型文件');
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy('');
    }
  };

  const switchTo = async (entry) => {
    setBusy('switch');
    setError('');
    try {
      if (kind === 'llm') {
        const payload = {
          source: entry.source || 'hf',
          repo: entry.repo || '',
          filename: entry.filename || entry.name || '',
          sha256: entry.sha256 || '',
          size: entry.size || 8 * 1024 ** 3,
          model: entry.model || (entry.filename || entry.name || 'koma-llm').split('/').pop().replace(/\.gguf$/i, ''),
          context_length: llm?.config?.context_length || 8192,
          gpu_layers: llm?.config?.gpu_layers ?? 99,
          mode: llm?.config?.mode || 'exclusive',
        };
        if (entry.url) payload.url = entry.url;
        const result = await StudioApi.switchLlm(payload);
        setLlm(result);
        onSelectModel?.(payload.model);
        onToast?.(`已切换大模型：${payload.model}`, 'good');
      } else {
        await StudioApi.studioAction('cache', '', 'fetch', entry);
        await refresh();
        onToast?.(`已加载模型：${entry.name || entry.filename}`, 'good');
      }
      const next = [entry, ...presets.filter((item) => (item.filename || item.name) !== (entry.filename || entry.name))].slice(0, 20);
      savePresets(next);
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy('');
    }
  };

  const persistDrive = async (name) => {
    setBusy('persist:' + name);
    setError('');
    try {
      const res = await StudioApi.persistModelCache(name);
      onToast?.(res.cached ? `Drive 已存在：${name}` : `已持久化到 Drive：${name}`, 'good');
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy('');
    }
  };

  const cachedItems = (cache?.items || []).filter((item) =>
    kind === 'llm' ? item.name.toLowerCase().endsWith('.gguf') : !item.name.toLowerCase().endsWith('.gguf')
  );

  return (
    <div className="ms-switcher-wrap">
      <div className="ms-row" style={{ gap: 8, flexWrap: 'wrap' }}>
        <button type="button" className="ms-btn ms-btn-sm" onClick={() => setOpen((v) => !v)}>
          {open ? '收起模型切换' : kind === 'llm' ? '快速切模型 / 持久化' : '旁路模型缓存 / Drive'}
        </button>
        {llm?.running && <span className="ms-tag good ms-mono">{llm.config?.model || currentModel}</span>}
      </div>
      {open && (
        <div className="ms-card ms-stack ms-switcher-drawer" style={{ marginTop: 10 }}>
          <div className="ms-row" style={{ justifyContent: 'space-between' }}>
            <strong style={{ fontSize: '0.86rem' }}>
              {kind === 'llm' ? '旁路 LLM 模型热切换 & Drive 持久化' : '本机缓存模型 & Drive 持久化'}
            </strong>
            <button type="button" className="ms-btn ms-btn-sm" disabled={Boolean(busy)} onClick={refresh}>
              刷新
            </button>
          </div>
          {error && <div className="ms-alert bad" role="alert">{error}</div>}
          <div className="ms-row" style={{ gap: 6 }}>
            <input
              className="ms-input ms-mono"
              style={{ flex: 1 }}
              placeholder="输入 HF Repo 一键解析，如 Qwen/Qwen3-8B-GGUF"
              value={repo}
              onChange={(e) => setRepo(e.target.value)}
            />
            <button type="button" className="ms-btn ms-btn-sm" disabled={Boolean(busy) || !repo.trim()} onClick={resolveRepo}>
              {busy === 'resolve' ? '解析中…' : '解析仓库'}
            </button>
          </div>
          {resolved.length > 0 && (
            <div className="ms-stack" style={{ gap: 4, maxHeight: 160, overflow: 'auto' }}>
              {resolved.map((file) => (
                <div className="ms-managed-row" key={file.filename} style={{ padding: '6px 0' }}>
                  <div>
                    <span className="ms-mono" style={{ fontSize: '0.78rem' }}>{file.filename}</span>
                    <small>{file.size ? `${(file.size / 1024 ** 3).toFixed(2)} GB` : '未知大小'} · {file.sha256 ? '已自动获取 SHA256' : '无 LFS 摘要'}</small>
                  </div>
                  <button
                    type="button"
                    className="ms-btn ms-btn-primary ms-btn-sm"
                    disabled={Boolean(busy) || !file.sha256}
                    onClick={() => switchTo({ source: 'hf', repo: repo.trim(), filename: file.filename, name: file.filename, sha256: file.sha256, size: file.size || 8 * 1024 ** 3 })}
                  >
                    {busy === 'switch' ? '切换中…' : kind === 'llm' ? '热切换并启动' : '拉取并挂载'}
                  </button>
                </div>
              ))}
            </div>
          )}
          {cachedItems.length > 0 && (
            <div className="ms-stack" style={{ gap: 4 }}>
              <span className="ms-eyebrow">已缓存模型（点击持久化或切换）</span>
              {cachedItems.map((item) => {
                const preset = presets.find((p) => (p.filename || p.name) === item.name);
                return (
                  <div className="ms-managed-row" key={item.name} style={{ padding: '6px 0' }}>
                    <div>
                      <span className="ms-mono" style={{ fontSize: '0.78rem' }}>{item.name}</span>
                      <small>{(item.bytes / 1024 ** 3).toFixed(2)} GB{item.protected ? ' · 使用中' : ''}</small>
                    </div>
                    <div className="ms-row" style={{ gap: 6 }}>
                      {kind === 'llm' && preset && (
                        <button type="button" className="ms-btn ms-btn-sm" disabled={Boolean(busy)} onClick={() => switchTo(preset)}>
                          切换运行
                        </button>
                      )}
                      {cache?.config?.drive_root && (
                        <button type="button" className="ms-btn ms-btn-sm" disabled={Boolean(busy)} onClick={() => persistDrive(item.name)}>
                          {busy === 'persist:' + item.name ? '同步中…' : '存到 Drive'}
                        </button>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
          {!cachedItems.length && !resolved.length && (
            <p className="ms-hint" style={{ margin: 0 }}>
              输入 Hugging Face 仓库名即可自动获取模型列表与 SHA256，支持热切换并持久化到 Google Drive。
            </p>
          )}
        </div>
      )}
    </div>
  );
}
