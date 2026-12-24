import React, { useCallback, useEffect, useState } from 'react';
import { Download, RefreshCw, Search, Square, X, CheckCircle2, AlertCircle, Loader2 } from 'lucide-react';
import { StudioApi } from '../api.js';

const DOMESTIC_PROVIDERS = new Set(['amd', 'modelscope']);

function defaultSourceForNode(node) {
  return DOMESTIC_PROVIDERS.has(node?.provider) ? 'hf-mirror' : 'huggingface';
}

const SOURCES_DOMESTIC = [
  { id: 'hf-mirror', label: 'HF-Mirror（国内推荐）' },
  { id: 'modelscope', label: 'ModelScope（魔搭）' },
  { id: 'huggingface', label: 'HuggingFace 官方' },
  { id: 'url', label: '直链 URL' },
];

const SOURCES_OVERSEAS = [
  { id: 'huggingface', label: 'HuggingFace（直连推荐）' },
  { id: 'hf-mirror', label: 'HF-Mirror 镜像' },
  { id: 'modelscope', label: 'ModelScope（魔搭）' },
  { id: 'url', label: '直链 URL' },
];

const TARGET_DIRS = [
  { id: 'checkpoints', label: 'checkpoints（主模型）' },
  { id: 'loras', label: 'loras（LoRA）' },
  { id: 'diffusion_models', label: 'diffusion_models（扩散模型 / UNet）' },
  { id: 'text_encoders', label: 'text_encoders（文本编码器）' },
  { id: 'vae', label: 'vae（VAE）' },
  { id: 'unet', label: 'unet（UNet）' },
  { id: 'clip', label: 'clip（CLIP）' },
  { id: 'controlnet', label: 'controlnet（ControlNet）' },
  { id: 'upscale_models', label: 'upscale_models（放大模型）' },
  { id: 'embeddings', label: 'embeddings（词嵌入）' },
  { id: 'llm', label: 'llm（GGUF 大模型缓存）' },
];

function formatBytes(bytes) {
  if (bytes == null || !Number.isFinite(Number(bytes))) return '—';
  const b = Number(bytes);
  if (b >= 1024 ** 3) return (b / 1024 ** 3).toFixed(2) + ' GB';
  if (b >= 1024 ** 2) return (b / 1024 ** 2).toFixed(1) + ' MB';
  if (b >= 1024) return (b / 1024).toFixed(1) + ' KB';
  return `${b} B`;
}

function formatSpeed(bps) {
  if (!bps || !Number.isFinite(Number(bps)) || bps <= 0) return '';
  return formatBytes(bps) + '/s';
}

function formatEta(seconds) {
  if (seconds == null || !Number.isFinite(Number(seconds))) return '';
  const minutes = Math.ceil(Number(seconds) / 60);
  return minutes >= 60 ? `约 ${Math.floor(minutes / 60)} 小时 ${minutes % 60} 分钟` : `约 ${minutes} 分钟`;
}

function inferTargetDir(filename) {
  const lower = String(filename || '').toLowerCase();
  if (lower.endsWith('.gguf')) return 'diffusion_models';
  if (lower.includes('lora')) return 'loras';
  if (lower.includes('vae')) return 'vae';
  if (lower.includes('clip') || lower.includes('t5') || lower.includes('qwen')) return 'text_encoders';
  return 'checkpoints';
}

export default function NodeDownloadModal({ open, node, onClose, onTaskChange, onToast, projects = [] }) {
  const isDomestic = DOMESTIC_PROVIDERS.has(node?.provider);
  const sourcesList = isDomestic ? SOURCES_DOMESTIC : SOURCES_OVERSEAS;
  const [source, setSource] = useState(() => defaultSourceForNode(node));
  const [repo, setRepo] = useState('');
  const [revision, setRevision] = useState('');
  const [filename, setFilename] = useState('');
  const [url, setUrl] = useState('');
  const [targetDir, setTargetDir] = useState('checkpoints');
  const [project, setProject] = useState('');
  const [sha256, setSha256] = useState('');
  const [token, setToken] = useState('');
  const [connections, setConnections] = useState(128);
  const [repoFiles, setRepoFiles] = useState([]);
  const [resolving, setResolving] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [tasks, setTasks] = useState([]);
  const [loadingTasks, setLoadingTasks] = useState(false);
  const [error, setError] = useState('');

  const nodeId = node?.is_primary ? 'primary' : (node?.id || '');
  const selectedProject = projects.some(item => item.name === project) ? project : '';

  useEffect(() => { setProject(''); }, [nodeId, open]);

  const loadTasks = useCallback(async (silent = false) => {
    if (!open || !node) return;
    if (!silent) setLoadingTasks(true);
    try {
      const res = await StudioApi.listNodeDownloads(nodeId);
      setTasks(Array.isArray(res?.items) ? res.items : []);
    } catch (err) {
      if (!silent) setError(err.message || '读取节点下载任务失败');
    } finally {
      if (!silent) setLoadingTasks(false);
    }
  }, [open, node, nodeId]);

  useEffect(() => {
    if (!open || !node) return;
    setSource(defaultSourceForNode(node));
    setError('');
    setRepoFiles([]);
    void loadTasks(false);
  }, [open, node, loadTasks]);

  useEffect(() => {
    if (!open || !node) return undefined;
    const hasActive = tasks.some(t => t.status === 'queued' || t.status === 'downloading');
    if (!hasActive) return undefined;
    const timer = setInterval(() => {
      if (!document.hidden) void loadTasks(true);
    }, 2000);
    return () => clearInterval(timer);
  }, [open, node, tasks, loadTasks]);

  if (!open || !node) return null;

  const isHfLike = source === 'huggingface' || source === 'hf-mirror';

  const handleResolveRepo = async () => {
    if (!repo.trim()) {
      setError('请先填写仓库名（例如 owner/repo）');
      return;
    }
    setResolving(true);
    setError('');
    try {
      const res = await StudioApi.resolveHfRepo(repo.trim(), source);
      const files = res?.files || [];
      setRepoFiles(files);
      if (files.length === 1) {
        setFilename(files[0].filename);
        if (files[0].sha256) setSha256(files[0].sha256);
        setTargetDir(inferTargetDir(files[0].filename));
      }
      onToast?.(`已解析仓库中的 ${files.length} 个模型文件`, 'good');
    } catch (err) {
      setError(err.message || '解析仓库文件失败');
    } finally {
      setResolving(false);
    }
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError('');
    setSubmitting(true);
    try {
      const payload = {
        node_id: nodeId,
        ...(selectedProject ? { project: selectedProject } : {}),
        source,
        target_dir: targetDir,
        connections,
        ...(filename.trim() ? { filename: filename.trim() } : {}),
        ...(sha256.trim() ? { sha256: sha256.trim() } : {}),
        ...(token.trim() ? { token: token.trim() } : {}),
      };
      if (source === 'url') {
        payload.url = url.trim();
      } else {
        payload.repo = repo.trim();
        if (revision.trim()) payload.revision = revision.trim();
      }
      const res = await StudioApi.startNodeDownload(payload);
      if (res?.task) {
        setTasks(prev => [res.task, ...prev.filter(item => item.id !== res.task.id)]);
      } else {
        await loadTasks(true);
      }
      setToken('');
      onTaskChange?.();
      onToast?.(`已向「${node.name}」下发后台模型下载任务`, 'good');
    } catch (err) {
      setError(err.message || '下发模型下载失败');
    } finally {
      setSubmitting(false);
    }
  };

  const handleCancelTask = async (taskId) => {
    try {
      await StudioApi.cancelNodeDownload(taskId, nodeId);
      await loadTasks(true);
      onTaskChange?.();
      onToast?.('已取消该下载任务');
    } catch (err) {
      setError(err.message || '取消下载失败');
    }
  };

  return (
    <div
      className="ms-modal-backdrop ms-glass-backdrop"
      style={{ zIndex: 110 }}
      role="dialog"
      aria-modal="true"
      aria-label="节点模型下载"
      onClick={onClose}
    >
      <div
        className="ms-modal ms-glass-sheet"
        style={{ width: 'min(700px, 100%)', maxHeight: '90vh', overflowY: 'auto' }}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="ms-modal-head">
          <h2>
            <Download size={18} style={{ color: 'var(--ms-accent)' }} />
            <span>节点模型下载 · {node.name}</span>
          </h2>
          <button type="button" className="ms-btn ms-btn-ghost ms-btn-sm" onClick={onClose} aria-label="关闭">
            <X size={16} />
          </button>
        </div>

        <div className="ms-modal-body ms-stack" style={{ gap: 14 }}>
          {error && <div className="ms-alert bad" role="alert">{error}</div>}

          <form className="ms-stack" style={{ gap: 11 }} onSubmit={handleSubmit}>
            <div>
              <label className="ms-label">
                下载来源（{isDomestic ? '国内云节点 · 优先国内镜像' : '海外云节点 · 默认直连官方源'}）
              </label>
              <div className="ms-dl-source-tabs">
                {sourcesList.map(item => (
                  <button
                    key={item.id}
                    type="button"
                    className={`ms-probe-filter-btn ${source === item.id ? 'active' : ''}`}
                    onClick={() => { setSource(item.id); setRepoFiles([]); setError(''); }}
                  >
                    {item.label}
                  </button>
                ))}
              </div>
            </div>

            {source === 'url' ? (
              <div className="ms-grid-2">
                <div>
                  <label className="ms-label">直链 HTTPS URL</label>
                  <input
                    className="ms-input ms-mono"
                    type="url"
                    required
                    value={url}
                    onChange={(e) => {
                      const val = e.target.value;
                      setUrl(val);
                      if (!filename) {
                        const guess = val.split('?')[0].split('/').pop() || '';
                        if (/\.(safetensors|gguf|pt|pth|bin|onnx|ckpt)$/i.test(guess)) {
                          setFilename(guess);
                          setTargetDir(inferTargetDir(guess));
                        }
                      }
                    }}
                    placeholder="https://example.com/path/to/model.safetensors"
                  />
                </div>
                <div>
                  <label className="ms-label">保存文件名（可自动识别）</label>
                  <input
                    className="ms-input ms-mono"
                    value={filename}
                    onChange={(e) => setFilename(e.target.value)}
                    placeholder="例如：my_lora.safetensors"
                  />
                </div>
              </div>
            ) : (
              <>
                <div className="ms-grid-2">
                  <div>
                    <label className="ms-label">
                      仓库 ID（owner/repo）
                    </label>
                    <div className="ms-row" style={{ gap: 6 }}>
                      <input
                        className="ms-input ms-mono"
                        required
                        style={{ flex: 1 }}
                        value={repo}
                        onChange={(e) => setRepo(e.target.value)}
                        placeholder={source === 'modelscope' ? '例如：AI-ModelScope/Flux.1-dev' : '例如：black-forest-labs/FLUX.1-dev'}
                      />
                      {isHfLike && (
                        <button
                          type="button"
                          className="ms-btn ms-btn-sm"
                          disabled={resolving || !repo.trim()}
                          onClick={() => void handleResolveRepo()}
                          title="自动读取仓库内模型文件列表"
                        >
                          <Search size={13} /> {resolving ? '解析中' : '列出文件'}
                        </button>
                      )}
                    </div>
                  </div>
                  <div>
                    <label className="ms-label">分支 / Revision（可选）</label>
                    <input
                      className="ms-input ms-mono"
                      value={revision}
                      onChange={(e) => setRevision(e.target.value)}
                      placeholder={source === 'modelscope' ? '默认 master' : '默认 main'}
                    />
                  </div>
                </div>

                {repoFiles.length > 0 && (
                  <div>
                    <label className="ms-label">快速选择仓库文件（已发现 {repoFiles.length} 个）</label>
                    <select
                      className="ms-select ms-mono"
                      value={filename}
                      onChange={(e) => {
                        const selected = repoFiles.find(f => f.filename === e.target.value);
                        setFilename(e.target.value);
                        if (selected?.sha256) setSha256(selected.sha256);
                        if (e.target.value) setTargetDir(inferTargetDir(e.target.value));
                      }}
                    >
                      <option value="">-- 选择文件或下方手动填写 --</option>
                      {repoFiles.map(f => (
                        <option key={f.filename} value={f.filename}>
                          {f.filename}{f.size ? ` (${formatBytes(f.size)})` : ''}
                        </option>
                      ))}
                    </select>
                  </div>
                )}

                <div>
                  <label className="ms-label">仓库内模型文件路径（filename）</label>
                  <input
                    className="ms-input ms-mono"
                    required
                    value={filename}
                    onChange={(e) => setFilename(e.target.value)}
                    placeholder="例如：flux1-dev-Q4_K_S.gguf 或 subfolder/lora.safetensors"
                  />
                </div>
              </>
            )}

            <div className="ms-grid-2">
              <div>
                <label className="ms-label">目标目录（自动软链到 ComfyUI models）</label>
                <select
                  className="ms-select"
                  value={targetDir}
                  onChange={(e) => setTargetDir(e.target.value)}
                >
                  {TARGET_DIRS.map(d => (
                    <option key={d.id} value={d.id}>{d.label}</option>
                  ))}
                </select>
              </div>
              <div>
                <label className="ms-label">SHA-256 校验（可选，留空自动计算）</label>
                <input
                  className="ms-input ms-mono"
                  value={sha256}
                  onChange={(e) => setSha256(e.target.value)}
                  placeholder="64 位十六进制摘要（可选）"
                />
              </div>
            </div>

            {projects.length > 0 && (
              <label className="ms-label">
                下载用量归属
                <select className="ms-select" value={selectedProject} onChange={e => setProject(e.target.value)}>
                  <option value="">共享下载</option>
                  {projects.map(item => <option key={item.name} value={item.name}>{item.name}</option>)}
                </select>
              </label>
            )}

            <details>
              <summary className="ms-hint" style={{ cursor: 'pointer' }}>高级选项：私有仓库访问令牌（Token，仅当次下载内存使用，不落盘）</summary>
              <div style={{ marginTop: 8 }}>
                <input
                  type="password"
                  className="ms-input ms-mono"
                  autoComplete="new-password"
                  value={token}
                  onChange={(e) => setToken(e.target.value)}
                  placeholder="HF_TOKEN / ModelScope Token（可选）"
                />
              </div>
            </details>

            <div>
              <label className="ms-label">下载并发连接</label>
              <select className="ms-select" value={connections} onChange={e => setConnections(Number(e.target.value))}>
                <option value={1}>1 路（兼容模式）</option>
                <option value={4}>4 路</option>
                <option value={8}>8 路（大文件加速）</option>
                <option value={16}>16 路（高速出口）</option>
                <option value={32}>32 路（AMD 实测加速）</option>
                <option value={64}>64 路（高并发）</option>
                <option value={128}>128 路（默认）</option>
              </select>
              <p className="ms-hint">大文件自动分段加速；支持续传的来源可在取消后用相同参数重新下发继续下载。</p>
            </div>

            <div className="ms-row" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
              <span className="ms-hint">任务将在目标节点后台异步下载，关闭此弹窗不会中断下载。</span>
              <button type="submit" className="ms-btn ms-btn-primary" disabled={submitting}>
                <Download size={14} /> {submitting ? '正在下发…' : '开始后台下载'}
              </button>
            </div>
          </form>

          {/* Background download tasks list */}
          <div className="ms-stack" style={{ gap: 8, paddingTop: 10, borderTop: '1px solid var(--ms-border)' }}>
            <div className="ms-row" style={{ justifyContent: 'space-between' }}>
              <strong style={{ fontSize: '0.9rem' }}>该节点下载队列（{tasks.length}）</strong>
              <button type="button" className="ms-btn ms-btn-ghost ms-btn-sm" disabled={loadingTasks} onClick={() => void loadTasks(false)}>
                <RefreshCw size={12} className={loadingTasks ? 'ms-spin' : ''} /> 刷新进度
              </button>
            </div>

            {tasks.length === 0 ? (
              <p className="ms-hint" style={{ margin: 0 }}>暂无下载记录。</p>
            ) : (
              tasks.map(task => {
                const active = task.status === 'queued' || task.status === 'downloading';
                const pctVal = Number.isFinite(Number(task.percent)) ? Number(task.percent) : 0;
                return (
                  <div key={task.id} className="ms-dl-task-row">
                    <div className="ms-dl-task-head">
                      <div style={{ minWidth: 0 }}>
                        <strong className="ms-mono" style={{ fontSize: '0.84rem', overflowWrap: 'anywhere' }}>
                          {task.basename || task.filename}
                        </strong>
                        <div className="ms-hint ms-mono" style={{ fontSize: '0.75rem' }}>
                          {task.source}{task.repo ? ` · ${task.repo}` : ''} → {task.target || task.target_dir}
                        </div>
                      </div>
                      <div className="ms-row" style={{ gap: 6 }}>
                        <span className={`ms-tag ${task.status === 'done' ? 'good' : task.status === 'failed' ? 'bad' : active ? 'accent' : ''}`}>
                          {task.status === 'done' && <CheckCircle2 size={11} />}
                          {task.status === 'failed' && <AlertCircle size={11} />}
                          {active && <Loader2 size={11} className="ms-spin" />}
                          {active && task.phase === 'verifying' ? '校验中' : ({ queued: '排队中', downloading: '下载中', done: '已完成', failed: '失败', cancelled: '已取消' }[task.status] || task.status)}
                        </span>
                        {active && (
                          <button type="button" className="ms-btn ms-btn-danger ms-btn-sm" onClick={() => void handleCancelTask(task.id)}>
                            <Square size={11} /> 取消
                          </button>
                        )}
                      </div>
                    </div>

                    {(active || task.status === 'done') && (
                      <div className="ms-probe-bar">
                        <div
                          className={`ms-probe-bar-fill ${task.status === 'done' ? 'good' : 'warn'}`}
                          style={{ width: `${Math.max(active ? 5 : 0, Math.min(100, pctVal))}%` }}
                        />
                      </div>
                    )}

                    <div className="ms-row ms-mono" style={{ justifyContent: 'space-between', fontSize: '0.75rem', color: 'var(--ms-ink-2)' }}>
                      <span>
                        {formatBytes(task.downloaded_bytes)}
                        {task.total_bytes ? ` / ${formatBytes(task.total_bytes)} (${pctVal.toFixed(1)}%)` : ''}
                      </span>
                      <span>{active ? formatSpeed(task.speed_bps) : task.sha256 ? `SHA256: ${task.sha256.slice(0, 12)}…` : ''}</span>
                    </div>

                    {task.connections > 0 && (
                      <div className="ms-hint" style={{ fontSize: '0.75rem' }}>
                        {task.connections} 路连接
                        {task.download_host ? ` · ${task.download_host}` : ''}
                        {active && task.eta_seconds != null ? ` · 剩余${formatEta(task.eta_seconds)}` : ''}
                        {task.resumed_bytes > 0 ? ` · 已续传 ${formatBytes(task.resumed_bytes)}` : ''}
                        {task.retries > 0 ? ` · 重试 ${task.retries} 次` : ''}
                      </div>
                    )}

                    {task.error && <div className="ms-alert bad" style={{ padding: '6px 9px', fontSize: '0.78rem' }}>{task.error}</div>}
                  </div>
                );
              })
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
