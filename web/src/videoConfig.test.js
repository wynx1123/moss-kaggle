import test from 'node:test';
import assert from 'node:assert/strict';
import { exportVideoConfig, importVideoConfig, matchingVideoWorkflows, onlyH3Workflow, reuseVideoSettings, textToVideoDefaults, videoProbeStatus } from './videoConfig.js';

const form = {
  job_type: 'video', mode: 'ref2v', profile: 'minimax-h3', wf: 'video-workflow',
  width: 512, height: 896, frames: 124, fps: 24, steps: 20, cfg_scale: 3,
  vae_tiling: true, offload: true, prompt: 'private prompt', negative_prompt: 'private negative',
  seed: '12345', bindings: '{"prompt":{"node_id":"6","input":"text"}}',
  route_requirements: { node_id: 'private-node' }, api_key: 'private-key',
};

test('shared video configs retain portable settings and exclude user/private runtime data', () => {
  const config = exportVideoConfig(form);
  assert.deepEqual(config, { format: 'koma-video-config', version: 1, settings: {
    profile: 'minimax-h3', mode: 'ref2v', width: 512, height: 896, frames: 124, fps: 24,
    steps: 20, cfg_scale: 3, vae_tiling: true, offload: true,
  } });
  assert.doesNotMatch(JSON.stringify(config), /private|node_id|bindings|prompt/i);
  assert.deepEqual(importVideoConfig(JSON.stringify(config)), config.settings);
});

test('video workflow selection uses local capabilities, ready status and only native defaults', () => {
  const workflow = { name: 'minimax-h3-t2v', job_types: ['video'], profiles: ['minimax-h3'], modes: ['t2v'], ready: true };
  const alias = { ...workflow, name: 'local', defaults: { width: 832, height: 480, frames: 56, seed: 0, prompt: 'hidden' } };
  const other = { ...workflow, name: 'other', modes: ['storyboard'] };
  assert.deepEqual(matchingVideoWorkflows([other, alias, workflow], 't2v', 'minimax-h3'), [workflow, alias]);
  assert.equal(matchingVideoWorkflows([{ ...workflow, ready: false }, alias], 't2v', 'minimax-h3')[0], alias);
  assert.deepEqual(matchingVideoWorkflows([workflow, alias], 't2v', 'wan'), []);
  assert.deepEqual(textToVideoDefaults(alias), { width: 832, height: 480, frames: 56, fps: 24, seed: '0', steps: 20 });
  assert.deepEqual(textToVideoDefaults({default_parameters: {steps: 14}}), {width: 512, height: 896, frames: 124, fps: 24, seed: '1', steps: 14});
});

test('H3 reuse restores gallery dimensions and frame count without stale workflow data', () => {
  const gallery = {operation: 't2v', media_type: 'video', size: '832x480', frame_count: 56, fps: 24,
    steps: 12, seed: '18446744073709551615', prompt: 'A boat crosses a lake', wf: 'minimax-h3-t2v',
    url: '/private/path', bindings: {prompt: 'old'}, route_requirements: {node_id: 'private-node'}};
  const restored = reuseVideoSettings(gallery);
  assert.deepEqual(restored, {job_type: 'video', profile: 'minimax-h3', mode: 't2v', wf: gallery.wf,
    width: 832, height: 480, frames: 56, fps: 24, prompt: gallery.prompt, seed: gallery.seed, steps: 12});
  assert.deepEqual(reuseVideoSettings({...restored, bindings: {prompt: 'old'}}), restored);
  const legacy = reuseVideoSettings({operation: 't2v', size: 'bad', frame_count: 12, seed: 0});
  assert.equal(legacy.width, 512);assert.equal(legacy.height, 896);
  assert.equal(legacy.frames, 124);assert.equal(legacy.seed, '0');
  assert.equal(reuseVideoSettings(form), form);
});

test('only an unambiguous, ready text-only H3 node defaults to text-to-video', () => {
  const workflow = { name:'h3', ready:true, profiles:['minimax-h3'], modes:['t2v'], job_types:['video'] };
  const other = { ...workflow, name:'other', modes:['ref2v'] };
  assert.equal(onlyH3Workflow({media_workflows:[workflow, {...other,ready:false}]}), workflow);
  assert.equal(onlyH3Workflow({media_workflows:[workflow, {...other,job_types:['seedvr2']}]}), workflow);
  for (const media_workflows of [[],[other],[workflow,other],[{...workflow,ready:false}],[{...workflow,modes:['t2v','ref2v']}],[{...workflow,profiles:['wan']}]]) {
    assert.equal(onlyH3Workflow({media_workflows}), null);
  }
  assert.equal(onlyH3Workflow({available:false,media_workflows:[workflow]}), null);
});

test('FFmpeg probing fallback is usable and suppresses an unnecessary install hint', () => {
  const fallback={ffmpeg:true,ffprobe:false,probe_fallback:true,install_hint:'install tools'};
  assert.deepEqual(videoProbeStatus(fallback),{ready:true,label:'已启用 FFmpeg 回退',hint:''});
  assert.deepEqual(videoProbeStatus({...fallback,ffprobe:true}),{ready:true,label:'ffprobe ✓',hint:''});
  for (const missing of [{ffmpeg:false},{probe_fallback:false}]) {
    assert.deepEqual(videoProbeStatus({...fallback,...missing}),{ready:false,label:'ffprobe 缺失',hint:'install tools'});
  }
});

test('video config import rejects invalid envelopes, unknown private fields and unsupported model values', () => {
  const valid = exportVideoConfig(form);
  for (const input of ['{', null, [], { ...valid, api_key: 'secret' },
    { ...valid, settings: { ...valid.settings, node_id: 'secret' } },
    { ...valid, settings: { ...valid.settings, frames: 125 } },
    { ...valid, settings: { ...valid.settings, profile: 'unknown' } }]) {
    assert.throws(() => importVideoConfig(input));
  }
  assert.throws(() => exportVideoConfig({ ...form, fps: 16 }));
});

test('H3 text-to-video sharing omits controls the native workflow cannot consume', () => {
  const config = exportVideoConfig({ ...form, mode: 't2v', wf: 'minimax-h3-t2v' });
  assert.deepEqual(config.settings, { profile: 'minimax-h3', mode: 't2v', width: 512, height: 896, frames: 124, fps: 24, steps: 20 });
  assert.deepEqual(importVideoConfig(config), config.settings);
  for (const key of ['cfg_scale', 'vae_tiling', 'offload']) {
    assert.throws(() => importVideoConfig({ ...config, settings: { ...config.settings, [key]: form[key] } }));
  }
  assert.throws(() => exportVideoConfig({ ...form, mode: 't2v', profile: 'wan' }));
  assert.throws(() => exportVideoConfig({ ...form, mode: 't2v', frames: 3621 }));
});
