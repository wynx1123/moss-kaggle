import React from 'react';
import { createRoot } from 'react-dom/client';
import App from './App.jsx';
import './styles/app.css';

const container = document.getElementById('root');
async function mount() {
  if (import.meta.env.VITE_DEMO_MODE === '1') {
    const { installDemoMock } = await import('./demoMock.js');
    await installDemoMock();
    document.documentElement.classList.add('ms-demo-mode');
    const banner = document.createElement('div');
    banner.className = 'ms-demo-banner';
    banner.textContent = '离线演示 · 操作仅保存于此浏览器，不申请 GPU 或发送通知';
    document.body.prepend(banner);
  }
  if (container) {
  createRoot(container).render(
    <React.StrictMode>
      <App />
    </React.StrictMode>,
  );
  }
}
void mount();
