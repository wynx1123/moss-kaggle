import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

const root = path.dirname(fileURLToPath(import.meta.url));

export default defineConfig(({mode}) => {
 const demo = mode === 'demo' || process.env.VITE_DEMO_MODE === '1';
 return {
  plugins: [react()],
  define: { 'import.meta.env.VITE_DEMO_MODE': JSON.stringify(demo ? '1' : '0') },
  base: './',
  build: {
    outDir: path.resolve(root, demo ? 'demo-dist' : '../panel'),
    emptyOutDir: false,
    cssCodeSplit: false,
    sourcemap: false,
    assetsDir: '',
    rollupOptions: {
      input: path.resolve(root, demo ? 'index.html' : 'src/main.jsx'),
      output: {
        format: 'es',
        entryFileNames: 'studio-app.js',
        chunkFileNames: 'studio-chunk-[name].js',
        assetFileNames: (assetInfo) => {
          if (assetInfo.name && assetInfo.name.endsWith('.css')) return 'studio-app.css';
          return 'studio-asset-[name][extname]';
        },
        manualChunks: undefined,
      },
    },
  },
  server: {
    port: 5173,
    proxy: {
      '/api': 'http://127.0.0.1:8765',
      '/files': 'http://127.0.0.1:8765',
      '/wallpapers': 'http://127.0.0.1:8765',
    },
  },
};
});
