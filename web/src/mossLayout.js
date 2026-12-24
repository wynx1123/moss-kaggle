/**
 * MOSS Visual Coordinate Layout Compiler & Presets (Clean-room implementation).
 * Compiles interactive 2D region boxes into OpenMOSS abs_centralized yxyx single-line JSON.
 */

export const LAYOUT_ROLES = [
  { id: 'character', label: '角色', color: '#38bdf8' },
  { id: 'object', label: '物体 / 特写', color: '#f59e0b' },
  { id: 'text', label: '文字 / 气泡', color: '#a78bfa' },
];

export const TEXT_CONFLICT_PATTERNS = [
  /\btext\b/i,
  /\bspeech\s+bubbles?\b/i,
  /\bword\s+bubbles?\b/i,
  /\btypography\b/i,
  /\bletters?\b/i,
  /\bwords?\b/i,
  /\bcaptions?\b/i,
  /\bsubtitles?\b/i,
  /\bwatermark\b/i,
  /\bsignature\b/i,
  /\blogo\b/i,
];

export function snap16(value, min = 256, max = 2048) {
  const n = Number(value);
  if (!Number.isFinite(n)) return min;
  const clamped = Math.min(max, Math.max(min, n));
  return Math.max(min, Math.min(max, Math.round(clamped / 16) * 16));
}

export function clampRegion(region, width, height) {
  const w = Math.max(64, Number(width) || 1024);
  const h = Math.max(64, Number(height) || 1024);
  const x = Math.max(0, Math.min(w - 16, Math.round(Number(region.x) || 0)));
  const y = Math.max(0, Math.min(h - 16, Math.round(Number(region.y) || 0)));
  const rw = Math.max(16, Math.min(w - x, Math.round(Number(region.w) || 160)));
  const rh = Math.max(16, Math.min(h - y, Math.round(Number(region.h) || 160)));
  return {
    id: region.id || `box-${Math.random().toString(36).slice(2, 8)}`,
    role: ['character', 'object', 'text'].includes(region.role) ? region.role : 'character',
    label: String(region.label || '').trim(),
    description: String(region.description || '').trim(),
    text: String(region.text || '').trim(),
    panel: Number.isInteger(region.panel) ? region.panel : 1,
    x,
    y,
    w: rw,
    h: rh,
  };
}

/**
 * Convert top-left box (x, y, w, h) into OpenMOSS abs_centralized yxyx [y1, x1, y2, x2]
 * where (0, 0) is the canvas center.
 */
export function boxToCenteredYxyx(box, canvasWidth, canvasHeight) {
  const cx = canvasWidth / 2;
  const cy = canvasHeight / 2;
  const y1 = Math.round(box.y - cy);
  const x1 = Math.round(box.x - cx);
  const y2 = Math.round(box.y + box.h - cy);
  const x2 = Math.round(box.x + box.w - cx);
  return [y1, x1, y2, x2];
}

export function centeredYxyxToBox(bbox, canvasWidth, canvasHeight) {
  if (!Array.isArray(bbox) || bbox.length !== 4) return null;
  const [y1, x1, y2, x2] = bbox.map(Number);
  if ([y1, x1, y2, x2].some((v) => !Number.isFinite(v))) return null;
  const cx = canvasWidth / 2;
  const cy = canvasHeight / 2;
  return {
    x: Math.round(x1 + cx),
    y: Math.round(y1 + cy),
    w: Math.max(16, Math.round(x2 - x1)),
    h: Math.max(16, Math.round(y2 - y1)),
  };
}

export function compileMossLayout({ width, height, mode = 'single', globalDescription = '', regions = [] }) {
  const w = snap16(width, 256, 2048);
  const h = snap16(height, 256, 2048);
  const items = regions.map((raw, idx) => {
    const r = clampRegion(raw, w, h);
    const entry = {
      id: idx + 1,
      role: r.role,
      bbox: boxToCenteredYxyx(r, w, h),
      description: r.description || r.label || `${r.role} ${idx + 1}`,
    };
    if (r.role === 'text' && r.text) entry.text = r.text;
    if (mode === 'multi_panel') entry.panel = r.panel || 1;
    return entry;
  });

  const payload = {
    layout_mode: mode === 'multi_panel' ? 'multi_panel' : 'single',
    canvas: { width: w, height: h },
    bbox_coord_space: 'abs_centralized',
    bbox_format: 'yxyx',
    ...(globalDescription.trim() ? { scene: globalDescription.trim() } : {}),
    regions: items,
  };
  return JSON.stringify(payload);
}

export function parseMossLayout(text) {
  if (typeof text !== 'string' || !text.trim()) return null;
  const trimmed = text.trim();
  let candidate = null;
  const start = trimmed.indexOf('{');
  const end = trimmed.lastIndexOf('}');
  if (start < 0 || end <= start) return null;
  try {
    candidate = JSON.parse(trimmed.slice(start, end + 1));
  } catch {
    return null;
  }
  if (!candidate || candidate.bbox_coord_space !== 'abs_centralized' || !Array.isArray(candidate.regions)) {
    return null;
  }
  const width = snap16(candidate.canvas?.width || 1024);
  const height = snap16(candidate.canvas?.height || 1024);
  const regions = [];
  for (let i = 0; i < candidate.regions.length; i += 1) {
    const item = candidate.regions[i];
    const box = centeredYxyxToBox(item?.bbox, width, height);
    if (!box) continue;
    regions.push(
      clampRegion(
        {
          id: `parsed-${i + 1}`,
          role: item.role,
          label: item.label || item.text || item.description?.slice(0, 18) || `区域 ${i + 1}`,
          description: item.description || '',
          text: item.text || '',
          panel: Number.isInteger(item.panel) ? item.panel : 1,
          ...box,
        },
        width,
        height,
      ),
    );
  }
  return {
    width,
    height,
    mode: candidate.layout_mode === 'multi_panel' ? 'multi_panel' : 'single',
    globalDescription: candidate.scene || '',
    regions,
  };
}

export function detectOutOfBounds(regions, width, height) {
  return regions.filter(
    (r) => r.x < 0 || r.y < 0 || r.x + r.w > width || r.y + r.h > height,
  );
}

export function rescaleLayoutToCanvas(layout, nextWidth, nextHeight) {
  const targetW = snap16(nextWidth);
  const targetH = snap16(nextHeight);
  const scaleX = targetW / Math.max(1, layout.width);
  const scaleY = targetH / Math.max(1, layout.height);
  return {
    ...layout,
    width: targetW,
    height: targetH,
    regions: layout.regions.map((r) =>
      clampRegion(
        {
          ...r,
          x: Math.round(r.x * scaleX),
          y: Math.round(r.y * scaleY),
          w: Math.max(32, Math.round(r.w * scaleX)),
          h: Math.max(32, Math.round(r.h * scaleY)),
        },
        targetW,
        targetH,
      ),
    ),
  };
}

export function cleanTextConflictsFromNegative(negativePrompt) {
  const raw = String(negativePrompt || '');
  if (!raw.trim()) return { cleaned: '', removed: [] };
  const removed = [];
  const kept = [];
  for (const part of raw.split(',')) {
    const token = part.trim();
    if (!token) continue;
    if (TEXT_CONFLICT_PATTERNS.some((re) => re.test(token))) {
      removed.push(token);
    } else {
      kept.push(token);
    }
  }
  return { cleaned: kept.join(', '), removed };
}

export function hasTextRegion(regions) {
  return Array.isArray(regions) && regions.some((r) => r.role === 'text');
}

export const MOSS_LAYOUT_PRESETS = [
  {
    id: 'guochao-calligraphy',
    name: '国潮书法海报',
    mode: 'single',
    width: 896,
    height: 1280,
    globalDescription: 'Chinese ink-wash editorial poster, vermilion seal accents, dramatic rim light',
    regions: [
      { id: 'gc-1', role: 'text', label: '主标题书法', text: '山海长明', description: 'Bold vertical brush calligraphy title in gold ink', x: 592, y: 80, w: 224, h: 480 },
      { id: 'gc-2', role: 'character', label: '主角立绘', description: 'Elegant swordswoman in flowing hanfu holding lantern, centered heroic pose', x: 144, y: 272, w: 560, h: 880 },
      { id: 'gc-3', role: 'object', label: '朱砂印章', description: 'Traditional red lacquer seal stamp at bottom left', x: 80, y: 1024, w: 144, h: 144 },
    ],
  },
  {
    id: 'cinema-keyvisual',
    name: '电影主视觉海报',
    mode: 'single',
    width: 896,
    height: 1280,
    globalDescription: 'Cinematic anime film key visual, golden hour atmospheric haze, 35mm lens flare',
    regions: [
      { id: 'ck-1', role: 'character', label: '中心主角', description: 'Young traveler looking toward glowing horizon, wind-swept coat', x: 176, y: 176, w: 544, h: 752 },
      { id: 'ck-2', role: 'object', label: '远景地标', description: 'Floating monolithic tower above clouds in warm sunset light', x: 544, y: 96, w: 288, h: 352 },
      { id: 'ck-3', role: 'text', label: '片名主标', text: 'THE LAST HORIZON', description: 'Clean cinema serif title block centered along bottom third', x: 128, y: 992, w: 640, h: 176 },
    ],
  },
  {
    id: 'magazine-cover',
    name: '潮流杂志封面',
    mode: 'single',
    width: 896,
    height: 1280,
    globalDescription: 'High-fashion glossy editorial magazine cover, crisp studio key lighting',
    regions: [
      { id: 'mc-1', role: 'text', label: '刊头 Logo', text: 'MOSS VOL.09', description: 'Ultra-bold modernist editorial masthead across top edge', x: 64, y: 48, w: 768, h: 176 },
      { id: 'mc-2', role: 'character', label: '封面人物', description: 'Stylish anime model portrait in avant-garde streetwear looking at camera', x: 192, y: 208, w: 576, h: 992 },
      { id: 'mc-3', role: 'text', label: '专题导语', text: 'AUTUMN LIGHT & INK', description: 'Left-aligned editorial cover lines with crisp hierarchy', x: 48, y: 784, w: 288, h: 320 },
    ],
  },
  {
    id: 'manga-burst-3',
    name: '破框爆裂三格',
    mode: 'multi_panel',
    width: 896,
    height: 1280,
    globalDescription: 'Dynamic Japanese comic page, crisp ink lineart, screentone contrast, dramatic speed lines',
    regions: [
      { id: 'mb-1', role: 'character', panel: 1, label: '顶格远景', description: 'Wide establishing panel of rooftop showdown at dusk', x: 48, y: 48, w: 800, h: 352 },
      { id: 'mb-2', role: 'character', panel: 2, label: '中格破框特写', description: 'Explosive close-up breaking panel border with motion blur', x: 48, y: 432, w: 512, h: 464 },
      { id: 'mb-3', role: 'text', panel: 2, label: '台词气泡', text: '就是现在！', description: 'Jagged action speech bubble with bold comic lettering', x: 592, y: 464, w: 256, h: 208 },
      { id: 'mb-4', role: 'object', panel: 3, label: '底格收尾', description: 'Aftermath wide panel showing sparks drifting into night sky', x: 48, y: 928, w: 800, h: 304 },
    ],
  },
  {
    id: 'manga-left-col-4',
    name: '左通栏四格张力',
    mode: 'multi_panel',
    width: 896,
    height: 1280,
    globalDescription: 'Full-color anime manga page with asymmetric left tall column and three right story beats',
    regions: [
      { id: 'ml-1', role: 'character', panel: 1, label: '左通栏主角色', description: 'Tall vertical full-body character panel on left side', x: 48, y: 48, w: 320, h: 1184 },
      { id: 'ml-2', role: 'character', panel: 2, label: '右上分镜', description: 'Eye close-up expressing sudden realization', x: 400, y: 48, w: 448, h: 368 },
      { id: 'ml-3', role: 'object', panel: 3, label: '右中道具', description: 'Glowing pocket watch held in gloved hand', x: 400, y: 448, w: 448, h: 368 },
      { id: 'ml-4', role: 'text', panel: 4, label: '右下台词格', text: '时间不多了。', description: 'Quiet dialogue panel with clean speech balloon', x: 400, y: 848, w: 448, h: 384 },
    ],
  },
  {
    id: 'split-contrast-2',
    name: '撞色双格封面',
    mode: 'multi_panel',
    width: 1024,
    height: 1024,
    globalDescription: 'Bold graphic novel split cover, warm amber left panel vs deep cyan night right panel',
    regions: [
      { id: 'sc-1', role: 'character', panel: 1, label: '左格暖色角色', description: 'Side profile character bathed in warm amber sunset light', x: 48, y: 64, w: 432, h: 896 },
      { id: 'sc-2', role: 'character', panel: 2, label: '右格冷色角色', description: 'Mirrored counterpart character in cool cyan moonlight rain', x: 544, y: 64, w: 432, h: 896 },
      { id: 'sc-3', role: 'text', panel: 1, label: '居中副标', text: 'DAY / NIGHT', description: 'Minimalist split typography badge across center seam', x: 336, y: 816, w: 352, h: 112 },
    ],
  },
];
