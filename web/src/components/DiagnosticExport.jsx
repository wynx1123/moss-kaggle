import React, { useRef, useState } from 'react';
import { Download, FileCheck2, ShieldCheck } from 'lucide-react';
import { buildDiagnostics } from '../diagnostics.js';
import '../styles/diagnostics.css';

function downloadReport(text) {
  const link = document.createElement('a');
  const url = URL.createObjectURL(new Blob([text], { type: 'application/json;charset=utf-8' }));
  try {
    link.href = url;
    link.download = 'koma-diagnostics.json';
    document.body.appendChild(link);
    link.click();
  } finally {
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}

export default function DiagnosticExport(props) {
  const dialog = useRef(null);
  const [preview, setPreview] = useState('');
  const [failed, setFailed] = useState(false);

  function open() {
    // Freeze the bytes on open so background polling cannot change the download.
    setPreview(JSON.stringify(buildDiagnostics(props), null, 2));
    setFailed(false);
    dialog.current.showModal();
  }

  function download() {
    try {
      downloadReport(preview);
      dialog.current.close();
    } catch {
      setFailed(true);
    }
  }

  return <>
    <button type="button" className="ms-btn ms-btn-sm" aria-haspopup="dialog" onClick={open}>
      <FileCheck2 size={13} /> 脱敏诊断
    </button>
    <dialog ref={dialog} className="ms-diagnostics" aria-labelledby="diagnostics-title"
      aria-describedby="diagnostics-note" onClose={() => setPreview('')}>
      <header className="ms-row">
        <ShieldCheck size={18} />
        <h2 id="diagnostics-title">脱敏诊断预览</h2>
      </header>
      <p id="diagnostics-note">报告仅在本机生成，不会自动上传。只包含前端版本、部署类型、运行阶段、错误码和探测耗时。</p>
      <pre className="ms-mono" tabIndex={0} aria-label="诊断报告 JSON">{preview}</pre>
      <p className="ms-hint">已排除账号、凭据、地址、路径、提示词、图片和日志。分享前请核对上方内容。</p>
      {failed && <p role="alert">浏览器无法下载文件，请复制上方内容。</p>}
      <footer className="ms-row">
        <button type="button" className="ms-btn" onClick={() => dialog.current.close()}>关闭</button>
        <button type="button" className="ms-btn ms-btn-primary" onClick={download}>
          <Download size={14} /> 下载 JSON
        </button>
      </footer>
    </dialog>
  </>;
}
