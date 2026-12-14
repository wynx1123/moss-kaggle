import test from 'node:test';
import assert from 'node:assert/strict';
import {
  notebookChannels, llmTemplates, imageTemplates, modelTemplateBytes, notebookLaunchDefaults, platformTemplates, platformRecipeOptions, recipeExposesGateway, channelDraft, importedNode,
  decodeConnectionInput, buildBootstrapCommand, buildLocalRunnerCommand, buildColabCommand, templateToEngineLlm,
} from './notebookChannels.js';

test('four platform presets keep AMD RAM separate from unknown VRAM', () => {
  assert.equal(notebookChannels.length, 4);
  const amd = notebookChannels.find(item => item.provider === 'amd');
  assert.equal(amd.ram_gb, 55);
  assert.equal(channelDraft(amd).vram_gb, 0);
  assert.equal(channelDraft(amd).managed, false);
});

test('AMD deployment picker opens on chat with the configured Q5 default', () => {
  assert.deepEqual(notebookLaunchDefaults('amd'), { mode: 'chat', llmPreset: 'qwen35-35b-a3b-uncensored-q5' });
  assert.deepEqual(notebookLaunchDefaults('amd', { id: 'qwen35-35b-a3b-uncensored-q6' }),
    { mode: 'chat', llmPreset: 'qwen35-35b-a3b-uncensored-q6' });
  assert.deepEqual(notebookLaunchDefaults('modelscope'), { mode: 'image', llmPreset: 'qwen3-8b' });
});

test('the AMD public Qwen recipe preserves Q6 / Q5, embeds the manifest and enables authenticated handoff', () => {
  const platform = platformTemplates.find(p => p.id === 'amd:gpu');
  const channel = notebookChannels.find(c => c.provider === 'amd');
  const recipe = platform.recipes.find(r => r.id === 'amd-qwen35-35b-a3b');
  assert.equal(recipe.verified, true);
  assert.equal(recipeExposesGateway(platform, recipe), true);
  assert.equal(recipeExposesGateway(platform, platform.recipes.find(r => r.id === 'amd-qwen4-512k-mtp')), false);
  assert.equal(recipeExposesGateway(platform, { kind: 'llm' }), false);
  const options = platformRecipeOptions(platform, recipe);
  assert.equal(platform.default_options.llmPreset, 'qwen35-35b-a3b-uncensored-q5');
  assert.equal(options.llmPreset, 'qwen35-35b-a3b-uncensored-q5');
  assert.equal(recipe.default_options.llmPreset, options.llmPreset);
  for (const id of [options.llmPreset, 'qwen35-35b-a3b-uncensored-q6']) {
    const template = llmTemplates.find(t => t.id === id);
    assert.ok(template.platforms.includes('amd:gpu'));
    assert.deepEqual(template.verified_platforms, ['amd:gpu']);
    const cmd = buildBootstrapCommand(channel, { ...options, template });
    assert.match(cmd, /--provider amd --instance-type gpu --tunnel --with-panel --template-file "\$tpl"/);
    assert.match(cmd, /--llm-source hf-mirror --download-connections 128 --print-token/);
    assert.doesNotMatch(cmd, /--no-smoke|--builtin-models|--llm-preset/);
    const encoded = cmd.match(/printf %s (\S+) \| base64 -d/)[1];
    const model = JSON.parse(Buffer.from(encoded, 'base64').toString('utf8'));
    assert.equal(model.id, id);
    assert.equal(model.verified_platforms, undefined);
    assert.equal(model.revision, template.revision);
    assert.deepEqual(model.files, template.files);
    const manual = buildBootstrapCommand(channel, { llmPreset: id, printToken: false });
    assert.ok(manual.endsWith('--llm-preset ' + id + ' --download-connections 128'));
    assert.doesNotMatch(manual, /--tunnel|--print-token/);
  }
  const node = importedNode({ ...channel, capabilities: ['llm'], api_key: 'a'.repeat(32), url: 'https://amd.example' });
  assert.equal(node.deploy_profile, 'llm-only');
  assert.deepEqual(node.capabilities, ['llm']);
  assert.throws(() => buildBootstrapCommand(channel, { llmPreset: 'ok', llmSource: 'url; exit' }));
  assert.throws(() => buildLocalRunnerCommand('bad id'));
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
  const imageCmd = buildBootstrapCommand(amd, {builtinModels: true, printToken: true});
  assert.equal(imageCmd, 'python notebooks/bootstrap.py --provider amd --instance-type gpu --builtin-models --model-source huggingface --download-connections 128 --print-token');
  assert.match(buildBootstrapCommand(amd, {builtinModels: true, downloadConnections: 16}), /--download-connections 16 /);
  for (const downloadConnections of [0, -1, 1.5, '128foo', 129]) {
    assert.throws(() => buildBootstrapCommand(amd, {builtinModels: true, downloadConnections}), /并发/);
  }
  const legacyImageCmd = buildBootstrapCommand(amd, {builtinModels: true, modelSource: 'kaggle', printToken: true});
  assert.match(legacyImageCmd, /--model-source kaggle/);
  const preset = buildBootstrapCommand(amd, {qwenPreset: true, withLlm: true, builtinModels: true});
  assert.match(preset, /--llm-preset qwen4-uncensored --download-connections 128/);
  assert.doesNotMatch(preset, /--with-llm|--builtin-models/);
  const syncCmd = buildBootstrapCommand(amd, {autoSync: true, tunnel: true, printToken: true});
  assert.doesNotMatch(syncCmd, /ghfast\.top|gh-proxy\.org/);
  const proxyCmd = buildBootstrapCommand(amd, {autoSync: true, useProxy: true});
  assert.match(proxyCmd, /for src in 'https:\/\/github\.com.*ghfast\.top.*gh-proxy\.org/);
  assert.match(syncCmd, /git clone --depth 1 --filter=blob:none --no-checkout -b 'codex\/phase5-video-preflight'/);
  assert.match(syncCmd, /sparse-checkout set --no-cone/);
  assert.match(syncCmd, /sparse-checkout add --stdin/);
  assert.doesNotMatch(syncCmd, /sparse-checkout add --no-cone/);
  assert.doesNotMatch(syncCmd, /rm -rf|pull --ff-only \|\| true/);
  assert.match(syncCmd, /scripts\/verify_deployment\.py/);
  assert.match(syncCmd, /python notebooks\/bootstrap\.py --provider amd --instance-type gpu --tunnel --print-token\)$/);
  const directCmd = buildBootstrapCommand(amd, {autoSync: true, useProxy: false});
  assert.doesNotMatch(directCmd, /ghfast\.top|gh-proxy\.org/);
  assert.match(directCmd, /for src in 'https:\/\/github\.com\/wynx1123\/moss-kaggle\.git'/);
  assert.match(buildBootstrapCommand(amd,{ builtinModels: true, smokeImage: true }), /--smoke-image/);
  assert.doesNotMatch(buildBootstrapCommand(amd,{ builtinModels: true, llmOnly: true }), /--builtin-models/);
  assert.match(buildBootstrapCommand(amd,{ llmPreset: 'my-model', customTemplate: true }), /--template-file .\/my-model.template.json/);
});

test('fork deployments use the chosen repository and its default branch unless explicitly pinned', () => {
  const channel = notebookChannels.find(item => item.provider === 'modelscope');
  const options = {autoSync: true, repoUrl: 'https://github.com/example/fork.git'};
  const fork = buildBootstrapCommand(channel, options);
  assert.match(fork, /for src in 'https:\/\/github\.com\/example\/fork\.git';/);
  assert.doesNotMatch(fork, /--no-checkout -b|phase5-video-preflight|modelscope\.cn\/wynx1123\/moss-kaggle/);
  assert.match(buildBootstrapCommand(channel, {...options, branch: 'release/stable'}), /--no-checkout -b 'release\/stable'/);
});

test('Colab uses the selected model with CUDA and retains the exported template path', () => {
  const template = {id: 'my-model', _custom: true};
  const cmd = buildColabCommand(template, {autoSync: true, withPanel: true, customTemplate: true, llmPreset: template.id});
  assert.ok(cmd.endsWith('python -m pip install -r requirements.txt && python -m notebooks.llm_presets run "$tpl" --with-panel --backend cuda --build-llama)'));
  assert.throws(() => buildLocalRunnerCommand({...template, id: 'my model'}));
});

test('template catalogs, ModelScope mirror commands, and Engine LLM mapping stay consistent', () => {
  assert.equal(llmTemplates.length >= 7, true);
  assert.equal(platformTemplates.length >= 7, true);
  const msCpu = notebookChannels.find(item => item.provider === 'modelscope' && item.instance_type === 'cpu');
  const msCmd = buildBootstrapCommand(msCpu, {
    autoSync: true,
    useModelscopeMirror: true,
    withPanel: true,
    llmPreset: 'qwen4-uncen-cpu',
    tunnel: false,
  });
  assert.match(msCmd, /https:\/\/www\.modelscope\.cn\/wynx1123\/moss-kaggle\.git/);
  assert.match(msCmd, /--with-panel --llm-preset qwen4-uncen-cpu/);
  assert.doesNotMatch(msCmd, /--tunnel/);

  const hfTpl = llmTemplates.find(t => t.id === 'qwen3.5-4b-vision');
  assert.equal(modelTemplateBytes(hfTpl), hfTpl.files[0].size + hfTpl.mmproj.size);
  const hfMapped = templateToEngineLlm(hfTpl);
  assert.equal(hfMapped.source, 'hf');
  assert.equal(hfMapped.repo, 'unsloth/Qwen3.5-4B-GGUF');
  assert.equal(hfMapped.mmproj_filename, 'mmproj-F16.gguf');
  assert.equal(hfMapped.speculative_type, 'none');
  const mtpMapped = templateToEngineLlm({...hfTpl,context_length:524288,speculative_type:'draft-mtp',draft_tokens:3});
  assert.equal(mtpMapped.context_length,524288);
  assert.equal(mtpMapped.speculative_type,'draft-mtp');
  assert.equal(mtpMapped.draft_tokens,3);

  const msTpl = llmTemplates.find(t => t.id === 'qwen4-uncen-cpu');
  const msMapped = templateToEngineLlm(msTpl);
  assert.equal(msMapped.source, 'r2');
  assert.match(msMapped.url, /^https:\/\/modelscope\.cn\/models\/zonqio\/Qwen4-35B-A3B-Uncen-GGUF\/resolve\/master\//);
  assert.match(msMapped.mmproj_url, /mmproj-Qwen4-35B-A3B-f16\.gguf$/);

  const localCmd = buildLocalRunnerCommand(hfTpl, { withPanel: true, noSmoke: false });
  assert.equal(localCmd, 'python -m notebooks.llm_presets run qwen3.5-4b-vision --with-panel');
});

test('verified AMD recipe produces an unattended 512K MTP deployment with panel sources', () => {
  const channel = notebookChannels.find(c => c.provider === 'amd');
  const platform = platformTemplates.find(p => p.id === 'amd:gpu');
  const recipe = platform.recipes.find(r => r.id === 'amd-qwen4-512k-mtp');
  const tpl = llmTemplates.find(t => t.id === recipe.default_preset);
  const options = {...platform.default_options, ...recipe.default_options};
  const cmd = buildBootstrapCommand(channel, options);
  assert.equal(tpl.context_length,524288);
  assert.equal(tpl.speculative_type,'draft-mtp');
  assert.equal(tpl.draft_tokens,3);
  assert.equal(tpl.files.length,2);
  assert.match(cmd,/--with-panel --llm-preset qwen4-amd-verified --llm-source hf-mirror --download-connections 128/);
  assert.match(cmd,/'\/panel\/'/);
  assert.match(cmd,/sparse-checkout add --stdin/);
  assert.doesNotMatch(cmd,/'!\/panel\/'|--no-smoke|--tunnel|--builtin-models/);
  const mapped = templateToEngineLlm(tpl);
  assert.equal(mapped.speculative_type,'draft-mtp');
  assert.equal(mapped.context_length,524288);
});

test('MOSS image recipes retain all four verified weights and start ComfyUI without an inherited LLM', () => {
  const template = imageTemplates.find(item => item.id === 'moss-image-int8');
  assert.equal(template.files.length, 4);
  assert.equal(template.total_bytes, 16996851102);
  assert.equal(template.files.some(file => file.filename.startsWith('diffusion_models/')), true);
  assert.equal(template.files.some(file => file.filename.startsWith('text_encoders/')), true);
  assert.equal(template.files.some(file => file.filename.startsWith('vae/')), true);
  assert.equal(template.files.some(file => file.filename.startsWith('loras/')), true);
  assert.ok(template.files.every(file => /^[0-9a-f]{64}$/.test(file.sha256)));
  assert.equal(template.source, 'huggingface');
  assert.equal(template.files[0].filename, 'diffusion_models/moss_image_sft_int8_convrot.safetensors');
  for (const id of ['amd:gpu', 'modelscope:gpu', 'modelscope:amd']) {
    const platform = platformTemplates.find(item => item.id === id);
    const recipe = platform.recipes.find(item => item.image_preset === template.id);
    const options = platformRecipeOptions(platform, recipe);
    const channel = notebookChannels.find(item => `${item.provider}:${item.instance_type}` === id);
    const command = buildBootstrapCommand(channel, options);
    assert.equal(recipe.verified, false);
    assert.equal(options.llmOnly, false);
    assert.equal(options.llmPreset, '');
    assert.match(command, id === 'amd:gpu'
      ? /--with-panel --builtin-models --model-source huggingface --download-connections 128 --print-token\)$/
      : /--with-panel --builtin-models --model-source huggingface --print-token\)$/);
    assert.doesNotMatch(command, /--llm-preset|--llm-only|--with-llm|--tunnel/);
  }
});
