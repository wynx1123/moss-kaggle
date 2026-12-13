import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  BookOpen, Check, Copy, Cpu, Download, FileCode2, Play, Plus,
  RefreshCw, Search, ShieldAlert, Sparkles, Terminal, Trash2, Upload, Eye,
} from 'lucide-react';
import {
  buildBootstrapCommand,
  buildColabCommand,
  buildLocalRunnerCommand,
  llmTemplates,
  imageTemplates,
  notebookChannels,
  platformTemplates,
  platformRecipeOptions,
} from '../notebookChannels.js';

const CUSTOM_TEMPLATES_KEY = 'koma.custom_templates.v1';

const CAPABILITY_LABELS = {
  chat: '对话',
  coding: '编程',
  vision: '视觉看图',
  uncensored: '无审查',
  llm: '大模型推理',
  image: '文生图',
  fullstack: '生图+大模型',
};

function formatGiB(bytes) {
  const n = Number(bytes);
  if (!Number.isFinite(n) || n <= 0) return '—';
  if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(2)} GiB`;
  return `${(n / 1024 ** 2).toFixed(0)} MiB`;
}

function loadCustomTemplates() {
  try {
    const parsed = JSON.parse(localStorage.getItem(CUSTOM_TEMPLATES_KEY) || '[]');
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

function validateGgufEntry(entry, label = '文件') {
  if (!entry || typeof entry !== 'object') {
    throw new Error(`${label}必须为对象`);
  }
  if (!entry.filename || !String(entry.filename).toLowerCase().endsWith('.gguf')) {
    throw new Error(`${label}必须为 .gguf 文件`);
  }
  if (!Number.isInteger(entry.size) || entry.size < 1) {
    throw new Error(`${entry.filename} 缺少有效的正整数字节数 size`);
  }
  if (entry.sha256 && !/^[a-fA-F0-9]{64}$/.test(entry.sha256)) {
    throw new Error(`${entry.filename} 的 sha256 必须为 64 位十六进制`);
  }
  if (entry.url && !String(entry.url).startsWith('https://')) {
    throw new Error(`${entry.filename} 的直链 url 必须使用 HTTPS`);
  }
}

function validateImportedTemplate(raw, fallbackName = 'custom-template') {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    throw new Error('模板文件必须为 JSON 对象');
  }
  const src = raw.templates && typeof raw.templates === 'object'
    ? Object.values(raw.templates)[0]
    : raw;
  if (!src || typeof src !== 'object') {
    throw new Error('找不到有效的模板定义字段');
  }
  const id = String(src.id || fallbackName).trim().replace(/[^a-zA-Z0-9._-]/g, '-').slice(0, 64);
  if (!id) throw new Error('模板缺少有效 id');
  if (llmTemplates.some(t => t.id === id)) throw new Error('此 ID 已用于内置模板，请为自定义模板更换 ID。');
  if (!Array.isArray(src.files) || src.files.length === 0) {
    throw new Error('模板 files 数组不能为空');
  }
  for (const file of src.files) validateGgufEntry(file, '模型文件');
  if (src.mmproj) validateGgufEntry(src.mmproj, '视觉投影 mmproj');
  const totalBytes = src.files.reduce((sum, item) => sum + Number(item.size || 0), 0)
    + Number(src.mmproj?.size || 0);
  return {
    ...src,
    id,
    title: String(src.title || id),
    description: String(src.description || ''),
    sources: Array.isArray(src.sources) && src.sources.length ? src.sources : [src.source || 'modelscope'],
    source: (Array.isArray(src.sources) && src.sources[0]) || src.source || 'modelscope',
    model: String(src.model || id),
    recommended_ram_gb: Number(src.recommended_ram_gb || 8),
    recommended_vram_gb: Number(src.recommended_vram_gb || 0),
    context_length: Number(src.context_length || 8192),
    gpu_layers: Number.isInteger(src.gpu_layers) ? src.gpu_layers : 999,
    capabilities: Array.isArray(src.capabilities) && src.capabilities.length
      ? src.capabilities
      : (src.mmproj ? ['chat', 'vision'] : ['chat']),
    platforms: Array.isArray(src.platforms) && src.platforms.length
      ? src.platforms
      : ['modelscope:cpu', 'modelscope:gpu', 'amd:gpu', 'local:any'],
    total_bytes: totalBytes,
    _custom: true,
  };
}

export default function TemplatesPage({ onApplyTemplateToEngine, onGoEngine, onToast }) {
  const fileInputRef = useRef(null);
  const [customTemplates, setCustomTemplates] = useState(loadCustomTemplates);
  const [selectedPlatform, setSelectedPlatform] = useState('all');
  const [category, setCategory] = useState('all');
  const [query, setQuery] = useState('');
  const [selectedKey, setSelectedKey] = useState('');

  // Workbench interactive script toggles
  const [targetPlatformId, setTargetPlatformId] = useState('modelscope:cpu');
  const [pairedPresetId, setPairedPresetId] = useState('');
  const [codeTab, setCodeTab] = useState('shell'); // shell | local | json
  const [autoSync, setAutoSync] = useState(true);
  const [useModelscopeMirror, setUseModelscopeMirror] = useState(true);
  const [tunnel, setTunnel] = useState(false);
  const [withPanel, setWithPanel] = useState(true);
  const [llmOnly, setLlmOnly] = useState(true);
  const [noSmoke, setNoSmoke] = useState(false);
  const [sourceOverride, setSourceOverride] = useState('');
  const [localAction, setLocalAction] = useState('run');
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    try {
      localStorage.setItem(CUSTOM_TEMPLATES_KEY, JSON.stringify(customTemplates));
    } catch {}
  }, [customTemplates]);

  const allModels = useMemo(() => {
    const byId = new Map();
    for (const tpl of llmTemplates) byId.set(tpl.id, tpl);
    for (const tpl of customTemplates) if (!byId.has(tpl.id)) byId.set(tpl.id, tpl);
    return Array.from(byId.values());
  }, [customTemplates]);

  const catalogEntries = useMemo(() => {
    const items = [];
    for (const plat of platformTemplates) {
      for (const recipe of plat.recipes || []) {
        items.push({
          key: `platform:${recipe.id}`,
          kind: 'platform',
          platformId: plat.id,
          platform: plat,
          recipe,
          title: recipe.title,
          subtitle: `${plat.label} · ${plat.specs}`,
          summary: recipe.summary,
          notes: recipe.notes || '',
          platforms: [plat.id],
          capabilities: [recipe.kind, ...(plat.backend ? [] : [])],
          verified: recipe.verified === true,
          defaultPresetId: recipe.default_preset || '',
        });
      }
    }
    for (const tpl of allModels) {
      const totalBytes = tpl.total_bytes
        || (tpl.files || []).reduce((s, f) => s + Number(f.size || 0), 0) + Number(tpl.mmproj?.size || 0);
      items.push({
        key: `model:${tpl.id}`,
        kind: tpl._custom ? 'custom' : 'model',
        template: { ...tpl, total_bytes: totalBytes },
        title: tpl.title || tpl.id,
        subtitle: `${tpl.repo || 'direct'} · ${tpl.model}`,
        summary: tpl.description || '',
        notes: tpl.notes || '',
        platforms: Array.isArray(tpl.platforms) && tpl.platforms.length
          ? tpl.platforms
          : ['modelscope:cpu', 'modelscope:gpu', 'amd:gpu', 'local:any'],
        capabilities: tpl.capabilities || ['chat'],
        verified: !tpl._custom && tpl.id === 'qwen4-amd-verified',
        defaultPresetId: tpl.id,
      });
    }
    return items;
  }, [allModels]);

  const filteredEntries = useMemo(() => {
    const q = query.trim().toLowerCase();
    return catalogEntries.filter(entry => {
      if (selectedPlatform !== 'all' && !entry.platforms.includes(selectedPlatform)) return false;
      if (category === 'model' && entry.kind !== 'model' && entry.kind !== 'custom') return false;
      if (category === 'image' && entry.recipe?.image_preset !== 'moss-image-int8') return false;
      if (category === 'platform' && entry.kind !== 'platform') return false;
      if (category === 'custom' && entry.kind !== 'custom') return false;
      if (!q) return true;
      const hay = `${entry.title} ${entry.subtitle} ${entry.summary} ${entry.notes} ${entry.capabilities.join(' ')}`.toLowerCase();
      return hay.includes(q);
    });
  }, [catalogEntries, selectedPlatform, category, query]);

  useEffect(() => {
    if (!filteredEntries.some(e => e.key === selectedKey)) {
      setSelectedKey(filteredEntries[0]?.key || '');
    }
  }, [filteredEntries, selectedKey]);

  const activeEntry = useMemo(
    () => filteredEntries.find(e => e.key === selectedKey) || filteredEntries[0] || null,
    [filteredEntries, selectedKey],
  );

  // Sync sensible defaults when user switches active catalog entry or top platform rail
  useEffect(() => {
    if (!activeEntry) return;
    if (activeEntry.kind === 'platform') {
      const plat = activeEntry.platform;
      const defs = platformRecipeOptions(plat, activeEntry.recipe);
      setTargetPlatformId(plat.id);
      setPairedPresetId(activeEntry.defaultPresetId || defs.llmPreset || '');
      setAutoSync(defs.autoSync !== false);
      setTunnel(false);
      setWithPanel(plat.provider !== 'kaggle');
      setLlmOnly(Boolean(defs.llmOnly));
      setUseModelscopeMirror(plat.provider === 'modelscope');
      setSourceOverride(defs.llmSource || '');
      setCodeTab(plat.id === 'local:any' ? 'local' : 'shell');
    } else if (activeEntry.template) {
      const tpl = activeEntry.template;
      const preferredPlat = (selectedPlatform !== 'all' && activeEntry.platforms.includes(selectedPlatform))
        ? selectedPlatform
        : (activeEntry.platforms.includes('modelscope:cpu') ? 'modelscope:cpu' : (activeEntry.platforms[0] || 'local:any'));
      setTargetPlatformId(preferredPlat);
      setPairedPresetId(tpl.id);
      setLlmOnly(true);
      setSourceOverride('');
      const platMeta = platformTemplates.find(p => p.id === preferredPlat);
      const defs = platMeta?.default_options || {};
      setAutoSync(preferredPlat !== 'local:any');
      setTunnel(false);
      setWithPanel(true);
      setUseModelscopeMirror(preferredPlat.startsWith('modelscope:'));
      setCodeTab(preferredPlat === 'local:any' ? 'local' : 'shell');
    }
  }, [activeEntry?.key, selectedPlatform]);

  const activePlatformMeta = useMemo(
    () => platformTemplates.find(p => p.id === targetPlatformId) || null,
    [targetPlatformId],
  );
  const railPlatformMeta = useMemo(
    () => (selectedPlatform === 'all' ? null : platformTemplates.find(p => p.id === selectedPlatform) || null),
    [selectedPlatform],
  );
  const resolvedModelTemplate = useMemo(() => {
    if (activeEntry?.template) return activeEntry.template;
    if (pairedPresetId) return allModels.find(m => m.id === pairedPresetId) || null;
    return null;
  }, [activeEntry, pairedPresetId, allModels]);
  const resolvedImageTemplate = imageTemplates.find(t => t.id === activeEntry?.recipe?.image_preset);

  const shellCommand = useMemo(() => {
    if (!activeEntry) return '';
    if (activeEntry.kind === 'platform' && activeEntry.recipe?.custom_command && !pairedPresetId) {
      return activeEntry.recipe.custom_command;
    }
    if (targetPlatformId === 'colab:gpu') {
      if (!resolvedModelTemplate) return '';
      return buildColabCommand(resolvedModelTemplate, {
        autoSync, withPanel, noSmoke, llmSource: sourceOverride,
        customTemplate: resolvedModelTemplate._custom, llmPreset: resolvedModelTemplate.id,
      });
    }
    if (targetPlatformId === 'local:any') {
      return resolvedModelTemplate
        ? buildLocalRunnerCommand(resolvedModelTemplate, {
            action: localAction,
            llmSource: sourceOverride,
            withPanel,
            noSmoke,
          })
        : 'python -m notebooks.llm_presets list';
    }
    const ch = notebookChannels.find(c => `${c.provider}:${c.instance_type}` === targetPlatformId);
    if (ch) {
      return buildBootstrapCommand(ch, {
        autoSync,
        useModelscopeMirror,
        tunnel,
        withPanel,
        llmOnly: llmOnly || Boolean(pairedPresetId),
        withLlm: Boolean(activeEntry.recipe?.kind === 'fullstack'),
        builtinModels: platformRecipeOptions(activePlatformMeta, activeEntry.recipe).builtinModels && !pairedPresetId,
        modelSource: platformRecipeOptions(activePlatformMeta, activeEntry.recipe).modelSource,
        llmPreset: pairedPresetId || '',
        customTemplate: resolvedModelTemplate?._custom,
        smokeImage: Boolean(resolvedImageTemplate) && !noSmoke,
        llmSource: sourceOverride,
        downloadConnections: activeEntry.recipe?.default_options?.downloadConnections,
        noSmoke,
        printToken: tunnel,
      });
    }
    if (activeEntry.recipe?.custom_command) {
      return activeEntry.recipe.custom_command;
    }
    if (resolvedModelTemplate) {
      return buildLocalRunnerCommand(resolvedModelTemplate, {
        action: localAction,
        llmSource: sourceOverride,
        withPanel,
        noSmoke,
      });
    }
    return '';
  }, [
    activeEntry, pairedPresetId, targetPlatformId, resolvedModelTemplate, localAction,
    sourceOverride, withPanel, noSmoke, autoSync, useModelscopeMirror, tunnel, llmOnly, activePlatformMeta,
  ]);

  const localCliCommand = useMemo(() => {
    if (!resolvedModelTemplate) {
      return '# 当前流程模板不含独立 GGUF 模型；可在下方「联动模型预设」选择一个大模型，或查看左侧大模型列表';
    }
    return buildLocalRunnerCommand(resolvedModelTemplate, {
      action: localAction,
      llmSource: sourceOverride,
      withPanel,
      noSmoke,
    });
  }, [resolvedModelTemplate, localAction, sourceOverride, withPanel, noSmoke]);

  const manifestJsonText = useMemo(() => {
    if (resolvedModelTemplate) return JSON.stringify(resolvedModelTemplate, null, 2);
    if (activeEntry?.recipe) return JSON.stringify({ platform: activeEntry.platform, recipe: activeEntry.recipe, image_template: resolvedImageTemplate }, null, 2);
    return '{}';
  }, [resolvedModelTemplate, resolvedImageTemplate, activeEntry]);

  const displayedCode = codeTab === 'shell' ? shellCommand : codeTab === 'local' ? localCliCommand : manifestJsonText;

  const copyDisplayed = async () => {
    if (!displayedCode) return;
    try {
      await navigator.clipboard.writeText(displayedCode);
      setCopied(true);
      onToast?.('已复制到剪贴板', 'good');
      setTimeout(() => setCopied(false), 1800);
    } catch {
      onToast?.('浏览器未授予剪贴板权限，请手动选中复制', 'bad');
    }
  };

  const handleImportTemplateFile = async (event) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file) return;
    try {
      if (file.size > 262144) throw new Error('模板 JSON 文件不能超过 256 KB');
      const raw = JSON.parse(await file.text());
      const tpl = validateImportedTemplate(raw, file.name.replace(/\.json$/i, ''));
      setCustomTemplates(prev => [tpl, ...prev.filter(item => item.id !== tpl.id)]);
      setCategory('all');
      setSelectedPlatform('all');
      setSelectedKey(`model:${tpl.id}`);
      onToast?.(`已导入自定义模板「${tpl.title}」`, 'good');
    } catch (err) {
      onToast?.(err.message || '模板导入失败', 'bad');
    }
  };

  const handleExportTemplate = () => {
    if (!manifestJsonText) return;
    const filename = `${resolvedModelTemplate?.id || activeEntry?.recipe?.id || 'koma-template'}.template.json`;
    const blob = new Blob([manifestJsonText + '\n'], { type: 'application/json;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    onToast?.(`已导出 ${filename}`, 'good');
  };

  return (
    <div className="ms-page ms-tpl-page">
      <div className="ms-page-head">
        <div>
          <span className="ms-eyebrow">DEPLOYMENT TEMPLATES · 一键复现与本地自动化</span>
          <h1>部署模板库</h1>
          <p className="ms-page-sub">
            生图与大模型部署脚本、模型文件及 SHA256 清单，支持选择平台生成启动命令；各模板单独标明实机验证状态。
          </p>
        </div>
        <div className="ms-row" style={{ gap: 8, flexWrap: 'wrap' }}>
          <input ref={fileInputRef} type="file" accept=".json,application/json" hidden onChange={handleImportTemplateFile} />
          <button type="button" className="ms-btn ms-btn-sm" onClick={() => fileInputRef.current?.click()}>
            <Upload size={14} /> 导入自定义模板 (.json)
          </button>
          {customTemplates.length > 0 && (
            <button
              type="button"
              className="ms-btn ms-btn-sm ms-btn-ghost"
              onClick={() => { setCustomTemplates([]); onToast?.('已清空自定义导入模板', 'normal'); }}
            >
              <Trash2 size={14} /> 清空自定义 ({customTemplates.length})
            </button>
          )}
          <button type="button" className="ms-btn ms-btn-sm" onClick={onGoEngine}>
            <Cpu size={14} /> 去 GPU 引擎接入节点
          </button>
        </div>
      </div>

      {/* Platform Rail */}
      <section className="ms-card ms-tpl-rail-card" aria-label="目标运行平台筛选">
        <div className="ms-tpl-platforms" role="tablist" aria-label="目标平台">
          <button
            type="button"
            className={`ms-chip ${selectedPlatform === 'all' ? 'active' : ''}`}
            onClick={() => setSelectedPlatform('all')}
          >
            全部平台 ({catalogEntries.length})
          </button>
          {platformTemplates.map(plat => (
            <button
              key={plat.id}
              type="button"
              className={`ms-chip ${selectedPlatform === plat.id ? 'active' : ''}`}
              onClick={() => setSelectedPlatform(plat.id)}
            >

              {plat.label}
            </button>
          ))}
        </div>

        {railPlatformMeta && (
          <div className="ms-tpl-platform-brief">
            <div className="ms-tpl-brief-head">
              <strong>{railPlatformMeta.label}</strong>
              <span className="ms-tag">{railPlatformMeta.specs}</span>

            </div>
            <ul className="ms-tpl-pitfalls">
              {(railPlatformMeta.pitfalls || []).map((line, i) => <li key={i}>{line}</li>)}
            </ul>
          </div>
        )}

        <div className="ms-tpl-toolbar">
          <div className="ms-tpl-cats">
            {[
              ['all', '全部模板'],
              ['model', '大模型与多模态'],
              ['image', 'MOSS 生图'],
              ['platform', '平台启动脚本'],
              ...(customTemplates.length ? [['custom', `自定义 (${customTemplates.length})`]] : []),
            ].map(([id, label]) => (
              <button
                key={id}
                type="button"
                className={`ms-chip ${category === id ? 'active' : ''}`}
                onClick={() => setCategory(id)}
              >
                {label}
              </button>
            ))}
          </div>
          <label className="ms-tpl-search">
            <Search size={14} />
            <input
              type="search"
              placeholder="搜索模型名、平台或关键词（如 qwen4 / 视觉 / rocm）"
              value={query}
              onChange={e => setQuery(e.target.value)}
            />
          </label>
        </div>
      </section>

      {/* Split Workspace: Left 34% Catalog + Right 66% Inspector */}
      <div className="ms-tpl-split">
        <aside className="ms-tpl-catalog" aria-label="模板列表">
          {filteredEntries.length === 0 ? (
            <div className="ms-card ms-empty-state">
              <p>当前筛选条件下暂无匹配模板，试试切换回「全部平台」或清空搜索词。</p>
            </div>
          ) : filteredEntries.map(entry => {
            const isSelected = activeEntry?.key === entry.key;
            const tpl = entry.template;
            return (
              <button
                key={entry.key}
                type="button"
                className={`ms-tpl-item ${isSelected ? 'active' : ''}`}
                onClick={() => setSelectedKey(entry.key)}
              >
                <div className="ms-tpl-item-top">
                  <strong>{entry.title}</strong>
                  <span className={entry.verified ? 'ms-tpl-verified-pill' : 'ms-tpl-verified-pill pending'}>{entry.verified ? '● 已通过' : '○ 待实机验收'}</span>
                </div>
                <div className="ms-tpl-item-sub">{entry.subtitle}</div>
                <div className="ms-tpl-item-tags">
                  {entry.capabilities.map(cap => (
                    <span key={cap} className={`ms-tag ${cap === 'vision' ? 'ms-tag-accent' : ''}`}>
                      {cap === 'vision' && <Eye size={11} style={{ marginRight: 3, verticalAlign: -1 }} />}
                      {CAPABILITY_LABELS[cap] || cap}
                    </span>
                  ))}
                  {tpl && (
                    <span className="ms-tag">
                      {formatGiB(tpl.total_bytes)} · {tpl.recommended_ram_gb}G 内存
                    </span>
                  )}
                </div>
              </button>
            );
          })}
        </aside>

        {activeEntry && (
          <section className="ms-card ms-tpl-workbench" aria-label="脚本配置与导出工作台">
            <div className="ms-tpl-wb-head">
              <div>
                <div className="ms-row" style={{ gap: 8, flexWrap: 'wrap' }}>
                  <span className={activeEntry.verified ? 'ms-tpl-verified-pill' : 'ms-tpl-verified-pill pending'}>{activeEntry.verified ? '● 已通过验证' : '○ 待实机验收'}</span>
                  {resolvedModelTemplate?.mmproj && (
                    <span className="ms-tag ms-tag-accent"><Eye size={11} style={{ marginRight: 3, verticalAlign: -1 }} />含视觉投影 mmproj</span>
                  )}
                  {resolvedModelTemplate?.source && (
                    <span className="ms-tag">默认源：{resolvedModelTemplate.source}</span>
                  )}
                </div>
                <h2>{activeEntry.title}</h2>
                <p className="ms-hint">{activeEntry.summary}</p>
              </div>
              <div className="ms-row" style={{ gap: 6, flexWrap: 'wrap' }}>
                {resolvedModelTemplate && (
                  <button
                    type="button"
                    className="ms-btn ms-btn-sm ms-btn-primary"
                    onClick={() => onApplyTemplateToEngine?.(resolvedModelTemplate)}
                  >
                    <Sparkles size={14} /> 一键填入 GPU 引擎
                  </button>
                )}
                <button type="button" className="ms-btn ms-btn-sm" onClick={handleExportTemplate}>
                  <Download size={14} /> 导出 JSON
                </button>
                {activeEntry.kind === 'custom' && (
                  <button
                    type="button"
                    className="ms-btn ms-btn-sm ms-btn-ghost"
                    onClick={() => {
                      setCustomTemplates(prev => prev.filter(item => item.id !== activeEntry.template.id));
                      onToast?.('已移除自定义模板', 'normal');
                    }}
                  >
                    <Trash2 size={14} /> 删除
                  </button>
                )}
              </div>
            </div>

            {activeEntry.notes && (
              <div className="ms-nb-notice">
                <ShieldAlert size={14} />
                <span>{activeEntry.notes}</span>
              </div>
            )}

            {/* Verified model spec / artifact summary */}
            {resolvedModelTemplate && (
              <div className="ms-tpl-spec-box">
                <div className="ms-tpl-spec-grid">
                  <div>
                    <span>模型别名</span>
                    <strong className="ms-mono">{resolvedModelTemplate.model}</strong>
                  </div>
                  <div>
                    <span>下载体积</span>
                    <strong>{formatGiB(resolvedModelTemplate.total_bytes)}</strong>
                  </div>
                  <div>
                    <span>建议内存 / 显存</span>
                    <strong>
                      {resolvedModelTemplate.recommended_ram_gb} GB RAM
                      {resolvedModelTemplate.recommended_vram_gb > 0 ? ` · ${resolvedModelTemplate.recommended_vram_gb} GB VRAM` : ' · CPU 可跑'}
                    </strong>
                  </div>
                  <div>
                    <span>默认上下文</span>
                    <strong>{resolvedModelTemplate.context_length} tokens</strong>
                  </div>
                  {resolvedModelTemplate.speculative_type === 'draft-mtp' && (
                    <div><span>投机解码</span><strong>MTP · {resolvedModelTemplate.draft_tokens} tokens</strong></div>
                  )}
                </div>
                <div className="ms-tpl-files">
                  {(resolvedModelTemplate.files || []).map(f => (
                    <div key={f.filename} className="ms-tpl-file-row">
                      <span className="ms-mono">{f.filename}</span>
                      <span>{formatGiB(f.size)} · SHA256 {f.sha256 ? f.sha256.slice(0, 12) + '…' : '首次锁定'}</span>
                    </div>
                  ))}
                  {resolvedModelTemplate.mmproj && (
                    <div className="ms-tpl-file-row mmproj">
                      <span className="ms-mono">+ {resolvedModelTemplate.mmproj.filename}（视觉投影）</span>
                      <span>
                        {formatGiB(resolvedModelTemplate.mmproj.size)} · SHA256{' '}
                        {resolvedModelTemplate.mmproj.sha256 ? resolvedModelTemplate.mmproj.sha256.slice(0, 12) + '…' : '首次锁定'}
                      </span>
                    </div>
                  )}
                </div>
              </div>
            )}

            {resolvedImageTemplate && (
              <div className="ms-tpl-spec-box">
                <div className="ms-tpl-spec-grid">
                  <div><span>生图模型</span><strong>{resolvedImageTemplate.title}</strong></div>
                  <div><span>核心权重体积</span><strong>{formatGiB(resolvedImageTemplate.total_bytes)}</strong></div>
                  <div><span>默认采样</span><strong>8 步 · CFG 1 · Euler / simple</strong></div>
                  <div><span>模型来源</span><strong>{resolvedImageTemplate.source === 'huggingface'
                    ? 'Hugging Face 镜像优先，失败回退官方源'
                    : 'Kaggle 私有数据集（需已有凭据）'}</strong></div>
                </div>
                <div className="ms-tpl-files">
                  {resolvedImageTemplate.files.map(file => (
                    <div key={file.filename} className="ms-tpl-file-row">
                      <span className="ms-mono">{file.filename}</span>
                      <span>{formatGiB(file.size)} · SHA256 {file.sha256.slice(0, 12)}…</span>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Interactive Controls */}
            <div className="ms-tpl-controls">
              <div className="ms-tpl-control-row">
                <label>
                  目标生成平台
                  <select
                    className="ms-select"
                    value={targetPlatformId}
                    onChange={e => {
                      const nextPlat = e.target.value;
                      setTargetPlatformId(nextPlat);
                      if (nextPlat === 'local:any') setCodeTab('local');
                      else if (codeTab === 'local') setCodeTab('shell');
                    }}
                  >
                    {platformTemplates
                      .filter(p => activeEntry.platforms.includes(p.id))
                      .map(p => (
                        <option key={p.id} value={p.id}>{p.label}（{p.specs}）</option>
                      ))}
                  </select>
                </label>

                {activeEntry.kind === 'platform' && activeEntry.recipe?.kind !== 'image' && (
                  <label>
                    联动大模型预设（可选）
                    <select className="ms-select" value={pairedPresetId} onChange={e => setPairedPresetId(e.target.value)}>
                      {targetPlatformId !== 'colab:gpu' && <option value="">不预设大模型（按当前通道原生流程）</option>}
                      {allModels.filter(m => m.platforms?.includes(targetPlatformId)).map(m => (
                        <option key={m.id} value={m.id}>{m.title} ({formatGiB(m.total_bytes)})</option>
                      ))}
                    </select>
                  </label>
                )}

                {resolvedModelTemplate && (
                  <label>
                    下载源覆盖
                    <select className="ms-select" value={sourceOverride} onChange={e => setSourceOverride(e.target.value)}>
                      <option value="">自动故障转移（{(resolvedModelTemplate.sources || []).join(' → ')}）</option>
                      <option value="modelscope">魔搭 ModelScope 内网优先</option>
                      <option value="hf-mirror">HF-Mirror 国内镜像</option>
                      <option value="huggingface">HuggingFace 官方</option>
                    </select>
                  </label>
                )}
              </div>

              {resolvedModelTemplate?._custom && <p className="ms-hint">先导出模板，将 {resolvedModelTemplate.id}.template.json 放在执行命令的目录。</p>}
              {targetPlatformId === 'colab:gpu' && <p className="ms-hint">在已分配 GPU 的 Colab 终端运行，使用实例内 CUDA。托管开机请前往 GPU 引擎。</p>}
              {targetPlatformId !== 'kaggle:gpu' && <div className="ms-nb-toggles">
                {targetPlatformId !== 'local:any' && (
                  <>
                    <label className="ms-nb-pill-toggle">
                      <input type="checkbox" checked={autoSync} onChange={e => setAutoSync(e.target.checked)} />
                      <span>自动克隆/更新最新源码</span>
                    </label>
                    {targetPlatformId.startsWith('modelscope:') && (
                      <label className="ms-nb-pill-toggle">
                        <input type="checkbox" checked={useModelscopeMirror} onChange={e => setUseModelscopeMirror(e.target.checked)} />
                        <span>走魔搭公开镜像仓（免 GitHub）</span>
                      </label>
                    )}
                    {targetPlatformId !== 'colab:gpu' && <><label className="ms-nb-pill-toggle">
                      <input type="checkbox" checked={tunnel} onChange={e => setTunnel(e.target.checked)} />
                      <span>公网 HTTPS 隧道 (--tunnel)</span>
                    </label>
                    <label className="ms-nb-pill-toggle">
                      <input type="checkbox" checked={llmOnly} disabled={Boolean(pairedPresetId) || Boolean(resolvedImageTemplate)} onChange={e => setLlmOnly(e.target.checked)} />
                      <span>仅启动大模型网关 (--llm-only)</span>
                    </label></>}
                  </>
                )}
                <label className="ms-nb-pill-toggle">
                  <input type="checkbox" checked={withPanel} onChange={e => setWithPanel(e.target.checked)} />
                  <span>启动 8081 本地工作台 (--with-panel)</span>
                </label>
                {(resolvedModelTemplate || resolvedImageTemplate) && (
                  <label className="ms-nb-pill-toggle">
                    <input type="checkbox" checked={noSmoke} onChange={e => setNoSmoke(e.target.checked)} />
                    <span>跳过推理自检</span>
                  </label>
                )}
              </div>}
            </div>

            {/* 3-Tab Script Output */}
            <div className="ms-tpl-code-section">
              <div className="ms-tpl-code-head">
                <div className="ms-operations-tabs" role="tablist" aria-label="脚本输出视图">
                  <button type="button" role="tab" aria-selected={codeTab === 'shell'} className={codeTab === 'shell' ? 'active' : ''} onClick={() => setCodeTab('shell')}>
                    <Terminal size={13} style={{ verticalAlign: -2, marginRight: 5 }} /> 一键平台命令
                  </button>
                  <button type="button" role="tab" aria-selected={codeTab === 'local'} className={codeTab === 'local' ? 'active' : ''} onClick={() => setCodeTab('local')}>
                    <Play size={13} style={{ verticalAlign: -2, marginRight: 5 }} /> 本地 Python CLI
                  </button>
                  <button type="button" role="tab" aria-selected={codeTab === 'json'} className={codeTab === 'json' ? 'active' : ''} onClick={() => setCodeTab('json')}>
                    <FileCode2 size={13} style={{ verticalAlign: -2, marginRight: 5 }} /> 模板 JSON 清单
                  </button>
                </div>

                <div className="ms-row" style={{ gap: 6 }}>
                  {codeTab === 'local' && resolvedModelTemplate && (
                    <select className="ms-select" style={{ width: 'auto' }} value={localAction} onChange={e => setLocalAction(e.target.value)}>
                      <option value="run">run · 拉取+启动+自检</option>
                      <option value="download">download · 仅下载校验</option>
                    </select>
                  )}
                  <button type="button" className="ms-btn ms-btn-sm ms-btn-primary" onClick={copyDisplayed}>
                    {copied ? <><Check size={14} /> 已复制</> : <><Copy size={14} /> 复制当前内容</>}
                  </button>
                </div>
              </div>

              <pre className="ms-tpl-code-pre ms-mono">
                <code>{displayedCode}</code>
              </pre>
            </div>
          </section>
        )}
      </div>
    </div>
  );
}
