/**
 * Pure utility helpers for Koma Studio v2.2 Gallery, Project Folders,
 * Tagging, Cloud Share Links, and Client-Side Filtering.
 */
import { isVideoMedia } from './mediaUtils.js';

const CONTROL_CHARS_RE = /[\u0000-\u001f\u007f]/;
const SLASH_RE = /[/\\]/;
const RESERVED_PROJECT_NAMES = new Set(['.', '..', '__none__']);

export const MAX_PROJECT_NAME_LEN = 80;
export const MAX_TAGS_PER_ITEM = 30;
export const MAX_TAG_LEN = 40;

/**
 * Validates and normalizes a project folder name.
 * Trims whitespace, enforces 1..80 characters, and rejects slashes,
 * control characters, '.', '..', and '__none__'.
 */
export function validateProjectName(name) {
  const trimmed = String(name ?? '').trim();
  if (!trimmed) {
    return { ok: false, name: '', error: '项目名称不能为空' };
  }
  if (trimmed.length > MAX_PROJECT_NAME_LEN) {
    return { ok: false, name: '', error: `项目名称不能超过 ${MAX_PROJECT_NAME_LEN} 个字符` };
  }
  if (RESERVED_PROJECT_NAMES.has(trimmed)) {
    return { ok: false, name: '', error: '不能使用系统保留名称（. / .. / __none__）' };
  }
  if (SLASH_RE.test(trimmed)) {
    return { ok: false, name: '', error: '项目名称不能包含斜杠 / 或 \\' };
  }
  if (CONTROL_CHARS_RE.test(trimmed)) {
    return { ok: false, name: '', error: '项目名称不能包含控制字符' };
  }
  return { ok: true, name: trimmed, error: '' };
}

/**
 * Splits a tag input string (or array) by comma, Chinese comma, whitespace, or newline.
 * Trims, truncates each tag to <= 40 chars, deduplicates case-insensitively,
 * and limits to 30 tags.
 */
export function parseTagInput(text) {
  const rawParts = Array.isArray(text)
    ? text.flatMap((entry) => String(entry ?? '').split(/[,，\s\r\n]+/))
    : String(text ?? '').split(/[,，\s\r\n]+/);

  const result = [];
  const seen = new Set();
  for (const part of rawParts) {
    const clean = part.trim().slice(0, MAX_TAG_LEN).trim();
    if (!clean) continue;
    const key = clean.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    result.push(clean);
    if (result.length >= MAX_TAGS_PER_ITEM) break;
  }
  return result;
}

/**
 * Formats a public cloud image URL into direct URL, Markdown, or BBCode.
 */
export function formatShareLink(url, format = 'url', altText = 'MOSS image') {
  const cleanUrl = String(url ?? '').trim();
  if (!cleanUrl) return '';
  const fmt = String(format || 'url').trim().toLowerCase();
  if (fmt === 'markdown') {
    const safeAlt =
      String(altText ?? 'MOSS image')
        .replace(/[\r\n]+/g, ' ')
        .replace(/[\[\]]/g, '')
        .trim()
        .slice(0, 80) || 'MOSS image';
    return `![${safeAlt}](${cleanUrl})`;
  }
  if (fmt === 'bbcode') {
    return `[img]${cleanUrl}[/img]`;
  }
  return cleanUrl;
}

/**
 * Filters gallery items by query, provider, project folder, tag, favorite, and cloud sync state.
 * projectFilter supports 'all', '__none__' (uncategorized), or an exact project name.
 */
export function filterGalleryItems(
  items,
  {
    query = '',
    providerFilter = 'all',
    projectFilter = 'all',
    tagFilter = '',
    onlyFav = false,
    onlyCloud = false,
    mediaFilter = 'all',
  } = {},
) {
  if (!Array.isArray(items)) return [];
  const q = String(query ?? '').trim().toLowerCase();
  const tagLower = String(tagFilter ?? '').trim().toLowerCase();

  return items.filter((it) => {
    if (!it) return false;
    if (mediaFilter === 'video' && !isVideoMedia(it)) return false;
    if (mediaFilter === 'image' && isVideoMedia(it)) return false;
    if (providerFilter && providerFilter !== 'all' && (it.provider || 'kaggle') !== providerFilter) {
      return false;
    }

    const itemProject = String(it.project || '').trim();
    if (projectFilter === '__none__') {
      if (itemProject) return false;
    } else if (projectFilter && projectFilter !== 'all') {
      if (itemProject !== projectFilter) return false;
    }

    const tags = Array.isArray(it.tags) ? it.tags : [];
    if (tagLower && tagLower !== 'all') {
      if (!tags.some((t) => String(t || '').trim().toLowerCase() === tagLower)) {
        return false;
      }
    }

    if (onlyFav && !it.favorite) return false;
    if (onlyCloud && !it.cloud_url) return false;

    if (!q) return true;
    return (
      (it.prompt || '').toLowerCase().includes(q) ||
      (it.basePrompt || '').toLowerCase().includes(q) ||
      (it.wf || '').toLowerCase().includes(q) ||
      String(it.seed ?? '').toLowerCase().includes(q) ||
      (it.name || '').toLowerCase().includes(q) ||
      itemProject.toLowerCase().includes(q) ||
      tags.some((t) => String(t || '').toLowerCase().includes(q))
    );
  });
}

/**
 * Collects unique tags and counts across gallery items, sorted by frequency then name.
 */
export function collectGalleryTags(items) {
  if (!Array.isArray(items)) return [];
  const counts = new Map();
  for (const it of items) {
    if (!it || !Array.isArray(it.tags)) continue;
    const seenOnItem = new Set();
    for (const raw of it.tags) {
      const tag = String(raw || '').trim();
      if (!tag) continue;
      const key = tag.toLowerCase();
      if (seenOnItem.has(key)) continue;
      seenOnItem.add(key);
      const prev = counts.get(key);
      if (prev) prev.count += 1;
      else counts.set(key, { tag, count: 1 });
    }
  }
  return [...counts.values()].sort((a, b) => b.count - a.count || a.tag.localeCompare(b.tag, 'zh-CN'));
}

/**
 * Merges backend project summaries with live counts from current gallery items.
 */
export function mergeProjectSummaries(items, serverProjects = []) {
  const list = Array.isArray(items) ? items : [];
  const map = new Map();

  for (const proj of Array.isArray(serverProjects) ? serverProjects : []) {
    const name = typeof proj === 'string' ? proj.trim() : String(proj?.name || '').trim();
    if (!name) continue;
    map.set(name, {
      name,
      count: 0,
      serverCount: typeof proj === 'object' && Number.isFinite(proj?.count) ? proj.count : null,
      created_at: typeof proj === 'object' ? proj?.created_at : undefined,
    });
  }

  let uncategorized = 0;
  for (const it of list) {
    const p = String(it?.project || '').trim();
    if (!p) {
      uncategorized += 1;
      continue;
    }
    const existing = map.get(p);
    if (existing) {
      existing.count += 1;
    } else {
      map.set(p, { name: p, count: 1, serverCount: null });
    }
  }

  const projects = [...map.values()].map((p) => ({
    name: p.name,
    count: p.count > 0 || list.length > 0 ? p.count : (p.serverCount ?? 0),
    created_at: p.created_at,
  }));

  projects.sort((a, b) => a.name.localeCompare(b.name, 'zh-CN'));
  return { total: list.length, uncategorized, projects };
}
