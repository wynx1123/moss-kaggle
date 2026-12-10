"""Bounded local-only FFmpeg operations used by GPU media jobs."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import uuid

MAX_MEDIA_BYTES = 100 * 1024 * 1024
MEDIA_NAME = re.compile(r'koma_\d{1,13}_[0-9a-f]{8}\.(?:png|mp4|webm)')
MIMES = {'.png': 'image/png', '.mp4': 'video/mp4', '.webm': 'video/webm'}


class MediaError(ValueError):
    pass


def controlled_path(directory, name, *, exists=True):
    if not isinstance(name, str) or not MEDIA_NAME.fullmatch(name):
        raise MediaError('媒体文件名无效')
    root = Path(directory).resolve()
    path = (root / name).resolve()
    if path.parent != root or (exists and not path.is_file()):
        raise MediaError('媒体文件不存在')
    return path


def tool(name):
    configured = os.environ.get('KOMA_' + name.upper(), '')
    if configured and Path(configured).is_file():
        return configured
    found = shutil.which(name)
    if found:
        return found
    if name == 'ffmpeg':
        try:
            import imageio_ffmpeg
            return imageio_ffmpeg.get_ffmpeg_exe()
        except (ImportError, RuntimeError):
            pass
    return None


def capabilities():
    return {'ffmpeg': bool(tool('ffmpeg')), 'ffprobe': bool(tool('ffprobe')),
            'probe_fallback': bool(tool('ffmpeg')) and not bool(tool('ffprobe')),
            'install_hint': '安装 ffmpeg（包含 ffprobe），或设置 KOMA_FFMPEG / KOMA_FFPROBE；Ubuntu: sudo apt-get install ffmpeg；Windows: winget install Gyan.FFmpeg'}


def run_ffmpeg(arguments, *, timeout=1800):
    executable = tool('ffmpeg')
    if not executable:
        raise MediaError('缺少 ffmpeg，请按能力页提示安装')
    try:
        completed = subprocess.run([executable, '-hide_banner', '-nostdin', '-y', '-loglevel', 'error',
                                    '-protocol_whitelist', 'file,pipe', *map(str, arguments)],
                                   capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise MediaError('媒体处理超时，子进程已停止') from None
    if completed.returncode:
        # FFmpeg may print local paths or input data. Keep diagnostics private.
        raise MediaError('ffmpeg 无法处理该媒体，请检查容器、编码或帧数')
    return completed


def probe(path):
    path = Path(path)
    if path.stat().st_size > MAX_MEDIA_BYTES:
        raise MediaError('媒体文件超过 100 MiB')
    if path.suffix.lower() == '.png':
        from PIL import Image
        with Image.open(path) as image:
            return {'width': image.width, 'height': image.height, 'frame_count': 1,
                    'media_type': 'image', 'mime_type': 'image/png'}
    executable = tool('ffprobe')
    if executable:
        try:
            reply = subprocess.run([executable, '-v', 'error', '-protocol_whitelist', 'file,pipe',
                                    '-select_streams', 'v:0', '-show_streams', '-show_format', '-of', 'json', str(path)],
                                   capture_output=True, timeout=30)
            data = json.loads(reply.stdout)
            stream = data['streams'][0]
            numerator, denominator = stream.get('avg_frame_rate', '0/1').split('/')
            fps = float(numerator) / float(denominator)
            duration = float(stream.get('duration') or data['format']['duration'])
            result = {'width': int(stream['width']), 'height': int(stream['height']),
                      'fps': fps, 'duration_sec': duration,
                      'frame_count': int(stream.get('nb_frames') or math.floor(duration * fps + .5))}
        except (ValueError, KeyError, IndexError, ZeroDivisionError, subprocess.TimeoutExpired):
            raise MediaError('ffprobe 无法读取视频轨道') from None
    else:
        executable = tool('ffmpeg')
        if not executable:
            raise MediaError('缺少 ffmpeg / ffprobe，无法验证视频')
        reply = subprocess.run([executable, '-hide_banner', '-nostdin', '-protocol_whitelist', 'file,pipe',
                                '-i', str(path), '-map', '0:v:0', '-c', 'copy', '-f', 'null', '-'],
                               capture_output=True, timeout=60)
        report = reply.stderr.decode('utf-8', 'replace')
        duration = re.search(r'Duration: (\d+):(\d+):([\d.]+)', report)
        size = re.search(r'Video:.*?\b(\d{2,5})x(\d{2,5})\b', report)
        rate = re.search(r'([\d.]+) fps', report)
        frames = re.findall(r'frame=\s*(\d+)', report)
        if reply.returncode or not all((duration, size, rate)):
            raise MediaError('ffmpeg 无法读取视频轨道')
        seconds = int(duration[1])*3600 + int(duration[2])*60 + float(duration[3])
        fps = float(rate[1])
        result = {'width': int(size[1]), 'height': int(size[2]), 'fps': fps,
                  'duration_sec': seconds, 'frame_count': int(frames[-1]) if frames else math.floor(seconds*fps+.5)}
    if not (0 < result['fps'] <= 240 and 0 < result['duration_sec'] <= 86400
            and 0 < result['frame_count'] <= 20736000 and 0 < result['width'] <= 16384
            and 0 < result['height'] <= 16384):
        raise MediaError('视频轨道参数超出允许范围')
    return {**result, 'media_type': 'video', 'mime_type': MIMES.get(path.suffix.lower(), 'video/mp4')}


def new_name(extension):
    import time
    return f'koma_{int(time.time()*1000)}_{uuid.uuid4().hex[:8]}.{extension}'


def extract_frames(source, directory, *, timestamps_sec=None, tail_frames=None, owned_paths=None):
    info = probe(source)
    if info['media_type'] != 'video':
        raise MediaError('抽帧需要视频')
    output = Path(directory)
    output.mkdir(parents=True, exist_ok=True)
    if tail_frames is not None:
        if type(tail_frames) is not int or not 1 <= tail_frames <= 32:
            raise MediaError('tail_frames 必须为 1–32')
        start = max(0, info['frame_count'] - tail_frames)
        selections = [f'eq(n,{n})' for n in range(start, info['frame_count'])]
    else:
        times = [0] if timestamps_sec is None else timestamps_sec
        if not isinstance(times, list) or not 1 <= len(times) <= 32:
            raise MediaError('时间戳必须包含 1–32 项')
        if any(type(t) not in (int, float) or not math.isfinite(t) or not 0 <= t < info['duration_sec'] for t in times):
            raise MediaError('抽帧时间戳超出视频范围')
        selections = [f'eq(n,{min(info["frame_count"]-1, math.floor(t*info["fps"]+.5))})' for t in times]
    paths = [] if owned_paths is None else owned_paths
    try:
        for selection in selections:
            target = output / new_name('png')
            # Register before invoking the encoder: a failed encoder can leave
            # a partial file, and a cancelled caller still needs its pathname.
            paths.append(target)
            run_ffmpeg(['-i', source, '-vf', 'select=' + selection.replace(',', r'\,'),
                        '-frames:v', '1', target], timeout=120)
            if not target.is_file() or target.stat().st_size == 0:
                raise MediaError('视频未返回请求的帧')
        return paths
    except BaseException:
        for path in paths:
            path.unlink(missing_ok=True)
        raise


def stitch(sources, target, *, overlap_frames=0, transition='cut', transition_sec=.2):
    if not isinstance(sources, list) or not 1 <= len(sources) <= 64:
        raise MediaError('拼接需要 1–64 段视频')
    info = [probe(source) for source in sources]
    if any(i['media_type'] != 'video' for i in info):
        raise MediaError('拼接输入必须全部为视频')
    first = info[0]
    if any((i['width'], i['height']) != (first['width'], first['height']) or abs(i['fps']-first['fps']) > .02 for i in info):
        raise MediaError('拼接视频的尺寸与帧率必须一致')
    overlaps = [overlap_frames]*(len(info)-1) if type(overlap_frames) is int else overlap_frames
    if not isinstance(overlaps, list) or len(overlaps) != len(info)-1 or any(type(n) is not int or not 0 <= n < min(info[k]['frame_count'], info[k+1]['frame_count']) for k,n in enumerate(overlaps)):
        raise MediaError('重叠帧数无效')
    transition = 'optical-flow' if transition == 'optical_flow' else transition
    if transition not in ('cut', 'fade', 'optical-flow'):
        raise MediaError('未知拼接过渡')
    if type(transition_sec) not in (int,float) or not math.isfinite(transition_sec) or not 0 < transition_sec <= 2:
        raise MediaError('过渡时长必须在 0–2 秒之间')
    arguments, filters, labels = [], [], []
    durations = []
    for index, (source, meta) in enumerate(zip(sources, info)):
        arguments.extend(['-i', source])
        trim = 0 if index == 0 else overlaps[index-1]
        filters.append(f'[{index}:v]trim=start_frame={trim},setpts=PTS-STARTPTS,fps={first["fps"]},format=yuv420p,settb=AVTB[v{index}]')
        labels.append(f'[v{index}]')
        durations.append((meta['frame_count']-trim)/meta['fps'])
    if transition == 'fade' and len(labels) > 1:
        duration = durations[0]
        previous = labels[0]
        for index in range(1, len(labels)):
            fade = min(transition_sec, durations[index]/2, durations[index-1]/2)
            filters.append(f'{previous}{labels[index]}xfade=transition=fade:duration={fade}:offset={duration-fade}[f{index}]')
            duration += durations[index]-fade
            previous = f'[f{index}]'
        filters.append(previous+'null[joined]')
    else:
        filters.append(''.join(labels)+f'concat=n={len(labels)}:v=1:a=0[joined]')
    if transition == 'optical-flow' and len(labels)>1:
        # Insert a real time interval at each seam, then estimate the frames in
        # that interval. Interpolating an unchanged same-FPS timeline is a no-op.
        boundaries, count = [], info[0]['frame_count']
        for index in range(1,len(info)):
            boundaries.append(f'{transition_sec}*gte(N\\,{count})')
            count += info[index]['frame_count']-overlaps[index-1]
        gap = '+'.join(boundaries)
        filters.append(f'[joined]setpts=PTS+({gap})/TB,minterpolate=fps={first["fps"]}:mi_mode=mci:mc_mode=aobmc:scd=none[out]')
    else:
        filters.append('[joined]null[out]')
    try:
        run_ffmpeg([*arguments, '-filter_complex', ';'.join(filters), '-map', '[out]', '-an',
                    '-c:v', 'libx264', '-crf', '18', '-preset', 'medium', '-movflags', '+faststart', target])
        return probe(target)
    except BaseException:
        Path(target).unlink(missing_ok=True)
        raise
