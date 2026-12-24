/**
 * MOSS Generation Profiles, Aspect Ratios & Parameter Guardrails.
 */

export const MAX_PIXELS = 1536 * 1536; // Matches koma_api.py area bound (2,359,296)
export const MAX_UINT64 = 18446744073709551615n;

/**
 * Strictly validates an optional uint64 decimal seed string and expands it across `count` batch shots.
 * Rejects partial numbers, decimals, negatives, and batch increments that would overflow uint64.
 */
export function parseAndExpandSeeds(rawSeed, count = 1) {
  const n = Math.max(1, Math.min(4, Number(count) || 1));
  const text = String(rawSeed ?? '').trim();
  if (!text) return Array.from({ length: n }, () => '');
  if (!/^[0-9]{1,20}$/.test(text)) {
    throw new Error('种子须为 0–18446744073709551615 之间的非负整数');
  }
  const base = BigInt(text);
  if (base < 0n || base > MAX_UINT64) {
    throw new Error('种子超出 64 位无符号整数范围');
  }
  if (base + BigInt(n - 1) > MAX_UINT64) {
    throw new Error(`连续生成 ${n} 张时种子递增将超出 64 位上限，请调小起始种子`);
  }
  return Array.from({ length: n }, (_, i) => (base + BigInt(i)).toString());
}

export const MOSS_PROFILES = {
  dmd8: {
    id: 'dmd8',
    name: 'MOSS 8步极速',
    badge: '内置 DMD',
    summary: '推荐默认配置：6 LoRA 8 步加速，T4 热生成约 14–20 秒。',
    defaults: { steps: 8, cfg_scale: 1.0, shift: 3.0, lora_strength: 1.0, width: 1024, height: 1024 },
  },
  base: {
    id: 'base',
    name: 'MOSS Base',
    badge: '厚涂高张力',
    summary: '适合自定义 Base 工作流：色彩笔触更厚重，建议高 Shift（4.5–6.0）与 30+ 步。',
    defaults: { steps: 32, cfg_scale: 3.5, shift: 5.0, lora_strength: 1.0, width: 896, height: 1280 },
  },
  sft: {
    id: 'sft',
    name: 'MOSS SFT',
    badge: '构图/分镜稳',
    summary: '适合自定义 SFT / 坐标排版工作流：肢体与文字排版更稳，建议 Shift 3.0–4.0。',
    defaults: { steps: 28, cfg_scale: 3.2, shift: 3.5, lora_strength: 1.0, width: 832, height: 1248 },
  },
};

export const ASPECT_PRESETS = [
  { id: '1:1', label: '1:1 方图', sizes: { std: [1024, 1024], hd: [1280, 1280], max: [1536, 1536] } },
  { id: '2:3', label: '2:3 竖版', sizes: { std: [832, 1248], hd: [960, 1440], max: [1152, 1728] } },
  { id: '3:2', label: '3:2 横版', sizes: { std: [1248, 832], hd: [1440, 960], max: [1728, 1152] } },
  { id: '3:4', label: '3:4 海报', sizes: { std: [896, 1184], hd: [1024, 1360], max: [1248, 1664] } },
  { id: '4:3', label: '4:3 画幅', sizes: { std: [1184, 896], hd: [1360, 1024], max: [1664, 1248] } },
  { id: '9:16', label: '9:16 手机', sizes: { std: [768, 1344], hd: [896, 1600], max: [1088, 1920] } },
  { id: '16:9', label: '16:9 宽屏', sizes: { std: [1344, 768], hd: [1600, 896], max: [1920, 1088] } },
];

export const RESOLUTION_TIERS = [
  { id: 'std', label: '标准 1K' },
  { id: 'hd', label: '高清 1.5K' },
  { id: 'max', label: '极限 2K' },
];

export function fitWithinMaxPixels(width, height, maxPixels = MAX_PIXELS) {
  let w = Math.max(256, Math.min(2048, Math.round(Number(width) || 1024)));
  let h = Math.max(256, Math.min(2048, Math.round(Number(height) || 1024)));
  w = Math.round(w / 16) * 16;
  h = Math.round(h / 16) * 16;
  if (w * h > maxPixels) {
    const scale = Math.sqrt(maxPixels / (w * h));
    w = Math.max(256, Math.floor((w * scale) / 16) * 16);
    h = Math.max(256, Math.floor((h * scale) / 16) * 16);
  }
  return { width: w, height: h };
}

export function evaluateParamWarnings(params, profileId = 'dmd8') {
  const warnings = [];
  const w = Number(params.width) || 0;
  const h = Number(params.height) || 0;
  const steps = Number(params.steps) || 0;
  const cfg = Number(params.cfg_scale);
  const shift = Number(params.shift);
  const prompt = String(params.prompt || '');
  const neg = String(params.negative_prompt || '');

  if (w < 256 || w > 2048 || h < 256 || h > 2048) {
    warnings.push({ level: 'error', code: 'dim-range', text: '宽高须在 256–2048 px 之间。' });
  } else if (w % 16 !== 0 || h % 16 !== 0) {
    warnings.push({ level: 'warn', code: 'dim-align', text: '宽高不是 16 的倍数，提交时会被后端自动对齐。' });
  }

  const pixels = w * h;
  if (pixels > MAX_PIXELS) {
    warnings.push({
      level: 'error',
      code: 'area-limit',
      text: `当前画布像素积 ${(pixels / 1e6).toFixed(2)} MP 超过接口上限（2.36 MP / 1536²），需等比缩小后再提交。`,
    });
  } else if (pixels > 1_850_000) {
    warnings.push({
      level: 'warn',
      code: 'vram-high',
      text: `画布像素积 ${(pixels / 1e6).toFixed(2)} MP，在 16GB T4 上显存压力较大，建议优先用标清生成再开启放大。`,
    });
  }

  if (profileId === 'base') {
    if (Number.isFinite(shift) && shift < 4.3) {
      warnings.push({ level: 'warn', code: 'base-shift', text: 'MOSS Base 建议 Shift ≥ 4.3（常用 4.5–5.5），偏低容易发灰。' });
    }
    if (steps > 0 && steps < 24) {
      warnings.push({ level: 'warn', code: 'base-steps', text: 'MOSS Base 非蒸馏模型建议步数 ≥ 28，当前步数偏低。' });
    }
    if (Number.isFinite(cfg) && cfg < 2.8) {
      warnings.push({ level: 'warn', code: 'base-cfg', text: 'MOSS Base 建议 CFG 3.0–4.0，过低可能构图松散。' });
    }
  } else if (profileId === 'sft') {
    if (Number.isFinite(shift) && (shift > 4.3 || shift < 2.4)) {
      warnings.push({ level: 'warn', code: 'sft-shift', text: 'MOSS SFT 建议 Shift 保持在 2.5–4.2 之间，过高易出现过曝伪影。' });
    }
  }

  if (prompt.includes('"bbox_coord_space"') && /\b(text|speech\s+bubbles?|typography|watermark)\b/i.test(neg)) {
    warnings.push({
      level: 'warn',
      code: 'layout-neg-conflict',
      text: '正向提示词包含 MOSS 排版 JSON，但负向词仍含 text / watermark 等词，可能抑制排版文字渲染。',
    });
  }

  return warnings;
}
