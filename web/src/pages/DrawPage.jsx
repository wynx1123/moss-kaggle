import React, { useMemo, useState } from 'react';
import {
  Sparkles, LayoutGrid, FileText, BookOpen, Palette, Shuffle, ArrowLeftRight,
  AlertTriangle, Wand2, Play, Square, Download, Layers, ImagePlus, Brush, Plus, Trash2, X, ChevronDown, ChevronUp, SlidersHorizontal,
} from 'lucide-react';
import {
  ASPECT_PRESETS,
  MOSS_PROFILES,
  RESOLUTION_TIERS,
  evaluateParamWarnings,
  fitWithinMaxPixels,
} from '../mossPresets.js';
import { cleanTextConflictsFromNegative } from '../mossLayout.js';
import { applyArtistPrompt } from '../promptTools.js';
import ModelSwitcherBar from '../components/ModelSwitcherBar.jsx';
import CivitaiLoraDrawer from '../components/CivitaiLoraDrawer.jsx';

export default function DrawPage({
  form,
  setForm,
  initImage,
  setInitImage,
  maskImage,
  setMaskImage,
  loraSlots,
  setLoraSlots,
  nodeId,
  nodeName,
  onUseLoraWorkflow,
  onWorkflowAdded,
  profileId,
  onSelectProfile,
  tier,
  setTier,
  artistEntries,
  selectedArtistId,
  onSelectArtist,
  workflowState,
  activeJob,
  queueCount,
  latestImage,
  sessionHistory,
  status,
  onSubmitGenerate,
  onCancelActive,
  onOpenLayout,
  onOpenBatch,
  onOpenPrompts,
  onOpenArtists,
  onOpenMaskEditor,
  onOpenLightbox,
  onSendImageToEdit,
  onGoTab,
  onToast,
}) {
  const [mobileParamsOpen, setMobileParamsOpen] = useState(false);
  const [loraOpen, setLoraOpen] = useState(false);
  const [modelSwitcherBusy, setModelSwitcherBusy] = useState(false);
  const selectedArtist = artistEntries.find((a) => a.id === selectedArtistId) || null;
  const effectivePrompt = useMemo(() => applyArtistPrompt(form.prompt, selectedArtist), [form.prompt, selectedArtist]);
  const warnings = useMemo(() => evaluateParamWarnings(form, profileId), [form, profileId]);
  const hasBlockingError = warnings.some((w) => w.level === 'error')
    || (form.mode === 'img2img' && !initImage)
    || (form.mode === 'inpaint' && (!initImage || !maskImage));

  const readFileAsDataUrl = (file) => {
    if (!file) return;
    if (file.size > 12 * 1024 * 1024) {
      onToast?.('参考图不能超过 12 MB', 'bad');
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      const dataUrl = String(reader.result || '');
      setInitImage(dataUrl);
      setMaskImage('');
      const img = new Image();
      img.onload = () => {
        if (img.naturalWidth && img.naturalHeight) {
          const fitted = fitWithinMaxPixels(img.naturalWidth, img.naturalHeight);
          setForm((prev) => ({ ...prev, width: fitted.width, height: fitted.height }));
        }
      };
      img.src = dataUrl;
    };
    reader.readAsDataURL(file);
  };

  const addExtraLora = () => {
    setLoraSlots((prev) => [
      ...prev,
      { id: `extra-${Date.now().toString(36)}`, lora_name: '', strength_model: 0.8, strength_clip: 0, enabled: true },
    ]);
  };

  const updateLoraSlot = (index, patch) => {
    setLoraSlots((prev) => prev.map((item, i) => (i === index ? { ...item, ...patch } : item)));
  };

  const removeLoraSlot = (index) => {
    setLoraSlots((prev) => prev.filter((_, i) => i !== index));
  };

  const applyAspect = (aspect) => {
    const pair = aspect.sizes[tier] || aspect.sizes.std;
    setForm((prev) => ({ ...prev, width: pair[0], height: pair[1] }));
  };

  const applyTier = (nextTier) => {
    setTier(nextTier);
    const matched = ASPECT_PRESETS.find((a) => Object.values(a.sizes).some(([w, h]) => w === form.width && h === form.height));
    if (matched) {
      const [w, h] = matched.sizes[nextTier];
      setForm((prev) => ({ ...prev, width: w, height: h }));
    }
  };

  const handleAutoFix = (code) => {
    if (code === 'area-limit' || code === 'dim-align' || code === 'dim-range') {
      const fitted = fitWithinMaxPixels(form.width, form.height);
      setForm((prev) => ({ ...prev, width: fitted.width, height: fitted.height }));
      onToast?.(`画布已自动对齐至 ${fitted.width}×${fitted.height}`, 'good');
    } else if (code === 'layout-neg-conflict') {
      const { cleaned, removed } = cleanTextConflictsFromNegative(form.negative_prompt);
      setForm((prev) => ({ ...prev, negative_prompt: cleaned }));
      onToast?.(`已移除负向冲突词：${removed.join(', ')}`, 'good');
    }
  };

  const progressPct = activeJob?.progress?.percent;
  const progressText = activeJob
    ? activeJob.progress?.total
      ? `${activeJob.progress.phase === 'sampling' ? '采样中' : activeJob.progress.phase || '执行中'} ${activeJob.progress.current ?? 0}/${activeJob.progress.total}${progressPct != null ? ` · ${Math.round(progressPct)}%` : ''}`
      : activeJob.progress?.phase || '已提交，等待 GPU 响应…'
    : '';

  return (
    <div className="ms-stack">
      {loraOpen && <CivitaiLoraDrawer
        key={JSON.stringify([nodeId, workflowState.active, workflowState.workflow_hash])}
        nodeId={nodeId} nodeName={nodeName} workflow={workflowState.active} steps={Number(form.steps) || 8}
        names={workflowState.names || []} onUseLoraWorkflow={onUseLoraWorkflow} onWorkflowAdded={onWorkflowAdded}
        prompt={form.prompt} setForm={setForm} slots={loraSlots} setSlots={setLoraSlots}
        onClose={() => setLoraOpen(false)}
        onFocusSlot={slot => {
          setLoraOpen(false);
          setMobileParamsOpen(true);
          requestAnimationFrame(() => document.getElementById(`draw-lora-${loraSlots.indexOf(slot)}`)?.focus());
        }}
      />}
      <div className="ms-page-head">
        <div className="ms-row">
          <div className="ms-seg" role="tablist" aria-label="生成模式">
            {[
              ['txt2img', '文生图'],
              ['img2img', '图生图'],
              ['inpaint', '局部重绘'],
            ].map(([m, label]) => (
              <button
                key={m}
                type="button"
                className={`ms-seg-btn ${form.mode === m ? 'active' : ''}`}
                onClick={() => setForm((prev) => ({
                  ...prev,
                  mode: m,
                  denoise: m === 'txt2img' ? 1.0 : m === 'img2img' ? (prev.denoise >= 0.99 ? 0.72 : prev.denoise) : (prev.denoise >= 0.99 ? 0.85 : prev.denoise),
                }))}
              >
                {m === 'inpaint' ? <Brush size={13} /> : m === 'img2img' ? <ImagePlus size={13} /> : <Sparkles size={13} />}
                {label}
              </button>
            ))}
          </div>

          <div className="ms-row">
            {Object.values(MOSS_PROFILES).map((prof) => (
              <button
                key={prof.id}
                type="button"
                className={`ms-chip ${profileId === prof.id ? 'active' : ''}`}
                onClick={() => onSelectProfile(prof.id)}
                title={prof.summary}
              >
                {prof.name}
              </button>
            ))}
          </div>
        </div>

        <button type="button" className="ms-chip" onClick={() => onGoTab('workflows')}>
          <Layers size={13} />
          {workflowState.active || '内置 MOSS'}
          {workflowState.draft ? <span className="ms-tag">本次绘图</span> : workflowState.active && (
            <span className={`ms-tag ${workflowState.runtime_verified ? 'good' : 'warn'}`} style={{ marginLeft: 2 }}>
              {workflowState.runtime_verified ? '已生效' : '待恢复'}
            </span>
          )}
        </button>
        {workflowState.draft ? <button type="button" className="ms-btn ms-btn-sm" onClick={() => onUseLoraWorkflow(null)}>
          恢复原工作流与槽位
        </button> : <ModelSwitcherBar
          kind="media"
          nodeId={nodeId}
          workflowName={workflowState?.active || ''}
          onBusyChange={setModelSwitcherBusy}
          onToast={onToast}
        />}
      </div>

      <div className="ms-draw-grid">
        {/* Left: Prompt & Parameter Controls */}
        <div className="ms-stack">
          <div className="ms-card ms-stack">
            <div className="ms-row" style={{ justifyContent: 'space-between' }}>
              <label className="ms-label" style={{ margin: 0 }}>正向提示词 / 画面描述</label>
              <div className="ms-row">
                <button type="button" className="ms-btn ms-btn-sm" onClick={onOpenLayout}>
                  <LayoutGrid size={13} /> 坐标排版
                </button>
                <button type="button" className="ms-btn ms-btn-sm" onClick={onOpenBatch}>
                  <FileText size={13} /> 分镜解析
                </button>
                <button type="button" className="ms-btn ms-btn-sm" onClick={onOpenPrompts}>
                  <BookOpen size={13} /> 动漫词库
                </button>
                <button type="button" className="ms-btn ms-btn-sm" onClick={() => setLoraOpen(true)}>
                  <Layers size={13} /> 找 LoRA
                </button>
              </div>
            </div>

            <textarea
              className="ms-textarea"
              style={{ minHeight: 118 }}
              value={form.prompt}
              onChange={(e) => setForm((prev) => ({ ...prev, prompt: e.target.value }))}
              placeholder="输入英文/中文画面描述，或点击上方「坐标排版」生成 OpenMOSS 精确布局 JSON…"
            />

            {/* Reference Image & Mask Controls for img2img / inpaint */}
            {form.mode !== 'txt2img' && (
              <div className="ms-card ms-stack" style={{ padding: 12, background: 'var(--ms-surface-2)' }}>
                <div className="ms-row" style={{ justifyContent: 'space-between' }}>
                  <strong style={{ fontSize: '0.86rem' }}>
                    {form.mode === 'inpaint' ? '局部重绘素材（参考图 + 涂鸦蒙版）' : '图生图参考图（img2img）'}
                  </strong>
                  <div className="ms-row">
                    <label className="ms-btn ms-btn-sm" style={{ cursor: 'pointer' }}>
                      <ImagePlus size={13} /> 选择图片
                      <input type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={(e) => { readFileAsDataUrl(e.target.files?.[0]); e.target.value = ''; }} />
                    </label>
                    {initImage && form.mode === 'inpaint' && (
                      <button type="button" className="ms-btn ms-btn-primary ms-btn-sm" onClick={onOpenMaskEditor}>
                        <Brush size={13} /> {maskImage ? '编辑涂鸦蒙版' : '绘制涂鸦蒙版'}
                      </button>
                    )}
                    {initImage && (
                      <button type="button" className="ms-btn ms-btn-ghost ms-btn-sm" onClick={() => { setInitImage(''); setMaskImage(''); }}>
                        <X size={13} /> 清空
                      </button>
                    )}
                  </div>
                </div>

                {!initImage ? (
                  <p className="ms-hint" style={{ margin: 0 }}>
                    上传本地参考图，或直接从「作品图库」点击任意图片的「图生图 / 局部重绘」载入。
                  </p>
                ) : (
                  <div className="ms-row" style={{ alignItems: 'flex-start', gap: 12 }}>
                    <img src={initImage} alt="参考图" style={{ width: 88, height: 88, objectFit: 'cover', borderRadius: 10, border: '1px solid var(--ms-border)' }} />
                    {form.mode === 'inpaint' && maskImage && (
                      <img src={maskImage} alt="蒙版" style={{ width: 88, height: 88, objectFit: 'cover', borderRadius: 10, border: '1px solid var(--ms-accent)' }} />
                    )}
                    <div className="ms-stack" style={{ flex: 1, gap: 6 }}>
                      <label className="ms-label" style={{ margin: 0 }}>
                        <span>重绘幅度（Denoise）</span>
                        <span className="ms-mono">{Number(form.denoise ?? 0.72).toFixed(2)}</span>
                      </label>
                      <input
                        type="range"
                        min={0.05}
                        max={1}
                        step={0.01}
                        value={form.denoise ?? 0.72}
                        onChange={(e) => setForm((prev) => ({ ...prev, denoise: Number(e.target.value) }))}
                      />
                      {form.mode === 'inpaint' && !maskImage && (
                        <span style={{ fontSize: '0.78rem', color: 'var(--ms-amber)' }}>
                          请先点击「绘制涂鸦蒙版」标出需要局部重绘的区域。
                        </span>
                      )}
                    </div>
                  </div>
                )}
              </div>
            )}

            {/* Primary Generate CTA directly below Prompt (Koma Studio UX standard) */}
            <div className="ms-row" style={{ justifyContent: 'space-between' }}>
              <div className="ms-row">
                <button
                  type="button"
                  className="ms-btn ms-btn-primary ms-btn-lg"
                  disabled={!form.prompt.trim() || hasBlockingError || modelSwitcherBusy}
                  onClick={onSubmitGenerate}
                >
                  <Play size={16} />
                  {form.count > 1 ? `加入队列（连续 ${form.count} 张）` : activeJob ? '追加到生成队列' : '开始生成'}
                </button>
                {activeJob && (
                  <button type="button" className="ms-btn ms-btn-danger" onClick={onCancelActive}>
                    <Square size={14} /> 取消当前
                  </button>
                )}
              </div>
              <div className="ms-row">
                <label className="ms-row" style={{ fontSize: '0.82rem', cursor: 'pointer' }}>
                  <input
                    type="checkbox"
                    checked={form.upscale}
                    onChange={(e) => setForm((prev) => ({ ...prev, upscale: e.target.checked }))}
                  />
                  2× 放大
                </label>
                <select
                  className="ms-select"
                  style={{ width: 86, padding: '6px 8px' }}
                  value={form.count}
                  onChange={(e) => setForm((prev) => ({ ...prev, count: Number(e.target.value) }))}
                  aria-label="连续生成张数"
                >
                  {[1, 2, 3, 4].map((n) => (
                    <option key={n} value={n}>{n} 张</option>
                  ))}
                </select>
              </div>
            </div>

            {status?.phase !== 'ready' && (
              <p className="ms-hint" style={{ color: 'var(--ms-amber)' }}>
                当前引擎状态：{status?.phase === 'off' ? '已关机（若开启自动开机，提交生成时将自动唤醒 GPU）' : status?.phase || '检查中'}
              </p>
            )}

            {/* Guardrail Warnings */}
            {warnings.map((w) => (
              <div key={w.code} className={`ms-alert ${w.level}`}>
                <span>
                  <AlertTriangle size={14} style={{ verticalAlign: '-2px', marginRight: 6 }} />
                  {w.text}
                </span>
                {['area-limit', 'dim-align', 'dim-range', 'layout-neg-conflict'].includes(w.code) && (
                  <button type="button" className="ms-btn ms-btn-sm" onClick={() => handleAutoFix(w.code)}>
                    <Wand2 size={12} /> 一键修复
                  </button>
                )}
              </div>
            ))}

            {/* Artist String Selector */}
            <div className="ms-stack" style={{ gap: 6 }}>
              <div className="ms-row">
                <span className="ms-label" style={{ margin: 0, minWidth: 52 }}>画师串</span>
                <select
                  className="ms-select"
                  style={{ flex: 1, minWidth: 160 }}
                  value={selectedArtistId || ''}
                  onChange={(e) => onSelectArtist(e.target.value || null)}
                >
                  <option value="">不使用画师串</option>
                  {artistEntries.map((item) => (
                    <option key={item.id} value={item.id}>{item.name}</option>
                  ))}
                </select>
                <button type="button" className="ms-btn ms-btn-sm" onClick={onOpenArtists}>
                  <Palette size={13} /> 管理（{artistEntries.length}）
                </button>
              </div>
              {selectedArtist && (
                <details>
                  <summary className="ms-hint" style={{ cursor: 'pointer', color: 'var(--ms-accent)' }}>
                    已启用「{selectedArtist.name}」 · 展开查看实际提交的完整提示词
                  </summary>
                  <p className="ms-mono" style={{ margin: '6px 0 0', padding: 8, borderRadius: 8, background: 'var(--ms-surface-2)', fontSize: '0.76rem', wordBreak: 'break-word' }}>
                    {effectivePrompt}
                  </p>
                </details>
              )}
            </div>

            <div>
              <label className="ms-label">负向提示词（Negative）</label>
              <textarea
                className="ms-textarea"
                style={{ minHeight: 62 }}
                value={form.negative_prompt}
                onChange={(e) => setForm((prev) => ({ ...prev, negative_prompt: e.target.value }))}
                placeholder="低质量、变形、多余手指等（使用坐标排版文字时会自动避开 text 冲突词）"
              />
            </div>
          </div>

          {/* Mobile Collapsible Parameter Summary Trigger */}
          <button
            type="button"
            className="ms-param-mobile-bar"
            onClick={() => setMobileParamsOpen((v) => !v)}
            aria-expanded={mobileParamsOpen}
          >
            <span className="ms-row" style={{ gap: 6 }}>
              <SlidersHorizontal size={14} />
              <span className="ms-mono">{form.width}×{form.height}</span>
              <span>· {form.steps}步</span>
              <span>· CFG {form.cfg_scale}</span>
              {loraSlots.length > 0 && <span>· {loraSlots.length} LoRA</span>}
            </span>
            {mobileParamsOpen ? <ChevronUp size={15} /> : <ChevronDown size={15} />}
          </button>

          {/* Canvas & Sampling Parameters */}
          <div className={`ms-card ms-param-body ${mobileParamsOpen ? '' : 'mobile-collapsed'}`}>
            <div className="ms-card-head" style={{ marginBottom: 4 }}>
              <h3>画幅与采样参数</h3>
              <div className="ms-row">
                {RESOLUTION_TIERS.map((t) => (
                  <button
                    key={t.id}
                    type="button"
                    className={`ms-chip ${tier === t.id ? 'active' : ''}`}
                    style={{ padding: '3px 9px', fontSize: '0.74rem' }}
                    onClick={() => applyTier(t.id)}
                  >
                    {t.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="ms-row">
              {ASPECT_PRESETS.map((aspect) => {
                const [aw, ah] = aspect.sizes[tier] || aspect.sizes.std;
                const active = form.width === aw && form.height === ah;
                return (
                  <button
                    key={aspect.id}
                    type="button"
                    className={`ms-chip ${active ? 'active' : ''}`}
                    onClick={() => applyAspect(aspect)}
                  >
                    {aspect.label}
                  </button>
                );
              })}
            </div>

            <div className="ms-row" style={{ alignItems: 'flex-end' }}>
              <div style={{ flex: 1 }}>
                <label className="ms-label">宽（px）</label>
                <input
                  type="number"
                  step={16}
                  min={256}
                  max={2048}
                  className="ms-input ms-mono"
                  value={form.width}
                  onChange={(e) => setForm((prev) => ({ ...prev, width: Number(e.target.value) }))}
                />
              </div>
              <button
                type="button"
                className="ms-btn"
                title="交换宽高"
                onClick={() => setForm((prev) => ({ ...prev, width: prev.height, height: prev.width }))}
              >
                <ArrowLeftRight size={15} />
              </button>
              <div style={{ flex: 1 }}>
                <label className="ms-label">高（px）</label>
                <input
                  type="number"
                  step={16}
                  min={256}
                  max={2048}
                  className="ms-input ms-mono"
                  value={form.height}
                  onChange={(e) => setForm((prev) => ({ ...prev, height: Number(e.target.value) }))}
                />
              </div>
            </div>

            <div className="ms-grid-4">
              <div>
                <label className="ms-label">步数（Steps）</label>
                <input
                  type="number"
                  min={1}
                  max={50}
                  className="ms-input ms-mono"
                  value={form.steps}
                  onChange={(e) => setForm((prev) => ({ ...prev, steps: Number(e.target.value) }))}
                />
              </div>
              <div>
                <label className="ms-label">CFG</label>
                <input
                  type="number"
                  step={0.1}
                  min={0}
                  max={12}
                  className="ms-input ms-mono"
                  value={form.cfg_scale}
                  onChange={(e) => setForm((prev) => ({ ...prev, cfg_scale: Number(e.target.value) }))}
                />
              </div>
              <div>
                <label className="ms-label">LoRA 强度</label>
                <input
                  type="number"
                  step={0.1}
                  min={-4}
                  max={4}
                  className="ms-input ms-mono"
                  value={form.lora_strength}
                  onChange={(e) => setForm((prev) => ({ ...prev, lora_strength: Number(e.target.value) }))}
                />
              </div>
              <div>
                <label className="ms-label">Shift 参考</label>
                <input
                  type="number"
                  step={0.1}
                  min={0}
                  max={12}
                  className="ms-input ms-mono"
                  value={form.shift}
                  onChange={(e) => setForm((prev) => ({ ...prev, shift: Number(e.target.value) }))}
                />
              </div>
            </div>

            <div>
              <label className="ms-label">
                <span>随机种子（留空则每张随机）</span>
                <button
                  type="button"
                  className="ms-btn ms-btn-ghost ms-btn-sm"
                  onClick={() => setForm((prev) => ({ ...prev, seed: '' }))}
                >
                  <Shuffle size={12} /> 置为随机
                </button>
              </label>
              <input
                className="ms-input ms-mono"
                value={form.seed}
                onChange={(e) => setForm((prev) => ({ ...prev, seed: e.target.value.replace(/[^\d]/g, '').slice(0, 20) }))}
                placeholder="随机（完整保留 64 位整数精度）"
              />
            </div>

            {/* Multi-LoRA Independent Slots & Dynamic Tail Chaining */}
            <div className="ms-stack" style={{ paddingTop: 10, borderTop: '1px solid var(--ms-border)', gap: 8 }}>
              <div className="ms-row" style={{ justifyContent: 'space-between' }}>
                <strong style={{ fontSize: '0.86rem' }}>多 LoRA 独立槽位与动态串接（{loraSlots.length}）</strong>
                <button type="button" className="ms-btn ms-btn-sm" onClick={() => setLoraOpen(true)}>
                  <Layers size={13} /> 找 LoRA
                </button>
                <button type="button" className="ms-btn ms-btn-sm" onClick={addExtraLora}>
                  <Plus size={13} /> 追加动态 LoRA
                </button>
              </div>
              {loraSlots.length === 0 ? (
                <p className="ms-hint" style={{ margin: 0 }}>
                  启用含 LoRA 节点的自定义工作流后会自动列出独立槽位，也可直接点击「追加动态 LoRA」向模型链尾安全串接。
                </p>
              ) : (
                loraSlots.map((slot, idx) => (
                  <div key={slot.node_id || slot.id || idx} id={`draw-lora-${idx}`} tabIndex={-1} className="ms-card civ-slot" style={{ padding: 10, background: 'var(--ms-surface-2)' }}>
                    <div className="ms-row" style={{ justifyContent: 'space-between', marginBottom: 6 }}>
                      <label className="ms-row" style={{ cursor: 'pointer', fontSize: '0.82rem', fontWeight: 600 }}>
                        <input
                          type="checkbox"
                          checked={slot.enabled !== false}
                          onChange={(e) => updateLoraSlot(idx, { enabled: e.target.checked })}
                        />
                        {slot.node_id ? `节点 #${slot.node_id} · ${slot.class_type || 'LoRA'}` : slot.civitai ? `${slot.civitai.name} · ${slot.civitai.version}` : '动态尾链 LoRA'}
                      </label>
                      {!slot.node_id && (
                        <button type="button" className="ms-btn ms-btn-ghost ms-btn-sm" onClick={() => removeLoraSlot(idx)}>
                          <Trash2 size={13} />
                        </button>
                      )}
                    </div>
                    {slot.civitai ? <div className="civ-weights">
                      <span className="ms-hint civ-workflow-name">{slot.civitai.wf || '内置 MOSS'} · {slot.civitai.base_name}</span>
                      <input className="ms-input ms-mono" aria-label="已核验文件" readOnly value={slot.lora_name} />
                      {['strength_model', 'strength_clip'].map(key => slot[key] !== null && (
                        <label key={key}>{key === 'strength_model' ? 'MODEL' : 'CLIP'}
                          <input type="number" className="ms-input ms-mono" min={-4} max={4} step={0.05} value={slot[key]} disabled={!slot.enabled} onChange={event => updateLoraSlot(idx, { [key]: Number(event.target.value) })} />
                        </label>
                      ))}
                      {slot.strength_clip === null && <span className="ms-hint">当前链路仅支持 MODEL</span>}
                      {slot.enabled && !slot.strength_model && <span className="civ-warning">请设非零权重或取消勾选</span>}
                    </div> : <div className="ms-grid-3">
                      <input
                        className="ms-input ms-mono"
                        style={{ gridColumn: 'span 2' }}
                        value={slot.lora_name}
                        readOnly={Boolean(slot.node_id)}
                        placeholder="loras/ 目录下的相对文件名，例如 style.safetensors"
                        onChange={(e) => updateLoraSlot(idx, { lora_name: e.target.value })}
                      />
                      <input
                        type="number"
                        step={0.05}
                        min={-4}
                        max={4}
                        className="ms-input ms-mono"
                        value={slot.strength_model}
                        disabled={slot.enabled === false}
                        title="模型权重"
                        onChange={(e) => updateLoraSlot(idx, { strength_model: Number(e.target.value) })}
                      />
                    </div>}
                  </div>
                ))
              )}
            </div>
          </div>
        </div>

        {/* Right: Sticky Darkroom Stage & Contact Sheet Filmstrip */}
        <div className="ms-stack ms-stage-col">
          <div className="ms-card ms-stack">
            <div className="ms-card-head" style={{ marginBottom: 4 }}>
              <h3>实时预览台</h3>
              {queueCount > 0 && (
                <button type="button" className="ms-btn ms-btn-sm" onClick={() => onGoTab('queue')}>
                  队列待处理：{queueCount}
                </button>
              )}
            </div>

            {activeJob && (
              <div className="ms-alert info" style={{ flexDirection: 'column', gap: 6 }}>
                <div className="ms-row" style={{ width: '100%', justifyContent: 'space-between' }}>
                  <strong>{progressText}</strong>
                  <span className="ms-mono" style={{ fontSize: '0.75rem' }}>
                    {activeJob.snapshot.width}×{activeJob.snapshot.height} · {activeJob.snapshot.steps}步
                  </span>
                </div>
                <div className="ms-progress-bar">
                  <div
                    className="ms-progress-fill"
                    style={{ width: `${Math.max(6, Math.min(100, progressPct ?? 12))}%` }}
                  />
                </div>
              </div>
            )}

            <div className="ms-stage">
              {latestImage ? (
                <img
                  src={latestImage.url}
                  alt={latestImage.prompt || '最新生成作品'}
                  onClick={() => onOpenLightbox(latestImage)}
                />
              ) : (
                <div style={{ textAlign: 'center', color: 'var(--ms-ink-3)', padding: 24 }}>
                  <Sparkles size={32} style={{ opacity: 0.45, marginBottom: 8 }} />
                  <p style={{ margin: 0, fontWeight: 600 }}>准备就绪</p>
                  <p className="ms-hint">输入提示词或打开坐标排版器，生成结果将在此实时呈现并自动归档至图库。</p>
                </div>
              )}
            </div>

            {latestImage && (
              <div className="ms-row" style={{ justifyContent: 'space-between' }}>
                <div className="ms-row">
                  {latestImage.seed && <span className="ms-tag ms-mono">Seed {latestImage.seed}</span>}
                  {latestImage.size && <span className="ms-tag ms-mono">{latestImage.size}</span>}
                </div>
                <div className="ms-row">
                  <button type="button" className="ms-btn ms-btn-sm" onClick={() => onSendImageToEdit?.(latestImage, 'img2img')}>
                    <ImagePlus size={13} /> 图生图
                  </button>
                  <button type="button" className="ms-btn ms-btn-sm" onClick={() => onSendImageToEdit?.(latestImage, 'inpaint')}>
                    <Brush size={13} /> 局部修图
                  </button>
                  {latestImage.seed && (
                    <button
                      type="button"
                      className="ms-btn ms-btn-sm"
                      onClick={() => setForm((prev) => ({ ...prev, seed: String(latestImage.seed) }))}
                    >
                      锁定种子
                    </button>
                  )}
                  <a className="ms-btn ms-btn-sm" href={latestImage.url} download={latestImage.name || 'koma.png'}>
                    <Download size={13} /> 下载
                  </a>
                </div>
              </div>
            )}
          </div>

          {sessionHistory.length > 0 && (
            <div className="ms-card ms-stack">
              <div className="ms-card-head" style={{ marginBottom: 4 }}>
                <h3>本次会话出图（{sessionHistory.length}）</h3>
                <button type="button" className="ms-btn ms-btn-ghost ms-btn-sm" onClick={() => onGoTab('gallery')}>
                  打开完整图库 →
                </button>
              </div>
              <div className="ms-filmstrip">
                {sessionHistory.slice(0, 12).map((item) => (
                  <button
                    key={item.id || item.name || item.url}
                    type="button"
                    className="ms-filmstrip-item"
                    onClick={() => onOpenLightbox(item)}
                  >
                    <img src={item.thumbUrl || item.url} alt="" />
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
