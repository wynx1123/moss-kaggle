import { unzipSync } from 'fflate';

export const services = {
  chat: {
    openai: ['OpenAI', 'https://api.openai.com/v1', 'gpt-4.1-mini', '/chat/completions'],
    claude: ['Claude', 'https://api.anthropic.com/v1', 'claude-sonnet-4-6', '/messages'],
    gemini: ['Gemini', 'https://generativelanguage.googleapis.com/v1beta', 'gemini-2.5-flash', '/models/{模型}:streamGenerateContent'],
  },
  image: {
    openai: ['OpenAI Images', 'https://api.openai.com/v1', 'gpt-image-1', '/images/generations'],
    nai: ['NovelAI (NAI)', 'https://image.novelai.net', 'nai-diffusion-4-5-full', '/ai/generate-image'],
  },
};

export function chatPayload(protocol, messages) {
  if (protocol === 'openai') return { messages };
  const system = messages.filter(message => message.role === 'system').map(message => message.content).join('\n');
  const turns = messages.filter(message => message.role !== 'system');
  const claude = protocol === 'claude';
  const contents = turns.map(({ role, content }) => {
    const parts = (Array.isArray(content) ? content : [{ type: 'text', text: content }]).map(part => {
      if (part.type === 'text') return claude ? { type: 'text', text: part.text } : { text: part.text };
      const match = /^data:(image\/(?:png|jpeg|webp|gif));base64,([a-zA-Z0-9+/=]+)$/.exec(part.image_url?.url);
      if (!match) throw new Error('外部对话仅支持上传的图片');
      return claude ? { type: 'image', source: { type: 'base64', media_type: match[1], data: match[2] } }
        : { inlineData: { mimeType: match[1], data: match[2] } };
    });
    return claude ? { role, content: parts } : { role: role === 'assistant' ? 'model' : 'user', parts };
  });
  if (claude) return { system, messages: contents };
  return { ...(system ? { systemInstruction: { parts: [{ text: system }] } } : {}), contents };
}

export function chatEvent(protocol, value) {
  if (value.error || value.type === 'error') throw new Error('外部对话返回错误，请检查模型、权限或额度');
  if (protocol === 'claude') {
    const text = value.delta?.text ?? value.content_block?.text ?? value.content?.map(part => part.text || '').join('');
    return { text, done: value.type === 'message_stop' };
  }
  if (protocol === 'gemini') {
    const candidate = value.candidates?.[0];
    if (value.promptFeedback?.blockReason || ['SAFETY', 'RECITATION', 'BLOCKLIST', 'PROHIBITED_CONTENT'].includes(candidate?.finishReason)) {
      throw new Error('Gemini 未返回此内容，请调整输入');
    }
    const text = candidate?.content?.parts?.filter(part => !part.thought).map(part => part.text || '').join('');
    return { text, finished: Boolean(candidate?.finishReason) };
  }
  const choice = value.choices?.[0];
  return { text: choice?.delta?.content ?? choice?.message?.content ?? '', done: false, finished: Boolean(choice?.finish_reason) };
}

export function imagePayload(config, options) {
  const { prompt, size, negative, steps, scale, seed } = options;
  if (config.protocol === 'openai') return { prompt, size };
  const [width, height] = size.split('x').map(Number);
  const parameters = { width, height, steps, scale, seed, negative_prompt: negative, sampler: 'k_euler_ancestral',
    noise_schedule: 'karras', n_samples: 1, ucPreset: 0, qualityToggle: false, params_version: 3 };
  if (/nai-diffusion-4/.test(config.model)) {
    parameters.v4_prompt = { caption: { base_caption: prompt, char_captions: [] }, use_coords: false, use_order: true };
    parameters.v4_negative_prompt = { caption: { base_caption: negative, char_captions: [] } };
    parameters.characterPrompts = [];
  }
  return { input: prompt, parameters };
}

const maxImage = 32 * 1024 * 1024;
async function readBytes(response, limit) {
  const reader = response.body?.getReader();
  if (!reader) throw new Error('外部 API 未返回图片');
  const chunks = [];
  let total = 0;
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      total += value.length;
      if (total > limit) throw new Error('外部图片过大，单张上限为 32 MB');
      chunks.push(value);
    }
  } finally { await reader.cancel().catch(() => {}); }
  return new Uint8Array(await new Blob(chunks).arrayBuffer());
}

export async function imageResult(response, signal, fetcher = fetch) {
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(error.error || `外部生图失败（HTTP ${response.status}）`);
  }
  const json = response.headers.get('content-type')?.includes('application/json');
  let bytes = await readBytes(response, json ? 45 * 1024 * 1024 : maxImage);
  if (json) {
    const result = JSON.parse(new TextDecoder().decode(bytes));
    const item = result.data?.[0] ?? result.images?.[0];
    const encoded = typeof item === 'string' ? item : item?.b64_json || item?.image;
    if (encoded) {
      const data = atob(encoded.replace(/^data:image\/[\w+.-]+;base64,/, ''));
      bytes = new Uint8Array(data.length);
      for (let index = 0; index < data.length; index++) bytes[index] = data.charCodeAt(index);
    } else if (item?.url) {
      const url = new URL(item.url);
      if (url.protocol !== 'https:' || url.username || url.password) throw new Error('外部图片链接无效');
      let download;
      try { download = await fetcher(url.href, { signal, credentials: 'omit', referrerPolicy: 'no-referrer', redirect: 'error' }); }
      catch { signal?.throwIfAborted(); }
      if (!download?.ok) return { url: url.href };
      bytes = await readBytes(download, maxImage);
    } else throw new Error('外部生图未返回图片，请检查模型和提示词');
  }
  if (bytes[0] === 80 && bytes[1] === 75) {
    let selected = false;
    const files = unzipSync(bytes, { filter: entry => {
      if (selected || !/\.(png|jpe?g|webp)$/i.test(entry.name) || entry.originalSize > maxImage) return false;
      selected = true;
      return true;
    } });
    bytes = Object.values(files)[0];
  }
  if (!bytes?.length || bytes.length > maxImage) throw new Error('未找到 32 MB 以内的图片');
  const header = String.fromCharCode(...bytes.subarray(0, 12));
  const type = header.startsWith('\x89PNG\r\n\x1a\n') ? 'png' : header.startsWith('\xff\xd8\xff') ? 'jpeg'
    : header.startsWith('RIFF') && header.endsWith('WEBP') ? 'webp' : '';
  if (!type) throw new Error('外部图片格式无效，需要 PNG、JPEG 或 WebP');
  return { file: new File([bytes], `external.${type}`, { type: `image/${type}` }) };
}
