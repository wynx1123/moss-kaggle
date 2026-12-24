import test from 'node:test';
import assert from 'node:assert/strict';
import { parseBatchPrompts } from './promptParser.js';

test('parseBatchPrompts extracts markdown headings, prompts, negatives, and inline params while ignoring notes', () => {
  const md = `
### 分镜 1：屋顶对峙
> 说明：这段备注不能混进提示词
正向：1girl, rooftop at dusk, glowing lantern, cinematic lighting
负向：blurry, lowres
size: 896x1280, steps: 12, cfg: 2.5, seed: 424242

### 分镜 2：雨夜特写
Prompt: close-up portrait in neon rain, wet hair, sharp focus
Negative: bad hands, extra fingers
Steps: 10, Size: 1024x1024, lora_strength: 0.8
`;
  const items = parseBatchPrompts(md, { steps: 8, width: 1024, height: 1024 });
  assert.equal(items.length, 2);
  assert.equal(items[0].title, '分镜 1：屋顶对峙');
  assert.ok(!items[0].prompt.includes('备注'));
  assert.equal(items[0].width, 896);
  assert.equal(items[0].height, 1280);
  assert.equal(items[0].steps, 12);
  assert.equal(items[0].seed, '424242');
  assert.equal(items[1].lora_strength, 0.8);
  assert.equal(items[1].negative_prompt, 'bad hands, extra fingers');
});

test('parseBatchPrompts parses markdown tables', () => {
  const table = `
| 镜头 | 正向提示词 | 负向提示词 | 参数 |
| --- | --- | --- | --- |
| Shot A | sunset over sea, anime style | blurry | 1280x768 steps:8 |
| Shot B | forest temple, misty morning | text | 832x1248 steps:16 |
`;
  const items = parseBatchPrompts(table);
  assert.equal(items.length, 2);
  assert.equal(items[0].title, 'Shot A');
  assert.equal(items[0].width, 1280);
  assert.equal(items[1].steps, 16);
});
