import test from 'node:test';
import assert from 'node:assert/strict';
import {
  identifyBase, makeLoraSlot, matchVersion, mergeCivitaiSlot, preflightLoras, rankVersions, searchParams, workflowMatch,
} from './civitaiLora.js';
import { buildLoraOverridesPayload, buildStoryboardLoraPayload, mergeWorkflowLoraSlots } from './loraSlots.js';

const file = { fileId: 3349094, size: 145157248, name: '35mm.safetensors', sha256: 'a'.repeat(64) };
const film = { modelId: 3035672, versionId: 3449403, name: 'MOSS 35mm', version: 'v1', baseModel: 'MOSS Image', files: [file], tags: ['film'], trainedWords: [] };
const context = {
  instance: 'instance', base_name: 'moss_image_sft_int8_convrot.safetensors', workflow_hash: '', can_clip: true,
  can_append: true, workflow_ready: true, active_loras: ['MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors'],
  items: [{ sha256: file.sha256, available: true, lora_name: 'moss/胶片.safetensors' }],
};
const slot = makeLoraSlot(film, file, context.items[0].lora_name, context, { node_id: 'primary', wf: null });
const snapshot = { wf: null, steps: 8, prompt: '山间雨夜，胶片风格', loras: buildLoraOverridesPayload([slot]) };

test('search uses explicit keywords or extracts only trusted Civitai identifiers', () => {
  assert.deepEqual(searchParams('胶片'), { query: '35mm' });
  assert.deepEqual(searchParams('水彩'), { query: 'watercolor' });
  assert.deepEqual(searchParams('Moss', 'tag'), { tag: 'Moss' });
  assert.deepEqual(searchParams(' 雨夜 ', 'username'), { username: '雨夜' });
  assert.deepEqual(searchParams('3449403', 'versionId'), { versionId: '3449403' });
  assert.deepEqual(searchParams('https://civitai.com/models/3035672/moss-35?modelVersionId=3449403&ignore=1'), { modelId: '3035672', versionId: '3449403' });
  assert.deepEqual(searchParams('civitai.com/api/download/models/3449403'), { versionId: '3449403' });
  assert.deepEqual(searchParams('www.civitai.com/models/42'), { modelId: '42' });
  for (const value of ['https://civitai.com.example.com/models/1', 'https://civitai.com/models/1?modelVersionId=invalid', 'https://x@civitai.com/models/1']) {
    assert.throws(() => searchParams(value));
  }
});

test('workflow filename governs architecture, variant and active accelerator checks', () => {
  assert.deepEqual(identifyBase('folder/Moss-大师pornmasterMoss_v1_int8_convrot.safetensors'), { family: 'MOSS Image', variant: 'SFT' });
  assert.equal(matchVersion(film, { base_name: 'custom.safetensors' }).uncertain, true);
  assert.match(matchVersion({ ...film, baseModel: 'SDXL 1.0' }, context).blocked, /SDXL/);
  assert.match(matchVersion({ ...film, versionId: 3412961 }, context).blocked, /Base/);
  assert.match(matchVersion({ ...film, versionId: 3414043 }, context).blocked, /Base/);
  assert.match(matchVersion({ ...film, versionId: 3429014 }, { base_name: 'moss_base.safetensors' }).blocked, /SFT/);
  assert.equal(matchVersion({ ...film, versionId: 3429070 }, context).label, 'MOSS Image · SFT');
  assert.match(matchVersion({ ...film, versionId: 3422966 }, context).blocked, /加速/);
  assert.match(matchVersion({ ...film, versionId: 3429070 }, { base_name: 'moss_image_base.safetensors' }).blocked, /SFT/);
});

test('alternative workflows require verified dependencies, a matching base and a live output path', () => {
  const check = patch => workflowMatch(film, file, { ...context, ...patch });
  assert.equal(check({}).local, slot.lora_name);
  assert.ok(!check({}).blocked);
  assert.match(check({ workflow_ready: false, workflow_reason: '缺少 VAE' }).blocked, /VAE/);
  assert.match(check({ can_append: false }).blocked, /挂载/);
  assert.match(check({ base_name: 'unknown.safetensors' }).blocked, /兼容性/);
  assert.match(check({ base_name: 'sdxl.safetensors' }).blocked, /SDXL/);
  assert.match(check({ items: [], free_bytes: 100 }).blocked, /空间/);
  assert.match(check({ active_loras: [slot.lora_name] }).blocked, /已有/);
});

test('version-specific MOSS targets and renamed acceleration files are checked', () => {
  const plain = { ...context, active_loras: [] };
  const base = { ...plain, base_name: 'moss_base.safetensors' };
  for (const version of ['MossSFT_8steps_dmd_latest', 'MOSS_Image_SFT_4_steps_v2', 'MOSS-SFT-Distill-4stepv3']) {
    assert.match(matchVersion({ ...film, version }, base).blocked, /SFT/);
  }
  assert.match(matchVersion({ ...film, version: 'MOSS-Base-Distill-4stepv1' }, plain).blocked, /Base/);
  assert.equal(matchVersion({ ...film, version: 'Base / SFT' }, plain).label, 'MOSS Image');
  const turbo = { ...film, version: 'MossSFT_8steps_dmd_latest' };
  assert.match(matchVersion(turbo, context).blocked, /加速/);
  const active = makeLoraSlot(turbo, file, 'civ_3478963_file.safetensors', plain, {});
  assert.match(matchVersion({ ...film, name: 'MOSS_Turbo' }, plain, [active]).blocked, /加速/);
});

test('existing Turbo weights block a second accelerator under original and installed filenames', () => {
  const turbo = { ...film, versionId: 3501275, name: 'Moss Image Turbo LoRas' };
  for (const filename of [
    'moss_sft_4step_chk60000_rank_64_lora_comfyui.safetensors',
    'sub/moss_image_sft_4stepakhaliq-4step_merge.safetensors',
    'lodestones-8-steps-dmd2-lora.safetensors',
    'sub\\civ_3478963_123_abc.safetensors',
    'civ_3501275_123_abc.safetensors',
    'civ_999999_123_dmd2.safetensors',
    'Turbo / SFT',
  ]) {
    const current = { ...context, active_loras: [filename] };
    assert.match(matchVersion(turbo, current).blocked, /加速/);
    assert.equal(matchVersion(film, current).blocked, undefined);
  }
  for (const filename of ['civ_35012750_1_abc.safetensors', 'turbo/civ_3449403_1_abc.safetensors', '4step-art.safetensors']) {
    assert.equal(matchVersion(turbo, { ...context, active_loras: [filename] }).blocked, undefined);
  }
});

test('Turbo labels retain the published step count and withhold unconfirmed variants', () => {
  const plain = { ...context, active_loras: [] };
  const turbo = { ...film, modelId: 3006599, name: 'Moss Image Turbo LoRas' };
  assert.match(matchVersion({ ...turbo, versionId: 3501275, version: 'MOSS-SFT-Distill-4stepv3' }, plain).label, /SFT · 4 步/);
  assert.match(matchVersion({ ...turbo, versionId: 3478963, version: 'MossSFT_8steps_dmd_latest' }, plain).label, /SFT · 8 步/);
  const unknown = { ...turbo, versionId: 3420002, version: 'kromoss_8_step_dmd2_v2' };
  assert.equal(matchVersion(unknown, plain).uncertain, true);
  assert.match(workflowMatch(unknown, file, plain).blocked, /无法确认/);
  assert.deepEqual(rankVersions([unknown], { context: plain, favorites: new Set(), available: new Map() }), []);
});

test('rank filters incompatible variants, explains a local prompt hit and deduplicates hashes', () => {
  const other = { ...film, name: 'contrast', tags: [], modelId: 1, versionId: 1, downloads: 90000, files: [{ ...file, sha256: 'b'.repeat(64) }] };
  const items = [other, film, { ...film, modelId: 2 }, { ...film, versionId: 3412961 }];
  const settings = { context, slots: [], prompt: snapshot.prompt, favorites: new Set([1]), available: new Map() };
  const ranked = rankVersions(items, settings);
  assert.deepEqual(ranked.map(item => item.modelId), [film.modelId, 1]);
  assert.ok(ranked[0].reasons.includes('匹配「胶片」'));
  assert.equal(rankVersions(items, { ...settings, prompt: '' })[0].versionId, 1);
  assert.deepEqual(rankVersions(items, { ...settings, context: null }), []);
  for (const patch of [{ workflow_ready: false }, { can_append: false }, { free_bytes: 10 }]) {
    assert.deepEqual(rankVersions(items, { ...settings, context: { ...context, ...patch } }), []);
  }
  assert.deepEqual(rankVersions([film], { ...settings, slots: [slot] }), []);
  assert.deepEqual(rankVersions([film], { ...settings, available: new Map([[file.sha256, context.active_loras[0]]]) }), []);
});

test('joining existing files preserves weights and leaves workflow slots intact', () => {
  const mounted = mergeCivitaiSlot([{ ...slot, strength_model: -0.25, strength_clip: 0.2, enabled: false }], slot);
  assert.equal(mounted.length, 1);
  assert.deepEqual(buildLoraOverridesPayload(mounted), [{ lora_name: slot.lora_name, strength_model: -0.25, strength_clip: 0.2, enabled: true }]);
  const builtin = [{ node_id: '5', lora_name: slot.lora_name }];
  assert.equal(mergeCivitaiSlot(builtin, slot), builtin);
  assert.deepEqual(mergeWorkflowLoraSlots([], mounted), mounted);
});

test('one check pins a whole batch and freezes full identities separately from generation slots', async () => {
  const checks = [];
  const output = await preflightLoras([snapshot, snapshot], [slot], true, async body => { checks.push(body); return context; });
  assert.deepEqual(checks, [{ node_id: 'primary', wf: null, steps: 8, workflow_values: undefined, files: [{ sha256: file.sha256, filename: file.name, size: file.size }] }]);
  assert.equal(output.length, 2);
  assert.equal(output[1].route_requirements.node_id, 'primary');
  assert.deepEqual(output[0].lora_context.files, [{ sha256: file.sha256, lora_name: slot.lora_name, versionId: film.versionId, fileId: file.fileId }]);
  assert.equal('lora_context' in snapshot, false);
  assert.equal('civitai' in output[0].loras[0], false);
});

test('storyboard LoRA preflight keeps edited shots reusable after a failed check', async () => {
  const shots = [snapshot, { ...snapshot, prompt: 'rainy night, neon reflections' }];
  const original = structuredClone(shots);
  await assert.rejects(preflightLoras(shots, [slot], true, async () => { throw new Error('network offline'); }), /network offline/);
  await assert.rejects(preflightLoras(shots, [slot], true, async () => ({ ...context, instance: 'new' })), /重启/);
  assert.deepEqual(shots, original);
  const retried = await preflightLoras(shots, [slot], true, async () => context);
  assert.deepEqual(retried.map(shot => shot.prompt), original.map(shot => shot.prompt));
  assert.ok(retried.every(shot => shot.lora_context.instance === context.instance));
});

test('only verified targets can be queued, even with a card or browser fallback', async () => {
  const fail = (snapshot, slots, report = context, durable = true) => preflightLoras([snapshot], slots, durable, async () => report);
  for (const patch of [{ instance: 'restarted' }, { workflow_hash: 'changed' }, { base_name: 'another' }, { items: [] }, { can_append: false }, { workflow_ready: false }]) {
    await assert.rejects(fail(snapshot, [slot], { ...context, ...patch }));
  }
  await assert.rejects(fail({ ...snapshot, wf: 'other' }, [slot]), /工作流已切换/);
  const routed = { ...snapshot, route_requirements: { node_id: 'worker' } };
  await assert.rejects(fail(routed, [slot]), /切换/);
  const externalSlot = { ...slot, civitai: { ...slot.civitai, node_id: 'worker' } };
  await assert.rejects(fail(routed, [externalSlot], context, false), /持久队列/);
  assert.equal((await fail(routed, [externalSlot]))[0].route_requirements.node_id, 'worker');
  const duplicate = buildStoryboardLoraPayload([slot], { loras: [{ name: slot.lora_name }] });
  await assert.rejects(fail({ ...snapshot, loras: duplicate }, [slot]), /重复/);
  await assert.rejects(fail(snapshot, [{ ...slot, strength_model: 0, strength_clip: 0.2 }]), /MODEL/);
  await assert.rejects(fail(snapshot, [{ ...slot, strength_model: 0 }]), /MODEL/);
  await assert.rejects(fail(snapshot, [{ ...slot, strength_clip: 6 }]), /权重/);
  await assert.rejects(fail({ ...snapshot, loras: Array(17).fill(slot) }, [slot]), /16/);
});

test('manual and disabled slots do not require a live Civitai node', async () => {
  const original = [{ wf: null, loras: [{ lora_name: 'manual.safetensors', enabled: true }] }];
  assert.equal(await preflightLoras(original, [{ ...slot, enabled: false }], false, () => assert.fail()), original);
});
