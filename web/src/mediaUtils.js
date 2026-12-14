export const MAX_VIDEO_BYTES = 100 * 1024 * 1024;
export const MEDIA_NAME_RE = /^koma_\d{1,13}_[0-9a-f]{8}\.(png|mp4|webm)$/i;

export function isVideoMedia(item) {
  return item?.media_type === 'video' || /^video\//i.test(item?.mime_type || '') || /\.(mp4|webm)$/i.test(item?.name || '');
}

export function videoFileMime(file) {
  if (file?.type === 'video/mp4' || file?.type === 'video/webm') return file.type;
  if (/\.mp4$/i.test(file?.name || '')) return 'video/mp4';
  if (/\.webm$/i.test(file?.name || '')) return 'video/webm';
  return '';
}

export function acceptsMediaFile(file) {
  return Boolean(videoFileMime(file) || file?.type?.startsWith('image/') || /\.(png|jpe?g|webp)$/i.test(file?.name || ''));
}

export function formatDuration(seconds) {
  if (seconds == null || seconds === '' || !Number.isFinite(Number(seconds)) || Number(seconds) < 0) return '—';
  if (Number(seconds) > 0 && Number(seconds) < 1) return Number(seconds).toFixed(2) + ' 秒';
  const total = Math.floor(Number(seconds));
  const sec = String(total % 60).padStart(2, '0');
  const min = Math.floor(total / 60);
  return min >= 60 ? `${Math.floor(min / 60)}:${String(min % 60).padStart(2, '0')}:${sec}` : `${min}:${sec}`;
}

export function gallerySourceLabel(item) {
  if (item?.provider === 'imported') return '导入';
  if (isVideoMedia(item) && item.operation === 't2v' && (item.wf === 'minimax-h3-t2v' || item.profile === 'minimax-h3')) return 'MiniMax H3';
  return item?.provider === 'colab' ? 'Colab' : 'Kaggle';
}

export function mediaReference(item) {
  if (!item || !MEDIA_NAME_RE.test(item.name || '') || !['kaggle', 'colab', 'imported'].includes(item.provider)) throw new Error('请先将素材导入当前图库');
  return { provider: item.provider, name: item.name };
}

/** Decode only local browser-supported media. Object URLs are always released. */
export function inspectVideoFile(file) {
  if (!videoFileMime(file)) return Promise.reject(new Error('仅支持 MP4 / WebM 视频'));
  if (!file.size || file.size > MAX_VIDEO_BYTES) return Promise.reject(new Error('视频须为 1 字节至 100 MB'));
  return new Promise((resolve, reject) => {
    const video = document.createElement('video');
    const source = URL.createObjectURL(file);
    let finished = false;
    const finish = (error, value) => {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      video.onloadeddata = video.onerror = null;
      video.pause();
      video.removeAttribute('src');
      video.load();
      URL.revokeObjectURL(source);
      if (error) reject(error); else resolve(value);
    };
    const timer = setTimeout(() => finish(new Error('读取视频超时，请使用浏览器支持的 MP4 / WebM 编码')), 20000);
    video.preload = 'auto';
    video.muted = true;
    video.playsInline = true;
    video.onerror = () => finish(new Error('浏览器无法解码该视频，请转换为 H.264 MP4 或 VP9 WebM'));
    video.onloadeddata = () => {
      try {
        const width = video.videoWidth;
        const height = video.videoHeight;
        const duration = video.duration;
        if (!width || !height || !Number.isFinite(duration) || duration <= 0) throw new Error('视频缺少有效尺寸或时长');
        const canvas = document.createElement('canvas');
        const factor = Math.min(1, 1280 / Math.max(width, height));
        canvas.width = Math.max(1, Math.round(width * factor));
        canvas.height = Math.max(1, Math.round(height * factor));
        const context = canvas.getContext('2d');
        if (!context) throw new Error('浏览器无法生成视频封面');
        context.drawImage(video, 0, 0, canvas.width, canvas.height);
        canvas.toBlob(blob => {
          if (!blob) finish(new Error('视频封面生成失败'));
          else finish(null, { poster: blob, metadata: { media_type: 'video', mime_type: videoFileMime(file), duration_sec: duration, width, height, size: `${width}x${height}` } });
        }, 'image/png');
      } catch (error) { finish(error); }
    };
    video.src = source;
  });
}
