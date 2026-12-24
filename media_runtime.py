"""Authenticated media workflow execution, isolated from the active image graph."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import time
import uuid

import httpx
from anyio import CancelScope
from fastapi import Request
from fastapi.responses import JSONResponse

from video_support import (MAX_MEDIA_BYTES, MIMES, MediaError, capabilities, controlled_path,
                           extract_frames, new_name, probe, stitch)
from workflow_support import normalize_workflow, workflow_hash
try:
    from panel.video_constraints import validate_h3_text_video, validate_video_request
except ModuleNotFoundError:
    from video_constraints import validate_h3_text_video, validate_video_request

H3_T2V_INPUTS = {'prompt', 'width', 'height', 'frames', 'fps', 'steps', 'seed'}

SEMANTICS = {'prompt', 'negative_prompt', 'width', 'height', 'frames', 'fps', 'seed',
             'steps', 'cfg_scale', 'reference_images', 'source_media', 'tail_images', 'end_image',
             'motion_strength', 'target_short_edge', 'scale', 'denoise', 'color_correction',
             'tile_size', 'batch_size'}
ALIASES = {'length': 'frames', 'num_frames': 'frames', 'frame_count': 'frames',
           'frame_rate': 'fps', 'noise_seed': 'seed', 'cfg': 'cfg_scale',
           'color_correction_method': 'color_correction', 'frames_per_chunk': 'batch_size',
           'resolution': 'target_short_edge', 'scale_by': 'scale'}


async def bounded_thread(function, *args, **kwargs):
    task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # Keep the activity lease and cleanup scope until the bounded child
        # operation exits; cancelling an await cannot leave an orphan encoder.
        try:
            with CancelScope(shield=True):
                # AnyIO cancels at every await in a cancelled request scope.
                # Keep waiting for the bounded encoder rather than cancelling
                # the child task and losing ownership of its partial files.
                while not task.done():
                    try:
                        await asyncio.shield(task)
                    except asyncio.CancelledError:
                        continue
                task.result()
        finally:
            raise


def node_inputs(info, node):
    schema = info.get(node['class_type'], {}).get('input', {})
    return {**schema.get('required', {}), **schema.get('optional', {})}


def infer_bindings(graph, info):
    result, loaders = {}, []
    for nid, node in graph.items():
        schema = node_inputs(info, node)
        for key, value in node['inputs'].items():
            if key not in schema:
                continue
            if schema[key][0] == 'IMAGE' and node['class_type'] != 'LoadImage':
                # The final video mux consumes decoded frames here. Its image
                # input is an internal pipeline link, never a user reference.
                if node['class_type'] == 'CreateVideo' and key == 'images':
                    continue
                semantic = ('end_image' if key in ('end_image', 'last_image', 'last_frame') else
                            'tail_images' if node['class_type'] in ('LTXVAddGuide', 'MiniMaxH3AddGuide') else 'reference_images')
                result.setdefault(semantic, []).append({'node_id': nid, 'input': key})
                continue
            if isinstance(value, list):
                continue
            semantic = ALIASES.get(key, key)
            if key in ('text', 'prompt') and node['class_type'] != 'MiniMaxH3ImageToVideo':
                title = (str(node.get('_meta', {}).get('title', '')) + str(value)).lower()
                semantic = 'negative_prompt' if 'negative' in title or '负' in title else 'prompt'
            if node['class_type'] == 'LoadImage' and key == 'image':
                loaders.append({'node_id': nid, 'input': key})
            elif key in ('video', 'file', 'filename') and 'load' in node['class_type'].lower():
                result.setdefault('source_media', []).append({'node_id': nid, 'input': key})
            elif semantic in SEMANTICS:
                result.setdefault(semantic, []).append({'node_id': nid, 'input': key})
        if node['class_type'] == 'MiniMaxH3AddGuide' and 'image' in schema:
            result['tail_images'] = [{'node_id': nid, 'input': 'image'}]
    if loaders and not result.get('reference_images') and not result.get('tail_images'):
        result['reference_images'] = loaders
    if is_h3_text_video(graph, result):
        # BasicScheduler.denoise stays fixed at 1.0 for text generation.
        result = {key: entries for key, entries in result.items() if key in H3_T2V_INPUTS}
    return result


def is_h3_text_video(graph, bindings):
    if any(bindings.get(key) for key in ('reference_images', 'end_image', 'tail_images', 'source_media')):
        return False
    h3_nodes = [node for node in graph.values() if node['class_type'] == 'MiniMaxH3ImageToVideo']
    return bool(h3_nodes) and all(not {'first_frame', 'last_frame'}.intersection(node['inputs']) for node in h3_nodes)


def numeric_defaults(graph, bindings):
    defaults = {}
    for key in (H3_T2V_INPUTS - {'prompt'}).intersection(bindings):
        entry = bindings[key][0]
        value = graph[entry['node_id']]['inputs'].get(entry['input'])
        if type(value) in (int, float):
            defaults[key] = value
    return defaults


def checked_bindings(graph, info, value):
    if not isinstance(value, dict) or set(value) - SEMANTICS:
        raise MediaError('工作流绑定包含未知语义')
    result = {}
    destinations = set()
    for semantic, entries in value.items():
        entries = [entries] if isinstance(entries, dict) else entries
        if not isinstance(entries, list) or not 1 <= len(entries) <= 128:
            raise MediaError('工作流绑定须为 node_id/input 对象或数组')
        result[semantic] = []
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) != {'node_id', 'input'}:
                raise MediaError('工作流绑定格式无效')
            nid, key = entry['node_id'], entry['input']
            if not isinstance(nid, str) or nid not in graph or not isinstance(key, str) or key not in node_inputs(info, graph[nid]):
                raise MediaError('绑定指向不存在的节点输入')
            if (nid, key) in destinations:
                raise MediaError('多个语义不能覆盖同一节点输入')
            destinations.add((nid, key))
            result[semantic].append(entry)
    return result


def patch_graph(graph, info, bindings, values):
    graph = copy.deepcopy(graph)
    next_id = max([int(nid) for nid in graph if nid.isdigit()] + [0]) + 1

    def batch_image(names):
        nonlocal next_id
        if 'LoadImage' not in info or (len(names) > 1 and 'ImageBatch' not in info):
            raise MediaError('缺少 LoadImage / ImageBatch 节点')
        previous = None
        for name in names:
            nid = str(next_id); next_id += 1
            graph[nid] = {'class_type': 'LoadImage', 'inputs': {'image': name}}
            link = [nid, 0]
            if previous:
                nid = str(next_id); next_id += 1
                graph[nid] = {'class_type': 'ImageBatch', 'inputs': {'image1': previous, 'image2': link}}
                link = [nid, 0]
            previous = link
        return previous

    for semantic, value in values.items():
        entries = bindings.get(semantic, [])
        if not entries or value is None:
            continue
        is_media = semantic in ('reference_images', 'tail_images', 'end_image')
        if semantic == 'end_image' and isinstance(value, str):
            value = [value]
        if is_media and not value:
            continue
        image_socket = is_media and len(entries) == 1 and node_inputs(info, graph[entries[0]['node_id']])[entries[0]['input']][0] == 'IMAGE'
        if is_media and not image_socket and len(value) > len(entries):
            raise MediaError('工作流的参考帧输入数量不足')
        for index, entry in enumerate(entries):
            nid, key = entry['node_id'], entry['input']
            if image_socket:
                replacement = batch_image(value)
            elif is_media:
                if index >= len(value):
                    continue
                replacement = value[index]
            else:
                replacement = value
            graph[nid]['inputs'][key] = replacement
    return graph


def references(body):
    refs = body.get('reference_images', [])
    if not isinstance(refs, list) or len(refs) > 6:
        raise MediaError('参考图最多六张')
    def name(value):
        result = value.get('name') if isinstance(value, dict) else value
        # controlled_path verifies syntax without requiring the file yet.
        controlled_path(Path.cwd(), result, exists=False)
        return result
    names = [name(ref) for ref in refs]
    source = name(body['source_media']) if body.get('source_media') else None
    if any(not n.endswith('.png') for n in names):
        raise MediaError('关键帧必须是 PNG 图片')
    return names, source


def validate_job(body):
    fields = (('job_type', 'profile', 'width', 'height', 'frames', 'fps', 'vram_gb', 'vae_tiling', 'offload')
              if body.get('job_type') == 'video' else
              ('job_type', 'media_type', 'scale', 'target_short_edge', 'denoise', 'color_correction', 'tile_size', 'batch_size'))
    report = validate_video_request({key: body[key] for key in fields if key in body})
    if not report['ok']:
        raise MediaError('; '.join(error['message'] for error in report['errors']))
    names, source = references(body)
    if body['job_type'] == 'seedvr2':
        if not source:
            raise MediaError('精修需要来源媒体')
    else:
        mode = body.get('mode', 'ref2v')
        if mode not in ('t2v', 'ref2v', 'storyboard', 'continuation'):
            raise MediaError('未知视频模式')
        if mode == 't2v':
            try:
                validate_h3_text_video(body)
            except ValueError as exc:
                raise MediaError(str(exc)) from None
        if mode == 'ref2v' and not 1 <= len(names) <= 3:
            raise MediaError('Ref2V 需要 1–3 张参考图')
        if mode == 'storyboard' and not 2 <= len(names) <= 6:
            raise MediaError('分镜视频需要 2–6 张关键帧')
        if mode == 'continuation' and (not source or not source.endswith(('.mp4', '.webm'))):
            raise MediaError('续写需要来源视频')
        tail = body.get('tail_frames', 5)
        if type(tail) is not int or not 5 <= tail <= 9:
            raise MediaError('续写尾帧数必须为 5–9')
    for key in ('prompt', 'negative_prompt'):
        if not isinstance(body.get(key, ''), str) or len(body.get(key, '')) > 40000:
            raise MediaError('提示词格式或长度无效')
    return report['parameters']


async def execute_graph(gateway, graph, comfy, expected_video, progress=None):
    from koma_progress import ComfyProgress
    monitor = ComfyProgress(comfy, graph, progress or (lambda event: gateway.ENGINE_JOB.update(event)))
    pid = None
    destination = None
    try:
        await monitor.start()
        async with httpx.AsyncClient(timeout=gateway.TIMEOUT) as client:
            response = await client.post(comfy + '/prompt', json={'prompt': graph, 'client_id': monitor.client_id})
            if response.status_code != 200:
                raise MediaError('ComfyUI 拒绝媒体工作流，请检查节点输入')
            result = response.json()
            pid = result.get('prompt_id')
            if not isinstance(pid, str) or result.get('node_errors'):
                raise MediaError('媒体工作流未通过 ComfyUI 校验')
            monitor.bind(pid)
            gateway.ENGINE_JOB.update(prompt_id=pid, phase='queued', started_at=time.time())
            deadline = time.monotonic() + gateway.TIMEOUT
            while time.monotonic() < deadline:
                reply = await client.get(comfy + '/history/' + pid)
                reply.raise_for_status()
                entry = reply.json().get(pid, {})
                status = entry.get('status', {})
                if status.get('status_str') == 'error':
                    raise MediaError('媒体工作流执行失败，请检查 GPU 端节点日志')
                if status.get('completed') is True:
                    break
                await asyncio.sleep(.4)
            else:
                raise TimeoutError('媒体工作流超时')
            assets = []
            def visit(value):
                if isinstance(value, dict):
                    filename = value.get('filename')
                    if isinstance(filename, str) and Path(filename).suffix.lower() in MIMES and value.get('type', 'output') == 'output':
                        assets.append(value)
                    for child in value.values():
                        visit(child)
                elif isinstance(value, list):
                    for child in value:
                        visit(child)
            visit(entry.get('outputs', {}))
            assets = [asset for asset in assets if (Path(asset['filename']).suffix.lower() != '.png') == expected_video]
            if not assets:
                raise MediaError('工作流没有保存所需的 PNG / MP4 / WebM 结果')
            asset = assets[-1]
            destination = gateway.OUT_DIR / new_name(Path(asset['filename']).suffix.lower().lstrip('.'))
            total = 0
            async with client.stream('GET', comfy + '/view', params={key: asset.get(key, 'output' if key == 'type' else '') for key in ('filename', 'subfolder', 'type')}) as response:
                response.raise_for_status()
                with destination.open('xb') as output:
                    async for chunk in response.aiter_bytes(65536):
                        total += len(chunk)
                        if total > MAX_MEDIA_BYTES:
                            raise MediaError('视频输出超过 100 MiB')
                        output.write(chunk)
            await bounded_thread(probe, destination)
            return destination
    except BaseException:
        if pid:
            await asyncio.shield(gateway._cancel_comfy_prompt(pid, comfy_url=comfy))
        if destination:
            destination.unlink(missing_ok=True)
        raise
    finally:
        await monitor.stop()


def attach_media(gateway):
    def input_dir():
        directory = gateway.OUT_DIR / '_inputs'
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def local(name):
        try:
            return controlled_path(input_dir(), name)
        except MediaError:
            return controlled_path(gateway.OUT_DIR, name)

    async def object_info(comfy):
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(comfy + '/object_info')
            response.raise_for_status()
            result = response.json()
        if not isinstance(result, dict):
            raise MediaError('无法读取 ComfyUI 节点表')
        return result

    async def upload(client, comfy, path):
        with path.open('rb') as source:
            response = await client.post(comfy + '/upload/image', files={'image': (path.name, source, MIMES[path.suffix])}, data={'overwrite': 'true', 'type': 'input'})
        response.raise_for_status()
        value = response.json()
        if value.get('name') != path.name or value.get('subfolder', ''):
            raise MediaError('ComfyUI 未确认输入文件名')
        return path.name

    async def record(path, body):
        posters = []
        sidecar = path.with_suffix(path.suffix + '.json')
        temporary = sidecar.with_suffix(sidecar.suffix + '.tmp')
        try:
            meta = await bounded_thread(probe, path)
            result = {**meta, 'name': path.name, 'url': '/files/' + path.name,
                      'size': f"{meta['width']}x{meta['height']}",
                      'operation': body.get('operation') or body.get('mode') or body.get('job_type'),
                      'seed': body.get('seed', 0)}
            if type(body.get('steps')) is int and 1 <= body['steps'] <= 1000:
                result['steps'] = body['steps']
            if body.get('parent_id'):
                result['parent_id'] = body['parent_id']
            if meta['media_type'] == 'video':
                await bounded_thread(extract_frames, path, gateway.OUT_DIR, timestamps_sec=[0], owned_paths=posters)
                result['poster_name'] = posters[0].name
            temporary.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
            temporary.replace(sidecar)
            return result
        except BaseException:
            for target in [path, sidecar, temporary, *posters]:
                target.unlink(missing_ok=True)
            raise

    @gateway.app.exception_handler(MediaError)
    async def media_error(request: Request, exc: MediaError):
        return JSONResponse({'error': str(exc)}, status_code=400, headers={'Cache-Control': 'no-store'})

    @gateway.app.put('/media/inputs/{name}')
    async def stage(name: str, request: Request):
        gateway.check_auth(request)
        destination = controlled_path(input_dir(), name, exists=False)
        if request.headers.get('content-type', '').split(';')[0] != MIMES[destination.suffix]:
            return JSONResponse({'error': '媒体类型与文件名不匹配'}, status_code=415)
        temporary = destination.with_name(destination.stem + '.' + uuid.uuid4().hex + destination.suffix)
        total = 0
        try:
            with temporary.open('xb') as output:
                async for chunk in request.stream():
                    total += len(chunk)
                    if total > MAX_MEDIA_BYTES:
                        return JSONResponse({'error': '媒体超过 100 MiB'}, status_code=413)
                    output.write(chunk)
            metadata = await bounded_thread(probe, temporary)
            if destination.exists():
                def digest(path):
                    with path.open('rb') as file:
                        return hashlib.file_digest(file, 'sha256').hexdigest()
                if await bounded_thread(digest, destination) != await bounded_thread(digest, temporary):
                    return JSONResponse({'error': '同名输入内容冲突'}, status_code=409)
            else:
                temporary.replace(destination)
            return {'ok': True, 'name': name, **metadata}
        finally:
            temporary.unlink(missing_ok=True)

    @gateway.app.get('/media/capabilities')
    @gateway.app.get('/video/capabilities')
    async def media_capabilities(request: Request):
        gateway.check_auth(request)
        tools = capabilities()
        workflows = []
        try:
            info = await object_info(gateway.COMFY)
        except (httpx.HTTPError, ValueError):
            info = {}
        for name in gateway.list_workflows():
            try:
                bundle = gateway.saved_bundle(name)
                graph = bundle['workflow']
                classes = ' '.join(n['class_type'].lower() for n in graph.values())
                job_type = 'seedvr2' if 'seedvr' in classes else 'video'
                if job_type == 'video' and not any(marker in classes for marker in ('video', 'vhs_', 'wan', 'ltx', 'h3')):
                    continue
                bindings = infer_bindings(graph, info)
                profiles = ['minimax-h3'] if 'minimax' in classes or 'h3' in classes else ['wan'] if 'wan' in classes else ['ltx-video'] if 'ltx' in classes else []
                slots = bindings.get('reference_images', [])
                modes = ['t2v'] if is_h3_text_video(graph, bindings) else []
                modes += (['ref2v'] if slots else []) + (['storyboard'] if len(slots) >= 2 or bindings.get('end_image') else []) + (['continuation'] if bindings.get('tail_images') or bindings.get('source_media') else [])
                report = gateway.inspect_workflow(bundle, info) if info else {'ok': False}
                ready = bool(report['ok'] and tools['ffmpeg'])
                if 't2v' in modes and not H3_T2V_INPUTS.issubset(bindings):
                    ready = False
                workflows.append({'name': name, 'job_types': [job_type], 'profiles': profiles,
                                  'modes': modes, 'bindings': bindings, 'ready': ready,
                                  'parameters': sorted(bindings), 'defaults': numeric_defaults(graph, bindings),
                                  'error': None if ready else '缺少节点、模型或 ffmpeg'})
            except ValueError:
                workflows.append({'name': name, 'ready': False, 'error': '工作流格式无效', 'job_types': [], 'profiles': [], 'modes': [], 'bindings': {}})
        return {**tools, 'media_workflows': workflows, 'binding_semantics': sorted(SEMANTICS)}

    async def generate_media(body, progress=None):
        if not isinstance(body, dict):
            raise MediaError('媒体请求必须为 JSON 对象')
        parameters = validate_job(body)
        from workflow_forms import validate_loras
        loras = validate_loras(body.get('loras', []))
        if not capabilities()['ffmpeg']:
            raise MediaError('缺少 ffmpeg，无法验证及保存媒体结果')
        bundle = normalize_workflow(body['workflow_bundle']) if body.get('workflow_bundle') else gateway.saved_bundle(body.get('wf', ''))
        original = bundle['workflow']
        names, source = references(body)
        for name in names + ([source] if source else []):
            local(name)
        mode = body.get('mode', 'ref2v')
        expected_video = body['job_type'] == 'video' or body.get('media_type') == 'video'
        intermediates = []
        output = None
        saved = False
        try:
            with gateway.ACTIVITY.job():
                async with asyncio.timeout(gateway.TIMEOUT), gateway._acquire_comfy_port() as comfy:
                    info = await object_info(comfy)
                    if body.get('workflow_values'):
                        from workflow_forms import apply_workflow_values
                        bundle = apply_workflow_values(bundle, info, body['workflow_values'])
                        original = bundle['workflow']
                    report = gateway.inspect_workflow(bundle, info)
                    if not report['ok']:
                        raise MediaError('媒体工作流依赖未就绪')
                    original = gateway.apply_lora_overrides(copy.deepcopy(original), loras)
                    if not gateway.inspect_workflow({**bundle, 'workflow': original}, info)['ok']:
                        raise MediaError('LoRA 工作流依赖未就绪')
                    inferred = infer_bindings(original, info)
                    bindings = checked_bindings(original, info, body.get('bindings') or inferred)
                    if body['job_type'] == 'video' and mode == 't2v':
                        if not is_h3_text_video(original, inferred) or not H3_T2V_INPUTS.issubset(bindings):
                            raise MediaError('请选择具有完整参数绑定的 MiniMax H3 纯文生视频工作流')
                    elif body['job_type'] == 'video' and is_h3_text_video(original, inferred):
                        raise MediaError('当前 MiniMax H3 工作流只支持纯文生视频')
                    values = {**parameters, **{key: body[key] for key in SEMANTICS if key in body}}
                    values.pop('source_media', None); values.pop('reference_images', None)
                    values['seed'] = int(values.get('seed') or 0)
                    async with httpx.AsyncClient(timeout=300) as client:
                        for name in names + ([source] if source else []):
                            await upload(client, comfy, local(name))
                        if body['job_type'] == 'seedvr2':
                            meta = await bounded_thread(probe, local(source))
                            if meta['media_type'] != body['media_type']:
                                raise MediaError('精修来源类型与请求不一致')
                            if 'source_media' not in bindings and meta['media_type'] == 'video':
                                raise MediaError('该工作流没有视频载入绑定')
                            values['source_media'] = source
                            values['reference_images'] = [source] if meta['media_type'] == 'image' else []
                            if 'scale' in parameters and 'scale' not in bindings:
                                values['width'] = round(meta['width'] * parameters['scale'])
                                values['height'] = round(meta['height'] * parameters['scale'])
                                if 'target_short_edge' in bindings:
                                    values['target_short_edge'] = round(min(meta['width'], meta['height']) * parameters['scale'])
                            elif 'target_short_edge' in parameters and 'target_short_edge' not in bindings:
                                factor = parameters['target_short_edge'] / min(meta['width'], meta['height'])
                                values['width'], values['height'] = round(meta['width']*factor), round(meta['height']*factor)
                            if not any(key in bindings for key in ('scale', 'target_short_edge')) and not all(key in bindings for key in ('width', 'height')):
                                raise MediaError('该 SeedVR2 工作流没有目标尺寸绑定')
                            for key in ('denoise', 'color_correction', 'tile_size', 'batch_size'):
                                if key not in bindings and key in body:
                                    raise MediaError(f'工作流不支持 {key}，请绑定实际节点输入')
                            graph = patch_graph(original, info, bindings, values)
                            output = await execute_graph(gateway, graph, comfy, expected_video, progress)
                            refined = await bounded_thread(probe, output)
                            factor = parameters.get('scale') or parameters['target_short_edge']/min(meta['width'], meta['height'])
                            expected_width, expected_height = round(meta['width']*factor), round(meta['height']*factor)
                            if (refined['media_type'] != meta['media_type'] or abs(refined['width']-expected_width)>32 or abs(refined['height']-expected_height)>32):
                                raise MediaError('精修结果类型或目标尺寸不符，请检查 SeedVR2 绑定')
                            if meta['media_type']=='video' and (refined['frame_count'] != meta['frame_count'] or abs(refined['fps']-meta['fps'])>.02):
                                raise MediaError('精修视频帧数或帧率改变，请检查时间窗和保存节点')
                        else:
                            if mode == 'continuation':
                                if not bindings.get('tail_images') and not bindings.get('source_media'):
                                    raise MediaError('续写工作流需要尾帧批次或视频载入绑定')
                                tail = []
                                try:
                                    await bounded_thread(extract_frames, local(source), gateway.OUT_DIR, tail_frames=body.get('tail_frames', 5), owned_paths=tail)
                                finally:
                                    intermediates.extend(tail)
                                for path in tail:
                                    await upload(client, comfy, path)
                                values['tail_images'] = [path.name for path in tail]
                                if bindings.get('source_media'):
                                    from video_support import run_ffmpeg
                                    clip = gateway.OUT_DIR / new_name('mp4')
                                    intermediates.append(clip)
                                    meta = await bounded_thread(probe, local(source))
                                    start = max(0, meta['frame_count'] - body.get('tail_frames', 5))
                                    await bounded_thread(run_ffmpeg, ['-i', local(source), '-vf', f'trim=start_frame={start},setpts=PTS-STARTPTS', '-an', '-c:v', 'libx264', '-crf', '18', clip])
                                    await upload(client, comfy, clip)
                                    values['source_media'] = clip.name
                                values['reference_images'] = [tail[-1].name] if not bindings.get('tail_images') else []
                            elif mode != 't2v':
                                values['reference_images'] = names
                            segments = []
                            segment_count = len(names)-1 if mode == 'storyboard' else 1
                            if mode == 'storyboard' and len(bindings.get('reference_images', [])) < 2 and not bindings.get('end_image'):
                                raise MediaError('分镜工作流需要首帧和尾帧两个绑定')
                            prompts = body.get('keyframe_prompts', [])
                            if not isinstance(prompts, list) or any(not isinstance(p, str) or len(p)>40000 for p in prompts):
                                raise MediaError('分镜过渡提示词格式错误')
                            for index in range(segment_count):
                                segment_values = {**values}
                                if mode == 'storyboard':
                                    segment_values['reference_images'] = names[index:index+2] if len(bindings.get('reference_images', [])) >= 2 else [names[index]]
                                    segment_values['end_image'] = names[index+1]
                                    if index < len(prompts):
                                        segment_values['prompt'] = prompts[index]
                                graph = patch_graph(original, info, bindings, segment_values)
                                segment = await execute_graph(gateway, graph, comfy, True, progress)
                                metadata = await bounded_thread(probe, segment)
                                if ((metadata['width'],metadata['height'],metadata['frame_count']) != (parameters['width'],parameters['height'],parameters['frames'])
                                        or abs(metadata['fps']-parameters['fps']) > .02):
                                    segment.unlink(missing_ok=True)
                                    raise MediaError('工作流输出尺寸、帧数或帧率与参数不符，请检查绑定')
                                segments.append(segment)
                                intermediates.append(segment)
                            if mode in ('storyboard', 'continuation'):
                                intermediates.extend(segments)
                                output = gateway.OUT_DIR / new_name('mp4')
                                sources = [local(source), *segments] if mode == 'continuation' else segments
                                await bounded_thread(stitch, sources, output, overlap_frames=body.get('overlap_frames') if body.get('overlap_frames') is not None else body.get('tail_frames', 5) if mode == 'continuation' else 0)
                            else:
                                output = segments[0]
                    gateway.STATS.update(last_workflow=body.get('wf'), last_workflow_hash=workflow_hash(bundle))
                    try:
                        result = await record(output, body)
                        saved = True
                        return {'images': [result]}
                    finally:
                        for path in intermediates:
                            if saved and path == output:
                                continue
                            path.unlink(missing_ok=True)
        finally:
            for path in intermediates:
                if saved and path == output:
                    continue
                path.unlink(missing_ok=True)
            if output and not saved:
                output.unlink(missing_ok=True)

    gateway.generate_media = generate_media

    @gateway.app.post('/media/generate')
    async def media_generate(request: Request):
        gateway.check_auth(request)
        return await gateway.generate_media(await gateway.workflow_body(request))

    @gateway.app.post('/video/extract-frames')
    async def frames(request: Request):
        gateway.check_auth(request)
        body = await gateway.workflow_body(request)
        _, source = references(body)
        if not source:
            raise MediaError('需要 source_media')
        with gateway.ACTIVITY.job():
            paths, saved = [], False
            try:
                await bounded_thread(extract_frames, local(source), gateway.OUT_DIR,
                                     timestamps_sec=body.get('timestamps_sec'), tail_frames=body.get('tail_frames'), owned_paths=paths)
                images = [await record(path, {**body, 'operation': 'extract'}) for path in paths]
                saved = True
                return {'ok': True, 'images': images}
            finally:
                if not saved:
                    for path in paths:
                        path.unlink(missing_ok=True)
                        path.with_suffix(path.suffix + '.json').unlink(missing_ok=True)

    @gateway.app.post('/video/stitch')
    async def join(request: Request):
        gateway.check_auth(request)
        body = await gateway.workflow_body(request)
        refs = body.get('segments')
        if not isinstance(refs, list) or not 1 <= len(refs) <= 64:
            raise MediaError('segments 必须为 1–64 项')
        paths = [local(ref.get('name') if isinstance(ref, dict) else ref) for ref in refs]
        output = gateway.OUT_DIR / new_name('mp4')
        with gateway.ACTIVITY.job():
            saved = False
            try:
                await bounded_thread(stitch, paths, output, overlap_frames=body.get('overlap_frames', 0),
                                     transition=body.get('transition', 'cut'), transition_sec=body.get('transition_sec', .2))
                result = await record(output, {**body, 'operation': 'stitch'})
                saved = True
                return {'ok': True, 'images': [result]}
            finally:
                if not saved:
                    output.unlink(missing_ok=True)
