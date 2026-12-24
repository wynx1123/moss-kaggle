import { createHash } from 'node:crypto';
import { mkdir, readFile, readdir, rm, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const panel = path.resolve(root, '../panel');
const output = path.join(root, 'dist');
// Publish UI and the public prompt catalog. Private credentials and runtime source stay outside ASSETS.
const files = (await readdir(panel)).filter(name => /\.(html|css|js|webmanifest)$/.test(name)).sort();
for (const required of ['index.html', 'admin.html', 'login.html', 'studio.css', 'studio.js', 'studio-app.css', 'studio-app.js', 'progress.js', 'artist_library.js', 'workflow_install.js', 'power_controls.js', 'runtime_switch.js']) {
  if (!files.includes(required)) throw new Error(`Missing panel/${required}`);
}

const sources = new Map();
for (const name of files) sources.set(name, await readFile(path.join(panel, name)));
sources.set('prompt_catalog.json', await readFile(path.join(panel, 'prompt_catalog.json')));
// FastAPI exposes this file with a hyphen, while its source filename uses an underscore.
if (sources.has('prompt_library.js')) sources.set('prompt-library.js', sources.get('prompt_library.js'));
for (const name of (await readdir(path.join(panel, 'wallpapers'))).sort()) {
  if (/\.(svg|webp|png|jpe?g|avif)$/.test(name)) {
    sources.set(`wallpapers/${name}`, await readFile(path.join(panel, 'wallpapers', name)));
  }
}
for (const name of ['cloudflare.html', 'cloudflare.css', 'cloudflare.js', 'cloudflare-routes.js', 'setup.html', 'setup.js', 'setup.css']) {
  sources.set(name, await readFile(path.join(root, 'ui', name)));
}
const digest = createHash('sha256');
const manifestFiles = [];
for (const [name, bytes] of sources) {
  digest.update(name).update('\0').update(bytes);
}
const revision = digest.digest('hex').slice(0, 12);
// This path is fixed under cloudflare/, never supplied by the caller.
if (path.dirname(output) !== root || path.basename(output) !== 'dist') throw new Error('Unsafe build output directory');
await rm(output, { recursive: true, force: true });
await mkdir(output, { recursive: true });
for (const [name, bytes] of sources) {
  let content = bytes;
  if (name.endsWith('.html')) {
    let html = bytes.toString('utf8');
    // Fail instead of silently shipping a page whose relative links use the wrong prefix.
    if (!html.includes('<base href="__BASE__/">')) throw new Error(`Missing base placeholder in ${name}`);
    for (const match of html.matchAll(/(?:src|href)="([^"?#]+\.(?:js|css))(?:\?[^"#]*)?"/g)) {
      const asset = match[1];
      if (!/^(https?:)?\/\//.test(asset) && !sources.has(asset)) throw new Error(`Missing UI asset ${asset} referenced by ${name}`);
    }
    // Bust all local UI URLs together, including scripts which previously had no version.
    html = html.replace(/((?:src|href)="[^"?#]+\.(?:js|css))(?:\?[^"#]*)?"/g, `$1?v=${revision}"`);
    if (name !== 'cloudflare.html') {
      html = html.replace('</head>', `<link rel="stylesheet" href="cloudflare.css?v=${revision}">\n<script src="cloudflare-routes.js?v=${revision}"></script>\n<script defer src="cloudflare.js?v=${revision}"></script>\n</head>`);
    }
    if (name === 'index.html') {
      const marker = ['/* __KOMA_EDGE_ROUTES__ */', '/* ---------------- 启动 ---------------- */'].find(token => html.includes(token));
      if (!marker) throw new Error('Missing studio startup marker for edge route installation');
      html = html.replace(marker, `window.KomaEdgeRoutes.install();\n${marker}`);
    }
    content = Buffer.from(html, 'utf8');
  }
  await mkdir(path.dirname(path.join(output, name)), { recursive: true });
  await writeFile(path.join(output, name), content);
  manifestFiles.push({ path: name, bytes: content.length, sha256: createHash('sha256').update(content).digest('hex'),
    source_bytes: bytes.length, source_sha256: createHash('sha256').update(bytes).digest('hex') });
}
const manifest = { revision, built_at: new Date().toISOString(), files: manifestFiles };
await writeFile(path.join(output, 'build-manifest.json'), JSON.stringify(manifest, null, 2) + '\n');
console.log(`Synchronized ${sources.size} UI files from panel/ · ${revision}`);
