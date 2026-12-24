import test from 'node:test';
import assert from 'node:assert/strict';
import { buildLoraOverridesPayload, buildStoryboardLoraPayload, mergeWorkflowLoraSlots } from './loraSlots.js';

test('mergeWorkflowLoraSlots preserves per-node toggles and extra dynamic tail LoRAs', () => {
  const discovered = [
    { node_id: '10', class_type: 'LoraLoaderModelOnly', lora_name: 'style_a.safetensors', strength_model: 1.0, strength_clip: null, enabled: true },
    { node_id: '11', class_type: 'LoraLoader', lora_name: 'detail.safetensors', strength_model: 0.7, strength_clip: 0.5, enabled: true },
  ];
  const previous = [
    { node_id: '10', lora_name: 'style_a.safetensors', strength_model: 0.6, enabled: false },
    { id: 'extra-1', lora_name: 'extra_tail.safetensors', strength_model: 0.85, strength_clip: 0, enabled: true },
  ];
  const merged = mergeWorkflowLoraSlots(discovered, previous);
  assert.equal(merged.length, 3);
  assert.equal(merged[0].enabled, false);
  assert.equal(merged[0].strength_model, 0.6);
  assert.equal(merged[1].enabled, true);
  assert.equal(merged[2].lora_name, 'extra_tail.safetensors');
});

test('storyboard LoRAs replace previous character slots regardless of the mounting mode', () => {
  const style = {node_id:'10',lora_name:'style.safetensors',strength_model:0.4,enabled:true};
  const current = {id:'current',loras:[{name:'hero.safetensors',strength:0.7}]};
  assert.deepEqual(buildStoryboardLoraPayload([style],current), [
    {node_id:'10',lora_name:'style.safetensors',strength_model:0.4,enabled:true},
    {lora_name:'hero.safetensors',strength_model:0.7,strength_clip:0.7,enabled:true},
  ]);
  const old = {lora_name:'old.safetensors',strength_model:1,enabled:true,character_card_id:'old'};
  const mounted = {...old,lora_name:'hero.safetensors',character_card_id:'current'};
  assert.deepEqual(buildStoryboardLoraPayload([style,old,mounted],current),buildStoryboardLoraPayload([style],current));
  assert.deepEqual(buildStoryboardLoraPayload([style,old],{id:'empty',loras:[]}),buildLoraOverridesPayload([style]));
  assert.deepEqual(buildStoryboardLoraPayload([style],null),buildLoraOverridesPayload([style]));
});

test('buildLoraOverridesPayload clamps strengths and omits disabled dynamic extras', () => {
  const payload = buildLoraOverridesPayload([
    { node_id: '10', lora_name: 'a.safetensors', strength_model: 5.5, enabled: true },
    { node_id: '11', lora_name: 'b.safetensors', strength_model: 0.8, enabled: false },
    { lora_name: 'disabled_extra.safetensors', strength_model: 1.0, enabled: false },
    { lora_name: 'sub\\tail.safetensors', strength_model: 0.75, strength_clip: 0.25, enabled: true },
  ]);
  assert.equal(payload.length, 3);
  assert.equal(payload[0].strength_model, 4);
  assert.equal(payload[1].enabled, false);
  assert.equal(payload[2].lora_name, 'sub/tail.safetensors');
  assert.equal(payload[2].strength_clip, 0.25);
});
