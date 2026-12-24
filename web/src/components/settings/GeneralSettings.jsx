import React, { useEffect, useState } from 'react';
import {
  Activity, ArrowUpRight, ChevronRight, Cloud, CloudDownload, CloudUpload, Eye, EyeOff, FileCode2,
  GalleryHorizontalEnd, Grid2X2, Grid3X3, KeyRound, ListOrdered, LogOut, Monitor, Moon, Palette, ShieldCheck, Sun, Wallpaper,
} from 'lucide-react';
import { StudioApi } from '../../api.js';
import QueueConcurrency from '../QueueConcurrency.jsx';

const themeChoices = [['light', '浅色', Sun], ['dark', '深色', Moon], ['auto', '跟随系统', Monitor]];
const galleryChoices = [['standard', '标准', Grid2X2], ['compact', '紧凑', Grid3X3]];

function Choices({ label, options, value, onChange }) {
  return (
    <div className="ms-seg" role="group" aria-label={label}>
      {options.map(([key, name, Icon]) => (
        <button type="button" className={`ms-seg-btn${key === value ? ' active' : ''}`} key={key}
          aria-pressed={key === value} onClick={() => onChange(key)}><Icon size={14} />{name}</button>
      ))}
    </div>
  );
}

function Row({ icon: Icon, label, detail, children }) {
  return (
    <div className="ms-setting-row">
      <div className="ms-setting-name"><Icon size={18} /><div>{label}{detail && <small>{detail}</small>}</div></div>
      {children}
    </div>
  );
}

export default function GeneralSettings({
  deployment, cloudConfig, onOpenCloudConfig, durable, concurrency, maxConcurrency,
  onChangeConcurrency, onToast, onNavigate,
}) {
  const appearance = window.KomaAppearance;
  const [preferences, setPreferences] = useState(() => appearance?.preferences?.());
  const [busy, setBusy] = useState(false);
  const [pwOpen, setPwOpen] = useState(false);
  const [pwBusy, setPwBusy] = useState(false);
  const [pwShow, setPwShow] = useState(false);
  const [pwError, setPwError] = useState('');
  const [pwStatus, setPwStatus] = useState(null);
  const [pwForm, setPwForm] = useState({ current: '', next: '', confirm: '' });
  const demo = deployment === 'demo';
  const cloudflare = deployment === 'cloudflare';

  useEffect(() => {
    const sync = () => setPreferences(appearance?.preferences?.());
    window.addEventListener('koma:appearance', sync);
    return () => window.removeEventListener('koma:appearance', sync);
  }, [appearance]);

  useEffect(() => {
    if (demo) return undefined;
    let active = true;
    StudioApi.getPanelPasswordStatus()
      .then(data => { if (active && data?.ok) setPwStatus(data); })
      .catch(() => {});
    return () => { active = false; };
  }, [demo]);

  async function submitPassword(event) {
    event.preventDefault();
    setPwError('');
    if (!pwForm.current) {
      setPwError('请输入当前密码');
      return;
    }
    if (pwForm.next.length < 8 || pwForm.next.length > 128 || !pwForm.next.trim()) {
      setPwError('新密码长度需在 8–128 个字符之间且不能全为空格');
      return;
    }
    if (pwForm.next !== pwForm.confirm) {
      setPwError('两次输入的新密码不一致');
      return;
    }
    if (pwForm.next === pwForm.current) {
      setPwError('新密码不能与当前密码相同');
      return;
    }
    setPwBusy(true);
    try {
      const result = await StudioApi.changePanelPassword({
        current_password: pwForm.current,
        new_password: pwForm.next,
        confirm_password: pwForm.confirm,
      });
      setPwStatus(prev => ({ ...(prev || {}), overridden: true, updated_at: result?.updated_at ?? prev?.updated_at ?? null }));
      setPwForm({ current: '', next: '', confirm: '' });
      setPwOpen(false);
      setPwShow(false);
      onToast(result?.message || '面板密码已更新，其他设备会话已失效', 'good');
    } catch (failure) {
      const message = failure?.message || '修改密码失败';
      setPwError(message);
      onToast(message, 'bad');
    } finally {
      setPwBusy(false);
    }
  }

  function update(values) {
    if (appearance.updatePreferences(values)) return true;
    onToast('本地存储不可用，调整仅本次生效', 'bad');
    return false;
  }

  async function syncCloud(upload) {
    setBusy(true);
    try {
      const response = await StudioApi.getPreferences();
      const settings = response?.settings;
      if (response?.ok === false || !settings || typeof settings !== 'object' || Array.isArray(settings)) {
        throw new Error(response?.message || response?.detail || '读取云端显示偏好失败');
      }
      if (upload) {
        const result = await StudioApi.savePreferences({ ...settings, ...appearance.preferences() });
        if (result?.ok !== true) throw new Error(result?.message || result?.detail || '保存云端显示偏好失败');
        onToast('显示偏好已保存到 Cloudflare', 'good');
      } else if (!Object.keys(settings).length) {
        onToast('云端尚未保存显示偏好');
      } else if (update(settings)) {
        onToast('已应用云端显示偏好', 'good');
      }
    } catch (failure) { onToast(failure.message, 'bad'); }
    finally { setBusy(false); }
  }

  return (
    <div className="ms-general">
      <section>
        <h2>外观与图库</h2>
        {preferences && (
          <Row icon={Palette} label="界面主题">
            <Choices label="界面主题" options={themeChoices} value={preferences.theme} onChange={theme => update({ theme })} />
          </Row>
        )}
        {appearance?.open && (
          <Row icon={Wallpaper} label="主题壁纸">
            <button type="button" className="ms-btn" onClick={() => appearance.open()}>壁纸与透明度<ChevronRight size={14} /></button>
          </Row>
        )}
        {preferences && (
          <Row icon={GalleryHorizontalEnd} label="图库密度">
            <Choices label="图库密度" options={galleryChoices} value={preferences.gallery_view} onChange={gallery_view => update({ gallery_view })} />
          </Row>
        )}
        {cloudflare && preferences && (
          <Row icon={Cloud} label="云端显示偏好" detail="自定义图片仅保存在本机">
            <div className="ms-row">
              <button type="button" className="ms-btn" disabled={busy} onClick={() => syncCloud(false)}><CloudDownload size={15} />从云端读取</button>
              <button type="button" className="ms-btn" disabled={busy} onClick={() => syncCloud(true)}><CloudUpload size={15} />保存到云端</button>
            </div>
          </Row>
        )}
      </section>
      <section>
        <h2>生成与存储</h2>
        <Row icon={ListOrdered} label="任务队列" detail={durable && maxConcurrency < 2 ? '当前引擎支持单路，双端口可用时生效' : ''}>
          {durable ? <QueueConcurrency concurrency={concurrency} maxConcurrency={maxConcurrency} onChange={onChangeConcurrency} /> : <span>浏览器队列</span>}
        </Row>
        <Row icon={Cloud} label="云端图库" detail={cloudConfig?.enabled ? '已启用' : '未启用'}>
          <button type="button" className="ms-btn" onClick={onOpenCloudConfig}>同步设置<ChevronRight size={14} /></button>
        </Row>
      </section>
      <div className="ms-mobile-tools">
        <button type="button" className="ms-btn" onClick={() => onNavigate('templates')}><FileCode2 size={16} />模板库</button>
        <button type="button" className="ms-btn" onClick={() => onNavigate('probe')}><Activity size={16} />负载探针</button>
      </div>
      {!demo && (
        <section>
          <h2>账户与安全</h2>
          <Row
            icon={KeyRound}
            label="面板登录密码"
            detail={pwStatus?.overridden
              ? '已启用网页自定义密码；修改后其他设备会话将立即失效'
              : '修改控制台网页登录密码；修改后其他设备会话将立即失效'}
          >
            <button
              type="button"
              className="ms-btn"
              onClick={() => { setPwOpen(open => !open); setPwError(''); }}
            >
              {pwOpen ? '收起' : '修改密码'}
            </button>
          </Row>
          {pwOpen && (
            <form className="ms-password-form" onSubmit={submitPassword}>
              <div className="ms-grid-2">
                <label>
                  当前密码
                  <input
                    type={pwShow ? 'text' : 'password'}
                    className="ms-input"
                    autoComplete="current-password"
                    value={pwForm.current}
                    onChange={e => setPwForm(f => ({ ...f, current: e.target.value }))}
                    placeholder="输入当前登录密码"
                    required
                  />
                </label>
                <label>
                  新密码（8–128 位）
                  <input
                    type={pwShow ? 'text' : 'password'}
                    className="ms-input"
                    autoComplete="new-password"
                    minLength={8}
                    maxLength={128}
                    value={pwForm.next}
                    onChange={e => setPwForm(f => ({ ...f, next: e.target.value }))}
                    placeholder="输入新密码"
                    required
                  />
                </label>
                <label>
                  确认新密码
                  <input
                    type={pwShow ? 'text' : 'password'}
                    className="ms-input"
                    autoComplete="new-password"
                    minLength={8}
                    maxLength={128}
                    value={pwForm.confirm}
                    onChange={e => setPwForm(f => ({ ...f, confirm: e.target.value }))}
                    placeholder="再次输入新密码"
                    required
                  />
                </label>
              </div>
              {pwError && <p className="ms-password-error" role="alert">{pwError}</p>}
              <div className="ms-row ms-password-actions">
                <button type="button" className="ms-btn" onClick={() => setPwShow(v => !v)}>
                  {pwShow ? <EyeOff size={15} /> : <Eye size={15} />}{pwShow ? '隐藏密码' : '显示密码'}
                </button>
                <button
                  type="button"
                  className="ms-btn"
                  disabled={pwBusy}
                  onClick={() => { setPwOpen(false); setPwError(''); setPwShow(false); setPwForm({ current: '', next: '', confirm: '' }); }}
                >
                  取消
                </button>
                <button type="submit" className="ms-btn ms-btn-primary" disabled={pwBusy}>
                  {pwBusy ? '保存中…' : '保存新密码'}
                </button>
              </div>
            </form>
          )}
        </section>
      )}
      {!demo && (
        <div className="ms-settings-links">
          <a href="admin"><ShieldCheck size={16} />管理控制台<ArrowUpRight size={13} /></a>
          {cloudflare && <a href="cloudflare"><Activity size={16} />连接状态<ArrowUpRight size={13} /></a>}
          <a href="logout"><LogOut size={16} />退出登录</a>
        </div>
      )}
    </div>
  );
}
