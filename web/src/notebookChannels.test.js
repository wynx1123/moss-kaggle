import test from 'node:test';
import assert from 'node:assert/strict';
import {notebookChannels, channelDraft, importedNode, decodeConnectionInput, buildBootstrapCommand} from './notebookChannels.js';

test('four platform presets keep AMD RAM separate from unknown VRAM', () => {
  assert.equal(notebookChannels.length, 4);
  const amd = notebookChannels.find(item => item.provider === 'amd');
  assert.equal(amd.ram_gb, 55);
  assert.equal(channelDraft(amd).vram_gb, 0);
  assert.equal(channelDraft(amd).managed, false);
});

test('connection import allowlists fields and preserves actual GPU memory', () => {
  for (const channel of notebookChannels) {
    const value = importedNode({...channel, url: 'https://gpu.example/', api_key: 'a'.repeat(32),
      managed: true, id: 'overwrite-existing', vram_gb: 31.5, capabilities: ['image','video','llm','other'],
      token: 'private', ram_gb: 55});
    assert.equal(value.id, undefined);
    assert.equal(value.token, undefined);
    assert.equal(value.ram_gb, undefined);
    assert.equal(value.managed, false);
    assert.equal(value.url, 'https://gpu.example');
    assert.equal(value.vram_gb, 31.5);
    assert.deepEqual(value.capabilities, ['image','video','llm']);
  }
});

test('invalid platform files and credential-bearing URLs are rejected', () => {
  const valid = {provider: 'amd', instance_type: 'gpu', url: 'https://gpu.example', api_key: 'a'.repeat(32)};
  for (const value of [null, [], {...valid, provider:'colab'}, {...valid, instance_type:'cpu'},
    {...valid, api_key:''}, ...['javascript:alert(1)', 'https://user:pass@gpu.example',
    'https://gpu.example/?key=private', 'https://gpu.example/#private'].map(url => ({...valid, url}))]) {
    assert.throws(() => importedNode(value));
  }
  assert.equal(importedNode({...valid, vram_gb: -1}).vram_gb, 0);
});

test('decodeConnectionInput parses koma-node token and raw JSON', () => {
  const payload = {name: 'AMD 节点', provider: 'amd', instance_type: 'gpu', url: 'https://amd.example/', api_key: 'b'.repeat(32), vram_gb: 64, capabilities: ['image', 'video']};
  const b64 = Buffer.from(JSON.stringify(payload), 'utf8').toString('base64url');
  const fromToken = decodeConnectionInput(`  koma-node://${b64}  `);
  assert.equal(fromToken.name, 'AMD 节点');
  assert.equal(fromToken.url, 'https://amd.example');
  assert.equal(fromToken.vram_gb, 64);
  const fromJson = decodeConnectionInput(JSON.stringify(payload));
  assert.equal(fromJson.url, 'https://amd.example');
  assert.throws(() => decodeConnectionInput(''));
  assert.throws(() => decodeConnectionInput('koma-node://%%%invalid%%%'));
});

test('buildBootstrapCommand composes optional flags cleanly', () => {
  const amd = notebookChannels.find(item => item.provider === 'amd');
  const cmd = buildBootstrapCommand(amd, {tunnel: true, withLlm: true, builtinModels: false, printToken: true});
  assert.equal(cmd, 'python notebooks/bootstrap.py --provider amd --instance-type gpu --tunnel --with-llm --print-token');
  const syncCmd = buildBootstrapCommand(amd, {autoSync: true, tunnel: true, printToken: true});
  assert.match(syncCmd, /for p in https:\/\/ghfast\.top\/ https:\/\/gh-proxy\.org\/ ""/);
  assert.match(syncCmd, /--connect-timeout 5 --max-time 8 "\$\{u\}\/info\/refs\?service=git-upload-pack"/);
  assert.match(syncCmd, /GIT_HTTP_LOW_SPEED_LIMIT=1024 GIT_HTTP_LOW_SPEED_TIME=15 git clone --depth 1 --filter=blob:none --no-checkout -b codex\/phase5-video-preflight "\$\{u\}" moss-kaggle/);
  assert.match(syncCmd, /sparse-checkout init --no-cone && git -C moss-kaggle sparse-checkout set/);
  assert.match(syncCmd, /'\/panel\/video_constraints\.py'/);
  assert.match(syncCmd, /python notebooks\/bootstrap\.py --provider amd --instance-type gpu --tunnel --print-token$/);
  const directCmd = buildBootstrapCommand(amd, {autoSync: true, useProxy: false});
  assert.doesNotMatch(directCmd, /ghfast\.top|gh-proxy\.org/);
  assert.match(directCmd, /git clone --depth 1 --filter=blob:none --no-checkout -b codex\/phase5-video-preflight https:\/\/github\.com\/wynx1123\/moss-kaggle\.git moss-kaggle/);
});
