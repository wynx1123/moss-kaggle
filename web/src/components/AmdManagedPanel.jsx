import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Check, Copy, Cpu, ExternalLink, Image, KeyRound, LogIn, LogOut, MessageSquare,
  Power, RefreshCw, Server, Terminal, Trash2, Upload, XCircle,
} from 'lucide-react';
import { StudioApi } from '../api.js';
import { llmTemplates } from '../notebookChannels.js';

const deployPhases = {
  idle: '就绪',
  checking: '检查授权与密钥',
  creating: '申请 GPU 实例中',
  deploying: 'SSH 自动部署中',
  connecting: '自动接入节点中',
  ready: '已自动接入',
  error: '部署失败',
};

export default function AmdManagedPanel({ onToast, onDeployed }) {
  const [state, setState] = useState(null);
  const [catalog, setCatalog] = useState(null);
  const [loading, setLoading] = useState(true);
  const [acting, setActing] = useState(false);
  const [copiedPubCmd, setCopiedPubCmd] = useState(false);
  const [error, setError] = useState('');
  const [form, setForm] = useState({
    site: 'china',
    mode: 'ondemand',
    llm_preset: 'qwen4-amd-verified',
    env: '',
    pod_type: '',
    resource_template: '',
    use_pvc: true,
  });
  const formInitialized = useRef(false);
  const prevDeployPhase = useRef('idle');
  const sshKeyFileRef = useRef(null);

  const amdPresets = useMemo(
    () => llmTemplates.filter(tpl => !tpl.platforms?.length || tpl.platforms.some(p => p.startsWith('amd:'))),
    [],
  );

  const loadStatus = async (refresh = false) => {
    try {
      const data = await StudioApi.getAmdManagedStatus(refresh);
      setState(data);
      if (data?.config && !formInitialized.current) {
        formInitialized.current = true;
        setForm(prev => ({
          ...prev,
          site: data.config.site || 'china',
          mode: data.config.mode || 'ondemand',
          llm_preset: data.config.llm_preset || prev.llm_preset,
          env: data.config.env || '',
          pod_type: data.config.pod_type || '',
          resource_template: data.config.resource_template || '',
          use_pvc: data.config.use_pvc !== false,
        }));
      }
      const nextPhase = data?.deploy?.phase || 'idle';
      if (prevDeployPhase.current !== 'ready' && nextPhase === 'ready') {
        onToast?.('AMD 托管实例已就绪并自动接入工作台！', 'good');
        onDeployed?.();
      }
      prevDeployPhase.current = nextPhase;
      return data;
    } catch (err) {
      setError(err.message || '读取 AMD 托管状态失败');
      return null;
    } finally {
      setLoading(false);
    }
  };

  const loadCatalog = async (refresh = false) => {
    try {
      const data = await StudioApi.getAmdManagedCatalog(refresh);
      setCatalog(data);
    } catch {
      /* Catalog requires authenticated rcc session; silently ignore when unauthenticated. */
    }
  };

  useEffect(() => {
    void loadStatus(false);
  }, []);

  useEffect(() => {
    if (state?.authenticated && !catalog) {
      void loadCatalog(false);
    }
  }, [state?.authenticated, catalog]);

  const pollingActive = Boolean(state?.login_flow?.active || state?.deploy?.active);
  useEffect(() => {
    if (!pollingActive) return undefined;
    const timer = setInterval(() => { void loadStatus(true); }, 2500);
    return () => clearInterval(timer);
  }, [pollingActive]);

  const runAction = async (task) => {
    setActing(true);
    setError('');
    try {
      await task();
    } catch (err) {
      setError(err.message || '操作失败');
      onToast?.(err.message || '操作失败', 'bad');
    } finally {
      setActing(false);
    }
  };

  const handleLogin = () => runAction(async () => {
    const res = await StudioApi.startAmdManagedLogin(form.site);
    const url = res?.login_flow?.url;
    if (url) {
      window.open(url, '_blank', 'noopener,noreferrer');
      onToast?.('已打开 AMD 浏览器授权页，点击批准后将自动完成绑定', 'good');
    } else {
      onToast?.('正在生成 AMD 授权链接，请稍候…', 'good');
    }
    await loadStatus(true);
  });

  const handleLogout = () => runAction(async () => {
    if (!window.confirm('确认退出当前 AMD CLI 授权？（不会销毁运行中的云端实例）')) return;
    await StudioApi.logoutAmdManaged();
    setCatalog(null);
    onToast?.('已退出 AMD 账号授权', 'good');
    await loadStatus(true);
  });

  const handleRegisterKey = () => runAction(async () => {
    await StudioApi.registerAmdManagedSshKey();
    onToast?.('SSH 公钥已生成并注册到 AMD Radeon Cloud（对新开机实例生效）', 'good');
    await loadStatus(true);
  });

  const handleDeploy = () => runAction(async () => {
    const res = await StudioApi.deployAmdManaged(form);
    onToast?.(res?.msg || '已开始 AMD 自动托管部署', 'good');
    await loadStatus(true);
  });

  const handleCancelDeploy = () => runAction(async () => {
    await StudioApi.cancelAmdManagedDeploy();
    onToast?.('已请求取消本次部署', 'good');
    await loadStatus(true);
  });

  const handleDestroy = () => runAction(async () => {
    if (!window.confirm('确认销毁当前 AMD Radeon Cloud GPU 实例并停止积分计费？（持久化 /workspace 中的模型将保留）')) return;
    const res = await StudioApi.destroyAmdManaged();
    onToast?.(res?.msg || '已销毁 AMD GPU 实例', 'good');
    await loadStatus(true);
    onDeployed?.();
  });

  const authed = Boolean(state?.authenticated);
  const inst = state?.instance;
  const deploy = state?.deploy || {};
  const loginFlow = state?.login_flow || {};
  const credits = state?.credits;

  const statusDot = deploy.active
    ? 'booting'
    : deploy.phase === 'error'
      ? 'error'
      : inst?.ready
        ? 'ready'
        : authed
          ? 'off'
          : 'checking';

  const statusText = deploy.active
    ? (deployPhases[deploy.phase] || deploy.phase)
    : inst?.ready
      ? (inst.ssh_ready ? '实例运行中 · SSH 就绪' : '实例运行中 · 未开启 SSH')
      : inst?.exists
        ? `实例状态：${inst.status || '准备中'}`
        : authed
          ? '已授权 · 待开机'
          : state?.rcc_installed === false
            ? '未安装 rcc CLI'
            : '待授权 AMD 账号';

  return (
    <section className="ms-channel-runtime" aria-label="AMD 自动托管">
      <div className="ms-channel-actions">
        <div className="ms-row ms-channel-phase">
          <h3><Cpu size={17} /> AMD Radeon Cloud 自动托管</h3>
          <span role="status"><span className={`ms-dot ${statusDot}`} />{loading ? '检查中…' : statusText}</span>
        </div>
        <div className="ms-row" style={{ flexWrap: 'wrap', gap: 8 }}>
          {!authed ? (
            <button
              type="button"
              className="ms-btn ms-btn-primary"
              disabled={acting || loading || state?.rcc_installed === false}
              onClick={() => void handleLogin()}
            >
              <LogIn size={15} /> {loginFlow.active ? '等待浏览器批准…' : '一键授权 AMD 账号'}
            </button>
          ) : (
            <>
              {!deploy.active ? (
                <button
                  type="button"
                  className="ms-btn ms-btn-primary"
                  disabled={acting || Boolean(inst?.ready && !inst?.ssh_ready)}
                  title={inst?.ready && !inst?.ssh_ready ? '当前运行中的实例未绑定 SSH 公钥，需先销毁后新建实例' : '自动创建/连接 AMD GPU 实例、通过 SSH 同步代码并接入工作台'}
                  onClick={() => void handleDeploy()}
                >
                  <Power size={15} /> {inst?.ready && inst?.ssh_ready ? 'SSH 同步并重启服务' : '一键开机并部署'}
                </button>
              ) : (
                <button type="button" className="ms-btn" disabled={acting} onClick={() => void handleCancelDeploy()}>
                  <XCircle size={15} /> 取消部署
                </button>
              )}
              {inst?.exists && (
                <button type="button" className="ms-btn ms-btn-danger" disabled={acting} onClick={() => void handleDestroy()}>
                  <Trash2 size={15} /> 销毁实例释放算力
                </button>
              )}
            </>
          )}
          <button type="button" className="ms-btn" disabled={acting} onClick={() => void runAction(() => loadStatus(true))}>
            <RefreshCw size={14} /> 刷新
          </button>
        </div>
      </div>

      {state?.rcc_installed === false && (
        <div role="alert" className="ms-channel-actions ms-channel-warning">
          <span>本机尚未安装 AMD 官方 CLI（<code>amd-oneclick-sdk</code>），点击右侧按钮可自动安装。</span>
          <button
            type="button"
            className="ms-btn ms-btn-primary ms-btn-sm"
            disabled={acting}
            onClick={() => void runAction(async () => {
              const next = await StudioApi.installAmdCli();
              setState(next);
              onToast?.('AMD rcc CLI 安装完成，可以直接授权登录', 'good');
            })}
          >
            {acting ? '正在安装 rcc CLI…' : '一键自动安装 rcc CLI'}
          </button>
        </div>
      )}

      {error && <div role="alert" className="ms-channel-error">{error}</div>}
      {state?.error && !error && <div role="alert" className="ms-channel-error">{state.error}</div>}

      {loginFlow.active && loginFlow.url && (
        <div className="ms-channel-actions ms-channel-warning">
          <span>请在浏览器中批准 AMD Radeon Cloud 设备授权（有效期 5 分钟），批准后本页会自动刷新并注册 SSH 公钥。</span>
          <a className="ms-btn ms-btn-primary" href={loginFlow.url} target="_blank" rel="noreferrer">
            打开 AMD 授权页面 <ExternalLink size={12} />
          </a>
        </div>
      )}

      {authed && (
        <div className="ms-channel-metrics ms-mono">
          {state.account?.email && <span>账号 {state.account.email}</span>}
          {credits && (
            <span>
              算力积分 {credits.unlimited_credits ? '无限制' : `${credits.credits} 积分`}
            </span>
          )}
          {inst?.instance_id && <span>实例 {inst.instance_id}</span>}
          {inst?.ssh_ready && <span>SSH {inst.ssh_host}:{inst.ssh_port}</span>}
          <span>{state.ssh_key_ready ? 'SSH 密钥已就绪' : '待生成 SSH 密钥'}</span>
          <button type="button" className="ms-btn ms-btn-sm" disabled={acting} onClick={() => void handleRegisterKey()}>
            <KeyRound size={12} /> 注册/同步 SSH 公钥
          </button>
          <input
            ref={sshKeyFileRef}
            type="file"
            hidden
            onChange={async (event) => {
              const file = event.target.files?.[0];
              event.target.value = '';
              if (!file) return;
              await runAction(async () => {
                const text = await file.text();
                await StudioApi.importAmdManagedSshKey(text);
                await loadStatus(true);
                onToast?.('已导入已有 SSH 私钥，现在可直接 SSH 连接已开机的 AMD 实例（无需重新排队）', 'good');
              });
            }}
          />
          <button
            type="button"
            className="ms-btn ms-btn-sm"
            disabled={acting}
            title="如果你已用其他电脑或旧目录排好队开机，直接导入对应的 amd_ed25519 / id_ed25519 私钥即可免重排连上"
            onClick={() => sshKeyFileRef.current?.click()}
          >
            <Upload size={12} /> 导入已有 SSH 私钥
          </button>
          {state.ssh_public_key && (
            <button
              type="button"
              className="ms-btn ms-btn-sm"
              title="如果实例是在 AMD 网页端先排队开好的，复制此命令到实例网页终端执行一次，即可免销毁直接 SSH 接管"
              onClick={async () => {
                const escaped = state.ssh_public_key.replace(/'/g, "'\\''");
                const cmd = `mkdir -p ~/.ssh && chmod 700 ~/.ssh && grep -qxF '${escaped}' ~/.ssh/authorized_keys 2>/dev/null || echo '${escaped}' >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys && echo 'SSH_KEY_READY'`;
                try {
                  await navigator.clipboard.writeText(cmd);
                  setCopiedPubCmd(true);
                  onToast?.('已复制「公钥注入命令」：在已开机 AMD 实例的网页终端粘贴回车，即可免重排队直接 SSH 部署', 'good');
                  setTimeout(() => setCopiedPubCmd(false), 2500);
                } catch {
                  onToast?.('复制失败，请检查浏览器剪贴板权限', 'bad');
                }
              }}
            >
              {copiedPubCmd ? <><Check size={12} /> 已复制注入命令</> : <><Copy size={12} /> 复制公钥注入命令（免重排队）</>}
            </button>
          )}
          <button type="button" className="ms-btn ms-btn-sm ms-btn-ghost" disabled={acting} onClick={() => void handleLogout()}>
            <LogOut size={12} /> 退出授权
          </button>
        </div>
      )}

      {authed && inst?.ready && !inst?.ssh_ready && (
        <p className="ms-alert warn" style={{ margin: 0 }}>
          当前运行中的实例（<code>{inst.instance_id}</code>）是在绑定 SSH 公钥前创建的，未开启 SSH，因此可继续通过下方「已接入节点」正常使用；如需使用一键 SSH 自动部署，请在用完当前实例后点击「销毁实例释放算力」，再点「一键开机并部署」即可（持久化 <code>/workspace</code> 模型会保留）。
        </p>
      )}

      {authed && (
        <>
          <div className="ms-task-select" role="group" aria-label="AMD 自动部署任务">
            <button
              type="button"
              aria-pressed={form.mode === 'ondemand'}
              disabled={deploy.active}
              onClick={() => setForm(prev => ({ ...prev, mode: 'ondemand' }))}
            >
              <Server size={15} />
              <strong>快速接入（不预下模型 · 推荐）</strong>
              <span>秒连探针与网关 · 稍后在模板库自由选生图/千问</span>
            </button>
            <button
              type="button"
              aria-pressed={form.mode === 'chat'}
              disabled={deploy.active}
              onClick={() => setForm(prev => ({ ...prev, mode: 'chat' }))}
            >
              <MessageSquare size={15} />
              <strong>预装对话模型（LLM）</strong>
              <span>自动下载千问并开 --jinja 工具调用</span>
            </button>
            <button
              type="button"
              aria-pressed={form.mode === 'image'}
              disabled={deploy.active}
              onClick={() => setForm(prev => ({ ...prev, mode: 'image' }))}
            >
              <Image size={15} />
              <strong>MOSS 生图</strong>
              <span>ROCm GPU · HF-Mirror 加速下载</span>
            </button>
          </div>

          {form.mode === 'chat' && (
            <label className="ms-launch-line">
              预设对话模型
              <select
                className="ms-select"
                value={form.llm_preset}
                disabled={deploy.active}
                onChange={e => setForm(prev => ({ ...prev, llm_preset: e.target.value }))}
              >
                {amdPresets.map(tpl => (
                  <option key={tpl.id} value={tpl.id}>
                    {tpl.title} · {tpl.recommended_vram_gb || 48} GB 显存
                  </option>
                ))}
              </select>
            </label>
          )}

          <details className="ms-fold">
            <summary><Server size={14} /> 实例规格与持久化配置（默认自动选择最优 GPU）</summary>
            <div className="ms-media-fields" style={{ marginTop: 10 }}>
              <label>
                站点
                <select className="ms-select" value={form.site} disabled={deploy.active}
                  onChange={e => setForm(prev => ({ ...prev, site: e.target.value }))}>
                  <option value="china">中国站（developer.amd.com.cn）</option>
                  <option value="global">Global 国际站</option>
                </select>
              </label>
              <label>
                环境镜像（留空自动选择）
                <select className="ms-select" value={form.env} disabled={deploy.active}
                  onChange={e => setForm(prev => ({ ...prev, env: e.target.value }))}>
                  <option value="">自动选择（PyTorch / Base ROCm）</option>
                  {(catalog?.environments || []).map(item => (
                    <option key={item.id} value={item.id}>{item.name}</option>
                  ))}
                </select>
              </label>
              <label>
                资源池（留空自动选择）
                <select className="ms-select" value={form.pod_type} disabled={deploy.active}
                  onChange={e => setForm(prev => ({ ...prev, pod_type: e.target.value }))}>
                  <option value="">自动选择</option>
                  {(catalog?.resource_pools || []).map(item => (
                    <option key={item.id} value={item.id}>{item.name}</option>
                  ))}
                </select>
              </label>
              <label>
                规格模板（留空自动选择）
                <select className="ms-select" value={form.resource_template} disabled={deploy.active}
                  onChange={e => setForm(prev => ({ ...prev, resource_template: e.target.value }))}>
                  <option value="">自动选择</option>
                  {(catalog?.resource_templates || []).map(item => (
                    <option key={item.id} value={item.id}>{item.name}</option>
                  ))}
                </select>
              </label>
            </div>
            <label className="ms-channel-check" style={{ marginTop: 8 }}>
              <input
                type="checkbox"
                checked={form.use_pvc}
                disabled={deploy.active}
                onChange={e => setForm(prev => ({ ...prev, use_pvc: e.target.checked }))}
              />
              <span>启用持久化工作区（<code>--use-pvc</code>，销毁后保留 <code>/workspace</code> 中已下载的模型）</span>
            </label>
          </details>
        </>
      )}

      {(deploy.active || deploy.detail || (deploy.logs && deploy.logs.length > 0)) && (
        <div className="ms-amd-managed-log">
          <div className="ms-row" style={{ justifyContent: 'space-between' }}>
            <strong><Terminal size={13} /> {deploy.detail || deployPhases[deploy.phase] || '部署状态'}</strong>
            {deploy.active && <span className="ms-hint">自动轮询进度中…</span>}
          </div>
          {deploy.error && <div className="ms-channel-error">{deploy.error}</div>}
          {deploy.logs?.length > 0 && (
            <pre className="ms-mono">{deploy.logs.slice(-12).map(row => row.msg).join('\n')}</pre>
          )}
        </div>
      )}
    </section>
  );
}
