import React from 'react';
import { createRoot } from 'react-dom/client';
import './styles/app.css';
import './styles/workspace.css';
import './styles/settings.css';
import App from './App.jsx';

const container = document.getElementById('root');
async function mount() {
  if (import.meta.env.VITE_DEMO_MODE === '1') {
    const { installDemoMock } = await import('./demoMock.js');
    await installDemoMock();
    document.documentElement.classList.add('ms-demo-mode');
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
