import path from 'node:path';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

const root = path.dirname(fileURLToPath(import.meta.url));

// Keep the notices in the JS itself so a standalone copy (including a demo
// or a notebook release) doesn't depend on an extra file being served.
function licenseBanner({ moduleIds }) {
  const directories = new Set();
  for (const id of moduleIds) {
    const file = id.replace(/^\0/, '').replaceAll('\\', '/');
    const directory = file.match(/^.*\/node_modules\/(?:@[^/]+\/)?[^/]+(?=\/)/)?.[0];
    if (directory) directories.add(directory);
  }

  const notices = new Map();
  function addNotice(name, text) {
    const license = text.replaceAll('\r\n', '\n').trim();
    if (!license || license.includes('*/') || name.includes('*/')) throw new Error(`Cannot embed LICENSE for ${name}`);
    if (!notices.has(license)) notices.set(license, []);
    notices.get(license).push(name);
  }
  addNotice('Koma Studio original work. Third-party components retain their respective licenses.',
    readFileSync(path.resolve(root, '../LICENSE'), 'utf8'));
  for (const directory of [...directories].sort()) {
    const { name, version } = JSON.parse(readFileSync(path.join(directory, 'package.json'), 'utf8'));
    addNotice(`${name}@${version}`, readFileSync(path.join(directory, 'LICENSE'), 'utf8'));
  }
  // Vite removes unused metadata when it inlines the H3 template presets.
  const manifest = moduleIds.find(id => id.endsWith('/workflows/minimax-h3-t2v.manifest.json'));
  if (manifest) {
    const { derived_from } = JSON.parse(readFileSync(manifest, 'utf8'));
    addNotice(derived_from.workflow_repository, derived_from.workflow_license_text);
  }
  return [...notices].map(([license, packages]) =>
    `/*! ${packages.join(', ')}\n${license}\n*/`).join('\n');
}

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
        banner: licenseBanner,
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
