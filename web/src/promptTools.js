/**
 * Artist & Prompt Library composition helpers compatible with panel/artist_library.js
 * and panel/prompt_catalog.json.
 */

export function applyArtistPrompt(prompt, artist) {
  const base = String(prompt ?? '').trim();
  const fragment = artist?.prompt?.trim();
  if (!fragment) return base;
  const canonical = (value) => value.split(',').map((x) => x.trim()).join(',');
  if ((',' + canonical(base) + ',').includes(',' + canonical(fragment) + ',')) return base;
  return base ? `${base}, ${fragment}` : fragment;
}

export function resolveArtistReuse(item, entries) {
  const { artist, basePrompt, prompt } = item;
  const saved = typeof artist === 'string' ? { prompt: artist } : artist;
  const current = saved?.id && entries.find((entry) => entry.id === saved.id);
  // A storyboard can also have character tags that are absent from basePrompt.
  if (basePrompt && current && current.prompt === saved.prompt &&
      (!prompt || applyArtistPrompt(basePrompt, current) === prompt)) {
    return { prompt: basePrompt, artistId: current.id };
  }
  return { prompt: prompt || (basePrompt ? applyArtistPrompt(basePrompt, saved) : ''), artistId: null };
}

export function appendTagDedup(current, addition) {
  const add = String(addition || '').trim();
  if (!add) return String(current || '');
  const raw = String(current || '').trim();
  if (!raw) return add;
  const canonical = (v) => v.split(',').map((x) => x.trim().toLowerCase()).filter(Boolean);
  const existing = new Set(canonical(raw));
  const incoming = add.split(',').map((x) => x.trim()).filter(Boolean);
  const unique = incoming.filter((t) => !existing.has(t.toLowerCase()));
  if (!unique.length) return raw;
  return `${raw}, ${unique.join(', ')}`;
}

export function applyStyleTemplate(currentPositive, currentNegative, entry) {
  const posBase = String(currentPositive || '').trim();
  const tpl = String(entry?.prompt || '').trim();
  let nextPos = posBase;
  if (tpl) {
    if (tpl.includes('{prompt}')) {
      nextPos = tpl.replaceAll('{prompt}', posBase || 'anime illustration');
    } else {
      nextPos = appendTagDedup(posBase, tpl);
    }
  }
  const nextNeg = entry?.negative_prompt ? appendTagDedup(currentNegative, entry.negative_prompt) : String(currentNegative || '');
  return { prompt: nextPos, negative_prompt: nextNeg };
}

export function parseArtistImportText(text, filename = '') {
  if (typeof window !== 'undefined' && window.ArtistLibraryTools?.parse) {
    return window.ArtistLibraryTools.parse(text, filename);
  }
  const clean = String(text || '').replace(/^\uFEFF/, '').trim();
  if (!clean) throw new Error('导入内容为空');
  const hash = (value) => {
    let h = 2166136261;
    for (const c of value) h = Math.imul(h ^ c.codePointAt(0), 16777619);
    return (h >>> 0).toString(16);
  };
  const normalizeEntry = (raw, index) => {
    const obj = typeof raw === 'string' ? { prompt: raw } : raw;
    const prompt = String(obj?.prompt ?? obj?.artist_string ?? obj?.tags ?? obj?.value ?? '').trim();
    if (!prompt) throw new Error('画师串不能为空');
    const name = String(obj?.name ?? obj?.title ?? `画师串 ${index + 1}`).trim();
    return { id: 'artist:' + hash(name + '\n' + prompt), name, prompt };
  };
  if (/\.json$/i.test(filename) || /^[\[{]/.test(clean)) {
    try {
      const parsed = JSON.parse(clean);
      const rows = Array.isArray(parsed)
        ? parsed
        : parsed.entries || parsed.artists || parsed.styles || Object.entries(parsed).map(([name, prompt]) => ({ name, prompt }));
      return rows.map(normalizeEntry);
    } catch (e) {
      if (/\.json$/i.test(filename)) throw new Error('JSON 画师串格式错误：' + e.message);
    }
  }
  return clean
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter(Boolean)
    .map((line, i) => {
      const tab = line.indexOf('\t');
      return normalizeEntry(tab >= 0 ? { name: line.slice(0, tab), prompt: line.slice(tab + 1) } : { name: `画师串 ${i + 1}`, prompt: line }, i);
    });
}
