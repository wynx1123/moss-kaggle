"""Pure Phase 5 preflight rules, mirrored from web/src/videoUtils.js.

Duration is playback duration (frames / fps). These limits are application
guardrails; a successful preflight does not promise a model fits in GPU memory.
"""
from __future__ import annotations

import math


MAX_DIMENSION = 8192
MAX_FRAMES = 4096
MAX_SEGMENTS = 64
FPS = [16, 24, 25]
PROFILES = [
    {'id': 'minimax-h3', 'name': 'MiniMax H3', 'dimension_multiple': 32,
     'frame_base': 5, 'frame_step': 17, 'min_frames': 22, 'fps': [24]},
    {'id': 'wan', 'name': 'Wan', 'dimension_multiple': 32,
     'frame_base': 1, 'frame_step': 4, 'min_frames': 5, 'fps': FPS},
    {'id': 'ltx-video', 'name': 'LTX-Video', 'dimension_multiple': 32,
     'frame_base': 1, 'frame_step': 8, 'min_frames': 9, 'fps': FPS},
]
_MISSING = object()


def validate_h3_text_video(body):
    """Shared checks for text-only jobs before enqueueing or using the GPU."""
    if body.get('profile') != 'minimax-h3':
        raise ValueError('纯文生视频仅支持 MiniMax H3')
    if body.get('reference_images') or body.get('source_media') or body.get('parent_id'):
        raise ValueError('纯文生视频不能带入参考素材或来源作品')
    if body.get('operation', 't2v') != 't2v':
        raise ValueError('纯文生视频的操作类型应为 t2v')
    if not isinstance(body.get('prompt'), str) or not body['prompt'].strip():
        raise ValueError('纯文生视频提示词不能为空')
    if body['frames'] > 3600:
        raise ValueError('MiniMax H3 节点最多接受 3600 帧')
    if (body.get('negative_prompt') or body.get('cfg_scale', 1) != 1 or body.get('loras')
            or body.get('vae_tiling') or body.get('offload')):
        raise ValueError('当前纯文生视频工作流不支持负面提示、CFG、VAE 分块、Offload 或 LoRA')


def get_video_capabilities():
    return {
        'version': 1,
        'generation_available': False,
        'profiles': [{**profile, 'fps': list(profile['fps']), 'max_frames': MAX_FRAMES}
                     for profile in PROFILES],
        'limits': {'max_dimension': MAX_DIMENSION, 'max_frames': MAX_FRAMES,
                   'max_segments': MAX_SEGMENTS},
        'duration_convention': 'frames / fps',
        'modes': {'minimax-h3': ['t2v', 'ref2v', 'storyboard', 'continuation'],
                  'wan': ['ref2v', 'storyboard', 'continuation'],
                  'ltx-video': ['ref2v', 'storyboard', 'continuation']},
        'seedvr2': {'scales': [1.5, 2, 4], 'color_corrections': ['lab', 'wavelet', 'wavelet_adaptive', 'hsv', 'adain', 'none'],
                    'batch_base': 1, 'batch_step': 4, 'max_batch_size': 257},
    }


def _profile_for(profile_id):
    for profile in PROFILES:
        if profile['id'] == profile_id:
            return profile
    raise ValueError('不支持的视频 profile')


def _finite_number(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _integer_in(value, minimum, maximum):
    return (_finite_number(value) and abs(value) <= 2**53 - 1
            and value == int(value) and minimum <= value <= maximum)


def _rounded(value, mode):
    if mode == 'floor':
        return math.floor(value)
    if mode == 'ceil':
        return math.ceil(value)
    if mode == 'nearest':
        return math.floor(value + 0.5)
    raise ValueError('舍入模式仅支持 nearest、floor、ceil')


def snap32(value, mode='nearest'):
    if not _finite_number(value) or value <= 0 or value > MAX_DIMENSION:
        raise ValueError('尺寸应为有效正数且不超过 8192')
    return max(32, _rounded(value / 32, mode) * 32)


def is_valid_frame_count(frames, profile_id):
    profile = _profile_for(profile_id)
    return (_integer_in(frames, profile['min_frames'], MAX_FRAMES)
            and (frames - profile['frame_base']) % profile['frame_step'] == 0)


def snap_frame_count(value, profile_id, mode='nearest'):
    profile = _profile_for(profile_id)
    if not _finite_number(value) or value <= 0 or value > MAX_FRAMES:
        raise ValueError('帧数应为有效正数且不超过 4096')
    min_k = (profile['min_frames'] - profile['frame_base']) // profile['frame_step']
    max_k = (MAX_FRAMES - profile['frame_base']) // profile['frame_step']
    k = max(min_k, min(max_k, _rounded((value - profile['frame_base']) / profile['frame_step'], mode)))
    return profile['frame_base'] + profile['frame_step'] * k


def frames_to_seconds(frames, fps):
    if not _integer_in(frames, 1, MAX_FRAMES * MAX_SEGMENTS) or not _number_choice(fps, FPS):
        raise ValueError('帧数或 fps 无效')
    return math.floor(frames / fps * 1e6 + 0.5) / 1e6


def seconds_to_frames(seconds, fps, profile_id, mode='nearest'):
    profile = _profile_for(profile_id)
    if (not _finite_number(seconds) or seconds <= 0 or not _number_choice(fps, profile['fps'])
            or seconds * fps > MAX_FRAMES):
        raise ValueError('时长或 fps 无效')
    return snap_frame_count(seconds * fps, profile_id, mode)


def calculate_stitch_plan(frame_counts, overlap_frames=0, fps=24):
    """Trim only an incoming segment's duplicate head, preserving one copy."""
    if (not isinstance(frame_counts, list) or not 1 <= len(frame_counts) <= MAX_SEGMENTS
            or not all(_integer_in(count, 1, MAX_FRAMES) for count in frame_counts)):
        raise ValueError('分段帧数无效')
    if not _number_choice(fps, FPS):
        raise ValueError('fps 仅支持 16、24、25')
    overlaps = (list(overlap_frames) if isinstance(overlap_frames, list)
                else [overlap_frames] * (len(frame_counts) - 1))
    if ((not isinstance(overlap_frames, list) and not _integer_in(overlap_frames, 0, MAX_FRAMES - 1))
            or len(overlaps) != len(frame_counts) - 1
            or any(not _integer_in(overlap, 0, min(frame_counts[index], frame_counts[index + 1]) - 1)
                   for index, overlap in enumerate(overlaps))):
        raise ValueError('重叠帧数应小于相邻分段且与接缝数量一致')
    trims = [0, *overlaps]
    kept = [count - trims[index] for index, count in enumerate(frame_counts)]
    total = sum(kept)
    return {'frame_counts': list(frame_counts), 'overlap_frames': overlaps,
            'trim_start_frames': trims, 'kept_frames': kept, 'total_frames': total,
            'duration_sec': frames_to_seconds(total, fps)}


def is_valid_seedvr2_batch_size(value):
    return _integer_in(value, 1, 257) and (value - 1) % 4 == 0


def _number_choice(value, choices):
    return _finite_number(value) and value in choices


def validate_video_request(body):
    """Strict validation without coercion, input echo, storage or GPU work."""
    errors = []
    warnings = []
    job_type = None

    def fail(field, code, message):
        errors.append({'field': field, 'code': code, 'message': message})

    def result(parameters):
        return {'ok': not errors, 'job_type': job_type,
                'parameters': None if errors else parameters, 'errors': errors,
                'warnings': [] if errors else warnings}

    if not isinstance(body, dict):
        fail('body', 'type', '请求应为对象')
        return result(None)
    if body.get('job_type') not in ('video', 'seedvr2'):
        fail('job_type', 'choice', 'job_type 仅支持 video 或 seedvr2')
        return result(None)
    job_type = body['job_type']
    fields = (['job_type', 'profile', 'width', 'height', 'frames', 'fps', 'vram_gb',
               'vae_tiling', 'offload', 'segment_frames', 'overlap_frames']
              if job_type == 'video' else
              ['job_type', 'media_type', 'scale', 'target_short_edge', 'denoise',
               'color_correction', 'tile_size', 'batch_size'])
    if any(key not in fields for key in body):
        fail('body', 'unknown_field', '请求包含未支持的字段')

    def number(field, minimum, maximum, *, integer=False, fallback=_MISSING):
        value = body.get(field, fallback)
        if not _finite_number(value) or (integer and not _integer_in(value, -(2**53 - 1), 2**53 - 1)):
            fail(field, 'type', field + ' 应为' + ('整数' if integer else '有限数值'))
        elif value < minimum or value > maximum:
            fail(field, 'range', field + ' 超出允许范围')
        return value

    def choice(field, choices, fallback=_MISSING):
        value = body.get(field, fallback)
        if not any((type(value) is str and value == entry)
                   if isinstance(entry, str) else (_finite_number(value) and value == entry)
                   for entry in choices):
            fail(field, 'choice', field + ' 不受支持')
        return value

    if job_type == 'video':
        profile = next((entry for entry in PROFILES if entry['id'] == body.get('profile')), None)
        if profile is None:
            fail('profile', 'choice', '不支持的视频 profile')
        width = number('width', 32, MAX_DIMENSION, integer=True)
        height = number('height', 32, MAX_DIMENSION, integer=True)
        for field, value in (('width', width), ('height', height)):
            if _integer_in(value, 32, MAX_DIMENSION) and value % 32:
                fail(field, 'alignment', field + ' 应为 32 的倍数')
        frames = number('frames', profile['min_frames'] if profile else 1, MAX_FRAMES, integer=True)
        if (profile and _integer_in(frames, profile['min_frames'], MAX_FRAMES)
                and not is_valid_frame_count(frames, profile['id'])):
            fail('frames', 'alignment', '帧数不符合 profile 规则')
        fps = choice('fps', profile['fps'] if profile else FPS)
        vae_tiling = body.get('vae_tiling', False)
        offload = body.get('offload', False)
        for field, value in (('vae_tiling', vae_tiling), ('offload', offload)):
            if type(value) is not bool:
                fail(field, 'type', field + ' 应为布尔值')
        vram = _MISSING if 'vram_gb' not in body else number('vram_gb', 1, 1024)
        stitch_plan = None
        if 'segment_frames' in body:
            try:
                stitch_plan = calculate_stitch_plan(body['segment_frames'], body.get('overlap_frames', 0), fps)
                if profile and not all(is_valid_frame_count(count, profile['id']) for count in body['segment_frames']):
                    fail('segment_frames', 'alignment', '分段帧数不符合 profile 规则')
            except ValueError:
                fail('segment_frames', 'stitch', '分段帧数或重叠帧数无效')
        elif 'overlap_frames' in body:
            fail('overlap_frames', 'required', '重叠裁剪需要 segment_frames')
        if errors:
            return result(None)
        if vram is not _MISSING and vram < 16:
            warnings.append({'code': 'low_vram', 'message': '低显存建议降低分辨率或帧数，并启用 VAE 分块与 Offload；预检不保证显存足够'})
        if vram is not _MISSING and vram < 40 and (width * height > 768 * 1280 or frames > 124):
            warnings.append({'code': 'high_workload', 'message': '高清或长视频可能需要更多显存，请先缩小任务验证'})
        parameters = {'profile': profile['id'], 'width': width, 'height': height,
                      'frames': frames, 'fps': fps, 'duration_sec': frames_to_seconds(frames, fps),
                      'vae_tiling': vae_tiling, 'offload': offload}
        if vram is not _MISSING:
            parameters['vram_gb'] = vram
        if stitch_plan is not None:
            parameters['stitch_plan'] = stitch_plan
        return result(parameters)

    media_type = choice('media_type', ['image', 'video'])
    color = choice('color_correction', ['lab', 'wavelet', 'wavelet_adaptive', 'hsv', 'adain', 'none'], 'wavelet')
    denoise = number('denoise', 0, 1, fallback=0)
    tile = number('tile_size', 0, 2048, integer=True, fallback=512)
    if _integer_in(tile, 1, 2048) and (tile < 128 or tile % 64):
        fail('tile_size', 'alignment', 'tile_size 应为 0 或 128–2048 的 64 倍数')
    batch = number('batch_size', 1, 257, integer=True, fallback=1 if media_type == 'image' else 5)
    if _integer_in(batch, 1, 257) and not is_valid_seedvr2_batch_size(batch):
        fail('batch_size', 'alignment', 'batch_size 应满足 4n+1')
    if media_type == 'image' and _integer_in(batch, 1, 257) and batch != 1:
        fail('batch_size', 'conflict', '单图精修的 batch_size 应为 1')
    parameters = {'media_type': media_type, **{key: value for key, value in dict(denoise=denoise, color_correction=color, tile_size=tile, batch_size=batch).items() if key in body}}
    if 'target_short_edge' in body:
        parameters['target_short_edge'] = number('target_short_edge', 128, MAX_DIMENSION, integer=True)
        if 'scale' in body:
            fail('scale', 'conflict', 'scale 与 target_short_edge 只能选择一个')
    else:
        parameters['scale'] = choice('scale', [1.5, 2, 4], 2)
    return result(parameters)
