/**
 * Disconnect recovery & recent-result deduplication (M1).
 *
 * When a browser tab disconnects or a phone locks mid-generation, the gateway
 * still finishes the accepted GPU job, saves the PNG, and exposes it through
 * `/api/recent-results`. This module reconciles those results into history
 * without duplicates and waits for a disconnected job's outcome without ever
 * resubmitting.
 */

const KOMA_IMAGE_RE = /(koma_\d{1,13}_[0-9a-f]{8}\.(?:png|mp4|webm))$/i;

export function extractRecentFilename(item) {
  if (!item || typeof item !== 'object') return '';
  if (typeof item.name === 'string' && item.name) return item.name;
  try {
    const base = typeof document !== 'undefined' && document.baseURI ? document.baseURI : 'https://panel.example/';
    const pathname = new URL(item.url || '', base).pathname;
    return (KOMA_IMAGE_RE.exec(pathname) || [])[1] || '';
  } catch {
    return '';
  }
}

export function galleryRecordIdentity(item) {
  if (!item || typeof item !== 'object') return '';
  if (item.id) return String(item.id);
  const name = extractRecentFilename(item);
  if (item.provider && name) return `${item.provider}:${name}`;
  return String(item.url || name || '');
}

/**
 * Merge a freshly generated or recovered result into history, deduplicating by
 * filename so an earlier background sync is upgraded in place instead of creating
 * a duplicate record.
 */
export function mergeSingleResultIntoHistory(history, item, { maxItems = 60 } = {}) {
  const list = Array.isArray(history) ? history : [];
  const name = extractRecentFilename(item);
  const existing = name ? list.find((h) => extractRecentFilename(h) === name) : null;
  if (existing) {
    const definedFields = Object.fromEntries(
      Object.entries(item || {}).filter(([, value]) => value !== undefined),
    );
    const merged = { ...existing, ...definedFields, galleryOnly: false };
    const rest = list.filter((h) => h !== existing);
    const local = [merged, ...rest.filter((h) => !h.galleryOnly)].slice(0, maxItems);
    return [...local, ...rest.filter((h) => h.galleryOnly)];
  }
  const local = [item, ...list.filter((h) => !h.galleryOnly)].slice(0, maxItems);
  return [...local, ...list.filter((h) => h.galleryOnly)];
}

/**
 * Append completed items from `/api/recent-results` into history, skipping
 * active `skipJob`, user-deleted items, and filenames already present in history.
 */
export function mergeRecentItemsIntoHistory(
  history,
  items,
  { skipJob = null, deletedIds = null, maxItems = 60, mapItem = null } = {},
) {
  const list = Array.isArray(history) ? [...history] : [];
  if (!Array.isArray(items) || !items.length) {
    return { history: list, addedCount: 0 };
  }
  let addedCount = 0;
  for (const item of items) {
    if (!item || item.status !== 'complete' || item.job_id === skipJob || typeof item.url !== 'string') {
      continue;
    }
    const name = extractRecentFilename(item);
    if (!name) continue;
    const identity = galleryRecordIdentity(item);
    if (deletedIds && (deletedIds.has(identity) || deletedIds.has(name))) continue;
    if (list.some((h) => extractRecentFilename(h) === name)) continue;
    const { status, job_id, ...record } = item;
    const mapped = typeof mapItem === 'function' ? mapItem(record) : record;
    list.push({ ...mapped, gallerySaved: true });
    addedCount += 1;
  }
  if (addedCount > 0) {
    list.sort((a, b) => (Number(b.t) || 0) - (Number(a.t) || 0));
  }
  const local = list.filter((h) => !h.galleryOnly).slice(0, maxItems);
  const galleryOnly = list.filter((h) => h.galleryOnly);
  return { history: [...local, ...galleryOnly], addedCount };
}

export function pauseWithSignal(ms, signal) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException('已取消', 'AbortError'));
      return;
    }
    const stop = () => {
      clearTimeout(timer);
      reject(new DOMException('已取消', 'AbortError'));
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', stop);
      resolve();
    }, ms);
    signal?.addEventListener('abort', stop, { once: true });
  });
}

/**
 * Create a coordinator for syncing `/api/recent-results` and waiting on a
 * disconnected job ID.
 *
 * `fetchRecent()` contract:
 *  - Returns `{ ok: true, items: Array, available?: boolean }` when endpoint works.
 *  - Returns `{ ok: false, ... }` or `{ ok: true, available: false }` when unavailable (e.g. Cloudflare build).
 *  - Throws on transient network failure (treated as temporary offline; does NOT give up).
 */
export function createRecentResultsController({
  fetchRecent,
  onSyncItems = null,
  sleep = pauseWithSignal,
  pollIntervalMs = 5000,
  maxWaitMs = 32 * 60000,
  maxUnavailableMisses = 6,
  now = () => Date.now(),
}) {
  let inflight = null;

  async function sync(skipJob = null) {
    if (inflight) return inflight;
    inflight = (async () => {
      const response = await fetchRecent();
      if (!response || !response.ok || response.available === false || !Array.isArray(response.items)) {
        return null;
      }
      if (typeof onSyncItems === 'function') {
        onSyncItems(response.items, skipJob);
      }
      return response.items;
    })();
    try {
      return await inflight;
    } catch {
      // Transient network error: return undefined so waitForJob keeps waiting.
      return undefined;
    } finally {
      inflight = null;
    }
  }

  async function waitForJob(jobId, signal) {
    if (!jobId) return null;
    const deadline = now() + maxWaitMs;
    let misses = 0;
    while (now() < deadline) {
      const items = await sync(jobId);
      if (items === null) {
        if (++misses >= maxUnavailableMisses) return null;
      } else if (items !== undefined) {
        misses = 0;
        const found = items.find((item) => item && item.job_id === jobId);
        if (found) return found;
      }
      await sleep(pollIntervalMs, signal);
    }
    return null;
  }

  return { sync, waitForJob };
}
