import React, { useEffect, useRef, useState } from 'react';
import { Cpu, Download, Gauge, HardDrive, Library, Play, RefreshCw, Save, ScanSearch, Send, Server, Square, Trash2 } from 'lucide-react';
import { StudioApi } from '../../api.js';
import { llmTemplates, providerLabels, templateToEngineLlm } from '../../notebookChannels.js';
import { isMmprojFilename } from '../../studioUtils.js';
import './ModelSettings.css';

const defaults = {
  llm: {
    source: 'hf', repo: '', filename: '', url: '', sha256: '', size: '', trust_on_first_use: false,
    mmproj_filename: '', mmproj_url: '', mmproj_sha256: '', mmproj_size: '', mmproj_trust_on_first_use: false,
    context_length: 4096, gpu_layers: 99, mode: 'exclusive', model: 'koma-llm', speculative_type: 'none', draft_tokens: 3,
  },
  budgets: { enabled: false, daily_cu: 0, session_cu: 0, low_remaining_cu: 0, low_remaining_kaggle_hours: 0 },
  cache: { max_gb: 30, low_watermark_gb: 5, drive_root: '', prefetch: true, sources: [] },
};
const sources = { hf: 'Hugging Face', r2: 'R2 / HTTPS 直链', drive: 'Google Drive', local: 'GPU 本地缓存' };
// SettingsCenter retains each template request across tab remounts. A new selection creates a new object.
const appliedTemplates = new WeakSet();
const domesticProviders = new Set(['amd', 'modelscope']);
const repoPattern = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;
const shaPattern = '[0-9a-fA-F]{64}';
const gib = 1024 ** 3;
const fileSize = { type: 'number', min: 1, max: 500 * gib, step: 1 };
const decimal = { type: 'number', min: 0, max: 1e9, step: 'any', required: true };
const directUrl = { type: 'url', pattern: 'https://[^?#@]+', placeholder: 'https://…', title: '请填写不含凭据和查询参数的 HTTPS 地址' };

function formatBytes(bytes) {
  if (bytes >= gib) return `${(bytes / gib).toFixed(2)} GiB`;
  if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(1)} MiB`;
  return `${Math.ceil(bytes / 1024)} KiB`;
}

function formGroup(group, values) {
  const fields = { ...defaults[group], ...values };
  if (group === 'cache') {
    if (!Array.isArray(fields.sources)) throw new Error('缓存来源格式错误');
    fields.sources = JSON.stringify(fields.sources, null, 2);
  }
  return fields;
}

function checkResponse(data) {
  if (data?.ok === false) throw new Error(data.message || data.detail || '请求失败，请重试');
  if (!data || typeof data !== 'object' || Array.isArray(data)) throw new Error('未收到有效的设置响应，请重试');
}

function hasGroupFields(group, values) {
  return values && Object.keys(defaults[group]).some(key => Object.hasOwn(values, key));
}

function readSettings(data) {
  checkResponse(data);
  const settings = data.settings ?? data;
  const result = {};
  for (const group of Object.keys(defaults)) {
    const values = settings?.[group];
    if (!hasGroupFields(group, values)) {
      throw new Error('设置数据不完整');
    }
    result[group] = formGroup(group, values);
  }
  return result;
}

function changesFor(group, saved, draft) {
  const patch = {};
  for (const key of Object.keys(defaults[group])) {
    const value = draft[key];
    if (value === saved[key]) continue;
    // Both controllers merge fields. Omitting a cleared limit would retain the previous file's size.
    if ((key === 'size' || key === 'mmproj_size') && value === '') {
      patch[key] = (key === 'size' ? 8 : 2) * gib;
    } else {
      patch[key] = value;
    }
  }
  return patch;
}

function cachePatch(cache, patch) {
  if (cache.low_watermark_gb > cache.max_gb) throw new Error('最低可用空间不能超过缓存容量上限');
  if (patch.sources === undefined) return patch;
  let entries;
  try { entries = JSON.parse(patch.sources); }
  catch { throw new Error('请检查缓存来源的 JSON 格式'); }
  if (!Array.isArray(entries) || entries.length > 100) throw new Error('缓存来源应为最多 100 项的 JSON 数组');
  return { ...patch, sources: entries };
}

function checkStart(llm) {
  if (!llm.filename) throw new Error('请填写 GGUF 文件名');
  if (llm.source === 'hf' && !repoPattern.test(llm.repo)) throw new Error('请填写 owner/repository 格式的 Hugging Face 仓库');
  if (llm.source === 'r2' && !llm.url) throw new Error('请填写模型 HTTPS 直链');
  if (!llm.sha256 && !llm.trust_on_first_use) throw new Error('请在高级设置中填写模型 SHA-256，或启用首次下载指纹锁定');
  if (llm.mmproj_filename) {
    if (llm.source === 'r2' && !llm.mmproj_url) throw new Error('请填写 mmproj HTTPS 直链');
    if (!llm.mmproj_sha256 && !llm.mmproj_trust_on_first_use) throw new Error('请在高级设置中填写 mmproj SHA-256，或启用视觉权重指纹锁定');
  }
}

function fileFields(file, prefix = '') {
  return {
    [prefix + 'filename']: file?.filename || '',
    [prefix + 'sha256']: file?.sha256 || '',
    [prefix + 'size']: file?.size || '',
    [prefix + 'url']: '',
    [prefix + 'trust_on_first_use']: false,
  };
}

function fieldsFor(values, update) {
  return (key, label, { options, type = 'text', ...props } = {}) => {
    const onChange = ({ target }) => {
      if (type === 'checkbox') update({ [key]: target.checked });
      else update({ [key]: type === 'number' && target.value !== '' ? target.valueAsNumber : target.value });
    };
    if (type === 'checkbox') {
      return <label className="ms-model-check"><input type="checkbox" name={key} checked={values[key]} onChange={onChange} />{label}</label>;
    }
    const control = { name: key, value: values[key] ?? '', onChange, ...props };
    return (
      <label className="ms-model-field">
        {label}
        {options ? (
          <select className="ms-select" {...control}>
            {Object.entries(options).map(([value, title]) => <option key={value} value={value}>{title}</option>)}
          </select>
        ) : <input className="ms-input" type={type} {...control} />}
      </label>
    );
  };
}

function FilePicker({ files, value, label, optional, onChoose }) {
  if (!files.length) return null;
  return (
    <label className="ms-model-field">
      {label} · {files.length} 个文件
      <select className="ms-select" value={value} onChange={event => onChoose(files.find(file => file.filename === event.target.value))}>
        {optional && <option value="">纯文本，不使用视觉权重</option>}
        {value && !files.some(file => file.filename === value) && <option value={value}>{value}</option>}
        {files.map(file => (
          <option key={file.filename} value={file.filename}>{file.filename}{file.size ? ` (${formatBytes(file.size)})` : ''}</option>
        ))}
      </select>
    </label>
  );
}

function CacheDownload({ onFetch }) {
  const [asset, setAsset] = useState({ source: 'r2', name: '', filename: '', url: '', repo: '', sha256: '', trust_on_first_use: false, size: '', target: '' });
  const field = fieldsFor(asset, patch => setAsset(previous => ({ ...previous, ...patch })));
  const { source, name, filename, repo, url, sha256, trust_on_first_use, size, target } = asset;
  const hasPath = source === 'hf' || source === 'drive';
  const submit = event => {
    event.preventDefault();
    onFetch({
      source, name, filename: hasPath && filename ? filename : name,
      ...(source === 'hf' ? { repo } : {}),
      ...(source === 'r2' ? { url } : {}),
      ...(sha256 ? { sha256 } : { trust_on_first_use }),
      ...(size !== '' ? { size } : {}),
      ...(target ? { target } : {}),
    });
  };
  return (
    <details className="ms-model-details">
      <summary>受控下载与校验</summary>
      <form className="ms-model-stack" onSubmit={submit}>
        <div className="ms-model-grid">
          {field('source', '下载来源', { options: sources })}
          {field('name', '缓存文件名', { required: true, maxLength: 240, placeholder: 'model.safetensors' })}
          {source === 'r2' && field('url', '资产 HTTPS 直链', { type: 'url', pattern: 'https://.+', required: true })}
          {source === 'hf' && field('repo', '来源仓库', { pattern: '[A-Za-z0-9_.\\-]+/[A-Za-z0-9_.\\-]+', placeholder: 'owner/repository', required: true })}
          {hasPath && field('filename', '来源文件路径', { maxLength: 240, placeholder: '留空使用缓存文件名' })}
          {field('target', 'ComfyUI 目标路径（可选）', { maxLength: 240, placeholder: 'loras/model.safetensors' })}
          {field('size', '大小上限（字节，可选）', fileSize)}
          {field('sha256', '资产 SHA-256', { pattern: shaPattern, required: !trust_on_first_use })}
        </div>
        <div className="ms-row">
          {field('trust_on_first_use', '首次获取后锁定资产指纹', { type: 'checkbox' })}
          <button className="ms-btn" type="submit"><Download />{source === 'local' ? '校验本地文件' : '下载并校验'}</button>
        </div>
      </form>
    </details>
  );
}

function CacheResult({ data }) {
  if (!data) return null;
  const limit = data.config?.max_bytes ?? data.config?.max_gb * gib;
  return (
    <div className="ms-model-stack">
      {Number.isFinite(data.bytes) && (
        <div className="ms-row ms-model-usage" role="status">
          <span>已用 {formatBytes(data.bytes)}{Number.isFinite(limit) && ` / ${formatBytes(limit)}`}</span>
          {limit > 0 && <progress aria-label="缓存用量" value={data.bytes} max={limit} />}
          {Number.isFinite(data.free_bytes) && <span>磁盘可用 {formatBytes(data.free_bytes)}</span>}
        </div>
      )}
      {data.sha256 && <output>已校验 {data.name} · {data.sha256}</output>}
      {data.deleted && <output>已清理 {data.deleted.length} 个文件</output>}
      <details className="ms-model-details">
        <summary>缓存响应详情</summary>
        <pre className="ms-status-json">{JSON.stringify(data, null, 2)}</pre>
      </details>
    </div>
  );
}

export default function ModelSettings({ onToast, notebookProvider, prefillLlmTemplate, onOpenTemplates, isCloudflare }) {
  const [saved, setSaved] = useState(null);
  const [draft, setDraft] = useState(null);
  const [loadError, setLoadError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const [nodes, setNodes] = useState(null);
  const [nodeError, setNodeError] = useState('');
  const [target, setTarget] = useState(null);
  const [resolved, setResolved] = useState(null);
  const [llmStatus, setLlmStatus] = useState(null);
  const [cacheStatus, setCacheStatus] = useState(null);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState(null);
  const pendingTemplate = useRef(prefillLlmTemplate);
  const lastTemplate = useRef(null);
  const forms = useRef({});

  useEffect(() => {
    let live = true;
    StudioApi.getStudioSettings().then(data => {
      if (!live) return;
      const initial = readSettings(data);
      setSaved(initial);
      setDraft(initial);
    }).catch(failure => { if (live) setLoadError(failure.message); });
    return () => { live = false; };
  }, [attempt]);

  useEffect(() => {
    let live = true;
    StudioApi.listStudioItems('nodes').then(data => {
      if (live) setNodes(data.items || []);
    }).catch(failure => {
      if (live) {
        setNodes([]);
        setNodeError(failure.message);
      }
    });
    return () => { live = false; };
  }, [attempt]);

  const matches = nodes?.filter(node => notebookProvider && node.provider === notebookProvider && node.enabled !== false) || [];
  const preferred = matches.find(node => node.health?.online) || matches[0];
  const nodeId = target && target.provider === notebookProvider ? target.id : preferred?.id || '';
  const selected = nodes?.find(node => node.id === nodeId);
  const nodeArg = nodeId ? { node_id: nodeId } : {};
  const domestic = domesticProviders.has(selected?.provider || notebookProvider);

  useEffect(() => {
    setLlmStatus(null);
    setCacheStatus(null);
  }, [nodeId, notebookProvider]);

  const patch = (group, fields) => {
    setDraft(previous => ({ ...previous, [group]: { ...previous[group], ...fields } }));
  };

  const fillTemplate = template => {
    if (!template) return;
    try {
      const mapped = templateToEngineLlm(template);
      patch('llm', {
        ...mapped, size: mapped.size ?? '', mmproj_size: mapped.mmproj_size ?? '',
        // HF downloads resolve paths relative to the repository, including subdirectories.
        ...(mapped.source === 'hf' && {
          filename: template.files[0].filename, mmproj_filename: template.mmproj?.filename || '',
        }),
        mmproj_trust_on_first_use: Boolean(template.mmproj?.trust_on_first_use && !mapped.mmproj_sha256),
      });
      setResolved(null);
      setError(null);
      return mapped;
    } catch (failure) {
      setError({ group: 'llm', message: failure.message });
    }
  };

  const loaded = Boolean(saved);
  useEffect(() => {
    // The parent can clear the opening template before the settings request completes.
    if (prefillLlmTemplate) pendingTemplate.current = prefillLlmTemplate;
    if (!loaded || busy || !pendingTemplate.current) return;
    const template = pendingTemplate.current;
    pendingTemplate.current = null;
    const token = template._token ?? template;
    if (lastTemplate.current === token || appliedTemplates.has(template)) return;
    if (fillTemplate(template)) {
      lastTemplate.current = token;
      appliedTemplates.add(template);
    }
  }, [loaded, busy, prefillLlmTemplate]);

  if (!loaded) {
    if (!loadError) return <p role="status" className="ms-hint">正在读取模型、预算与缓存设置…</p>;
    return (
      <div className="ms-row ms-alert error ms-model-load-error" role="alert">
        设置读取失败 · {loadError}
        <button className="ms-btn" type="button" onClick={() => {
          setLoadError('');
          setNodeError('');
          setAttempt(value => value + 1);
        }}>重新读取</button>
      </div>
    );
  }

  const { llm, budgets, cache } = draft;
  const groups = Object.keys(defaults);
  const changes = Object.fromEntries(groups.map(group => [group, changesFor(group, saved[group], draft[group])]));
  const dirty = groups.filter(group => Object.keys(changes[group]).length > 0);
  const llmField = fieldsFor(llm, fields => {
    if ('repo' in fields || 'source' in fields) setResolved(null);
    if ('source' in fields && llm.source === 'r2') {
      fields.url = '';
      fields.mmproj_url = '';
    }
    if (fields.mmproj_filename === '') Object.assign(fields, fileFields(null, 'mmproj_'));
    if (fields.speculative_type === 'none') fields.draft_tokens = saved.llm.draft_tokens;
    patch('llm', fields);
  });
  const budgetField = fieldsFor(budgets, fields => patch('budgets', fields));
  const cacheField = fieldsFor(cache, fields => patch('cache', fields));

  const run = async (group, task) => {
    if (busy) return;
    setBusy(group);
    setError(null);
    try { await task(); }
    catch (failure) { setError({ group, message: failure.message }); }
    finally { setBusy(''); }
  };

  const resolveGguf = () => run('llm', async () => {
    const repo = llm.repo.trim();
    if (!repoPattern.test(repo)) throw new Error('请填写 owner/repository 格式的 Hugging Face 仓库');
    let source = domestic ? 'hf-mirror' : 'huggingface';
    let result;
    try { result = await StudioApi.resolveHfRepo(repo, source); }
    catch (failure) {
      if (!domestic) throw failure;
      source = 'huggingface';
      result = await StudioApi.resolveHfRepo(repo, source);
    }
    const files = (result.files || []).filter(file => /\.gguf$/i.test(file.filename));
    const models = files.filter(file => !isMmprojFilename(file.filename));
    const vision = files.filter(file => isMmprojFilename(file.filename));
    if (!models.length) throw new Error('仓库中未找到 GGUF 主模型文件');
    setResolved({ models, vision });
    patch('llm', { source: 'hf', repo, ...fileFields(models[0]), ...fileFields(vision.length === 1 ? vision[0] : null, 'mmproj_') });
    onToast?.(`${source === 'hf-mirror' ? 'HF-Mirror' : 'Hugging Face'} 已解析 ${models.length} 个模型、${vision.length} 个视觉权重`, 'good');
  });

  const save = async (requested, apply = false) => {
    const payload = {};
    for (const group of requested) {
      if (dirty.includes(group)) payload[group] = group === 'cache' ? cachePatch(cache, changes.cache) : changes[group];
    }
    if (!apply && !Object.keys(payload).length) return;
    const response = apply
      ? await StudioApi.applyCacheConfig({ cache: payload.cache || {}, ...nodeArg })
      : await StudioApi.saveStudioSettings(payload);
    checkResponse(response);
    // Settings PUT returns all sections. Only accept the sections that were submitted.
    const updated = {};
    for (const group of requested) {
      const submitted = payload[group] || {};
      // Some gateways acknowledge the cache PUT without echoing their configuration.
      if (apply && response.ok === true && response.config == null) {
        updated.cache = { ...saved.cache, ...submitted, sources: cache.sources };
        continue;
      }
      const result = apply ? response.config : response.settings?.[group];
      if (!hasGroupFields(group, result) || !Object.keys(submitted).every(key => Object.hasOwn(result, key))) {
        throw new Error('服务端未返回完整的保存结果，请重试');
      }
      updated[group] = formGroup(group, { ...saved[group], ...result });
    }
    if (apply) setCacheStatus(response);
    setSaved(previous => ({ ...previous, ...updated }));
    setDraft(previous => ({ ...previous, ...updated }));
    onToast?.(apply ? `缓存配置已应用到${selected?.name || '当前主引擎'}` : '设置已保存', 'good');
  };

  const formProps = group => ({
    className: 'ms-model-stack',
    ref: element => { forms.current[group] = element; },
    onSubmit: event => {
      event.preventDefault();
      const action = event.nativeEvent.submitter?.value;
      void run(group, async () => {
        if (action === 'start') checkStart(llm);
        await save([group], action === 'apply');
        if (action === 'start') {
          const result = await StudioApi.studioAction('llm', '', 'start', { mode: llm.mode, ...nodeArg });
          checkResponse(result);
          setLlmStatus(result);
        }
      });
    },
  });

  const feedback = group => (
    <>
      {busy === group && <span role="status" className="ms-hint">处理中…</span>}
      {error?.group === group && <div className="ms-alert error" role="alert">{error.message}</div>}
    </>
  );
  const saveButton = (group, label) => (
    <button className="ms-btn ms-model-save" type="submit" disabled={!dirty.includes(group)}><Save />{label}</button>
  );
  const status = llmStatus?.status?.state || llmStatus?.state || llmStatus?.phase || (llmStatus?.running ? '运行中' : '已返回状态');

  return (
    <fieldset className="ms-model-settings" disabled={Boolean(busy)} onInvalidCapture={event => {
      const details = event.target.closest('details');
      if (details) details.open = true;
    }}>
      <div className="ms-row ms-model-node">
        <label><Server />目标节点
          <select className="ms-select" disabled={!nodes} value={nodeId} onChange={event => setTarget({ provider: notebookProvider, id: event.target.value })}>
            <option value="">当前主引擎</option>
            {nodes?.map(node => (
              <option key={node.id} value={node.id}>{node.name}（{providerLabels[node.provider] || node.provider} · {node.health?.online ? '在线' : '离线'}）</option>
            ))}
          </select>
        </label>
        <span>{domestic ? '优先 HF-Mirror' : 'Hugging Face 直连'}</span>
        {dirty.length > 1 && (
          <button type="button" className="ms-btn ms-model-save" onClick={() => {
            if (dirty.every(group => forms.current[group].reportValidity())) void run('all', () => save(dirty));
          }}><Save />保存全部修改</button>
        )}
      </div>
      {nodeError && <div role="alert" className="ms-alert error">节点列表读取失败 · {nodeError}</div>}
      {feedback('all')}

      <section className="ms-model-section">
        <h3><Cpu />私有大模型</h3>
        <form {...formProps('llm')}>
          <div className="ms-row ms-model-tools">
            <select className="ms-select" value="" aria-label="模型模板" onChange={event => {
              const template = llmTemplates.find(item => item.id === event.target.value);
              const mapped = fillTemplate(template);
              if (mapped) onToast?.(`已填入 ${mapped.model}${mapped.mmproj_filename ? '（含视觉 mmproj）' : ''}`, 'good');
            }}>
              <option value="">从模板库填入…</option>
              {llmTemplates.map(item => <option key={item.id} value={item.id}>{item.title} · {item.mmproj ? '含视觉' : '纯文本'}</option>)}
            </select>
            {onOpenTemplates && <button type="button" className="ms-btn" onClick={onOpenTemplates}><Library />打开完整模板库</button>}
          </div>
          <div className="ms-model-grid">
            {llmField('source', '模型来源', { options: sources })}
            {llmField('model', '模型别名', { required: true, maxLength: 120, pattern: '[a-zA-Z0-9_.:\\/\\-]+' })}
          </div>
          {llm.source === 'hf' && (
            <div className="ms-row ms-model-tools">
              {llmField('repo', 'Hugging Face 仓库', { maxLength: 300, placeholder: 'owner/repository' })}
              <button className="ms-btn" type="button" disabled={!nodes || !llm.repo.trim()} onClick={resolveGguf}><ScanSearch />自动解析 GGUF</button>
            </div>
          )}
          {llm.source === 'r2' && llmField('url', '模型 HTTPS 直链', directUrl)}
          {resolved && (
            <div className="ms-model-grid">
              <FilePicker label="GGUF 量化版本" files={resolved.models} value={llm.filename} onChoose={file => patch('llm', fileFields(file))} />
              <FilePicker label="视觉投影 mmproj" optional files={resolved.vision} value={llm.mmproj_filename} onChoose={file => patch('llm', fileFields(file, 'mmproj_'))} />
            </div>
          )}
          <div className="ms-model-grid">
            {llmField('filename', 'GGUF 文件名', { maxLength: 240, pattern: '.+\\.[gG][gG][uU][fF]' })}
            {llmField('mmproj_filename', '视觉投影 mmproj（可选）', { maxLength: 240, pattern: '.+\\.[gG][gG][uU][fF]' })}
          </div>
          {llm.source === 'r2' && llm.mmproj_filename && llmField('mmproj_url', 'mmproj HTTPS 直链', directUrl)}
          <details className="ms-model-details">
            <summary>高级设置 · 文件校验与推理</summary>
            <div className="ms-model-grid">
              <div className="ms-model-stack">
                {llmField('sha256', '模型 SHA-256', { pattern: shaPattern })}
                {llmField('size', '模型大小上限（字节）', { ...fileSize, placeholder: '默认 8 GiB' })}
                {llmField('trust_on_first_use', '首次下载后锁定模型指纹', { type: 'checkbox' })}
              </div>
              <div className="ms-model-stack">
                {llmField('mmproj_sha256', 'mmproj SHA-256', { pattern: shaPattern })}
                {llmField('mmproj_size', 'mmproj 大小上限（字节）', { ...fileSize, max: 20 * gib, placeholder: '默认 2 GiB' })}
                {llmField('mmproj_trust_on_first_use', '首次下载后锁定视觉权重指纹', { type: 'checkbox' })}
              </div>
              {llmField('context_length', '上下文长度', { type: 'number', min: 512, max: 1048576, required: true })}
              {llmField('gpu_layers', 'GPU 层数', { type: 'number', min: 0, max: 999, required: true })}
              {llmField('mode', '显存运行模式', { options: { exclusive: '独占 · 释放 ComfyUI 显存', coexist: '共存 · 大显存节点' } })}
              {llmField('speculative_type', '投机解码', { options: { none: '关闭', 'draft-mtp': 'MTP · 需模型自带预测头' } })}
              {llm.speculative_type === 'draft-mtp' && llmField('draft_tokens', '每次草拟 token 数', { type: 'number', min: 1, max: 8, required: true })}
            </div>
          </details>
          <div className="ms-row">
            {saveButton('llm', '保存模型')}
            <button type="submit" className="ms-btn" disabled={!nodes} value="start"><Play />保存并启动 LLM</button>
            <button type="button" className="ms-btn" disabled={!nodes} onClick={() => run('llm', async () => setLlmStatus(await StudioApi.studioAction('llm', '', 'stop', nodeArg)))}><Square />停止 LLM</button>
            <button type="button" className="ms-btn" disabled={!nodes} onClick={() => run('llm', async () => setLlmStatus(await StudioApi.getLlmStatus(nodeId)))}><RefreshCw />读取状态</button>
            {llmStatus && <output>{status}</output>}
          </div>
          {feedback('llm')}
        </form>
      </section>

      <section className="ms-model-section">
        <div className="ms-row">
          <h3><Gauge />预算守护</h3>
          {budgetField('enabled', '启用 CU 预算熔断', { type: 'checkbox' })}
        </div>
        <form {...formProps('budgets')}>
          <span className="ms-hint">启用后，达到任一 CU 阈值会暂停算力。Kaggle 余量仅提醒。设为 0 可关闭单项阈值。</span>
          <div className="ms-model-grid ms-model-budget">
            {budgetField('daily_cu', '每日上限（CU）', decimal)}
            {budgetField('session_cu', '单次运行上限（CU）', decimal)}
            {budgetField('low_remaining_cu', '低余量熔断（CU）', decimal)}
            {budgetField('low_remaining_kaggle_hours', 'Kaggle 余量提醒（小时）', { ...decimal, max: isCloudflare ? 1e6 : 1e9, title: '设为 0 关闭提醒' })}
          </div>
          <div className="ms-row">{saveButton('budgets', '保存预算')}{feedback('budgets')}</div>
        </form>
      </section>

      <section className="ms-model-section">
        <h3><HardDrive />模型资产缓存</h3>
        <form {...formProps('cache')}>
          <div className="ms-model-grid">
            {cacheField('max_gb', '缓存容量上限（GiB）', { ...decimal, max: 10000 })}
            {cacheField('low_watermark_gb', '磁盘最低可用空间（GiB）', { ...decimal, max: 10000 })}
          </div>
          {cacheField('prefetch', '启动后预取已配置模型', { type: 'checkbox' })}
          <details className="ms-model-details">
            <summary>高级设置 · Drive 与缓存来源</summary>
            <div className="ms-model-stack">
              {cacheField('drive_root', '节点已挂载的 Google Drive 目录', { maxLength: isCloudflare ? 4096 : 1024, placeholder: '/content/drive/MyDrive/Koma' })}
              <label className="ms-model-field">
                缓存来源（JSON 数组，最多 100 项）
                <textarea className="ms-textarea ms-mono" name="sources" rows={4} spellCheck={false} value={cache.sources}
                  onChange={event => patch('cache', { sources: event.target.value })}
                  placeholder='[{"source":"hf","repo":"owner/repository","filename":"model.safetensors","sha256":"64 位十六进制摘要","target":"loras/model.safetensors"}]' />
              </label>
            </div>
          </details>
          <div className="ms-row">
            {saveButton('cache', '保存缓存设置')}
            <button type="submit" className="ms-btn" disabled={!nodes} value="apply"><Send />{dirty.includes('cache') ? '保存并应用到节点' : '应用到节点'}</button>
            <button type="button" className="ms-btn" disabled={!nodes} onClick={() => run('cache', async () => setCacheStatus(await StudioApi.getCacheStatus(nodeId)))}><RefreshCw />读取缓存</button>
            <button type="button" className="ms-btn" disabled={!nodes} onClick={() => run('cache', async () => setCacheStatus(await StudioApi.studioAction('cache', '', 'cleanup', nodeArg)))}><Trash2 />按水位清理</button>
          </div>
        </form>
        {feedback('cache')}
        <CacheResult data={cacheStatus} />
        <CacheDownload onFetch={asset => run('cache', async () => setCacheStatus(await StudioApi.studioAction('cache', '', 'fetch', { ...asset, ...nodeArg })))} />
      </section>
    </fieldset>
  );
}
