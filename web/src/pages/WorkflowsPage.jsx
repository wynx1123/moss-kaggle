import React, { useEffect, useState } from 'react';
import {
  Layers, Upload, CheckCircle2, AlertTriangle, Download, Trash2, Play, RefreshCw, KeyRound, Wrench,
} from 'lucide-react';
import { StudioApi } from '../api.js';
import WorkflowForm from '../components/WorkflowForm.jsx';

const SYNC_LABELS = {
  active: '已保存 · GPU 已确认生效',
  offline: '已保存 · 待开机恢复',
  pending: '已保存 · 等待确认状态',
  blocked: '已保存 · 依赖未就绪',
  builtin: '正在使用内置流程',
};

const INSTALL_STATES = {
  queued: '等待当前生图完成',
  installing: '正在下载并安装依赖',
  restarting: '正在重启 ComfyUI 加载节点',
  ready: '依赖安装完成，检查通过',
  needs_input: '部分依赖缺少直链或节点仓库',
  error: '依赖安装失败',
  interrupted: '依赖安装已中断',
};

export default function WorkflowsPage({ workflowState, onRefreshWorkflows, isCloudflare, onToast }) {
  const [selectedName, setSelectedName] = useState(workflowState.active || workflowState.names?.[0] || '');
  const [report, setReport] = useState(null);
  const [busy, setBusy] = useState(false);
  const [uploadName, setUploadName] = useState('');
  const [uploadJson, setUploadJson] = useState('');
  const [overwrite, setOverwrite] = useState(false);
  const [sourceEdits, setSourceEdits] = useState({ models: {}, nodes: {} });
  const [tokens, setTokens] = useState({ huggingface: '', civitai: '', github: '' });
  const [installJob, setInstallJob] = useState(null);

  useEffect(() => {
    const target = selectedName || workflowState.active || workflowState.names?.[0] || '';
    if (target && target !== selectedName) setSelectedName(target);
  }, [workflowState.active, workflowState.names]);

  const inspectByName = async (name) => {
    if (!name) return;
    setSelectedName(name);
    setBusy(true);
    try {
      const res = await StudioApi.checkWorkflow({ name });
      const rep = res.report || res;
      setReport(rep);
      const modelMap = {};
      for (const d of rep.dependencies || []) {
        if (d.source_url) modelMap[`${d.folder}/${d.filename}`] = d.source_url;
      }
      const nodeMap = {};
      for (const n of rep.node_dependencies || []) {
        if (n.source_url) nodeMap[n.class_type] = n.source_url;
      }
      setSourceEdits({ models: modelMap, nodes: nodeMap });
    } catch (err) {
      onToast?.(err.message, 'bad');
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    if (selectedName && !report) {
      void inspectByName(selectedName);
    }
  }, [selectedName]);

  useEffect(() => {
    if (!installJob || !['queued', 'installing', 'restarting'].includes(installJob.state)) return undefined;
    const timer = setTimeout(async () => {
      try {
        const next = await StudioApi.getWorkflowInstallStatus();
        setInstallJob(next);
        if (next.report) setReport(next.report);
        if (!['queued', 'installing', 'restarting'].includes(next.state)) {
          await onRefreshWorkflows();
        }
      } catch {}
    }, 2000);
    return () => clearTimeout(timer);
  }, [installJob]);

  const detectedUiFormat = (() => {
    try {
      const parsed = uploadJson.trim() ? JSON.parse(uploadJson) : null;
      return Boolean(parsed && typeof parsed === 'object' && Array.isArray(parsed.nodes));
    } catch {
      return false;
    }
  })();

  const handleUpload = async (e) => {
    e.preventDefault();
    if (!uploadJson.trim()) return;
    setBusy(true);
    try {
      const parsed = JSON.parse(uploadJson);
      const name = uploadName.trim() || 'custom_workflow';
      const res = await StudioApi.saveWorkflow({ name, workflow: parsed, overwrite });
      const savedName = res.name || name;
      setUploadJson('');
      setUploadName('');
      await onRefreshWorkflows();
      await inspectByName(savedName);
      onToast?.(res.converted_from_ui ? `UI 工作流已自动转为 API 格式并保存为「${savedName}」` : `工作流「${savedName}」已保存`, 'good');
    } catch (err) {
      onToast?.(err.message, 'bad');
    } finally {
      setBusy(false);
    }
  };

  const handleSaveSources = async () => {
    if (!selectedName) return;
    setBusy(true);
    try {
      const cleanModels = Object.fromEntries(Object.entries(sourceEdits.models).filter(([, v]) => String(v || '').trim()));
      const cleanNodes = Object.fromEntries(Object.entries(sourceEdits.nodes).filter(([, v]) => String(v || '').trim()));
      await StudioApi.saveWorkflowSources(selectedName, { models: cleanModels, nodes: cleanNodes });
      await inspectByName(selectedName);
      onToast?.('下载来源已保存', 'good');
    } catch (err) {
      onToast?.(err.message, 'bad');
    } finally {
      setBusy(false);
    }
  };

  const handleSaveTokens = async () => {
    const clean = Object.fromEntries(Object.entries(tokens).filter(([, v]) => v.trim()));
    if (!Object.keys(clean).length) {
      onToast?.('请先填写需要保存的令牌', 'bad');
      return;
    }
    setBusy(true);
    try {
      await StudioApi.saveWorkflowCredentials(clean);
      setTokens({ huggingface: '', civitai: '', github: '' });
      onToast?.('下载访问令牌已加密保存', 'good');
    } catch (err) {
      onToast?.(err.message, 'bad');
    } finally {
      setBusy(false);
    }
  };

  const handleInstall = async () => {
    if (!selectedName) return;
    setBusy(true);
    try {
      await handleSaveSources();
      const access = Object.fromEntries(Object.entries(tokens).filter(([, v]) => v.trim()));
      const job = await StudioApi.installWorkflowDeps(selectedName, access);
      setTokens({ huggingface: '', civitai: '', github: '' });
      setInstallJob(job);
      onToast?.('已提交依赖自动补齐任务', 'good');
    } catch (err) {
      onToast?.(err.message, 'bad');
    } finally {
      setBusy(false);
    }
  };

  const handleUse = async (name) => {
    setBusy(true);
    try {
      const res = await StudioApi.useWorkflow(name);
      if (res.report) setReport(res.report);
      await onRefreshWorkflows();
      onToast?.(res.runtime_verified ? `已启用「${name}」并通过真机校验` : `已保存选择「${name}」（开机后验证）`, 'good');
    } catch (err) {
      onToast?.(err.message, 'bad');
    } finally {
      setBusy(false);
    }
  };

  const handleExport = async (name) => {
    try {
      const data = await StudioApi.exportWorkflow(name);
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${name}.koma-workflow.json`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (err) {
      onToast?.(err.message, 'bad');
    }
  };

  const handleDelete = async (name) => {
    if (!window.confirm(`确定删除工作流「${name}」？`)) return;
    setBusy(true);
    try {
      await StudioApi.deleteWorkflow(name);
      setReport(null);
      setSelectedName('');
      await onRefreshWorkflows();
      onToast?.(`已删除「${name}」`);
    } catch (err) {
      onToast?.(err.message, 'bad');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="ms-stack">
      <div className="ms-page-head">
        <div>
          <h1>工作流与依赖</h1>
        </div>
        <div className="ms-row">
          <span className={`ms-tag ${workflowState.runtime_verified ? 'good' : 'accent'}`}>
            {SYNC_LABELS[workflowState.sync_state] || '已加载'}
          </span>
          <button type="button" className="ms-btn ms-btn-sm" onClick={onRefreshWorkflows}>
            <RefreshCw size={13} /> 刷新
          </button>
          {workflowState.active && (
            <button
              type="button"
              className="ms-btn ms-btn-sm"
              onClick={async () => {
                await StudioApi.useBuiltinWorkflow();
                await onRefreshWorkflows();
                onToast?.('已切回内置 MOSS 流程', 'good');
              }}
            >
              切回内置流程
            </button>
          )}
        </div>
      </div>

      {workflowState.sync_error && <div className="ms-alert warn">恢复异常：{workflowState.sync_error}</div>}

      <div className="ms-draw-grid ms-workflows-grid">
        {/* Left: Saved list & Upload form */}
        <div className="ms-stack">
          <div className="ms-card ms-stack">
            <div className="ms-card-head" style={{ marginBottom: 4 }}>
              <h3><Layers size={16} /> 已保存工作流（{workflowState.names?.length || 0}）</h3>
            </div>
            {(workflowState.names || []).length === 0 && (
              <p className="ms-hint">尚未上传自定义工作流，当前使用内置 MOSS 流程。</p>
            )}
            {(workflowState.names || []).map((name) => {
              const isActive = workflowState.active === name;
              const isSelected = selectedName === name;
              return (
                <div
                  key={name}
                  className="ms-card"
                  style={{
                    padding: 10,
                    cursor: 'pointer',
                    borderColor: isSelected ? 'var(--ms-accent)' : undefined,
                  }}
                  onClick={() => inspectByName(name)}
                >
                  <div className="ms-row" style={{ justifyContent: 'space-between' }}>
                    <strong style={{ fontSize: '0.88rem' }}>{name}</strong>
                    <div className="ms-row">
                      {isActive && (
                        <span className={`ms-tag ${workflowState.runtime_verified ? 'good' : 'warn'}`}>
                          {workflowState.runtime_verified ? '已生效' : '待恢复'}
                        </span>
                      )}
                      <button
                        type="button"
                        className="ms-btn ms-btn-ghost ms-btn-sm"
                        title="导出"
                        onClick={(e) => { e.stopPropagation(); handleExport(name); }}
                      >
                        <Download size={13} />
                      </button>
                      <button
                        type="button"
                        className="ms-btn ms-btn-ghost ms-btn-sm"
                        title="删除"
                        onClick={(e) => { e.stopPropagation(); handleDelete(name); }}
                      >
                        <Trash2 size={13} />
                      </button>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>

          <form className="ms-card ms-stack" onSubmit={handleUpload}>
            <div className="ms-card-head" style={{ marginBottom: 4 }}>
              <h3><Upload size={16} /> 导入新工作流</h3>
              <label className="ms-btn ms-btn-sm" style={{ cursor: 'pointer' }}>
                选择 JSON 文件
                <input
                  type="file"
                  accept=".json,application/json"
                  hidden
                  onChange={async (e) => {
                    const f = e.target.files?.[0];
                    if (!f) return;
                    setUploadName(f.name.replace(/\.json$/i, ''));
                    setUploadJson(await f.text());
                    e.target.value = '';
                  }}
                />
              </label>
            </div>
            <input
              className="ms-input"
              value={uploadName}
              onChange={(e) => setUploadName(e.target.value)}
              placeholder="工作流保存名称"
            />
            <textarea
              className="ms-textarea ms-mono"
              style={{ minHeight: 100 }}
              value={uploadJson}
              onChange={(e) => setUploadJson(e.target.value)}
              placeholder="粘贴 ComfyUI API JSON、LiteGraph UI Workflow JSON（开机自动转换）或 koma-workflow/v1 工作流包…"
            />
            {detectedUiFormat && (
              <div className="ms-alert info">
                检测到 ComfyUI 界面格式（LiteGraph UI JSON）· {workflowState.online ? 'GPU 已在线，保存时将自动调用 /object_info 转为 API 工作流。' : '请先开机以自动转换，或使用 Export (API) 导出。'}
              </div>
            )}
            <div className="ms-row" style={{ justifyContent: 'space-between' }}>
              <label className="ms-row" style={{ fontSize: '0.8rem', cursor: 'pointer' }}>
                <input type="checkbox" checked={overwrite} onChange={(e) => setOverwrite(e.target.checked)} />
                覆盖同名
              </label>
              <button type="submit" className="ms-btn ms-btn-primary ms-btn-sm" disabled={busy || !uploadJson.trim()}>
                保存并检查依赖
              </button>
            </div>
          </form>
        </div>

        {/* Right: Report & Dependency Installer */}
        <div className="ms-card ms-stack">
          <div className="ms-card-head">
            <h3>{selectedName ? `依赖检查 · ${selectedName}` : '选择一个工作流查看详情'}</h3>
            {selectedName && (
              <div className="ms-row">
                <button type="button" className="ms-btn ms-btn-sm" disabled={busy} onClick={() => inspectByName(selectedName)}>
                  重新检查
                </button>
                <button
                  type="button"
                  className="ms-btn ms-btn-primary ms-btn-sm"
                  disabled={busy || (!workflowState.online && !isCloudflare)}
                  onClick={() => handleUse(selectedName)}
                >
                  <Play size={13} /> {workflowState.online ? '检查并启用' : '保存选择（开机验证）'}
                </button>
              </div>
            )}
          </div>

          {report && (
            <>
              <div className={`ms-alert ${report.ok ? 'good' : report.verified ? 'warn' : 'info'}`}>
                <span>
                  {report.ok ? <CheckCircle2 size={14} style={{ verticalAlign: '-2px', marginRight: 6 }} /> : <AlertTriangle size={14} style={{ verticalAlign: '-2px', marginRight: 6 }} />}
                  {report.ok
                    ? `依赖完整并通过验证（${report.nodes} 节点）`
                    : report.verified
                      ? `缺 ${(report.missing_models || []).length} 个模型、${(report.missing_nodes || []).length} 个节点`
                      : `离线检查（${report.nodes} 节点）· GPU 开机后将自动核对实际文件`}
                </span>
                {report.workflow_hash && <span className="ms-mono" style={{ fontSize: '0.72rem' }}>SHA {report.workflow_hash.slice(0, 10)}</span>}
              </div>

              {(report.warnings || []).map((w, i) => (
                <div key={i} className="ms-alert warn">{w}</div>
              ))}
              {(report.invalid_inputs || []).map((w, i) => (
                <div key={i} className="ms-alert error">{w}</div>
              ))}

              {(report.lora_slots || []).length > 0 && (
                <div className="ms-alert info" style={{ flexDirection: 'column', gap: 4 }}>
                  <strong>已识别 {report.lora_slots.length} 个独立 LoRA 槽位（启用后可在绘图台自由开关和调权）：</strong>
                  {report.lora_slots.map((slot) => (
                    <span key={slot.node_id} className="ms-mono" style={{ fontSize: '0.76rem' }}>
                      #{slot.node_id} {slot.lora_name}（model={slot.strength_model}{slot.strength_clip != null ? `, clip=${slot.strength_clip}` : ''}）
                    </span>
                  ))}
                </div>
              )}

              {/* Missing Nodes */}
              {(report.node_dependencies || []).length > 0 && (
                <div className="ms-stack" style={{ gap: 8 }}>
                  <strong style={{ fontSize: '0.86rem' }}>缺失自定义节点（{report.node_dependencies.length}）</strong>
                  {report.node_dependencies.map((node) => (
                    <div key={node.class_type} className="ms-card" style={{ padding: 10 }}>
                      <div className="ms-row" style={{ justifyContent: 'space-between', marginBottom: 6 }}>
                        <span className="ms-mono" style={{ fontWeight: 650 }}>{node.class_type}</span>
                        {node.search_url && (
                          <a href={node.search_url} target="_blank" rel="noreferrer" className="ms-btn ms-btn-ghost ms-btn-sm">
                            GitHub 搜索 ↗
                          </a>
                        )}
                      </div>
                      <input
                        className="ms-input ms-mono"
                        value={sourceEdits.nodes[node.class_type] || ''}
                        onChange={(e) => setSourceEdits((prev) => ({ ...prev, nodes: { ...prev.nodes, [node.class_type]: e.target.value } }))}
                        placeholder="填写 HTTPS GitHub 仓库链接，例如 https://github.com/..."
                      />
                    </div>
                  ))}
                </div>
              )}

              {/* Model Dependencies */}
              {(report.dependencies || []).length > 0 && (
                <div className="ms-stack" style={{ gap: 8 }}>
                  <strong style={{ fontSize: '0.86rem' }}>模型依赖清单（{report.dependencies.length}）</strong>
                  {report.dependencies.map((dep) => {
                    const key = `${dep.folder}/${dep.filename}`;
                    return (
                      <div key={`${dep.node_id}-${dep.input}`} className="ms-card" style={{ padding: 10 }}>
                        <div className="ms-row" style={{ justifyContent: 'space-between', marginBottom: 6 }}>
                          <div>
                            <span className="ms-mono" style={{ fontWeight: 650 }}>{dep.filename}</span>
                            <span className="ms-hint" style={{ marginLeft: 8 }}>{dep.folder} · #{dep.node_id} {dep.class_type}</span>
                          </div>
                          <span className={`ms-tag ${dep.status === 'available' ? 'good' : dep.status === 'missing' ? 'bad' : 'warn'}`}>
                            {dep.status === 'available' ? '已就绪' : dep.status === 'missing' ? '缺失' : '待确认'}
                          </span>
                        </div>
                        <input
                          className="ms-input ms-mono"
                          value={sourceEdits.models[key] || ''}
                          onChange={(e) => setSourceEdits((prev) => ({ ...prev, models: { ...prev.models, [key]: e.target.value } }))}
                          placeholder="填写模型直链（HF / Civitai / 直链）"
                        />
                      </div>
                    );
                  })}
                </div>
              )}

              {/* Actions & Credentials */}
              <div className="ms-row">
                <button type="button" className="ms-btn ms-btn-sm" disabled={busy} onClick={handleSaveSources}>
                  保存下载来源
                </button>
                <button
                  type="button"
                  className="ms-btn ms-btn-primary ms-btn-sm"
                  disabled={busy || !workflowState.online}
                  onClick={handleInstall}
                >
                  <Wrench size={13} /> 自动补齐依赖
                </button>
              </div>

              <details>
                <summary className="ms-row" style={{ cursor: 'pointer', fontSize: '0.82rem', color: 'var(--ms-ink-2)' }}>
                  <KeyRound size={14} /> 私有模型/仓库下载令牌（HF / Civitai / GitHub，不随导出泄露）
                </summary>
                <div className="ms-grid-3" style={{ marginTop: 10 }}>
                  <input
                    type="password"
                    className="ms-input ms-mono"
                    placeholder="Hugging Face Token (hf_...)"
                    value={tokens.huggingface}
                    onChange={(e) => setTokens((prev) => ({ ...prev, huggingface: e.target.value }))}
                  />
                  <input
                    type="password"
                    className="ms-input ms-mono"
                    placeholder="Civitai API Token"
                    value={tokens.civitai}
                    onChange={(e) => setTokens((prev) => ({ ...prev, civitai: e.target.value }))}
                  />
                  <input
                    type="password"
                    className="ms-input ms-mono"
                    placeholder="GitHub PAT"
                    value={tokens.github}
                    onChange={(e) => setTokens((prev) => ({ ...prev, github: e.target.value }))}
                  />
                </div>
                <div className="ms-row" style={{ marginTop: 8 }}>
                  <button type="button" className="ms-btn ms-btn-sm" disabled={busy} onClick={handleSaveTokens}>
                    加密保存令牌
                  </button>
                </div>
              </details>

              {installJob && installJob.state !== 'idle' && (
                <div className="ms-alert info" style={{ flexDirection: 'column', gap: 4 }}>
                  <strong>{INSTALL_STATES[installJob.state] || installJob.state}</strong>
                  {installJob.error && <span>{installJob.error}</span>}
                  {(installJob.items || []).map((it, idx) => (
                    <span key={idx} className="ms-mono" style={{ fontSize: '0.76rem' }}>
                      {it.name} · {it.state}
                      {it.bytes ? ` (${(it.bytes / 1048576).toFixed(1)} MB${it.total_bytes ? ` / ${(it.total_bytes / 1048576).toFixed(1)} MB` : ''})` : ''}
                    </span>
                  ))}
                </div>
              )}
            </>
          )}
        </div>
      </div>
      <WorkflowForm wf={selectedName} onToast={onToast}/>
    </div>
  );
}
