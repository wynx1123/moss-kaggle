import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile, mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { Miniflare, convertV4MiniflareOptions } from 'miniflare';
import { build } from 'esbuild';
import { SCHEMA_SQL } from '../src/standalone/schema.js';
import { CLOUD_GALLERY_KV_KEY } from '../src/standalone/cloud_gallery.js';

const root = fileURLToPath(new URL('../', import.meta.url));
const origin = 'https://gallery-p3.test';
const password = 'phase3-password';
const apiKey = 'phase3-api-key';
const PNG_B64 = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jf9cAAAAASUVORK5CYII=';
const PNG_BYTES = Uint8Array.from(Buffer.from(PNG_B64, 'base64'));

let bundledRouter;
async function getBundledRouter() {
  if (!bundledRouter) {
    bundledRouter = (await build({
      entryPoints: [path.join(root, 'src/standalone/router.js')],
      bundle: true,
      write: false,
      format: 'esm',
      platform: 'browser',
      target: 'es2022',
      external: ['cloudflare:workers'],
    })).outputFiles[0].text;
  }
  return bundledRouter;
}

function parseStoredZip(buffer) {
  const bytes = buffer instanceof Uint8Array ? buffer : new Uint8Array(buffer);
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  // Locate EOCD at end (no comment)
  assert.ok(bytes.byteLength >= 22, 'ZIP too small');
  const eocdOffset = bytes.byteLength - 22;
  assert.equal(view.getUint32(eocdOffset, true), 0x06054b50, 'Invalid EOCD signature');
  const totalEntries = view.getUint16(eocdOffset + 10, true);
  const cdSize = view.getUint32(eocdOffset + 12, true);
  const cdOffset = view.getUint32(eocdOffset + 16, true);
  assert.equal(cdOffset + cdSize, eocdOffset, 'Central directory mismatch');

  const files = new Map();
  let pos = cdOffset;
  const dec = new TextDecoder();
  for (let i = 0; i < totalEntries; i++) {
    assert.equal(view.getUint32(pos, true), 0x02014b50, 'Invalid CD signature');
    const method = view.getUint16(pos + 10, true);
    assert.equal(method, 0, 'Expected ZIP_STORED');
    const crc = view.getUint32(pos + 16, true);
    const compSize = view.getUint32(pos + 20, true);
    const uncompSize = view.getUint32(pos + 24, true);
    assert.equal(compSize, uncompSize);
    const nameLen = view.getUint16(pos + 28, true);
    const extraLen = view.getUint16(pos + 30, true);
    const commentLen = view.getUint16(pos + 32, true);
    const localOffset = view.getUint32(pos + 42, true);
    const name = dec.decode(bytes.subarray(pos + 46, pos + 46 + nameLen));

    assert.equal(view.getUint32(localOffset, true), 0x04034b50, 'Invalid local header signature');
    const localNameLen = view.getUint16(localOffset + 26, true);
    const localExtraLen = view.getUint16(localOffset + 28, true);
    if (!(view.getUint16(localOffset + 6, true) & 8)) assert.equal(view.getUint32(localOffset + 14, true), crc);
    const dataStart = localOffset + 30 + localNameLen + localExtraLen;
    const data = bytes.slice(dataStart, dataStart + uncompSize);
    files.set(name, { name, crc, bytes: data });

    pos += 46 + nameLen + extraLen + commentLen;
  }
  assert.equal(pos, eocdOffset);
  return files;
}

async function createWorker(t, outboundHandler) {
  const dir = await mkdtemp(path.join(tmpdir(), 'koma-p3-'));
  const script = await getBundledRouter();
  const mf = new Miniflare(convertV4MiniflareOptions({
    name: 'koma-phase3-test',
    modules: true,
    script,
    compatibilityDate: '2026-11-17',
    d1Databases: ['KOMA_DB'],
    r2Buckets: ['KOMA_IMAGES'],
    kvNamespaces: ['KOMA_CONFIG'],
    resourcePersistencePath: path.join(dir, 'state'),
    bindings: {
      KOMA_PANEL_PASSWORD: password,
      KOMA_SECRET: 'phase3-fixture-secret',
      KOMA_API_KEY: apiKey,
      KOMA_PUBLIC_BASE_PATH: '/koma',
      KOMA_COLAB_PUBLIC_BASE_PATH: '/koma-colab',
    },
    outboundService: outboundHandler || (() => new Response('unexpected outbound request', { status: 503 })),
  }));
  t.after(async () => {
    await mf.dispose();
    assert.equal(path.dirname(path.resolve(dir)), path.resolve(tmpdir()));
    assert.match(path.basename(dir), /^koma-p3-/);
    await rm(dir, { recursive: true, force: true });
  });

  const loginRes = await mf.dispatchFetch(origin + '/koma/login', {
    method: 'POST',
    headers: { origin, 'content-type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({ password }),
    redirect: 'manual',
  });
  assert.equal(loginRes.status, 302);
  const cookie = loginRes.headers.get('set-cookie').split(';')[0];

  const req = async (urlPath, { method = 'GET', body, headers = {}, auth = 'session' } = {}) => {
    const hdrs = { ...headers };
    if (auth === 'session') hdrs.cookie = cookie;
    else if (auth === 'bearer') hdrs.authorization = 'Bearer ' + apiKey;
    const init = { method, headers: hdrs, redirect: 'manual' };
    if (body !== undefined) {
      if (body instanceof FormData) {
        if (!('origin' in hdrs) && method !== 'GET' && method !== 'HEAD') hdrs.origin = origin;
        const serialized = new Request(origin + urlPath, { method, body });
        hdrs['content-type'] = serialized.headers.get('content-type');
        init.body = new Uint8Array(await serialized.arrayBuffer());
      } else if (body instanceof Uint8Array || typeof body === 'string') {
        if (!('origin' in hdrs) && method !== 'GET' && method !== 'HEAD') hdrs.origin = origin;
        init.body = body;
      } else {
        if (!('origin' in hdrs) && method !== 'GET' && method !== 'HEAD') hdrs.origin = origin;
        if (!('content-type' in hdrs)) hdrs['content-type'] = 'application/json';
        init.body = JSON.stringify(body);
      }
    } else if (method !== 'GET' && method !== 'HEAD' && !('origin' in hdrs)) {
      hdrs.origin = origin;
    }
    return mf.dispatchFetch(origin + urlPath, init);
  };

  return { mf, cookie, req };
}

test('schema parity and Phase 3 routes enforce session-only auth and same-origin protection', async t => {
  const sqlFile = await readFile(new URL('../src/standalone/schema.sql', import.meta.url), 'utf8');
  assert.equal(sqlFile.replaceAll('\r\n', '\n').trim(), SCHEMA_SQL.replaceAll('\r\n', '\n').trim());
  assert.match(SCHEMA_SQL, /CREATE TABLE IF NOT EXISTS gallery_projects/);

  const { req } = await createWorker(t);

  // Bearer must be rejected (401) on all Phase 3 gallery & cloud-gallery endpoints
  for (const [method, endpoint] of [
    ['GET', '/koma/api/gallery'],
    ['GET', '/koma/api/gallery/projects'],
    ['POST', '/koma/api/gallery/projects'],
    ['POST', '/koma/api/gallery/batch'],
    ['POST', '/koma/api/gallery/import'],
    ['GET', '/koma/api/gallery/kaggle/koma_1700000000_aabbccdd.png/thumbnail'],
    ['GET', '/koma/api/gallery/kaggle/koma_1700000000_aabbccdd.png/preview'],
    ['GET', '/koma/api/cloud-gallery/config'],
    ['PUT', '/koma/api/cloud-gallery/config'],
    ['POST', '/koma/api/cloud-gallery/test'],
    ['POST', '/koma/api/cloud-gallery/push'],
    ['POST', '/koma/api/cloud-gallery/delete-remote'],
  ]) {
    const res = await req(endpoint, { method, auth: 'bearer', body: method === 'GET' ? undefined : {} });
    assert.equal(res.status, 401, `Bearer should be rejected on ${method} ${endpoint}`);
  }

  // Cross-origin mutating requests must be rejected (403)
  for (const [method, endpoint] of [
    ['POST', '/koma/api/gallery/projects'],
    ['PATCH', '/koma/api/gallery/projects/Demo'],
    ['DELETE', '/koma/api/gallery/projects/Demo'],
    ['POST', '/koma/api/gallery/batch'],
    ['POST', '/koma/api/gallery/import'],
    ['PUT', '/koma/api/cloud-gallery/config'],
    ['POST', '/koma/api/cloud-gallery/test'],
    ['POST', '/koma/api/cloud-gallery/push'],
    ['POST', '/koma/api/cloud-gallery/delete-remote'],
  ]) {
    const res = await req(endpoint, { method, body: {}, headers: { origin: 'https://evil.test' } });
    assert.equal(res.status, 403, `Cross-origin should be rejected on ${method} ${endpoint}`);
  }
});

test('direct PNG import validates payloads strictly and accepts multipart + JSON', async t => {
  const { req } = await createWorker(t);

  // Multipart valid PNG import
  const form = new FormData();
  form.append('file', new Blob([PNG_BYTES], { type: 'image/png' }), 'upload.png');
  form.append('project', 'Portraits');
  form.append('prompt', 'neon cyberpunk girl');
  form.append('tags', JSON.stringify(['cyberpunk', 'portrait', 'cyberpunk']));
  const mpRes = await req('/koma/api/gallery/import', { method: 'POST', body: form });
  assert.equal(mpRes.status, 200, await mpRes.clone().text());
  const mpJson = await mpRes.json();
  assert.equal(mpJson.ok, true);
  assert.equal(mpJson.count, 1);
  assert.match(mpJson.item.name, /^koma_\d+_[0-9a-f]{8}\.png$/);
  assert.equal(mpJson.item.project, 'Portraits');
  assert.equal(mpJson.item.prompt, 'neon cyberpunk girl');
  assert.deepEqual(mpJson.item.tags, ['cyberpunk', 'portrait']);

  // JSON valid PNG data URL import on colab provider
  const jsonRes = await req('/koma-colab/api/gallery/import', {
    method: 'POST',
    body: {
      image: `data:image/png;base64,${PNG_B64}`,
      project: 'Landscapes',
      prompt: 'misty mountain sunrise',
      tags: ['nature', 'sunrise'],
      wf: 'sdxl-v2',
      seed: '424242',
    },
  });
  assert.equal(jsonRes.status, 200, await jsonRes.clone().text());
  const jsonData = await jsonRes.json();
  assert.equal(jsonData.item.provider, 'colab');
  assert.equal(jsonData.item.project, 'Landscapes');
  assert.equal(jsonData.item.seed, '424242');

  // Reject HTML disguised as PNG in multipart
  const htmlForm = new FormData();
  htmlForm.append('file', new Blob(['<!DOCTYPE html><script>alert(1)</script>'], { type: 'image/png' }), 'evil.png');
  const htmlRes = await req('/koma/api/gallery/import', { method: 'POST', body: htmlForm });
  assert.ok([400, 415].includes(htmlRes.status), `Expected 400/415 for HTML, got ${htmlRes.status}`);

  // Reject SVG disguised as PNG in multipart
  const svgForm = new FormData();
  svgForm.append('file', new Blob(['<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'], { type: 'image/svg+xml' }), 'evil.svg');
  const svgRes = await req('/koma/api/gallery/import', { method: 'POST', body: svgForm });
  assert.ok([400, 415].includes(svgRes.status), `Expected 400/415 for SVG, got ${svgRes.status}`);

  // Reject non-PNG data URL in JSON
  const badDataUrl = await req('/koma/api/gallery/import', {
    method: 'POST',
    body: { image: 'data:image/svg+xml;base64,' + Buffer.from('<svg></svg>').toString('base64') },
  });
  assert.equal(badDataUrl.status, 415);

  // Reject corrupted PNG bytes (magic bytes only, bad chunks)
  const corrupt = new Uint8Array(40);
  corrupt.set([137, 80, 78, 71, 13, 10, 26, 10], 0);
  const corruptRes = await req('/koma/api/gallery/import', {
    method: 'POST',
    body: { image: Buffer.from(corrupt).toString('base64') },
  });
  assert.equal(corruptRes.status, 415);

  // Reject invalid project name in import
  const badProjRes = await req('/koma/api/gallery/import', {
    method: 'POST',
    body: { image: PNG_B64, project: '../escape' },
  });
  assert.equal(badProjRes.status, 400);
});

test('project CRUD creates, renames atomically, deletes without losing images, and rejects invalid names', async t => {
  const { req } = await createWorker(t);

  // Reject invalid project names
  for (const invalid of ['', '   ', '.', '..', '__none__', 'a/b', 'a\\b', 'bad\x07name', 'x'.repeat(81)]) {
    const res = await req('/koma/api/gallery/projects', { method: 'POST', body: { name: invalid } });
    assert.equal(res.status, 400, `Expected 400 for invalid project name ${JSON.stringify(invalid)}`);
  }

  // Create empty project
  const created = await req('/koma/api/gallery/projects', { method: 'POST', body: { name: 'EmptyFolder' } });
  assert.equal(created.status, 200);
  const createdData = await created.json();
  assert.equal(createdData.ok, true);
  assert.equal(createdData.project.name, 'EmptyFolder');
  assert.equal(createdData.project.count, 0);
  assert.ok(createdData.project.created_at > 0);

  // Import two images into Alpha
  const imp1 = await (await req('/koma/api/gallery/import', { method: 'POST', body: { image: PNG_B64, project: 'Alpha', prompt: 'one' } })).json();
  const imp2 = await (await req('/koma-colab/api/gallery/import', { method: 'POST', body: { image: PNG_B64, project: 'Alpha', prompt: 'two' } })).json();

  const list1 = await (await req('/koma/api/gallery/projects')).json();
  const alpha = list1.projects.find(p => p.name === 'Alpha');
  const empty = list1.projects.find(p => p.name === 'EmptyFolder');
  assert.equal(alpha.count, 2);
  assert.equal(empty.count, 0);

  // Rename Alpha -> Beta atomically updates both gallery_projects and gallery_images
  const renameRes = await req('/koma/api/gallery/projects/Alpha', {
    method: 'PATCH',
    body: { new_name: 'Beta' },
  });
  assert.equal(renameRes.status, 200, await renameRes.clone().text());
  const renameJson = await renameRes.json();
  assert.equal(renameJson.ok, true);
  assert.equal(renameJson.project.name, 'Beta');
  assert.equal(renameJson.project.count, 2);

  // Verify old project has 0 items, new project has both items
  const betaGallery = await (await req('/koma/api/gallery?project=Beta')).json();
  assert.equal(betaGallery.total, 2);
  assert.deepEqual(betaGallery.items.map(i => i.name).sort(), [imp1.item.name, imp2.item.name].sort());
  assert.ok(betaGallery.projects.some(p => p.name === 'Beta' && p.count === 2));
  assert.ok(!betaGallery.projects.some(p => p.name === 'Alpha'));

  // Rename collision returns 409; missing project returns 404
  const conflict = await req('/koma/api/gallery/projects/Beta', { method: 'PATCH', body: { new_name: 'EmptyFolder' } });
  assert.equal(conflict.status, 409);
  const missing = await req('/koma/api/gallery/projects/DoesNotExist', { method: 'PATCH', body: { new_name: 'Gamma' } });
  assert.equal(missing.status, 404);

  // Delete project Beta -> unassigns images to project "" (does not delete images!)
  const delRes = await req('/koma/api/gallery/projects/Beta', { method: 'DELETE' });
  assert.equal(delRes.status, 200);
  const delJson = await delRes.json();
  assert.equal(delJson.ok, true);
  assert.equal(delJson.deleted, true);
  assert.equal(delJson.updated, 2);

  const noneGallery = await (await req('/koma/api/gallery?project=__none__')).json();
  assert.equal(noneGallery.total, 2);
  assert.ok(noneGallery.items.every(i => i.project === ''));
  assert.ok(!noneGallery.projects.some(p => p.name === 'Beta'));
});

test('filtered GET /api/gallery supports project, __none__, tag, provider, favorite, cloud, and q search', async t => {
  const { req } = await createWorker(t);

  const a = (await (await req('/koma/api/gallery/import', {
    method: 'POST',
    body: {
      image: PNG_B64,
      project: 'SciFi',
      prompt: 'Golden Dragon flying over Mars',
      basePrompt: 'starship nebula',
      wf: 'FluxTurbo',
      seed: '99887766',
      favorite: true,
      tags: ['dragon', 'space'],
    },
  })).json()).item;

  const b = (await (await req('/koma-colab/api/gallery/import', {
    method: 'POST',
    body: {
      image: PNG_B64,
      prompt: 'quiet forest cabin',
      wf: 'AnimeClean',
      seed: '11223344',
      favorite: false,
      tags: ['forest'],
    },
  })).json()).item;

  // Persist cloud_url on item b via POST /api/gallery
  const cloudPatch = await req('/koma-colab/api/gallery', {
    method: 'POST',
    body: { name: b.name, cloud_url: 'https://cdn.example.test/file/b.png', cloud_provider: 'jsimages', cloud_synced_at: Date.now() },
  });
  assert.equal(cloudPatch.status, 200);

  // Full listing includes provider + projects
  const all = await (await req('/koma/api/gallery')).json();
  assert.equal(all.total, 2);
  assert.equal(all.provider, 'kaggle');
  assert.ok(all.projects.some(p => p.name === 'SciFi' && p.count === 1));

  // Filter: project=SciFi vs project=__none__
  assert.equal((await (await req('/koma/api/gallery?project=SciFi')).json()).total, 1);
  const unassigned = await (await req('/koma/api/gallery?project=__none__')).json();
  assert.equal(unassigned.total, 1);
  assert.equal(unassigned.items[0].name, b.name);

  // Filter: tag (case-insensitive parity with Python)
  const tagRes = await (await req('/koma/api/gallery?tag=DRAGON')).json();
  assert.equal(tagRes.total, 1);
  assert.equal(tagRes.items[0].name, a.name);

  // Filter: provider
  const colabOnly = await (await req('/koma/api/gallery?provider=colab')).json();
  assert.equal(colabOnly.total, 1);
  assert.equal(colabOnly.items[0].name, b.name);

  // Filter: favorite=1
  const favOnly = await (await req('/koma/api/gallery?favorite=1')).json();
  assert.equal(favOnly.total, 1);
  assert.equal(favOnly.items[0].name, a.name);

  // Filter: cloud=1
  const cloudOnly = await (await req('/koma/api/gallery?cloud=1')).json();
  assert.equal(cloudOnly.total, 1);
  assert.equal(cloudOnly.items[0].name, b.name);

  // Filter: q case-insensitive across prompt, basePrompt, wf, seed, project, tags
  for (const [q, expectedName] of [
    ['golden dragon', a.name],
    ['NEBULA', a.name],
    ['fluxturbo', a.name],
    ['99887766', a.name],
    ['scifi', a.name],
    ['SPACE', a.name],
    ['FOREST', b.name],
    ['11223344', b.name],
  ]) {
    const res = await (await req('/koma/api/gallery?q=' + encodeURIComponent(q))).json();
    assert.equal(res.total, 1, `q=${q} should match 1 item`);
    assert.equal(res.items[0].name, expectedName, `q=${q} matched wrong item`);
  }
});

test('thumbnail/preview endpoints serve immutable cache headers and /files supports HTTP 206 byte ranges', async t => {
  const { req } = await createWorker(t);

  const imported = (await (await req('/koma-colab/api/gallery/import', {
    method: 'POST',
    body: { image: PNG_B64, prompt: 'range & cache test' },
  })).json()).item;

  // Thumbnail and preview work cross-provider from /koma/ base path
  for (const variant of ['thumbnail', 'preview']) {
    const res = await req(`/koma/api/gallery/colab/${imported.name}/${variant}`);
    assert.equal(res.status, 200);
    assert.equal(res.headers.get('content-type'), 'image/png');
    assert.equal(res.headers.get('cache-control'), 'private, max-age=31536000, immutable');
    assert.equal(res.headers.get('x-content-type-options'), 'nosniff');
    const etag = res.headers.get('etag');
    assert.ok(etag, 'ETag header must be set');
    assert.deepEqual(new Uint8Array(await res.arrayBuffer()), PNG_BYTES);

    // Conditional 304 Not Modified
    const notMod = await req(`/koma/api/gallery/colab/${imported.name}/${variant}`, {
      headers: { 'if-none-match': etag },
    });
    assert.equal(notMod.status, 304);
  }

  // /files/{name} returns Accept-Ranges: bytes and handles 206 Partial Content
  const full = await req(`/koma-colab/files/${imported.name}`);
  assert.equal(full.status, 200);
  assert.equal(full.headers.get('accept-ranges'), 'bytes');
  assert.equal(Number(full.headers.get('content-length')), PNG_BYTES.byteLength);
  assert.deepEqual(new Uint8Array(await full.arrayBuffer()), PNG_BYTES);

  const partial = await req(`/koma-colab/files/${imported.name}`, {
    headers: { range: 'bytes=0-7' },
  });
  assert.equal(partial.status, 206);
  assert.equal(partial.headers.get('accept-ranges'), 'bytes');
  assert.equal(partial.headers.get('content-range'), `bytes 0-7/${PNG_BYTES.byteLength}`);
  assert.equal(partial.headers.get('content-length'), '8');
  assert.deepEqual(new Uint8Array(await partial.arrayBuffer()), PNG_BYTES.subarray(0, 8));

  const suffix = await req(`/koma-colab/files/${imported.name}`, {
    headers: { range: 'bytes=-8' },
  });
  assert.equal(suffix.status, 206);
  assert.equal(suffix.headers.get('content-range'), `bytes ${PNG_BYTES.byteLength - 8}-${PNG_BYTES.byteLength - 1}/${PNG_BYTES.byteLength}`);
  assert.deepEqual(new Uint8Array(await suffix.arrayBuffer()), PNG_BYTES.subarray(PNG_BYTES.byteLength - 8));

  const invalidRange = await req(`/koma-colab/files/${imported.name}`, {
    headers: { range: 'bytes=999999-' },
  });
  assert.equal(invalidRange.status, 416);
  assert.equal(invalidRange.headers.get('content-range'), `bytes */${PNG_BYTES.byteLength}`);

  // Deleting image makes thumbnail/preview return 404 immediately
  assert.equal((await req(`/koma-colab/api/gallery/colab/${imported.name}`, { method: 'DELETE' })).status, 200);
  assert.equal((await req(`/koma/api/gallery/colab/${imported.name}/thumbnail`)).status, 404);
  assert.equal((await req(`/koma/api/gallery/colab/${imported.name}/preview`)).status, 404);
});

test('POST /api/gallery/batch supports move, tag, favorite, zip (PNG + JSON sidecar), and tombstone delete', async t => {
  const { mf, req } = await createWorker(t);

  const img1 = (await (await req('/koma/api/gallery/import', {
    method: 'POST',
    body: { image: PNG_B64, prompt: 'first artwork', tags: ['v1'] },
  })).json()).item;
  const img2 = (await (await req('/koma-colab/api/gallery/import', {
    method: 'POST',
    body: { image: PNG_B64, prompt: 'second artwork', tags: ['v1', 'keep'] },
  })).json()).item;

  const selection = [
    { provider: img1.provider, name: img1.name },
    { provider: img2.provider, name: img2.name },
  ];

  // Move
  const moved = await (await req('/koma/api/gallery/batch', {
    method: 'POST',
    body: { action: 'move', items: selection, project: 'CollectionA' },
  })).json();
  assert.equal(moved.ok, true);
  assert.equal(moved.updated, 2);

  // Tag add + remove (accepts both tag_mode and mode)
  assert.equal((await req('/koma/api/gallery/batch', {
    method: 'POST',
    body: { action: 'tag', tag_mode: 'add', items: selection, tags: ['featured', 'v1'] },
  })).status, 200);
  assert.equal((await req('/koma/api/gallery/batch', {
    method: 'POST',
    body: { action: 'tag', tag_mode: 'remove', items: [selection[0]], tags: ['v1'] },
  })).status, 200);

  // Favorite
  const favRes = await (await req('/koma/api/gallery/batch', {
    method: 'POST',
    body: { action: 'favorite', items: selection, favorite: true },
  })).json();
  assert.equal(favRes.ok, true);
  assert.equal(favRes.updated, 2);

  const listed = await (await req('/koma/api/gallery?project=CollectionA&favorite=1')).json();
  assert.equal(listed.total, 2);
  const byName = Object.fromEntries(listed.items.map(x => [x.name, x]));
  assert.deepEqual(byName[img1.name].tags, ['featured']);
  assert.deepEqual(byName[img2.name].tags, ['v1', 'keep', 'featured']);

  // ZIP export: contains exact PNG bytes and <stem>.json UTF-8 sidecar metadata
  const zipRes = await req('/koma/api/gallery/batch', {
    method: 'POST',
    body: { action: 'zip', items: selection },
  });
  assert.equal(zipRes.status, 200);
  assert.equal(zipRes.headers.get('content-type'), 'application/zip');
  const files = parseStoredZip(await zipRes.arrayBuffer());
  assert.equal(files.size, 4);

  for (const original of [img1, img2]) {
    const stem = original.name.replace(/\.png$/, '');
    assert.ok(files.has(original.name), `ZIP missing ${original.name}`);
    assert.ok(files.has(`${stem}.json`), `ZIP missing ${stem}.json`);
    assert.deepEqual(files.get(original.name).bytes, PNG_BYTES);
    const sidecar = JSON.parse(new TextDecoder().decode(files.get(`${stem}.json`).bytes));
    assert.equal(sidecar.name, original.name);
    assert.equal(sidecar.provider, original.provider);
    assert.equal(sidecar.project, 'CollectionA');
    assert.equal(sidecar.favorite, true);
  }

  // Batch delete preserves permanent tombstones and deletes R2 objects
  const delRes = await (await req('/koma/api/gallery/batch', {
    method: 'POST',
    body: { action: 'delete', items: selection },
  })).json();
  assert.equal(delRes.ok, true);
  assert.equal(delRes.deleted, 2);
  assert.equal((await (await req('/koma/api/gallery')).json()).total, 0);

  const r2 = await mf.getR2Bucket('KOMA_IMAGES');
  assert.equal(await r2.head(`images/kaggle/${img1.name}`), null);
  assert.equal(await r2.head(`images/colab/${img2.name}`), null);

  // Tombstone blocks re-caching deleted filename
  const rePut = await req(`/koma/files/${img1.name}`, {
    method: 'PUT',
    body: PNG_BYTES,
    headers: { 'content-type': 'image/png' },
  });
  assert.equal(rePut.status, 409);
});

test('external API settings and dispatch are session only and bind keys to the configured URL', async t => {
  const calls = [];
  const { req } = await createWorker(t, async request => {
    calls.push({ url: request.url, headers: request.headers, data: await request.json() });
    return Response.json({ ok: true });
  });
  const root = '/koma/api/studio/external';
  assert.equal((await req(root, { auth: 'bearer' })).status, 401);
  for (const [kind, protocol, path, header] of [
    ['chat', 'openai', '/v1/chat/completions', 'authorization'],
    ['chat', 'claude', '/v1/messages', 'x-api-key'],
    ['chat', 'gemini', '/v1beta/models/example:streamGenerateContent?alt=sse', 'x-goog-api-key'],
    ['image', 'openai', '/v1/images/generations', 'authorization'],
    ['image', 'nai', '/ai/generate-image', 'authorization'],
  ]) {
    const route = root + '/' + kind;
    const config = { base_url: 'https://service.example', protocol, model: 'example' };
    const saved = await req(route, { method: 'PUT', body: { ...config, api_key: 'test-private' } });
    assert.equal(saved.status, 200);
    const { item } = await saved.json();
    assert.equal(item.api_key, undefined);
    assert.deepEqual((await (await req(root)).json())[kind], item);
    assert.equal((await req(route, { method: 'PUT', body: { ...config, base_url: 'https://other.example' } })).status, 400);
    const body = { revision: item.revision, payload: { messages: [], contents: [], parameters: {}, model: 'ignored' } };
    assert.equal((await req(route, { method: 'POST', body })).status, 200);
    assert.equal(calls.at(-1).url, config.base_url + path);
    assert.equal(calls.at(-1).headers.get(header), (header === 'authorization' ? 'Bearer ' : '') + 'test-private');
    assert.equal((await req(route, { method: 'DELETE' })).status, 200);
    assert.equal((await req(route, { method: 'POST', body })).status, 409);
  }
  assert.equal(calls.length, 5);
});

test('four concurrent external images persist to R2 and auto-sync without reupload', async t => {
  const uploads = [];
  const { req } = await createWorker(t, async request => {
    const file = (await request.formData()).get('file');
    uploads.push(new Uint8Array(await file.arrayBuffer()));
    return Response.json({ data: 'https://gallery.example/file/' + file.name });
  });
  const body = { enabled: true, auto_sync: true, endpoint: 'https://gallery.example' };
  assert.equal((await req('/koma/api/cloud-gallery/config', { method: 'PUT', body })).status, 200);
  const items = await Promise.all(Array.from({ length: 4 }, async () => {
    const form = new FormData();
    form.append('file', new Blob([PNG_BYTES], { type: 'image/png' }), 'external.png');
    const response = await req('/koma/api/gallery/import', { method: 'POST', headers: { 'X-Koma-Generated': 'external' }, body: form });
    return (await response.json()).item;
  }));
  assert.equal(new Set(items.map(item => item.cloud_url)).size, 4);
  for (const item of items) {
    assert.deepEqual(new Uint8Array(await (await req(item.url)).arrayBuffer()), PNG_BYTES);
    assert.equal((await req('/koma/api/gallery', { method: 'POST', body: { name: item.name } })).status, 200);
  }
  assert.equal(uploads.length, 4);
  for (const bytes of uploads) assert.deepEqual(bytes, PNG_BYTES);
});

test('cloud gallery connector encrypts password in KV, pushes with dual-channel auth, and deletes remote URLs', async t => {
  const outboundCalls = [];
  let uploadCounter = 0;

  const { mf, req } = await createWorker(t, async request => {
    const url = new URL(request.url);
    const authHeader = request.headers.get('authorization');

    if (request.method === 'GET' && url.pathname === '/') {
      outboundCalls.push({ kind: 'test', url: request.url, auth: authHeader });
      if (authHeader === 'Basic ' + Buffer.from('admin:wrong-pass').toString('base64')) {
        return new Response('Unauthorized', { status: 401 });
      }
      return new Response('JSimages OK', { status: 200 });
    }

    if (request.method === 'POST' && url.pathname === '/upload') {
      const form = await request.formData();
      const file = form.get('file');
      const fileBytes = new Uint8Array(await file.arrayBuffer());
      outboundCalls.push({
        kind: 'upload',
        url: request.url,
        auth: authHeader,
        _u: form.get('_u'),
        _p: form.get('_p'),
        filename: file.name,
        size: fileBytes.byteLength,
        bytes: fileBytes,
      });
      uploadCounter++;
      // First upload uses JSimages `{ data: url }`, second tests fallback `[{ src: '/file/...' }]`
      if (uploadCounter === 1) {
        return Response.json({ data: `${url.origin}/file/pushed_${uploadCounter}.png` });
      }
      return Response.json([{ src: `/file/pushed_${uploadCounter}.png` }]);
    }

    if (request.method === 'POST' && url.pathname === '/delete-images') {
      const urls = await request.json();
      outboundCalls.push({ kind: 'delete', url: request.url, auth: authHeader, urls });
      return Response.json({ ok: true, deleted: urls.length });
    }

    return new Response('not mocked: ' + request.url, { status: 404 });
  });

  // Unconfigured default config
  const initial = await (await req('/koma/api/cloud-gallery/config')).json();
  assert.equal(initial.configured, false);
  assert.equal(initial.enabled, false);
  assert.equal(initial.has_password, false);
  assert.equal('password' in initial, false);

  // Reject unsafe endpoints
  for (const badEndpoint of [
    'http://img.example.com',
    'http://169.254.169.254',
    'https://169.254.169.254/latest',
    'https://user:pass@img.example.com',
    'ftp://img.example.com',
    'https://img.example.com/' + 'a'.repeat(512),
  ]) {
    const res = await req('/koma/api/cloud-gallery/config', {
      method: 'PUT',
      body: { enabled: true, endpoint: badEndpoint },
    });
    assert.equal(res.status, 400, `Expected 400 for endpoint ${badEndpoint}`);
  }

  // Loopback http://127.0.0.1 is allowed
  const loopbackRes = await req('/koma/api/cloud-gallery/config', {
    method: 'PUT',
    body: { enabled: false, endpoint: 'http://127.0.0.1:8788/' },
  });
  assert.equal(loopbackRes.status, 200);
  assert.equal((await loopbackRes.json()).endpoint, 'http://127.0.0.1:8788');

  // Save real HTTPS JSimages config with password
  const secretPass = 'super-secret-jsimages-pass';
  const savedRes = await req('/koma/api/cloud-gallery/config', {
    method: 'PUT',
    body: {
      enabled: true,
      provider: 'jsimages',
      endpoint: 'https://r2.jsimages.test/',
      username: 'admin',
      password: secretPass,
      auto_sync: true,
      delete_remote_on_delete: false,
      link_format: 'markdown',
    },
  });
  assert.equal(savedRes.status, 200);
  const savedJson = await savedRes.json();
  assert.equal(savedJson.ok, true);
  assert.equal(savedJson.configured, true);
  assert.equal(savedJson.enabled, true);
  assert.equal(savedJson.endpoint, 'https://r2.jsimages.test');
  assert.equal(savedJson.username, 'admin');
  assert.equal(savedJson.has_password, true);
  assert.equal(savedJson.link_format, 'markdown');
  assert.equal('password' in savedJson, false);

  // Verify KV stores encrypted ciphertext without plaintext password
  const kv = await mf.getKVNamespace('KOMA_CONFIG');
  const rawKv = await kv.get(CLOUD_GALLERY_KV_KEY);
  assert.ok(rawKv, 'Expected encrypted config in KV');
  assert.ok(!rawKv.includes(secretPass), 'KV must never store plaintext password');
  assert.ok(!rawKv.includes('r2.jsimages.test'), 'KV payload should be encrypted');

  // GET config masks password; partial update preserves password
  const got = await (await req('/koma/api/cloud-gallery/config')).json();
  assert.equal(got.has_password, true);
  assert.equal('password' in got, false);
  const partialUpdate = await (await req('/koma/api/cloud-gallery/config', {
    method: 'PUT',
    body: { auto_sync: false },
  })).json();
  assert.equal(partialUpdate.has_password, true);
  assert.equal(partialUpdate.auto_sync, false);

  // Test connection endpoint (success and auth failure override)
  const testOk = await (await req('/koma/api/cloud-gallery/test', { method: 'POST', body: {} })).json();
  assert.equal(testOk.ok, true);
  assert.equal(testOk.status, 200);
  const expectedBasic = 'Basic ' + Buffer.from(`admin:${secretPass}`).toString('base64');
  assert.equal(outboundCalls.at(-1).auth, expectedBasic);

  const testFail = await (await req('/koma/api/cloud-gallery/test', {
    method: 'POST',
    body: { password: 'wrong-pass' },
  })).json();
  assert.equal(testFail.ok, false);
  assert.equal(testFail.status, 401);

  // Import two images and push #1 via /api/cloud-gallery/push, #2 via batch cloud_push
  const img1 = (await (await req('/koma/api/gallery/import', {
    method: 'POST',
    body: { image: PNG_B64, prompt: 'cloud sync 1' },
  })).json()).item;
  const img2 = (await (await req('/koma-colab/api/gallery/import', {
    method: 'POST',
    body: { image: PNG_B64, prompt: 'cloud sync 2' },
  })).json()).item;

  const push1 = await req('/koma/api/cloud-gallery/push', {
    method: 'POST',
    body: { provider: 'kaggle', name: img1.name },
  });
  assert.equal(push1.status, 200, await push1.clone().text());
  const push1Json = await push1.json();
  assert.equal(push1Json.ok, true);
  assert.equal(push1Json.cloud_url, 'https://r2.jsimages.test/file/pushed_1.png');
  assert.equal(push1Json.cloud_provider, 'jsimages');
  assert.ok(push1Json.cloud_synced_at > 0);
  assert.equal(push1Json.item.cloud_url, 'https://r2.jsimages.test/file/pushed_1.png');

  // Verify exact 0-RTT/JSimages dual-channel auth + multipart payload
  const uploadCall = outboundCalls.find(c => c.kind === 'upload');
  assert.equal(uploadCall.url, 'https://r2.jsimages.test/upload');
  assert.equal(uploadCall.auth, expectedBasic);
  assert.equal(uploadCall._u, 'admin');
  assert.equal(uploadCall._p, secretPass);
  assert.equal(uploadCall.filename, img1.name);
  assert.deepEqual(uploadCall.bytes, PNG_BYTES);

  // Batch cloud_push for img2 (also verifies fallback `[{ src: '/file/...' }]` resolution!)
  const batchPush = await (await req('/koma/api/gallery/batch', {
    method: 'POST',
    body: { action: 'cloud_push', items: [{ provider: 'colab', name: img2.name }] },
  })).json();
  assert.equal(batchPush.ok, true);
  assert.equal(batchPush.pushed, 1);
  assert.equal(batchPush.results[0].cloud_url, 'https://r2.jsimages.test/file/pushed_2.png');

  // Both appear in GET /api/gallery?cloud=1
  const syncedList = await (await req('/koma/api/gallery?cloud=1')).json();
  assert.equal(syncedList.total, 2);

  // Reject foreign URLs on /api/cloud-gallery/delete-remote
  const foreignDel = await req('/koma/api/cloud-gallery/delete-remote', {
    method: 'POST',
    body: { urls: ['https://other.example.test/file/pushed_1.png'] },
  });
  assert.equal(foreignDel.status, 400);

  // Delete pushed_1 remotely and verify D1 cloud_url is cleared
  const remoteDel = await req('/koma/api/cloud-gallery/delete-remote', {
    method: 'POST',
    body: { urls: ['https://r2.jsimages.test/file/pushed_1.png'] },
  });
  assert.equal(remoteDel.status, 200, await remoteDel.clone().text());
  const remoteDelJson = await remoteDel.json();
  assert.equal(remoteDelJson.ok, true);
  assert.equal(remoteDelJson.deleted, 1);
  assert.deepEqual(remoteDelJson.urls, ['https://r2.jsimages.test/file/pushed_1.png']);
  assert.equal(remoteDelJson.cleared, 1);

  const deleteCall = outboundCalls.find(c => c.kind === 'delete');
  assert.equal(deleteCall.url, 'https://r2.jsimages.test/delete-images');
  assert.equal(deleteCall.auth, expectedBasic);
  assert.deepEqual(deleteCall.urls, ['https://r2.jsimages.test/file/pushed_1.png']);

  // Only img2 remains in cloud=1 filter; img1 still exists locally with cleared cloud_url
  const afterDel = await (await req('/koma/api/gallery?cloud=1')).json();
  assert.equal(afterDel.total, 1);
  assert.equal(afterDel.items[0].name, img2.name);

  // Batch delete with delete_cloud: true triggers remote deletion for img2
  const batchDel = await (await req('/koma/api/gallery/batch', {
    method: 'POST',
    body: { action: 'delete', items: [{ provider: 'colab', name: img2.name }], delete_cloud: true },
  })).json();
  assert.equal(batchDel.ok, true);
  assert.equal(batchDel.deleted, 1);
  assert.equal(batchDel.cloud_deleted, 1);
  assert.deepEqual(outboundCalls.at(-1).urls, ['https://r2.jsimages.test/file/pushed_2.png']);
});
