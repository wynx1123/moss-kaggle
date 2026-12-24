/**
 * Mixed Markdown / Storyboard / WebUI Batch Prompt Parser.
 * Splits multi-shot scripts, code blocks, or parameter lists into structured generation items.
 */

const NOTE_LINE_RE = /^(?:>\s*|(?:说明|备注|思路|构图说明|镜头笔记|note|notes|comment|tip)\s*[:：])/i;
const HEADING_RE = /^#{1,4}\s+(.+)$/;
const NUMBERED_SHOT_RE = /^(?:(?:分镜|镜头|场景|画面|格|shot|scene|frame|panel)\s*#?\s*\d+[\s.:：\-—]*|\d+[.)、]\s+)(.*)$/i;
const POSITIVE_LABEL_RE = /^(?:正向(?:提示词)?|提示词|画面(?:描述)?|positive(?:\s*prompt)?|prompt)\s*[:：]\s*(.*)$/i;
const NEGATIVE_LABEL_RE = /^(?:负向(?:提示词)?|负面(?:提示词)?|反向(?:提示词)?|negative(?:\s*prompt)?|uc)\s*[:：]\s*(.*)$/i;

function extractInlineParams(text) {
  const params = {};
  const sizeMatch = text.match(/\b(\d{3,4})\s*[x×*]\s*(\d{3,4})\b/i);
  if (sizeMatch) {
    const w = Number(sizeMatch[1]);
    const h = Number(sizeMatch[2]);
    if (w >= 256 && w <= 2048 && h >= 256 && h <= 2048) {
      params.width = w;
      params.height = h;
    }
  }
  const stepsMatch = text.match(/(?:steps?|步数)\s*[:：=]\s*(\d{1,3})/i);
  if (stepsMatch) params.steps = Math.max(1, Math.min(50, Number(stepsMatch[1])));

  const cfgMatch = text.match(/(?:cfg(?:_scale)?|guidance(?:_scale)?|scale)\s*[:：=]\s*(\d+(?:\.\d+)?)/i);
  if (cfgMatch) params.cfg_scale = Math.max(0, Math.min(12, Number(cfgMatch[1])));

  const seedMatch = text.match(/(?:seed|种子)\s*[:：=]\s*(\d{1,20})/i);
  if (seedMatch) params.seed = seedMatch[1];

  const loraMatch = text.match(/(?:lora(?:_strength)?|lora权重)\s*[:：=]\s*(-?\d+(?:\.\d+)?)/i);
  if (loraMatch) params.lora_strength = Math.max(-4, Math.min(4, Number(loraMatch[1])));

  const shiftMatch = text.match(/(?:shift)\s*[:：=]\s*(\d+(?:\.\d+)?)/i);
  if (shiftMatch) params.shift = Number(shiftMatch[1]);

  return params;
}

function isPureParamLine(line) {
  return /^(?:steps?|步数|cfg|cfg_scale|scale|size|尺寸|分辨率|seed|种子|sampler|scheduler|shift|lora|lora_strength|model)\s*[:：=]/i.test(line.trim());
}

function parseTable(raw) {
  const lines = raw.split(/\r?\n/).map((l) => l.trim()).filter((l) => l.startsWith('|') && l.endsWith('|'));
  if (lines.length < 3) return [];
  const cells = (line) => line.slice(1, -1).split('|').map((c) => c.trim());
  const headers = cells(lines[0]).map((h) => h.toLowerCase());
  const sep = cells(lines[1]);
  if (!sep.every((c) => /^:?-+:?$/.test(c))) return [];

  const promptIdx = headers.findIndex((h) => /prompt|正向|画面|提示词/.test(h) && !/neg|负/.test(h));
  if (promptIdx < 0) return [];
  const negIdx = headers.findIndex((h) => /neg|负|uc/.test(h));
  const titleIdx = headers.findIndex((h) => /title|镜头|分镜|名称|编号|shot|scene/.test(h));
  const paramIdx = headers.findIndex((h) => /param|参数|尺寸|size|steps/.test(h));

  const items = [];
  for (let i = 2; i < lines.length; i += 1) {
    const row = cells(lines[i]);
    const prompt = (row[promptIdx] || '').trim();
    if (!prompt) continue;
    const extra = paramIdx >= 0 ? extractInlineParams(row[paramIdx] || '') : {};
    items.push({
      id: `shot-${items.length + 1}`,
      title: (titleIdx >= 0 && row[titleIdx]) || `分镜 ${items.length + 1}`,
      prompt,
      negative_prompt: negIdx >= 0 ? (row[negIdx] || '').trim() : '',
      ...extra,
    });
  }
  return items;
}

function parseSingleBlock(blockText, fallbackTitle) {
  const lines = blockText.split(/\r?\n/);
  let title = fallbackTitle;
  const posLines = [];
  const negLines = [];
  let mode = 'positive';
  let params = {};

  for (let rawLine of lines) {
    const line = rawLine.trim();
    if (!line || line === '---' || line === '***') continue;
    if (/^```/.test(line)) continue;
    if (NOTE_LINE_RE.test(line)) continue;

    const hMatch = line.match(HEADING_RE);
    if (hMatch) {
      title = hMatch[1].replace(/\*\*/g, '').trim();
      continue;
    }
    const negMatch = line.match(NEGATIVE_LABEL_RE);
    if (negMatch) {
      mode = 'negative';
      if (negMatch[1].trim()) negLines.push(negMatch[1].trim());
      continue;
    }
    const posMatch = line.match(POSITIVE_LABEL_RE);
    if (posMatch) {
      mode = 'positive';
      if (posMatch[1].trim()) posLines.push(posMatch[1].trim());
      continue;
    }
    if (isPureParamLine(line)) {
      params = { ...params, ...extractInlineParams(line) };
      continue;
    }
    const numMatch = !posLines.length && line.match(NUMBERED_SHOT_RE);
    if (numMatch && numMatch[1].trim()) {
      posLines.push(numMatch[1].trim());
      continue;
    }
    if (mode === 'negative') negLines.push(line);
    else posLines.push(line);
  }

  const prompt = posLines.join(', ').replace(/,\s*,+/g, ', ').trim();
  const negative_prompt = negLines.join(', ').replace(/,\s*,+/g, ', ').trim();
  if (!prompt) return null;
  return {
    title: title || fallbackTitle,
    prompt,
    negative_prompt,
    ...params,
  };
}

export function parseBatchPrompts(rawText, defaults = {}) {
  const text = String(rawText || '').replace(/^\uFEFF/, '').trim();
  if (!text) return [];

  // 1. Markdown table detection
  const tableItems = parseTable(text);
  if (tableItems.length > 0) {
    return tableItems.map((it, i) => ({
      ...defaults,
      ...it,
      id: `batch-${i + 1}`,
      enabled: true,
    }));
  }

  // 2. Split by Markdown headings, horizontal rules, or fenced code blocks
  const sections = [];
  const lines = text.split(/\r?\n/);
  let current = [];
  let inFence = false;

  const flush = () => {
    const joined = current.join('\n').trim();
    if (joined) sections.push(joined);
    current = [];
  };

  for (const line of lines) {
    const trimmed = line.trim();
    if (/^```/.test(trimmed)) {
      if (!inFence && current.length > 0 && !HEADING_RE.test(current[current.length - 1].trim())) {
        flush();
      }
      inFence = !inFence;
      if (!inFence) flush();
      continue;
    }
    if (!inFence && (HEADING_RE.test(trimmed) || /^[-*_]{3,}$/.test(trimmed))) {
      if (current.length > 0) flush();
      if (HEADING_RE.test(trimmed)) current.push(line);
      continue;
    }
    if (!inFence && !trimmed && current.length > 0) {
      // Blank line separates plain multi-paragraph prompts unless previous line was a heading or label
      const prev = current[current.length - 1].trim();
      const isContinuationHeader = HEADING_RE.test(prev) || POSITIVE_LABEL_RE.test(prev) || NEGATIVE_LABEL_RE.test(prev);
      const hasContent = current.some((l) => !HEADING_RE.test(l.trim()) && l.trim());
      if (!isContinuationHeader && hasContent && !lines.some((l) => HEADING_RE.test(l.trim()))) {
        flush();
        continue;
      }
    }
    current.push(line);
  }
  flush();

  const results = [];
  for (let i = 0; i < sections.length; i += 1) {
    const parsed = parseSingleBlock(sections[i], `分镜 ${results.length + 1}`);
    if (parsed) {
      results.push({
        width: defaults.width ?? 1024,
        height: defaults.height ?? 1024,
        steps: defaults.steps ?? 8,
        cfg_scale: defaults.cfg_scale ?? 1.0,
        lora_strength: defaults.lora_strength ?? 1.0,
        seed: defaults.seed ?? '',
        upscale: defaults.upscale ?? false,
        ...parsed,
        id: `batch-${results.length + 1}`,
        enabled: true,
      });
    }
  }
  return results;
}
