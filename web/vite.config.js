import path from 'node:path';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

const root = path.dirname(fileURLToPath(import.meta.url));

// The offline preview uses the same classic script and relative wallpaper URLs as the panel.
const demoAppearance = {
  name: 'koma-demo-appearance',
  apply: 'build',
  generateBundle() {
    for (const fileName of ['studio.js', 'studio.css', 'wallpapers/anime.webp', 'wallpapers/mist.svg', 'wallpapers/dusk.svg']) {
      this.emitFile({ type: 'asset', fileName, source: readFileSync(path.resolve(root, '../panel', fileName)) });
    }
  },
  transformIndexHtml() {
    return [
      { tag: 'link', attrs: { rel: 'stylesheet', href: './studio.css' }, injectTo: 'head-prepend' },
      { tag: 'script', attrs: { src: './studio.js' }, injectTo: 'head' },
    ];
  },
};

export default defineConfig(({mode}) => {
 const demo = mode === 'demo' || process.env.VITE_DEMO_MODE === '1';
 return {
  plugins: [react(), demo && demoAppearance],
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
