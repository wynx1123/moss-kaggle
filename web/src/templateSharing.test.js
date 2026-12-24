import test from 'node:test';
import assert from 'node:assert/strict';
import { imageTemplates, llmTemplates } from './notebookChannels.js';
import {
  buildTemplateDownloadPayloads, loadCustomTemplates, loadFavoriteTemplates,
  normalizeImportedTemplates, saveFavoriteTemplates, templateForExport, toggleFavoriteTemplate,
} from './templateSharing.js';
import { videoTemplates } from './videoTemplates.js';

const model = {
  id: 'example', repo: 'owner/model', title: '测试模型', revision: 'release-1',
  files: [{ filename: 'split/model.gguf', size: 12, sha256: 'A'.repeat(64) }],
  platforms: ['amd:gpu'],
};

test('every catalog model exports and imports as a separate copy with all runtime settings', () => {
  for (const template of llmTemplates) {
    const exported = templateForExport(template);
    const [copy] = normalizeImportedTemplates(exported);
    assert.equal(copy.id, template.id + '-custom');
    assert.equal(copy._custom, true);
    assert.deepEqual(templateForExport(copy), { ...exported, id: copy.id });
  }
});

test('the model manifest drops node credentials, private metadata and unrecognized file keys', () => {
  const [imported] = normalizeImportedTemplates({
    ...model, api_key: 'private', token: 'private', custom_command: 'private', _token: 'private', total_bytes: 50,
    files: [{ ...model.files[0], cookie: 'private' }], mmproj: { filename: 'v.gguf', size: 1, password: 'private' },
  });
  const output = templateForExport(imported);
  assert.doesNotMatch(JSON.stringify(output), /private|_custom|total_bytes/);
  assert.equal(output.files[0].sha256, 'a'.repeat(64));
  assert.equal(output.source, 'hf-mirror');
  assert.equal(output.smoke_tests.includes('vision'), true);
  assert.throws(() => normalizeImportedTemplates({ ...model, notes: 'koma-node://abc' }), /连接码/);
});

test('import validates each path segment, SHA, URL, source, resources and vision smoke tests', () => {
  const invalid = patch => assert.throws(() => normalizeImportedTemplates({ ...model, ...patch }));
  const invalidFile = patch => invalid({ files: [{ ...model.files[0], ...patch }] });
  for (const filename of ['a\\b.gguf', 'a/../b.gguf', '/b.gguf', 'C:/b.gguf', 'a//b.gguf', 'a/./b.gguf', 'x.py', 'x/'.repeat(512) + 'm.gguf']) {
    invalidFile({ filename });
  }
  for (const url of ['http://example.com/m', 'https://a:b@example.com/m', 'https://example.com/m?key=private',
    'https://example.com/m#private', 'https://example.com:0/m', 'https://example.com/m n']) invalidFile({ url });
  invalidFile({ sha256: 'a' });
  invalidFile({ size: -1 });
  for (const patch of [{ sources: ['url'] }, { sources: ['unsafe'] }, { id: 'x; echo' }, { draft_tokens: 10 },
    { gpu_layers: 1000 }, { context_length: -1 }, { smoke_tests: ['vision'] }, { platforms: ['unknown:abc'] },
    { engine: 'invalid' }, { engine: 'strata', speculative_type: 'draft-mtp' }]) invalid(patch);
  const [strata] = normalizeImportedTemplates({ ...model, engine: 'strata' });
  assert.equal(templateForExport(strata).engine, 'strata');
});

test('multi-model imports retain every item, reject duplicate IDs and isolate bad local storage entries', t => {
  const items = normalizeImportedTemplates({ templates: { a: model, b: { ...model, id: 'example-2' } } });
  assert.deepEqual(items.map(item => item.id), ['example', 'example-2']);
  assert.throws(() => normalizeImportedTemplates({ templates: { a: model, b: model } }), /重复/);
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: {
    getItem: () => JSON.stringify([{ ...model, id: '-invalid' }, ...items]),
  } });
  t.after(() => {
    if (previous) Object.defineProperty(globalThis, 'localStorage', previous);
    else delete globalThis.localStorage;
  });
  assert.deepEqual(loadCustomTemplates(), items);
});

test('favorite templates toggle, deduplicate, and persist safely', t => {
  const store = new Map();
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true,
    value: {
      getItem: key => store.get(key) ?? null,
      setItem: (key, val) => store.set(key, String(val)),
    },
  });
  t.after(() => {
    if (previous) Object.defineProperty(globalThis, 'localStorage', previous);
    else delete globalThis.localStorage;
  });
  let favs = toggleFavoriteTemplate([], 'model:demo');
  favs = toggleFavoriteTemplate(favs, 'video:minimax-h3-t2v');
  assert.deepEqual(favs, ['video:minimax-h3-t2v', 'model:demo']);
  assert.equal(saveFavoriteTemplates(favs), true);
  assert.deepEqual(loadFavoriteTemplates(), ['video:minimax-h3-t2v', 'model:demo']);
  favs = toggleFavoriteTemplate(favs, 'model:demo');
  assert.deepEqual(favs, ['video:minimax-h3-t2v']);
});

test('buildTemplateDownloadPayloads resolves LLM, image, and video templates for active nodes', () => {
  const hfImage = imageTemplates.find(item => item.source === 'huggingface');
  assert.ok(hfImage, 'expected public Hugging Face image template');
  const imagePayloads = buildTemplateDownloadPayloads({ imageTemplate: hfImage, provider: 'colab' });
  assert.equal(imagePayloads.length, hfImage.files.length);
  assert.ok(imagePayloads.every(p => p.source === 'url' && p.url.startsWith('https://huggingface.co/') && p.target_dir && p.filename && p.sha256));

  const videoPayloads = buildTemplateDownloadPayloads({ entry: videoTemplates[0], provider: 'colab' });
  assert.equal(videoPayloads.length, videoTemplates[0].files.length);
  assert.ok(videoPayloads.every(p => p.source === 'url' && ['diffusion_models', 'text_encoders', 'vae'].includes(p.target_dir)));

  const llmPayloads = buildTemplateDownloadPayloads({ modelTemplate: llmTemplates[0], provider: 'colab' });
  assert.ok(llmPayloads.length >= 1);
  assert.equal(llmPayloads[0].target_dir, 'llm');
  assert.equal(llmPayloads[0].repo, llmTemplates[0].repo);
  assert.equal(llmPayloads[0].source, 'huggingface');

  const amdImagePayloads = buildTemplateDownloadPayloads({ imageTemplate: hfImage, provider: 'amd' });
  assert.ok(amdImagePayloads.every(p => p.url.startsWith('https://hf-mirror.com/')));
  const amdLlmPayloads = buildTemplateDownloadPayloads({ modelTemplate: llmTemplates[0], provider: 'amd' });
  assert.equal(amdLlmPayloads[0].source, 'hf-mirror');
});
