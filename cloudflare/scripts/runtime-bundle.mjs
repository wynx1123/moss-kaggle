import { createHash } from 'node:crypto';
import { readFile, lstat, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { gzipSync } from 'node:zlib';

const cloudflare = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const root = path.dirname(cloudflare);
export const RUNTIME_FILES = ['LICENSE', 'model_cache.py', 'llm_runtime.py', 'workflow_forms.py', 'koma_api.py', 'gateway_jobs.py', 'media_runtime.py', 'video_support.py', 'panel/__init__.py', 'panel/video_constraints.py', 'koma_cleanup_guard.py', 'koma_power.py', 'koma_progress.py', 'koma_security.py', 'workflow_install.py', 'workflow_support.py', 'download_utils.py', 'requirements.txt', 'colab/deployment_profile.py', 'colab/runtime_setup.py', 'colab/model-manifest.json', 'colab/model-manifest-huggingface.json', 'cloudflare/runtime-bootstrap/main.py', 'cloudflare/runtime-bootstrap/jobs.py'];

// Deliberate allowlist: no photos, credentials, checkout state or Python panel.
export async function runtimeSources(directory = root) {
  const files = [];
  for (const name of [...RUNTIME_FILES].sort()) {
    const filename = path.resolve(directory, name);
    if (!filename.startsWith(path.resolve(directory) + path.sep) || (await lstat(filename)).isSymbolicLink()) throw new Error('Unsafe runtime source');
    files.push({ name, bytes: await readFile(filename) });
  }
  return files;
}
function tarHeader(name, size) {
  const block = Buffer.alloc(512);
  const field = (value, offset, length) => block.write(value, offset, length, 'ascii');
  if (Buffer.byteLength(name) > 100) throw new Error('Runtime archive path too long');
  field(name, 0, 100); field('0000644\0', 100, 8); field('0000000\0', 108, 8); field('0000000\0', 116, 8);
  field(size.toString(8).padStart(11, '0') + '\0', 124, 12); field('00000000000\0', 136, 12);
  block.fill(32, 148, 156); field('0', 156, 1); field('ustar\0', 257, 6); field('00', 263, 2);
  field(block.reduce((sum, byte) => sum + byte, 0).toString(8).padStart(6, '0') + '\0 ', 148, 8);
  return block;
}
export async function buildRuntimeBundle(directory = root, output = path.join(cloudflare, 'runtime-source.tar.gz')) {
  const files = await runtimeSources(directory), chunks = [];
  for (const file of files) chunks.push(tarHeader(file.name, file.bytes.length), file.bytes, Buffer.alloc((512 - file.bytes.length % 512) % 512));
  chunks.push(Buffer.alloc(1024));
  const archive = gzipSync(Buffer.concat(chunks), { level: 9 });
  const sha256 = createHash('sha256').update(archive).digest('hex');
  await writeFile(output, archive);
  const manifest = { sha256, bytes: archive.length, files: files.map(file => ({ path: file.name, sha256: createHash('sha256').update(file.bytes).digest('hex') })) };
  await writeFile(output.replace(/\.tar\.gz$/, '-manifest.json'), JSON.stringify(manifest, null, 2) + '\n');
  return { path: output, ...manifest };
}
if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) { const result = await buildRuntimeBundle(); console.log(`Built GPU source: ${result.files.length} files, ${result.bytes} bytes, SHA256 ${result.sha256}`); }
