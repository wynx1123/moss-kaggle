import React, { useEffect, useMemo, useRef, useState } from 'react';
import { readEdgeConfig, StudioApi } from '../api.js';
import { isMmprojFilename, normalizeWorkflowForm } from '../studioUtils.js';
import {
  buildBaseModelCacheTarget,
  findBaseModelOption,
  getBaseModelFields,
  supportsBaseModelFile,
} from '../workflowModelSwitcher.js';

const PRESET_MODELS_STORAGE = 'koma.model.presets.v1';
const cloudflareDeployment = readEdgeConfig().deployment === 'cloudflare';

function loadPresets() {
  try {
    const raw = JSON.parse(localStorage.getItem(PRESET_MODELS_STORAGE) || '[]');
    return Array.isArray(raw) ? raw : [];
  } catch {
    return [];
  }
}

export default function ModelSwitcherBar({ kind = 'llm', nodeId = '', currentModel = '', workflowName = '', onSelectModel, onToast, onBusyChange }) {
  const [open, setOpen] = useState(false);
  const [cache, setCache] = useState(null);
  const [r2Items, setR2Items] = useState([]);
  const [llm, setLlm] = useState(null);
  const [workflowForm, setWorkflowForm] = useState(null);
  const [selectedLoaderKey, setSelectedLoaderKey] = useState('');
  const [presets, setPresets] = useState(loadPresets);
  const [repo, setRepo] = useState('');
  const [resolved, setResolved] = useState([]);
  const [resolvedMmproj, setResolvedMmproj] = useState(null);
  const [trustOnFirstUse, setTrustOnFirstUse] = useState(false);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const refreshRequest = useRef(0);

  const modelFields = useMemo(() => getBaseModelFields(workflowForm || {}), [workflowForm]);
  const selectedModelField = modelFields.find((field) => field.key === selectedLoaderKey) || modelFields[0] || null;

  const savePresets = (next) => {
    setPresets(next);
    try {
      localStorage.setItem(PRESET_MODELS_STORAGE, JSON.stringify(next));
    } catch {}
  };

  const refresh = async () => {
    const requestId = ++refreshRequest.current;
    setError('');
    try {
      const workflowPromise = kind === 'media' && workflowName
        ? StudioApi.getWorkflowForm(workflowName).catch((failure) => {
          setError(failure.message);
          return null;
        })
        : Promise.resolve(null);
      const [cacheRes, llmRes, workflowRes] = await Promise.all([
        StudioApi.getCacheStatus(nodeId).catch(() => null),
        kind === 'llm' ? StudioApi.getLlmStatus(nodeId).catch(() => null) : Promise.resolve(null),
        workflowPromise,
      ]);
      const r2Res = cloudflareDeployment ? await StudioApi.listR2ModelCache().catch(() => null) : null;
      if (requestId !== refreshRequest.current) return;
      if (cacheRes) setCache(cacheRes);
      if (r2Res?.items) setR2Items(r2Res.items);
      if (llmRes) setLlm(llmRes);
      setWorkflowForm(workflowRes ? normalizeWorkflowForm(workflowRes) : null);
    } catch (failure) {
      if (requestId === refreshRequest.current) setError(failure.message);
    }
  };

  useEffect(() => {
    if (open) void refresh();
  }, [open, workflowName, kind, nodeId]);

  useEffect(() => {
    onBusyChange?.(Boolean(busy));
    return () => onBusyChange?.(false);
  }, [busy, onBusyChange]);

  useEffect(() => {
    if (!modelFields.some((field) => field.key === selectedLoaderKey)) {
      setSelectedLoaderKey(modelFields[0]?.key || '');
    }
  }, [modelFields, selectedLoaderKey]);

  const resolveRepo = async () => {
    if (!repo.trim()) return;
    setBusy('resolve');
    setError('');
    try {
      const res = await StudioApi.resolveHfRepo(repo.trim());
      const all = (res.files || []).filter((item) =>
        kind === 'llm' ? item.filename.toLowerCase().endsWith('.gguf') : supportsBaseModelFile(item.filename)
      );
      const files = kind === 'llm' ? all.filter((item) => !isMmprojFilename(item.filename)) : all;
      const mmproj = kind === 'llm' ? (all.find((item) => isMmprojFilename(item.filename)) || null) : null;
      setResolved(files);
      setResolvedMmproj(mmproj);
      if (!files.length) setError('该仓库未找到匹配的模型文件');
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy('');
    }
  };

  const persistWorkflowSelection = async (field, modelName, form = workflowForm) => {
    if (!workflowName || !form) throw new Error('请先选择并读取 ComfyUI 工作流');
    if (field.locked) throw new Error('该模型节点已锁定，请先在工作流参数中解锁');

    const values = { ...form.values, [field.key]: modelName };
    const result = await StudioApi.saveWorkflowForm({
      wf: workflowName,
      values,
      locked: form.locked,
      hidden: form.hidden,
    });
    setWorkflowForm(normalizeWorkflowForm(result.form || result));
    onToast?.(`已将工作流节点 #${field.nodeId} 设为 ${modelName}`, 'good');
  };

  const selectWorkflowModel = async (modelName) => {
    if (!selectedModelField || !modelName) return;
    setBusy('select');
    setError('');
    try {
      await persistWorkflowSelection(selectedModelField, modelName);
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy('');
    }
  };

  const fetchAndSelectWorkflowModel = async (entry) => {
    if (!workflowName || !selectedModelField) throw new Error('当前工作流没有可替换的 UNETLoader 或 CheckpointLoader');
    const target = buildBaseModelCacheTarget(entry, selectedModelField);
    const cachePayload = { ...entry, ...target };
    const allowedCacheFields = ['name', 'source', 'repo', 'filename', 'url', 'sha256', 'size', 'target', 'trust_on_first_use'];
    await StudioApi.studioAction('cache', '', 'fetch', Object.fromEntries(
      allowedCacheFields.filter((key) => cachePayload[key] !== undefined).map((key) => [key, cachePayload[key]]),
    ));

    const requestId = ++refreshRequest.current;
    const [cacheRes, formData] = await Promise.all([
      StudioApi.getCacheStatus(),
      StudioApi.getWorkflowForm(workflowName),
    ]);
    if (requestId !== refreshRequest.current) throw new Error('工作流已刷新，请重新选择模型');
    if (cacheRes) setCache(cacheRes);

    const form = normalizeWorkflowForm(formData);
    setWorkflowForm(form);
    const refreshedField = getBaseModelFields(form).find((field) => field.key === selectedModelField.key);
    const option = findBaseModelOption(refreshedField, target);
    if (!refreshedField || !option) {
      throw new Error(`模型已缓存到 ${target.target}，但 ComfyUI 尚未在该节点选项中列出它。请刷新工作流选项后重试。`);
    }

    await persistWorkflowSelection(refreshedField, option, form);
    onToast?.(`模型已缓存并用于工作流：${option}`, 'good');
  };

  const switchTo = async (entry) => {
    setBusy('switch');
    setError('');
    try {
      let presetEntry = entry;
      if (kind === 'llm') {
        const mmprojFilename = entry.mmproj_filename || '';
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
          trust_on_first_use: !entry.sha256 && trustOnFirstUse,
          ...(mmprojFilename ? {
            mmproj_filename: mmprojFilename,
            mmproj_sha256: entry.mmproj_sha256 || '',
            mmproj_size: entry.mmproj_size || 2 * 1024 ** 3,
            mmproj_trust_on_first_use: !entry.mmproj_sha256 && trustOnFirstUse,
          } : {}),
        };
        if (entry.url) payload.url = entry.url;
        if (nodeId) payload.node_id = nodeId;
        const result = await StudioApi.switchLlm(payload);
        setLlm(result);
        if (result?.config?.sha256 || result?.config?.mmproj_sha256) {
          presetEntry = {
            ...entry,
            ...(result.config.sha256 ? { sha256: result.config.sha256, trust_on_first_use: false } : {}),
            ...(result.config.mmproj_sha256 ? { mmproj_sha256: result.config.mmproj_sha256, mmproj_trust_on_first_use: false } : {}),
          };
        }
        onSelectModel?.(payload.model);
        onToast?.(`已切换大模型：${payload.model}`, 'good');
      } else {
        await fetchAndSelectWorkflowModel(entry);
      }
      const next = [presetEntry, ...presets.filter((item) => (item.filename || item.name) !== (presetEntry.filename || presetEntry.name))].slice(0, 20);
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
      const res = await StudioApi.persistModelCache(name, nodeId);
      onToast?.(res.cached ? `Drive 已存在：${name}` : `已持久化到 Drive：${name}`, 'good');
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy('');
    }
  };

  const persistR2 = async (name) => {
    setBusy('persist-r2:' + name);
    setError('');
    try {
      const res = await StudioApi.persistModelCacheR2(name);
      setR2Items((items) => [res, ...items.filter((item) => item.key !== res.key)]);
      onToast?.(res.cached ? `R2 已存在：${name}` : `已持久化到 R2：${name}`, 'good');
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy('');
    }
  };

  const restoreR2 = async (item) => {
    setBusy('restore-r2:' + item.key);
    setError('');
    try {
      if (kind === 'llm') {
        await StudioApi.restoreModelCacheR2(item);
        await switchTo({ source: 'local', name: item.name, filename: item.name, sha256: item.sha256, size: item.bytes });
      } else {
        if (!workflowName || !selectedModelField) throw new Error('请先选择当前工作流和模型加载节点');
        const target = buildBaseModelCacheTarget({ filename: item.name, name: item.name }, selectedModelField);
        await StudioApi.restoreModelCacheR2(item, target.target);
        const form = normalizeWorkflowForm(await StudioApi.getWorkflowForm(workflowName));
        setWorkflowForm(form);
        const field = getBaseModelFields(form).find((entry) => entry.key === selectedModelField.key);
        const option = findBaseModelOption(field, target);
        if (!field || !option) throw new Error(`模型已恢复到 ${target.target}，但当前工作流尚未列出该模型`);
        await persistWorkflowSelection(field, option, form);
      }
      onToast?.(`已从 R2 恢复模型：${item.name}`, 'good');
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy('');
    }
  };

  const cachedItems = (cache?.items || []).filter((item) =>
    kind === 'llm' ? item.name.toLowerCase().endsWith('.gguf') : !item.name.toLowerCase().endsWith('.gguf')
  );
  const cachedModelOption = selectedModelField && cachedItems.length
    ? (item) => findBaseModelOption(selectedModelField, { modelName: item.name, filename: item.name })
    : () => '';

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
          {kind === 'media' && (
            <div className="ms-card ms-stack" style={{ padding: 12, background: 'var(--ms-surface-2)' }}>
              <div className="ms-row" style={{ justifyContent: 'space-between' }}>
                <div>
                  <strong style={{ fontSize: '0.82rem' }}>ComfyUI 底座模型</strong>
                  <small style={{ display: 'block', marginTop: 4, color: 'var(--ms-ink-3)' }}>
                    {workflowName ? `工作流：${workflowName}` : '请先在工作流页启用 ComfyUI 工作流'}
                  </small>
                </div>
                <button type="button" className="ms-btn ms-btn-sm" disabled={Boolean(busy) || !workflowName} onClick={refresh}>
                  读取节点选项
                </button>
              </div>
              {modelFields.length > 1 && (
                <label className="ms-stack" style={{ gap: 5 }}>
                  <span className="ms-hint">选择要替换的模型加载节点</span>
                  <select className="ms-select" value={selectedModelField?.key || ''} onChange={(event) => setSelectedLoaderKey(event.target.value)}>
                    {modelFields.map((field) => (
                      <option key={field.key} value={field.key}>#{field.nodeId} · {field.classType} · {field.input}</option>
                    ))}
                  </select>
                </label>
              )}
              {selectedModelField ? (
                <label className="ms-stack" style={{ gap: 5 }}>
                  <span className="ms-hint">
                    #{selectedModelField.nodeId} · {selectedModelField.classType} · {selectedModelField.input}
                    {selectedModelField.locked ? ' · 已锁定' : ''}
                  </span>
                  <select
                    className="ms-select ms-mono"
                    aria-label="底座模型"
                    value={selectedModelField.value}
                    disabled={Boolean(busy) || selectedModelField.locked || !selectedModelField.options.length}
                    onChange={(event) => { void selectWorkflowModel(event.target.value); }}
                  >
                    {!selectedModelField.options.includes(selectedModelField.value) && selectedModelField.value && (
                      <option value={selectedModelField.value}>{selectedModelField.value} · 当前值</option>
                    )}
                    {selectedModelField.options.map((option) => <option key={option} value={option}>{option}</option>)}
                  </select>
                </label>
              ) : (
                <p className="ms-hint" style={{ margin: 0 }}>
                  {workflowName ? '此工作流没有可识别的 UNETLoader 或 CheckpointLoader 模型选项。' : '选择工作流后可读取 UNETLoader / CheckpointLoader 的真实模型选项。'}
                </p>
              )}
              {selectedModelField && !selectedModelField.options.length && (
                <p className="ms-hint" style={{ margin: 0 }}>当前没有运行时模型枚举，请启动 GPU 后重新读取节点选项。</p>
              )}
              {selectedModelField && !selectedModelField.locked && (
                <p className="ms-hint" style={{ margin: 0 }}>选择后会保存到工作流参数，并随 image/video 的队列提交生效。</p>
              )}
            </div>
          )}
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
          {kind === 'llm' && resolved.some((file) => !file.sha256) && (
            <label className="ms-row">
              <input type="checkbox" checked={trustOnFirstUse} onChange={(event) => setTrustOnFirstUse(event.target.checked)} />
              首次下载后计算并锁定 SHA-256
            </label>
          )}
          {resolved.length > 0 && (
            <div className="ms-stack" style={{ gap: 4, maxHeight: 160, overflow: 'auto' }}>
              {resolvedMmproj && (
                <div className="ms-hint" style={{ fontSize: '0.75rem' }}>
                  已检测到同仓库视觉投影：<span className="ms-mono">{resolvedMmproj.filename}</span>，切换时将自动挂载。
                </div>
              )}
              {resolved.map((file) => (
                <div className="ms-managed-row" key={file.filename} style={{ padding: '6px 0' }}>
                  <div>
                    <span className="ms-mono" style={{ fontSize: '0.78rem' }}>{file.filename}</span>
                    <small>{file.size ? `${(file.size / 1024 ** 3).toFixed(2)} GB` : '未知大小'} · {file.sha256 ? '已自动获取 SHA256' : '无 LFS 摘要'}</small>
                  </div>
                  <button
                    type="button"
                    className="ms-btn ms-btn-primary ms-btn-sm"
                    disabled={Boolean(busy) || (!file.sha256 && (kind !== 'llm' || !trustOnFirstUse)) || (kind === 'media' && !selectedModelField)}
                    onClick={() => switchTo({ source: 'hf', repo: repo.trim(), filename: file.filename, name: file.filename, sha256: file.sha256, trust_on_first_use: !file.sha256 && trustOnFirstUse, size: file.size || 8 * 1024 ** 3, ...(resolvedMmproj ? { mmproj_filename: resolvedMmproj.filename, mmproj_sha256: resolvedMmproj.sha256 || '', mmproj_size: resolvedMmproj.size || 2 * 1024 ** 3 } : {}) })}
                  >
                    {busy === 'switch' ? '切换中…' : busy === 'select' ? '保存中…' : kind === 'llm' ? '热切换并启动' : '下载并快捷替换'}
                  </button>
                </div>
              ))}
            </div>
          )}
          {cachedItems.length > 0 && (
            <div className="ms-stack" style={{ gap: 4 }}>
              <span className="ms-eyebrow">{kind === 'llm' ? '已缓存模型' : '已缓存模型（可持久化或用于当前节点）'}</span>
              {cachedItems.map((item) => {
                const preset = presets.find((p) => (p.filename || p.name) === item.name);
                return (
                  <div className="ms-managed-row" key={item.name} style={{ padding: '6px 0' }}>
                    <div>
                      <span className="ms-mono" style={{ fontSize: '0.78rem' }}>{item.name}</span>
                      <small>{(item.bytes / 1024 ** 3).toFixed(2)} GB{item.protected ? ' · 使用中' : ''}</small>
                    </div>
                    <div className="ms-row" style={{ gap: 6 }}>
                      {kind === 'media' && cachedModelOption(item) && (
                        <button type="button" className="ms-btn ms-btn-sm" disabled={Boolean(busy) || selectedModelField?.locked} onClick={() => selectWorkflowModel(cachedModelOption(item))}>
                          用于当前工作流
                        </button>
                      )}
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
                      {cloudflareDeployment && (
                        <button type="button" className="ms-btn ms-btn-sm" disabled={Boolean(busy)} onClick={() => persistR2(item.name)}>
                          {busy === 'persist-r2:' + item.name ? '上传中…' : '存到 R2'}
                        </button>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
          {cloudflareDeployment && r2Items.length > 0 && (
            <div className="ms-stack" style={{ gap: 4 }}>
              <span className="ms-eyebrow">R2 私有模型</span>
              {r2Items
                .filter((item) => kind === 'llm' ? item.name.toLowerCase().endsWith('.gguf') : !item.name.toLowerCase().endsWith('.gguf'))
                .map((item) => (
                  <div className="ms-managed-row" key={item.key} style={{ padding: '6px 0' }}>
                    <div>
                      <span className="ms-mono" style={{ fontSize: '0.78rem' }}>{item.name}</span>
                      <small>{(item.bytes / 1024 ** 3).toFixed(2)} GB · {item.sha256.slice(0, 12)}…</small>
                    </div>
                    <button type="button" className="ms-btn ms-btn-sm" disabled={Boolean(busy) || (kind === 'media' && !selectedModelField)} onClick={() => restoreR2(item)}>
                      {busy === 'restore-r2:' + item.key ? '恢复中…' : kind === 'llm' ? '恢复并运行' : '恢复并应用'}
                    </button>
                  </div>
                ))}
            </div>
          )}
          {!cachedItems.length && !resolved.length && (
            <p className="ms-hint" style={{ margin: 0 }}>
              {kind === 'llm'
                ? '输入 Hugging Face 仓库名即可自动获取模型列表与 SHA256，支持热切换并持久化到 Google Drive。'
                : '输入 Hugging Face 仓库名可获取模型文件与 SHA256，下载后会链接到当前 UNETLoader / CheckpointLoader 并保存为该工作流的新任务模型。'}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
