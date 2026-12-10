import { StudioError, object } from './studio-store.js';
import { imageKey, mediaMime, metadata, readBytes, validateStrictPng } from './storage.js';
import { crcUpdate, streamZipEntries, validateVideoHeader } from './media-storage.js';
import { validateAsset } from './media-jobs.js';

const MAX_MEDIA = 500 * 1024 * 1024, MAX_ARCHIVE = MAX_MEDIA + 12 * 1024 * 1024, MAX_FILES = 5000, PART = 5 * 1024 * 1024;
const encoder = new TextEncoder();
const hex = bytes => [...new Uint8Array(bytes)].map(byte => byte.toString(16).padStart(2,'0')).join('');
async function sha256(body) { const digest = new crypto.DigestStream('SHA-256'); await body.pipeTo(digest); return hex(await digest.digest); }
async function streamPut(bucket, key, body, limit, mime) {
  if (!body) throw new StudioError('备份内容为空');
  const multipart = await bucket.createMultipartUpload(key, { httpMetadata: { contentType: mime } });
  const reader = body.getReader(), parts = []; let buffer = new Uint8Array(PART), used = 0, total = 0;
  const flush = async () => { if (used) { parts.push(await multipart.uploadPart(parts.length + 1, buffer.subarray(0, used))); buffer = new Uint8Array(PART); used = 0; } };
  try {
    while (true) { const { value, done } = await reader.read(); if (done) break; total += value.byteLength; if (total > limit) throw new StudioError('备份体积超过上限', 413); let offset = 0; while (offset < value.length) { const count = Math.min(PART - used, value.length - offset); buffer.set(value.subarray(offset, offset + count), used); used += count; offset += count; if (used === PART) await flush(); } }
    if (!total) throw new StudioError('备份内容为空'); await flush(); await multipart.complete(parts); return total;
  } catch (error) { await multipart.abort().catch(() => {}); throw error; }
  finally { await reader.cancel().catch(() => {}); reader.releaseLock(); }
}
export async function exportArchive(context, snapshot) {
  const entries = [], mediaFiles = [], assets = new Map(); let total = 0;
  for (const row of snapshot.gallery) { assets.set(row.provider+':'+row.name,row); if(row.metadata?.poster_name)assets.set(row.provider+':'+row.metadata.poster_name,{provider:row.provider,name:row.metadata.poster_name}); }
  if (assets.size > MAX_FILES) throw new StudioError('媒体备份最多包含 5000 个文件', 413);
  for (const row of assets.values()) {
    validateAsset({ provider: row.provider, name: row.name }); const key = imageKey(row.provider, row.name); const asset = await context.env.KOMA_IMAGES.head(key);
    if (!asset) throw new StudioError('部分图库媒体尚未缓存，无法生成完整备份', 409);
    const max = row.name.endsWith('.png') ? 32 * 1024 * 1024 : 100 * 1024 * 1024; if (asset.size > max) throw new StudioError('媒体文件超过备份大小上限', 413);
    total += asset.size; if (total > MAX_MEDIA) throw new StudioError('媒体备份总量不能超过 500 MiB', 413);
    const path = 'media/' + row.provider + '/' + row.name;
    mediaFiles.push({path,provider:row.provider,name:row.name,size:asset.size,sha256:await sha256((await context.env.KOMA_IMAGES.get(key)).body)});
    entries.push({ name: path, key, size: asset.size });
  }
  const manifest = encoder.encode(JSON.stringify({ ...snapshot, media_included: true, media_bytes: total, archive_version:1, media_files:mediaFiles })); if (manifest.length > 10 * 1024 * 1024) throw new StudioError('备份清单过大', 413);
  entries.unshift({ name: 'manifest.json', bytes: manifest, size: manifest.length });
  return streamZipEntries(context, entries);
}
async function range(bucket, key, offset, length) {
  if (!Number.isSafeInteger(offset) || !Number.isSafeInteger(length) || offset < 0 || length < 1 || length > MAX_ARCHIVE) throw new StudioError('ZIP 文件范围无效');
  const result = await bucket.get(key, { range: { offset, length } }); if (!result) throw new StudioError('临时备份无法读取', 503); return result;
}
async function bytesAt(bucket, key, offset, length) { const result = await range(bucket, key, offset, length); return new Uint8Array(await result.arrayBuffer()); }
async function entriesFromArchive(bucket, key, size) {
  const tailLength = Math.min(size, 65557), tail = await bytesAt(bucket, key, size - tailLength, tailLength); const tv = new DataView(tail.buffer);
  let end = -1; for (let at = tail.length - 22; at >= 0; at--) if (tv.getUint32(at, true) === 0x06054b50 && at + 22 + tv.getUint16(at + 20, true) === tail.length) { end = at; break; }
  if (end < 0 || tv.getUint16(end + 4, true) || tv.getUint16(end + 6, true)) throw new StudioError('仅支持完整的单卷 ZIP 备份');
  const count = tv.getUint16(end + 10, true), centralSize = tv.getUint32(end + 12, true), centralOffset = tv.getUint32(end + 16, true);
  if (count < 1 || count > MAX_FILES + 1 || count !== tv.getUint16(end + 8, true) || centralSize > 2 * 1024 * 1024 || centralOffset + centralSize !== size - tailLength + end) throw new StudioError('ZIP 目录无效或文件过多');
  const central = await bytesAt(bucket, key, centralOffset, centralSize), view = new DataView(central.buffer), entries = [], names = new Set(); let offset = 0, total = 0;
  for (let index = 0; index < count; index++) {
    if (offset + 46 > central.length || view.getUint32(offset, true) !== 0x02014b50) throw new StudioError('ZIP 中央目录损坏');
    const flags = view.getUint16(offset + 8, true), method = view.getUint16(offset + 10, true), crc = view.getUint32(offset + 16, true), compressed = view.getUint32(offset + 20, true), length = view.getUint32(offset + 24, true), nameLength = view.getUint16(offset + 28, true), extraLength = view.getUint16(offset + 30, true), commentLength = view.getUint16(offset + 32, true), localOffset = view.getUint32(offset + 42, true), attributes = view.getUint32(offset + 38, true);
    if (method !== 0 || flags & ~0x0808 || compressed !== length || !length || view.getUint16(offset + 34, true) || (attributes >>> 16 & 0xf000) === 0xa000 || offset + 46 + nameLength + extraLength + commentLength > central.length) throw new StudioError('仅支持未加密 ZIP_STORED 格式备份');
    let name; try { name = new TextDecoder('utf-8', { fatal: true }).decode(central.subarray(offset + 46, offset + 46 + nameLength)); } catch { throw new StudioError('ZIP 文件名编码无效'); }
    if (names.has(name) || name !== 'manifest.json' && !/^media\/(colab|kaggle)\/koma_\d{1,13}_[0-9a-f]{8}\.(png|mp4|webm)$/.test(name)) throw new StudioError('ZIP 包含重复或不安全的文件路径'); names.add(name);
    const limit = name === 'manifest.json' ? 10 * 1024 * 1024 : name.endsWith('.png') ? 32 * 1024 * 1024 : 100 * 1024 * 1024;
    if (length > limit) throw new StudioError('ZIP 单个文件过大', 413); if (name !== 'manifest.json') total += length; if (total > MAX_MEDIA) throw new StudioError('ZIP 媒体总量超过 500 MiB', 413);
    if (localOffset + 30 > centralOffset) throw new StudioError('ZIP 文件偏移无效'); const local = await bytesAt(bucket, key, localOffset, 30), lv = new DataView(local.buffer);
    if (lv.getUint32(0, true) !== 0x04034b50 || lv.getUint16(6, true) !== flags || lv.getUint16(8, true) !== method) throw new StudioError('ZIP 本地文件头无效');
    const localNameLength = lv.getUint16(26, true), localExtraLength = lv.getUint16(28, true), dataOffset = localOffset + 30 + localNameLength + localExtraLength;
    const localName = await bytesAt(bucket, key, localOffset + 30, localNameLength); if (new TextDecoder().decode(localName) !== name || dataOffset + length > centralOffset) throw new StudioError('ZIP 本地路径或长度不一致');
    entries.push({ name, length, crc, dataOffset, localOffset, end: dataOffset + length }); offset += 46 + nameLength + extraLength + commentLength;
  }
  if (offset !== central.length || !names.has('manifest.json')) throw new StudioError('ZIP 备份缺少清单'); const sorted = [...entries].sort((a,b) => a.localOffset - b.localOffset); for (let i = 1; i < sorted.length; i++) if (sorted[i].localOffset < sorted[i - 1].end) throw new StudioError('ZIP 文件区间重叠');
  return entries;
}
async function verifyEntry(bucket, archiveKey, entry, expectedHash = '') {
  const asset = await range(bucket, archiveKey, entry.dataOffset, entry.length); let count = 0, crc = 0xffffffff, header = new Uint8Array(4096), headerSize = 0; const parts = entry.name === 'manifest.json' || entry.name.endsWith('.png') ? [] : null;
  const digest=expectedHash?new crypto.DigestStream('SHA-256'):null, writer=digest?.getWriter();
  const reader = asset.body.getReader(); try { while (true) { const { value, done } = await reader.read(); if (done) break; count += value.length; if (count > entry.length) throw new StudioError('ZIP 文件长度无效'); crc = crcUpdate(crc, value); if(writer)await writer.write(value); const n = Math.min(4096 - headerSize, value.length); if (n) { header.set(value.subarray(0,n), headerSize); headerSize += n; } if (parts) parts.push(value); } if(writer)await writer.close(); } catch(error){await writer?.abort().catch(()=>{});digest?.digest.catch(()=>{});throw error;} finally { await reader.cancel().catch(() => {}); reader.releaseLock(); }
  if (count !== entry.length || ((crc ^ 0xffffffff) >>> 0) !== entry.crc) throw new StudioError('ZIP 文件 CRC 校验失败');
  if(digest&&hex(await digest.digest)!==expectedHash)throw new StudioError('备份媒体 SHA256 校验失败');
  if (parts) { const bytes = new Uint8Array(count); let offset = 0; for (const part of parts) { bytes.set(part,offset); offset += part.length; } if (entry.name.endsWith('.png')) validateStrictPng(bytes); return bytes; }
  validateVideoHeader(header.subarray(0,headerSize), entry.name.endsWith('.mp4') ? 'video/mp4' : 'video/webm'); return null;
}
export async function importArchive(context, restore) {
  const { request, env } = context; if (request.headers.get('content-type')?.split(';')[0].trim().toLowerCase() !== 'application/zip') throw new StudioError('请上传 application/zip 备份', 415);
  if (Number(request.headers.get('content-length')) > MAX_ARCHIVE) throw new StudioError('备份体积超过 500 MiB 上限', 413);
  const archiveKey = 'studio-restore/' + crypto.randomUUID() + '.zip', created = [];
  try {
    const size = await streamPut(env.KOMA_IMAGES, archiveKey, request.body, MAX_ARCHIVE, 'application/zip'); const entries = await entriesFromArchive(env.KOMA_IMAGES, archiveKey, size);
    const manifestEntry = entries.find(entry => entry.name === 'manifest.json'); let snapshot; try { snapshot = JSON.parse(new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(await verifyEntry(env.KOMA_IMAGES, archiveKey, manifestEntry))); } catch (error) { if (error instanceof StudioError) throw error; throw new StudioError('备份清单不是有效 UTF-8 JSON'); }
    if (!object(snapshot) || snapshot.archive_version!==1 || snapshot.media_included !== true || !Array.isArray(snapshot.gallery) || !Array.isArray(snapshot.media_files) || snapshot.media_files.length !== entries.length - 1) throw new StudioError('备份媒体清单不完整');
    const media = new Map(); for (const row of snapshot.media_files) { validateAsset({ provider: row.provider, name: row.name }); const name = 'media/' + row.provider + '/' + row.name; if (row.path!==name||!Number.isSafeInteger(row.size)||row.size<1||!/^[a-f0-9]{64}$/.test(row.sha256)||media.has(name)) throw new StudioError('备份清单包含重复媒体或无效摘要'); media.set(name,row); }
    for(const row of snapshot.gallery){const fields=metadata(object(row.metadata)?row.metadata:JSON.parse(row.metadata));if(!media.has('media/'+row.provider+'/'+row.name)||fields.poster_name&&!media.has('media/'+row.provider+'/'+fields.poster_name))throw new StudioError('备份缺少图库作品或封面');}
    await restore(snapshot, { dryRun: true });
    const toCopy = [];
    for (const entry of entries) if (entry.name !== 'manifest.json') {
      const row = media.get(entry.name); if (!row) throw new StudioError('ZIP 包含清单以外的媒体'); const deleted = await env.KOMA_DB.prepare('SELECT 1 FROM gallery_deleted WHERE provider=? AND name=?').bind(row.provider,row.name).first(); if (deleted) throw new StudioError('备份包含已删除作品，请使用新的部署恢复', 409);
      if(row.size!==entry.length)throw new StudioError('备份媒体大小与清单不一致');await verifyEntry(env.KOMA_IMAGES, archiveKey, entry,row.sha256); const key = imageKey(row.provider,row.name); const existing = await env.KOMA_IMAGES.head(key);
      if (existing) { if (existing.size !== entry.length || await sha256((await env.KOMA_IMAGES.get(key)).body)!==row.sha256) throw new StudioError('目标存在内容不同的同名作品', 409); }
      else toCopy.push({ entry,row,key });
    }
    for (const { entry,row,key } of toCopy) { const source = await range(env.KOMA_IMAGES,archiveKey,entry.dataOffset,entry.length); await streamPut(env.KOMA_IMAGES,key,source.body,entry.length,mediaMime(row.name)); created.push(key); }
    const result = await restore(snapshot); return { ...result, media_included: true, restored_media: media.size };
  } catch (error) { for (const key of created) await env.KOMA_IMAGES.delete(key).catch(() => {}); throw error; }
  finally { await env.KOMA_IMAGES.delete(archiveKey).catch(() => {}); }
}
