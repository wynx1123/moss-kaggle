import test from 'node:test';
import assert from 'node:assert/strict';
import { zipSync } from 'fflate';
import { chatPayload, imagePayload, imageResult } from './externalApi.js';
import { createImageQueue } from './externalQueue.js';
import { buildUserMessageContent, streamChat } from './studioUtils.js';

const messages = [{ role: 'system', content: 'prompt' }, { role: 'user', content: buildUserMessageContent('question', ['data:image/png;base64,AAAA']) }, { role: 'assistant', content: 'answer' }];

test('native multimodal content and roles', () => {
  assert.deepEqual(chatPayload('openai', messages), { messages });
  const claude = chatPayload('claude', messages);
  assert.equal(claude.system, 'prompt');
  assert.equal(claude.messages[0].content[0].source.media_type, 'image/png');
  const gemini = chatPayload('gemini', messages);
  assert.equal(gemini.systemInstruction.parts[0].text, 'prompt');
  assert.equal(gemini.contents[0].parts[0].inlineData.data, 'AAAA');
  assert.equal(gemini.contents[1].role, 'model');
});

for (const [protocol, events] of Object.entries({
  claude: [{ type: 'content_block_delta', delta: { text: '回复' } }, { type: 'message_stop' }],
  gemini: [{ candidates: [{ content: { parts: [{ text: 'hidden', thought: true }, { text: '回复' }] }, finishReason: 'STOP' }] }],
  openai: [{ choices: [{ delta: { content: '回复' }, finish_reason: 'stop' }] }],
})) test(`stream ${protocol} without forwarding Studio identifiers`, async () => {
  const fetcher = async (path, request) => {
    assert.equal(path, 'api/studio/external/chat');
    assert.deepEqual(JSON.parse(request.body), { revision: 'one', payload: chatPayload(protocol, messages) });
    return new Response(events.map(event => `data: ${JSON.stringify(event)}\n\n`).join(''), { headers: { 'content-type': 'text/event-stream' } });
  };
  assert.equal(await streamChat({ messages, node_id: 'private', conversation_id: 'private' }, { fetcher, external: { protocol, revision: 'one' } }), '回复');
});

test('NAI v4 negative caption, seed zero, ZIP, JSON, OpenAI b64 and signed image downloads', async () => {
  const options = { prompt: 'sky', negative: 'blur', size: '832x1216', seed: 0 };
  const { parameters } = imagePayload({ protocol: 'nai', model: 'nai-diffusion-4-5-full' }, options);
  assert.equal(parameters.seed, 0);
  assert.equal(parameters.v4_negative_prompt.caption.base_caption, 'blur');
  assert.deepEqual(imagePayload({ protocol: 'openai' }, options), { prompt: 'sky', size: '832x1216' });
  const png = Buffer.from('\x89PNG\r\n\x1a\n', 'binary');
  const encoded = png.toString('base64');
  for (const response of [new Response(zipSync({ 'image.png': png })), Response.json({ images: [{ image: encoded }] }),
    Response.json({ data: [{ b64_json: encoded }] }), Response.json({ data: [{ url: 'https://cdn.example/test.png' }] })]) {
    const result = await imageResult(response, undefined, async (url, init) => {
      assert.equal(init.credentials, 'omit');
      assert.equal(init.redirect, 'error');
      return new Response(png);
    });
    assert.deepEqual(Buffer.from(await result.file.arrayBuffer()), png);
  }
  await assert.rejects(imageResult(Response.json({ data: [{ url: 'file:///test.png' }] })), /链接无效/);
});

test('concurrent batches respect a shared cap, isolate failures, cancel and keep snapshot seeds', async () => {
  let current = 0, peak = 0;
  const final = Promise.withResolvers();
  const queue = createImageQueue(async ({ id }, signal, saving) => {
    peak = Math.max(peak, ++current);
    await new Promise(resolve => setImmediate(resolve));
    current--;
    if (id === 2) throw new Error('rate limit');
    signal.throwIfAborted();
    saving();
    return { id };
  }, jobs => {
    if (jobs.length === 8 && jobs.every(job => ['done', 'failed', 'cancelled'].includes(job.status))) final.resolve(jobs);
  });
  queue.setLimit(4);
  queue.add({}, { seed: '0' }, 4);
  queue.add({}, { seed: '4' }, 4);
  queue.cancel(1);
  queue.cancel(6);
  const jobs = await final.promise;
  assert.equal(peak, 4);
  assert.deepEqual(jobs.map(job => job.status), ['cancelled', 'failed', 'done', 'done', 'done', 'cancelled', 'done', 'done']);
  assert.deepEqual(jobs.map(job => job.options.seed), [0,1,2,3,4,5,6,7]);
});
