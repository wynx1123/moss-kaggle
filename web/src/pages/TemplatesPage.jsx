import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle, Check, CheckCircle2, ChevronDown, CloudDownload, Copy, Cpu,
  Download, Eye, Film, Image as ImageIcon, MessageSquare, Play, Search,
  Sparkles, Star, Terminal, Trash2, Upload, XCircle,
} from 'lucide-react';
import { StudioApi } from '../api.js';
import {
  buildHardwareFromNode,
  evaluateTemplateFit,
  HARDWARE_PRESETS,
} from '../hardwareProfile.js';
import {
  buildBootstrapCommand,
  buildColabCommand,
  buildLocalRunnerCommand,
  imageTemplates,
  llmTemplates,
  modelTemplateBytes,
  notebookChannels,
  platformTemplates,
} from '../notebookChannels.js';
import {
  buildTemplateDownloadPayloads,
  CUSTOM_TEMPLATES_KEY,
  loadCustomTemplates,
  loadFavoriteTemplates,
  normalizeImportedTemplates,
  saveFavoriteTemplates,
  templateForExport,
  toggleFavoriteTemplate,
} from '../templateSharing.js';
import { importVideoConfig } from '../videoConfig.js';
import { videoTemplates } from '../videoTemplates.js';

// Keep default catalog crisp: these extra fine-grained Qwen4 quantization variants stay
// accessible when the user toggles "显示更多量化版本" (and remain intact for CLI/scripts).
const SECONDARY_VARIANT_IDS = new Set([
  'qwen4-35b-a3b-coder-uncensored-mtp-q5',
  'qwen4-35b-a3b-abliterated-mtp-q4xl',
  'qwen4-35b-a3b-uncensored-mtp-q5',
  'qwen4-35b-a3b-rp-uncensored-q5-strata',
  'qwen4-uncensored',
]);

const CAPABILITY_LABELS = {
  chat: '对话',
  coding: '编程',
  vision: '看图',
  uncensored: '无审查',
  image: '生图',
  video: '视频',
  audio: '同步音频',
};

function formatGiB(bytes) {
  const n = Number(bytes);
  if (!Number.isFinite(n) || n <= 0) return '—';
  if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(1)} GB`;
  return `${(n / 1024 ** 2).toFixed(0)} MB`;
}

function formatContext(tokens) {
  const n = Number(tokens);
  if (!Number.isFinite(n) || n <= 0) return '—';
  if (n >= 1048576) return '1M 上下文';
  if (n >= 1024) return `${Math.round(n / 1024)}K 上下文`;
  return `${n} tokens`;
}

function FitBadge({ fit, compact = false }) {
  if (!fit || fit.level === 'unknown' || !fit.badge) return null;
  const cls = fit.level === 'recommended' ? 'good' : fit.level === 'caution' ? 'warn' : 'bad';
  const Icon = fit.level === 'recommended' ? CheckCircle2 : fit.level === 'caution' ? AlertTriangle : XCircle;
  return (
    <span className={`ms-tpl-fit-pill ${cls} ${compact ? 'compact' : ''}`}>
      <Icon size={compact ? 11 : 12} aria-hidden="true" />
      {fit.badge}
    </span>
  );
}

function VideoTemplateWorkbench({
  entry,
  fit,
  isFavorite,
  onToggleFavorite,
  onDownloadToNode,
  downloading,
  canDownload,
  onOpen,
  onConnect,
  onExport,
  onCopy,
  copied,
}) {
  const { width, height, frames, fps, steps } = entry.config.settings;
  return (
    <section className="ms-card ms-tpl-workbench" aria-label="视频模板详情">
      <div className="ms-tpl-wb-head">
        <div>
          <div className="ms-row" style={{ gap: 6, flexWrap: 'wrap' }}>
            <span className="ms-tag">视频生成</span>
            {entry.verified && <span className="ms-tpl-verified-pill">✓ 实测通过</span>}
            <FitBadge fit={fit} />
          </div>
          <h2>{entry.title}</h2>
          <p className="ms-hint">{entry.summary}</p>
        </div>
      </div>

      {fit?.reason && (
        <div className={`ms-tpl-fit-banner ${fit.level}`}>
          <span>{fit.reason}</span>
        </div>
      )}

      <div className="ms-tpl-cta-row">
        {canDownload && (
          <button type="button" className="ms-btn ms-btn-primary" disabled={downloading} onClick={onDownloadToNode}>
            <CloudDownload size={15} /> {downloading ? '下发下载中…' : '一键下载到当前节点'}
          </button>
        )}
        <button type="button" className="ms-btn" onClick={onOpen}>
          <Play size={14} /> 进入文生视频
        </button>
        <button
          type="button"
          className={`ms-btn ${isFavorite ? 'ms-tpl-fav-btn active' : 'ms-tpl-fav-btn'}`}
          aria-pressed={isFavorite}
          onClick={onToggleFavorite}
        >
          <Star size={14} fill={isFavorite ? 'currentColor' : 'none'} /> {isFavorite ? '已收藏' : '收藏'}
        </button>
        <button type="button" className="ms-btn" onClick={onConnect}>
          <Cpu size={14} /> 接入 AMD 视频节点
        </button>
      </div>

      <div className="ms-tpl-spec-box">
        <div className="ms-tpl-spec-grid">
          <div><span>建议显存</span><strong>48 GB（AMD / A100）</strong></div>
          <div><span>下载体积</span><strong>{formatGiB(entry.bytes)}</strong></div>
          <div><span>默认画幅</span><strong>{width} × {height} · {steps} 步</strong></div>
          <div><span>默认片长</span><strong>{frames} 帧 · {(frames / fps).toFixed(1)} 秒</strong></div>
        </div>
        <div className="ms-tpl-files">
          {entry.files.map(file => (
            <div key={file.filename} className="ms-tpl-file-row">
              <span className="ms-mono" style={{ overflowWrap: 'anywhere' }}>{file.filename}</span>
              <span>{formatGiB(file.bytes)} · 已带校验</span>
            </div>
          ))}
        </div>
      </div>

      <details className="ms-tpl-advanced">
        <summary>
          <Terminal size={14} /> 高级选项：手动部署命令与配置导出
          <ChevronDown size={14} className="ms-tpl-adv-chevron" />
        </summary>
        <div className="ms-tpl-adv-body">
          <div className="ms-row" style={{ gap: 8, flexWrap: 'wrap' }}>
            <button type="button" className="ms-btn ms-btn-sm" onClick={onExport}>
              <Download size={14} /> 导出视频配置 (.json)
            </button>
            <button type="button" className="ms-btn ms-btn-sm" onClick={onCopy}>
              {copied ? <><Check size={14} /> 已复制命令</> : <><Copy size={14} /> 复制终端命令</>}
            </button>
          </div>
          <ol className="ms-tpl-pitfalls">
            <li>解压独立包 koma-amd-h3-share.zip，将 <b>{entry.notebook}</b> 上传至实例 JupyterLab 目录并点击 Run All。</li>
            <li>完成后下载私有 node.json，点上方「接入 AMD 视频节点」导入即可使用。</li>
          </ol>
          <pre className="ms-tpl-code-pre ms-mono"><code>{entry.command}</code></pre>
        </div>
      </details>
    </section>
  );
}

export default function TemplatesPage({
  status,
  hardwareNode,
  poolNodes = [],
  bgDownloads = [],
  onApplyTemplateToEngine,
  onOpenImageDraw,
  onOpenVideoTemplate,
  onOpenDownload,
  onOpenQueue,
  onGoEngine,
  onToast,
}) {
  const fileInputRef = useRef(null);
  const [customTemplates, setCustomTemplates] = useState(loadCustomTemplates);
  const [favoriteKeys, setFavoriteKeys] = useState(loadFavoriteTemplates);
  const [downloadingNode, setDownloadingNode] = useState(false);

  const [detectedNode, setDetectedNode] = useState(hardwareNode || null);
  const [hardwarePresetId, setHardwarePresetId] = useState('auto'); // 'auto' | 'all' | HARDWARE_PRESETS[].id
  const [onlyCompatible, setOnlyCompatible] = useState(false);
  const [showAllVariants, setShowAllVariants] = useState(false);

  const [category, setCategory] = useState('all'); // all | image | model | video | favorites | custom
  const [query, setQuery] = useState('');
  const [selectedKey, setSelectedKey] = useState('');

  // Advanced CLI script drawer state (collapsed by default)
  const [targetPlatformId, setTargetPlatformId] = useState('colab:gpu');
  const [codeTab, setCodeTab] = useState('shell'); // shell | local | json
  const [autoSync, setAutoSync] = useState(true);
  const [tunnel, setTunnel] = useState(false);
  const [withPanel, setWithPanel] = useState(true);
  const [noSmoke, setNoSmoke] = useState(false);
  const [sourceOverride, setSourceOverride] = useState('');
  const [localAction, setLocalAction] = useState('run');
  const [copied, setCopied] = useState(false);

  // Sync passed hardwareNode (when jumping from ProbePage)
  useEffect(() => {
    if (hardwareNode) {
      setDetectedNode(hardwareNode);
      setHardwarePresetId('auto');
      setOnlyCompatible(true);
    }
  }, [hardwareNode]);

  // Lightweight probe snapshot to know what GPU/RAM is currently online
  useEffect(() => {
    let active = true;
    if (hardwareNode) return undefined;
    const onlineFromPool = Array.isArray(poolNodes)
      ? poolNodes.find(n => n?.enabled !== false && n?.health?.online)
      : null;
    if (onlineFromPool && status?.phase !== 'ready') {
      setDetectedNode(onlineFromPool);
    }
    StudioApi.probeNodes(false)
      .then(data => {
        if (!active || !data) return;
        const candidates = [data.primary, ...(Array.isArray(data.nodes) ? data.nodes : [])].filter(Boolean);
        const onlineNode = candidates.find(n => n?.health?.online) || candidates.find(n => Number(n?.health?.vram_total_gb || n?.vram_gb || 0) > 0) || data.primary || null;
        if (onlineNode) setDetectedNode(onlineNode);
      })
      .catch(() => {});
    return () => { active = false; };
  }, [hardwareNode, poolNodes, status?.phase]);

  useEffect(() => {
    try {
      localStorage.setItem(CUSTOM_TEMPLATES_KEY, JSON.stringify(customTemplates));
    } catch {}
  }, [customTemplates]);

  useEffect(() => {
    saveFavoriteTemplates(favoriteKeys);
  }, [favoriteKeys]);

  const favoriteSet = useMemo(() => new Set(favoriteKeys), [favoriteKeys]);

  const detectedHardware = useMemo(() => buildHardwareFromNode(detectedNode), [detectedNode]);

  const activeHardware = useMemo(() => {
    if (hardwarePresetId === 'all') return null;
    if (hardwarePresetId === 'auto') {
      if (detectedHardware?.vramGb > 0) return detectedHardware;
      // Fallback: if status has gpu info
      if (Number(status?.gpu_vram_gb || 0) > 0) {
        return buildHardwareFromNode({
          id: 'primary',
          name: '当前主节点',
          provider: status?.runtime_provider || 'colab',
          health: {
            online: status?.phase === 'ready',
            vram_gb: status.gpu_vram_gb,
            gpu_name: status.gpu_accelerator || '',
          },
        });
      }
      return null;
    }
    return HARDWARE_PRESETS.find(item => item.id === hardwarePresetId) || null;
  }, [hardwarePresetId, detectedHardware, status]);

  const handleToggleFavorite = (key, title = '') => {
    const next = toggleFavoriteTemplate(favoriteKeys, key);
    const added = next.includes(key);
    setFavoriteKeys(next);
    if (title) onToast?.(added ? `已收藏「${title}」` : `已取消收藏「${title}」`, added ? 'good' : 'normal');
  };

  const allModels = useMemo(() => {
    const byId = new Map();
    for (const tpl of llmTemplates) byId.set(tpl.id, tpl);
    for (const tpl of customTemplates) if (!byId.has(tpl.id)) byId.set(tpl.id, tpl);
    return Array.from(byId.values());
  }, [customTemplates]);

  // Unified, deduplicated catalog: Image presets + Qwen LLMs + Video presets (+ custom)
  const catalogEntries = useMemo(() => {
    const items = [];

    for (const img of imageTemplates) {
      items.push({
        key: `image:${img.id}`,
        kind: 'image',
        imageTemplate: img,
        title: img.title,
        summary: img.description || '',
        notes: img.notes || '',
        styleTag: img.style_tag || '生图模型',
        platforms: img.platforms || ['colab:gpu', 'kaggle:gpu', 'amd:gpu', 'local:any'],
        capabilities: ['image'],
        recommendedVramGb: Number(img.recommended_vram_gb) || 12,
        recommendedRamGb: Number(img.recommended_ram_gb) || 12,
        totalBytes: Number(img.total_bytes) || 0,
        verified: img.id === 'moss-image-int8',
        secondary: false,
      });
    }

    for (const tpl of allModels) {
      items.push({
        key: `model:${tpl.id}`,
        kind: tpl._custom ? 'custom' : 'model',
        template: tpl,
        title: tpl.title || tpl.id,
        summary: tpl.description || '',
        notes: tpl.notes || '',
        platforms: Array.isArray(tpl.platforms) && tpl.platforms.length
          ? tpl.platforms
          : ['colab:gpu', 'amd:gpu', 'local:any'],
        capabilities: tpl.capabilities || ['chat'],
        recommendedVramGb: Number(tpl.recommended_vram_gb) || 0,
        recommendedRamGb: Number(tpl.recommended_ram_gb) || 0,
        totalBytes: modelTemplateBytes(tpl),
        verified: !tpl._custom && (tpl.id === 'qwen4-amd-verified' || tpl.verified_platforms?.includes('amd:gpu')),
        secondary: !tpl._custom && SECONDARY_VARIANT_IDS.has(tpl.id),
      });
    }

    for (const vid of videoTemplates) {
      items.push({
        ...vid,
        recommendedVramGb: 48,
        recommendedRamGb: 48,
        totalBytes: Number(vid.bytes) || 0,
        secondary: false,
      });
    }

    return items;
  }, [allModels]);

  const enrichedEntries = useMemo(
    () => catalogEntries.map(entry => ({
      ...entry,
      fit: evaluateTemplateFit(entry, activeHardware),
    })),
    [catalogEntries, activeHardware],
  );

  const filteredEntries = useMemo(() => {
    const q = query.trim().toLowerCase();
    const list = enrichedEntries.filter(entry => {
      if (entry.secondary && !showAllVariants && !q && !favoriteSet.has(entry.key)) return false;
      if (category === 'favorites' && !favoriteSet.has(entry.key)) return false;
      if (category === 'image' && entry.kind !== 'image') return false;
      if (category === 'model' && entry.kind !== 'model' && entry.kind !== 'custom') return false;
      if (category === 'video' && entry.kind !== 'video') return false;
      if (category === 'custom' && entry.kind !== 'custom') return false;
      if (onlyCompatible && activeHardware && entry.fit.level === 'incompatible') return false;
      if (!q) return true;
      const hay = `${entry.title} ${entry.summary} ${entry.notes} ${entry.styleTag || ''} ${entry.capabilities.join(' ')} ${entry.template?.repo || ''}`.toLowerCase();
      return hay.includes(q);
    });

    if (!activeHardware) return list;
    return [...list].sort((a, b) => {
      if (b.fit.score !== a.fit.score) return b.fit.score - a.fit.score;
      return 0;
    });
  }, [enrichedEntries, favoriteSet, category, query, onlyCompatible, activeHardware, showAllVariants]);

  useEffect(() => {
    if (!filteredEntries.some(e => e.key === selectedKey)) {
      setSelectedKey(filteredEntries[0]?.key || '');
    }
  }, [filteredEntries, selectedKey]);

  const activeEntry = useMemo(
    () => filteredEntries.find(e => e.key === selectedKey) || filteredEntries[0] || null,
    [filteredEntries, selectedKey],
  );

  useEffect(() => {
    if (!activeEntry) return;
    const preferredPlat = detectedHardware?.provider === 'amd'
      ? 'amd:gpu'
      : detectedHardware?.provider === 'local'
        ? 'local:any'
        : activeEntry.platforms?.includes('colab:gpu')
          ? 'colab:gpu'
          : (activeEntry.platforms?.[0] || 'amd:gpu');
    setTargetPlatformId(preferredPlat);
    setSourceOverride('');
    setAutoSync(preferredPlat !== 'local:any');
    setCodeTab(preferredPlat === 'local:any' ? 'local' : 'shell');
  }, [activeEntry?.key, detectedHardware?.provider]);

  const resolvedModelTemplate = activeEntry?.template || null;
  const resolvedImageTemplate = activeEntry?.imageTemplate || null;
  const primaryProvider = detectedNode?.provider || status?.runtime_provider || 'colab';

  const downloadPayloads = useMemo(
    () => buildTemplateDownloadPayloads({
      entry: activeEntry,
      modelTemplate: resolvedModelTemplate,
      imageTemplate: resolvedImageTemplate,
      sourceOverride,
      provider: primaryProvider,
    }),
    [activeEntry, resolvedModelTemplate, resolvedImageTemplate, sourceOverride, primaryProvider],
  );

  const handleDownloadTemplateToNode = async () => {
    if (!downloadPayloads.length || downloadingNode) return;
    if (status?.phase && status.phase !== 'ready' && !detectedNode?.health?.online) {
      onToast?.('当前 GPU 节点尚未开机就绪，请先到「设置中心 → 渠道设置」开机后再一键下载', 'bad');
      return;
    }
    const targetNodeId = detectedNode?.id || 'primary';
    setDownloadingNode(true);
    let started = 0;
    let firstError = '';
    try {
      for (const payload of downloadPayloads) {
        try {
          await StudioApi.startNodeDownload({ node_id: targetNodeId, ...payload });
          started += 1;
        } catch (err) {
          if (!firstError) firstError = err?.message || '下发下载任务失败';
        }
      }
      if (started > 0) {
        onToast?.(`已向节点下发 ${started} 个权重文件下载任务（按区域自动选最快源）`, 'good');
        onOpenDownload?.(detectedNode || {
          is_primary: true,
          id: 'primary',
          name: primaryProvider === 'colab' ? 'Colab 主节点' : primaryProvider === 'kaggle' ? 'Kaggle 主节点' : '当前主节点',
          provider: primaryProvider,
        });
      } else {
        onToast?.(firstError || '无法向当前节点下发下载任务，请确认 GPU 节点在线', 'bad');
      }
    } finally {
      setDownloadingNode(false);
    }
  };

  const shellCommand = useMemo(() => {
    if (!activeEntry) return '';
    if (activeEntry.kind === 'video') return activeEntry.command;
    if (resolvedImageTemplate) {
      if (resolvedImageTemplate.id === 'moss-image-int8') {
        const ch = notebookChannels.find(c => `${c.provider}:${c.instance_type}` === targetPlatformId) || notebookChannels[0];
        if (ch) {
          return buildBootstrapCommand(ch, {
            autoSync,
            tunnel,
            withPanel,
            llmOnly: false,
            builtinModels: true,
            modelSource: 'huggingface',
            smokeImage: !noSmoke,
            printToken: tunnel,
          });
        }
      }
      const cmds = downloadPayloads.map(item => `curl -L -C - -o "models/${item.target_dir}/${item.filename}" "${item.url}"`);
      return cmds.join(' && \\\n');
    }
    if (!resolvedModelTemplate) return '';
    if (targetPlatformId === 'colab:gpu') {
      return buildColabCommand(resolvedModelTemplate, {
        autoSync, withPanel, noSmoke, llmSource: sourceOverride,
        customTemplate: resolvedModelTemplate._custom, llmPreset: resolvedModelTemplate.id,
      });
    }
    if (targetPlatformId === 'local:any') {
      return buildLocalRunnerCommand(resolvedModelTemplate, {
        action: localAction, llmSource: sourceOverride, withPanel, noSmoke,
      });
    }
    const ch = notebookChannels.find(c => `${c.provider}:${c.instance_type}` === targetPlatformId);
    if (ch) {
      return buildBootstrapCommand(ch, {
        autoSync,
        tunnel,
        withPanel,
        llmOnly: true,
        llmPreset: resolvedModelTemplate.id,
        template: resolvedModelTemplate,
        customTemplate: resolvedModelTemplate._custom,
        llmSource: sourceOverride,
        noSmoke,
        printToken: tunnel,
      });
    }
    return buildLocalRunnerCommand(resolvedModelTemplate, {
      action: localAction, llmSource: sourceOverride, withPanel, noSmoke,
    });
  }, [
    activeEntry, resolvedImageTemplate, resolvedModelTemplate, targetPlatformId,
    autoSync, tunnel, withPanel, noSmoke, sourceOverride, localAction, downloadPayloads,
  ]);

  const localCliCommand = useMemo(() => {
    if (!resolvedModelTemplate) return '# 生图模型请直接使用上方「一键下载到当前节点」或复制 Shell 下载命令';
    return buildLocalRunnerCommand(resolvedModelTemplate, {
      action: localAction, llmSource: sourceOverride, withPanel, noSmoke,
    });
  }, [resolvedModelTemplate, localAction, sourceOverride, withPanel, noSmoke]);

  const manifestJsonText = useMemo(() => {
    if (activeEntry?.kind === 'video') return JSON.stringify(activeEntry.config, null, 2);
    if (resolvedModelTemplate) {
      const portable = templateForExport(resolvedModelTemplate);
      if (sourceOverride && portable.sources.includes(sourceOverride)) {
        portable.source = sourceOverride;
        portable.sources = [sourceOverride, ...portable.sources.filter(source => source !== sourceOverride)];
      }
      return JSON.stringify(portable, null, 2);
    }
    if (resolvedImageTemplate) return JSON.stringify(resolvedImageTemplate, null, 2);
    return '{}';
  }, [activeEntry, resolvedModelTemplate, resolvedImageTemplate, sourceOverride]);

  const displayedCode = activeEntry?.kind === 'video' || codeTab === 'shell'
    ? shellCommand
    : codeTab === 'local'
      ? localCliCommand
      : manifestJsonText;

  useEffect(() => setCopied(false), [displayedCode]);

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
      if (raw?.format === 'koma-video-config') {
        if (file.size > 65536) throw new Error('视频配置文件不能超过 64 KiB');
        onOpenVideoTemplate(importVideoConfig(raw));
        onToast?.('视频参数已载入视频工坊', 'good');
        return;
      }
      const imported = normalizeImportedTemplates(raw, file.name.replace(/(?:\.template)?\.json$/i, ''));
      const ids = new Set(imported.map(item => item.id));
      setCustomTemplates(prev => [...imported, ...prev.filter(item => !ids.has(item.id))]);
      setCategory('all');
      setQuery('');
      setHardwarePresetId('all');
      setOnlyCompatible(false);
      setSelectedKey('model:' + imported[0].id);
      onToast?.(imported.length === 1 ? `已导入自定义模板「${imported[0].title}」` : `已导入 ${imported.length} 个自定义模板`, 'good');
    } catch (err) {
      onToast?.(err.message || '模板导入失败', 'bad');
    }
  };

  const handleExportTemplate = () => {
    if (!manifestJsonText) return;
    const filename = activeEntry?.filename || `${resolvedModelTemplate?.id || resolvedImageTemplate?.id || 'koma-template'}.template.json`;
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

  const counts = useMemo(() => ({
    all: enrichedEntries.filter(e => !e.secondary || showAllVariants).length,
    image: enrichedEntries.filter(e => e.kind === 'image').length,
    model: enrichedEntries.filter(e => (e.kind === 'model' || e.kind === 'custom') && (!e.secondary || showAllVariants)).length,
    video: enrichedEntries.filter(e => e.kind === 'video').length,
  }), [enrichedEntries, showAllVariants]);

  return (
    <div className="ms-page ms-tpl-page">
      <div className="ms-page-head">
        <div>
          <h1>模型模板库</h1>
          <p className="ms-page-sub">
            按你的显卡与内存自动推荐合适的生图模型、千问热门大模型与视频模板，支持收藏和一键下载。
          </p>
        </div>
        <div className="ms-row" style={{ gap: 8, flexWrap: 'wrap' }}>
          {(() => {
            const activeCount = bgDownloads.filter(t => t.status === 'queued' || t.status === 'downloading').length;
            return (
              <button
                type="button"
                className={`ms-btn ms-btn-sm ${activeCount > 0 ? 'ms-btn-primary' : ''}`}
                onClick={() => (onOpenQueue ? onOpenQueue() : onOpenDownload?.(detectedNode || null))}
              >
                <CloudDownload size={14} />
                {activeCount > 0
                  ? `后台下载 (${activeCount} 进行中)`
                  : bgDownloads.length > 0
                    ? `下载记录 (${bgDownloads.length})`
                    : '后台下载'}
              </button>
            );
          })()}
          <input ref={fileInputRef} type="file" accept=".json,application/json" hidden onChange={handleImportTemplateFile} />
          <button type="button" className="ms-btn ms-btn-sm" onClick={() => fileInputRef.current?.click()}>
            <Upload size={14} /> 导入模板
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
          <button type="button" className="ms-btn ms-btn-sm" onClick={() => onGoEngine?.()}>
            <Cpu size={14} /> 管理算力节点
          </button>
        </div>
      </div>

      {/* Hardware Recommendation Bar + Clean Category Tabs */}
      <section className="ms-card ms-tpl-rail-card" aria-label="按机器配置推荐与筛选">
        <div className="ms-tpl-hw-bar">
          <div className="ms-tpl-hw-info">
            <Sparkles size={15} />
            <div>
              <strong>按机器配置推荐</strong>
              <span className="ms-hint">
                {activeHardware
                  ? `当前按「${activeHardware.gpuName || activeHardware.shortLabel} · ${activeHardware.vramGb}G 显存${activeHardware.ramGb ? ` / ${Number(activeHardware.ramGb).toFixed(1)}G 内存` : ''}」打分排序`
                  : '未检测到在线显卡，点击右侧常见显存档位即可看推荐模型'}
              </span>
            </div>
          </div>

          <div className="ms-tpl-hw-pills">
            {detectedHardware?.vramGb > 0 && (
              <button
                type="button"
                className={`ms-chip ${hardwarePresetId === 'auto' ? 'active' : ''}`}
                onClick={() => setHardwarePresetId('auto')}
              >
                当前机器 ({detectedHardware.gpuName || `${detectedHardware.vramGb}G`})
              </button>
            )}
            {HARDWARE_PRESETS.map(preset => (
              <button
                key={preset.id}
                type="button"
                className={`ms-chip ${hardwarePresetId === preset.id ? 'active' : ''}`}
                onClick={() => setHardwarePresetId(preset.id)}
              >
                {preset.label}
              </button>
            ))}
            <button
              type="button"
              className={`ms-chip ${hardwarePresetId === 'all' ? 'active' : ''}`}
              onClick={() => { setHardwarePresetId('all'); setOnlyCompatible(false); }}
            >
              不限配置
            </button>
          </div>
        </div>

        <div className="ms-tpl-toolbar">
          <div className="ms-tpl-cats" role="tablist" aria-label="模型分类">
            <button
              type="button"
              className={`ms-chip ${category === 'all' ? 'active' : ''}`}
              onClick={() => setCategory('all')}
            >
              全部 ({counts.all})
            </button>
            <button
              type="button"
              className={`ms-chip ${category === 'image' ? 'active' : ''}`}
              onClick={() => setCategory('image')}
            >
              <ImageIcon size={13} aria-hidden="true" /> 生图模型 ({counts.image})
            </button>
            <button
              type="button"
              className={`ms-chip ${category === 'model' ? 'active' : ''}`}
              onClick={() => setCategory('model')}
            >
              <MessageSquare size={13} aria-hidden="true" /> 千问大模型 ({counts.model})
            </button>
            <button
              type="button"
              className={`ms-chip ${category === 'video' ? 'active' : ''}`}
              onClick={() => setCategory('video')}
            >
              <Film size={13} aria-hidden="true" /> 视频生成
            </button>
            <button
              type="button"
              className={`ms-chip ${category === 'favorites' ? 'active' : ''}`}
              onClick={() => setCategory('favorites')}
            >
              <Star size={13} aria-hidden="true" /> 我的收藏{favoriteKeys.length ? ` (${favoriteKeys.length})` : ''}
            </button>
            {customTemplates.length > 0 && (
              <button
                type="button"
                className={`ms-chip ${category === 'custom' ? 'active' : ''}`}
                onClick={() => setCategory('custom')}
              >
                自定义 ({customTemplates.length})
              </button>
            )}
          </div>

          <div className="ms-tpl-right-filters">
            {activeHardware && (
              <label className="ms-tpl-toggle">
                <input
                  type="checkbox"
                  checked={onlyCompatible}
                  onChange={e => setOnlyCompatible(e.target.checked)}
                />
                只看本机能跑
              </label>
            )}
            <label className="ms-tpl-toggle" title="展开更多高精度或分片量化变体">
              <input
                type="checkbox"
                checked={showAllVariants}
                onChange={e => setShowAllVariants(e.target.checked)}
              />
              更多量化版
            </label>
            <label className="ms-tpl-search">
              <Search size={14} />
              <input
                type="search"
                placeholder="搜模型（如 千问 / 27b / flux / 二次元）"
                value={query}
                onChange={e => setQuery(e.target.value)}
              />
            </label>
          </div>
        </div>
      </section>

      {/* Split Workspace: Clean Card List + Plain-Language Inspector */}
      <div className="ms-tpl-split">
        <aside className="ms-tpl-catalog" aria-label="模型列表">
          {filteredEntries.length === 0 ? (
            <div className="ms-card ms-empty-state">
              <p>
                {category === 'favorites'
                  ? '还没有收藏模板，点任意模板右上角的星标即可收藏。'
                  : onlyCompatible
                    ? '当前分类下没有适合该显存档位的模型，可取消勾选「只看本机能跑」查看全部。'
                    : '没有匹配的模型，试试换个关键词或切换分类。'}
              </p>
            </div>
          ) : filteredEntries.map(entry => {
            const isSelected = activeEntry?.key === entry.key;
            const isFav = favoriteSet.has(entry.key);
            return (
              <div key={entry.key} className={`ms-tpl-item-wrap ${isSelected ? 'active' : ''}`}>
                <button
                  type="button"
                  className={`ms-tpl-item ${isSelected ? 'active' : ''} ${entry.fit.level === 'incompatible' ? 'dimmed' : ''}`}
                  onClick={() => setSelectedKey(entry.key)}
                >
                  <div className="ms-tpl-item-top">
                    <strong>{entry.title}</strong>
                  </div>
                  <div className="ms-tpl-item-sub">{entry.summary}</div>
                  <div className="ms-tpl-item-tags">
                    <FitBadge fit={entry.fit} compact />
                    {entry.verified && <span className="ms-tpl-verified-pill">✓ 实测</span>}
                    {entry.styleTag && <span className="ms-tag">{entry.styleTag}</span>}
                    {entry.capabilities.filter(c => c !== 'image' && c !== 'video').slice(0, 3).map(cap => (
                      <span key={cap} className={`ms-tag ${cap === 'vision' ? 'ms-tag-accent' : ''}`}>
                        {cap === 'vision' && <Eye size={11} style={{ marginRight: 2, verticalAlign: -1 }} />}
                        {Object.hasOwn(CAPABILITY_LABELS, cap) ? CAPABILITY_LABELS[cap] : cap}
                      </span>
                    ))}
                    <span className="ms-tag ms-mono">
                      {formatGiB(entry.totalBytes)}
                      {entry.recommendedVramGb > 0 ? ` · 需 ${entry.recommendedVramGb}G+` : ''}
                    </span>
                  </div>
                </button>
                <button
                  type="button"
                  className={`ms-tpl-star-pin ${isFav ? 'active' : ''}`}
                  aria-pressed={isFav}
                  aria-label={isFav ? `取消收藏 ${entry.title}` : `收藏 ${entry.title}`}
                  title={isFav ? '取消收藏' : '收藏模板'}
                  onClick={() => handleToggleFavorite(entry.key, entry.title)}
                >
                  <Star size={14} fill={isFav ? 'currentColor' : 'none'} />
                </button>
              </div>
            );
          })}
        </aside>

        {activeEntry?.kind === 'video' && (
          <VideoTemplateWorkbench
            entry={activeEntry}
            fit={activeEntry.fit}
            isFavorite={favoriteSet.has(activeEntry.key)}
            onToggleFavorite={() => handleToggleFavorite(activeEntry.key, activeEntry.title)}
            canDownload={downloadPayloads.length > 0}
            downloading={downloadingNode}
            onDownloadToNode={handleDownloadTemplateToNode}
            copied={copied}
            onCopy={copyDisplayed}
            onExport={handleExportTemplate}
            onOpen={() => onOpenVideoTemplate(activeEntry.config.settings)}
            onConnect={() => onGoEngine?.({ provider: 'amd', videoTemplate: activeEntry, tunnel: true })}
          />
        )}

        {activeEntry && activeEntry.kind !== 'video' && (
          <section className="ms-card ms-tpl-workbench" aria-label="模型详情与一键部署">
            <div className="ms-tpl-wb-head">
              <div>
                <div className="ms-row" style={{ gap: 6, flexWrap: 'wrap' }}>
                  <span className="ms-tag">
                    {activeEntry.kind === 'image' ? '生图模型' : '对话大模型'}
                  </span>
                  {activeEntry.styleTag && <span className="ms-tag ms-tag-accent">{activeEntry.styleTag}</span>}
                  {activeEntry.verified && <span className="ms-tpl-verified-pill">✓ 实测通过</span>}
                  {resolvedModelTemplate?.mmproj && (
                    <span className="ms-tag ms-tag-accent">
                      <Eye size={11} style={{ marginRight: 3, verticalAlign: -1 }} />支持看图
                    </span>
                  )}
                  <FitBadge fit={activeEntry.fit} />
                </div>
                <h2>{activeEntry.title}</h2>
                <p className="ms-hint">{activeEntry.summary}</p>
              </div>
            </div>

            {activeEntry.fit?.reason && (
              <div className={`ms-tpl-fit-banner ${activeEntry.fit.level}`}>
                <span>{activeEntry.fit.reason}</span>
              </div>
            )}

            {/* Clear Primary Actions */}
            <div className="ms-tpl-cta-row">
              {downloadPayloads.length > 0 && (
                <button
                  type="button"
                  className="ms-btn ms-btn-primary"
                  disabled={downloadingNode}
                  onClick={handleDownloadTemplateToNode}
                >
                  <CloudDownload size={15} />
                  {downloadingNode ? '正在下发下载…' : '一键下载到当前节点'}
                </button>
              )}
              {resolvedModelTemplate && (
                <button
                  type="button"
                  className="ms-btn"
                  onClick={() => onApplyTemplateToEngine?.(resolvedModelTemplate)}
                >
                  <Sparkles size={14} /> 填入模型设置
                </button>
              )}
              {resolvedImageTemplate && onOpenImageDraw && (
                <button type="button" className="ms-btn" onClick={() => onOpenImageDraw(resolvedImageTemplate)}>
                  <Play size={14} /> 启用并前往生图
                </button>
              )}
              <button
                type="button"
                className={`ms-btn ${favoriteSet.has(activeEntry.key) ? 'ms-tpl-fav-btn active' : 'ms-tpl-fav-btn'}`}
                aria-pressed={favoriteSet.has(activeEntry.key)}
                onClick={() => handleToggleFavorite(activeEntry.key, activeEntry.title)}
              >
                <Star size={14} fill={favoriteSet.has(activeEntry.key) ? 'currentColor' : 'none'} />
                {favoriteSet.has(activeEntry.key) ? '已收藏' : '收藏'}
              </button>
              {activeEntry.kind === 'custom' && (
                <button
                  type="button"
                  className="ms-btn ms-btn-ghost"
                  onClick={() => {
                    setCustomTemplates(prev => prev.filter(item => item.id !== activeEntry.template.id));
                    onToast?.('已移除自定义模板', 'normal');
                  }}
                >
                  <Trash2 size={14} /> 删除
                </button>
              )}
            </div>

            {/* Concise 4-Box Spec Summary */}
            <div className="ms-tpl-spec-box">
              <div className="ms-tpl-spec-grid">
                <div>
                  <span>建议显存</span>
                  <strong>{activeEntry.recommendedVramGb > 0 ? `${activeEntry.recommendedVramGb} GB 以上` : 'CPU / 任意显卡'}</strong>
                </div>
                <div>
                  <span>建议内存</span>
                  <strong>{activeEntry.recommendedRamGb > 0 ? `${activeEntry.recommendedRamGb} GB 以上` : '8 GB 以上'}</strong>
                </div>
                <div>
                  <span>下载总大小</span>
                  <strong>{formatGiB(activeEntry.totalBytes)}</strong>
                </div>
                <div>
                  <span>{resolvedImageTemplate ? '推荐采样参数' : '上下文 / 加速'}</span>
                  <strong>
                    {resolvedImageTemplate
                      ? `${resolvedImageTemplate.steps} 步 · CFG ${resolvedImageTemplate.cfg} · ${resolvedImageTemplate.sampler}`
                      : `${formatContext(resolvedModelTemplate?.context_length)}${resolvedModelTemplate?.speculative_type === 'draft-mtp' ? ' · MTP 加速' : ''}`}
                  </strong>
                </div>
              </div>

              {activeEntry.notes && (
                <p className="ms-hint" style={{ margin: 0 }}>{activeEntry.notes}</p>
              )}

              {/* Included Files */}
              <div className="ms-tpl-files">
                {(resolvedImageTemplate?.files || resolvedModelTemplate?.files || []).map(f => (
                  <div key={f.filename} className="ms-tpl-file-row">
                    <span className="ms-mono">{f.filename}</span>
                    <span>{formatGiB(f.size)} · {f.sha256 ? '已校验' : '首次锁定'}</span>
                  </div>
                ))}
                {resolvedModelTemplate?.mmproj && (
                  <div className="ms-tpl-file-row mmproj">
                    <span className="ms-mono">+ {resolvedModelTemplate.mmproj.filename}（看图组件）</span>
                    <span>{formatGiB(resolvedModelTemplate.mmproj.size)} · 已校验</span>
                  </div>
                )}
              </div>
            </div>

            {/* Collapsed Advanced CLI / Export Drawer */}
            <details className="ms-tpl-advanced">
              <summary>
                <Terminal size={14} /> 高级选项：手动终端脚本 / 下载源 / 导出 JSON
                <ChevronDown size={14} className="ms-tpl-adv-chevron" />
              </summary>
              <div className="ms-tpl-adv-body">
                <div className="ms-tpl-control-row">
                  <label>
                    目标平台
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
                      {platformTemplates.map(p => (
                        <option key={p.id} value={p.id}>{p.label}</option>
                      ))}
                    </select>
                  </label>
                  <label>
                    下载源（默认按节点区域自动选择）
                    <select
                      className="ms-select"
                      value={sourceOverride}
                      onChange={e => setSourceOverride(e.target.value)}
                    >
                      <option value="">自动（海外直连 HF / 国内 HF-Mirror）</option>
                      <option value="huggingface">Hugging Face 官方直连</option>
                      <option value="hf-mirror">HF-Mirror 国内镜像</option>
                    </select>
                  </label>
                </div>

                {resolvedModelTemplate && (
                  <div className="ms-tpl-checks">
                    <label><input type="checkbox" checked={autoSync} onChange={e => setAutoSync(e.target.checked)} /> 自动同步最新源码</label>
                    <label><input type="checkbox" checked={tunnel} onChange={e => setTunnel(e.target.checked)} /> 开启公网隧道</label>
                    <label><input type="checkbox" checked={withPanel} onChange={e => setWithPanel(e.target.checked)} /> 启动本地面板</label>
                    <label><input type="checkbox" checked={noSmoke} onChange={e => setNoSmoke(e.target.checked)} /> 跳过启动自检</label>
                  </div>
                )}

                <div className="ms-tpl-code-section">
                  <div className="ms-tpl-code-head">
                    <div className="ms-tpl-code-tabs">
                      <button type="button" className={`ms-chip ${codeTab === 'shell' ? 'active' : ''}`} onClick={() => setCodeTab('shell')}>
                        终端命令
                      </button>
                      {resolvedModelTemplate && (
                        <button type="button" className={`ms-chip ${codeTab === 'local' ? 'active' : ''}`} onClick={() => setCodeTab('local')}>
                          本地 CLI
                        </button>
                      )}
                      <button type="button" className={`ms-chip ${codeTab === 'json' ? 'active' : ''}`} onClick={() => setCodeTab('json')}>
                        模板 JSON
                      </button>
                    </div>
                    <div className="ms-row" style={{ gap: 6 }}>
                      {codeTab === 'local' && resolvedModelTemplate && (
                        <select className="ms-select" style={{ width: 'auto', padding: '3px 8px' }} value={localAction} onChange={e => setLocalAction(e.target.value)}>
                          <option value="run">下载并启动</option>
                          <option value="download">仅下载</option>
                        </select>
                      )}
                      <button type="button" className="ms-btn ms-btn-sm" onClick={handleExportTemplate}>
                        <Download size={13} /> 导出 JSON
                      </button>
                      <button type="button" className="ms-btn ms-btn-sm" onClick={copyDisplayed}>
                        {copied ? <><Check size={13} /> 已复制</> : <><Copy size={13} /> 复制</>}
                      </button>
                    </div>
                  </div>
                  <pre className="ms-tpl-code-pre ms-mono"><code>{displayedCode}</code></pre>
                </div>
              </div>
            </details>
          </section>
        )}
      </div>
    </div>
  );
}
