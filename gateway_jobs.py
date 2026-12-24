"""Durable, idempotent gateway jobs for every Koma GPU runtime.

The receipt is committed before invoking the existing generation handler. A
duplicate POST returns the receipt and never re-submits the ComfyUI workflow.
"""
from __future__ import annotations
import asyncio
import contextvars
import hashlib
import json
import os
from pathlib import Path
import re
import time

CURRENT_JOB = contextvars.ContextVar('koma_edge_job', default=None)


def attach_jobs(gateway):
    from fastapi import Request
    from fastapi.responses import JSONResponse
    import httpx
    # Request must also be available to FastAPI's postponed annotation resolver.
    globals()['Request'] = Request
    directory = Path(os.environ.get('KOMA_EDGE_JOBS_DIR') or os.environ.get('KOMA_JOBS_DIR') or str(gateway.OUT_DIR.parent / 'jobs'))
    directory.mkdir(parents=True, exist_ok=True)
    locks, tasks = {}, {}

    def read(job_id):
        path = directory / (job_id + '.json')
        return json.loads(path.read_text()) if path.exists() else None

    def save(job_id, **values):
        state = {**(read(job_id) or {}), **values, 'updated_at': time.time()}
        destination = directory / (job_id + '.json')
        temporary = destination.with_suffix('.tmp')
        temporary.write_text(json.dumps(state, ensure_ascii=False))
        temporary.chmod(0o600)
        temporary.replace(destination)
        return state

    def observe(generate, *, media=False):
        async def observed_generate(*args, **kwargs):
            job_id = CURRENT_JOB.get()
            if job_id:
                previous = kwargs.get('progress')

                def progress(event):
                    # Never persist raw Comfy exceptions or provider messages.
                    save(job_id, progress={k: v for k, v in event.items() if k != 'message'})
                    if previous:
                        previous(event)
                    elif media:
                        gateway.ENGINE_JOB.update(event)
                kwargs['progress'] = progress
            return await generate(*args, **kwargs)
        return observed_generate

    gateway.generate = observe(gateway.generate)
    if hasattr(gateway, 'generate_media'):
        gateway.generate_media = observe(gateway.generate_media, media=True)

    async def execute(job_id, body, protocol):
        token = CURRENT_JOB.set(job_id)
        save(job_id, phase='running', started_at=time.time())
        try:
            path = '/media/generate' if protocol == 'media' else '/ai/generate-image' if protocol == 'nai' else '/v1/images/generations'
            headers = {'Authorization': 'Bearer ' + gateway.API_KEY, 'Accept': 'application/json'}
            transport = httpx.ASGITransport(app=gateway.app)
            async with httpx.AsyncClient(transport=transport, base_url='http://127.0.0.1:8000', timeout=None) as client:
                response = await client.post(path, json=body, headers=headers)
            if response.status_code >= 400:
                save(job_id, phase='error', error={'message': '生成失败，请检查工作流或 GPU 引擎', 'status': response.status_code})
            else:
                result = response.json()
                result['metadata'] = {'workflow': gateway.STATS.get('last_workflow'),
                                      'wf': gateway.STATS.get('last_workflow'),
                                      'workflow_hash': gateway.STATS.get('last_workflow_hash')}
                save(job_id, phase='complete', result=result, completed_at=time.time())
        except BaseException as error:
            # Exceptions can carry provider access tokens; expose only the class.
            save(job_id, phase='error', error={'message': '生成任务中断或引擎失败', 'type': type(error).__name__})
            if isinstance(error, asyncio.CancelledError):
                raise
        finally:
            CURRENT_JOB.reset(token)
            tasks.pop(job_id, None)

    @gateway.app.post('/koma-jobs')
    async def submit(request: Request):
        gateway.check_auth(request)
        body = await gateway.workflow_body(request)
        if not isinstance(body, dict):
            return JSONResponse({'error': 'invalid job request'}, status_code=400)
        job_id = body.get('id')
        if not isinstance(job_id, str) or not re.fullmatch('[a-f0-9]{32}', job_id):
            return JSONResponse({'error': 'invalid job id'}, status_code=400)
        if body.get('protocol') not in {'openai', 'nai', 'media'} or not isinstance(body.get('body'), dict):
            return JSONResponse({'error': 'invalid job request'}, status_code=400)
        digest = hashlib.sha256(json.dumps({'body': body['body'], 'protocol': body['protocol']}, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        async with locks.setdefault(job_id, asyncio.Lock()):
            existing = read(job_id)
            if existing:
                if existing['request_hash'] != digest:
                    return JSONResponse({'error': 'idempotency conflict'}, status_code=409)
                return existing
            save(job_id, id=job_id, phase='queued', request_hash=digest, created_at=time.time(), result=None, error=None)
            tasks[job_id] = asyncio.create_task(execute(job_id, body['body'], body['protocol']))
            return read(job_id)

    @gateway.app.post('/koma-jobs/{job_id}/cancel')
    async def cancel(job_id: str, request: Request):
        gateway.check_auth(request)
        if not re.fullmatch('[a-f0-9]{32}', job_id):
            return JSONResponse({'error': 'invalid job id'}, status_code=400)
        async with locks.setdefault(job_id, asyncio.Lock()):
            state = read(job_id)
            if state is None:
                return JSONResponse({'error': 'job not found'}, status_code=404)
            task = tasks.get(job_id)
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                save(job_id, phase='error', cancelled=True, error={'message': '任务已取消'})
            return read(job_id)

    @gateway.app.get('/koma-jobs/{job_id}')
    async def status(job_id: str, request: Request):
        gateway.check_auth(request)
        if not re.fullmatch('[a-f0-9]{32}', job_id):
            return JSONResponse({'error': 'invalid job id'}, status_code=400)
        result = read(job_id)
        if result is None:
            return JSONResponse({'error': 'job not found'}, status_code=404)
        return result

    @gateway.app.on_event('startup')
    async def recover():
        # A gateway process restart cannot prove whether Comfy accepted its old
        # prompt. Preserve the receipt and report interruption instead of replay.
        for path in directory.glob('*.json'):
            state = json.loads(path.read_text())
            if state.get('phase') in {'queued', 'running'}:
                save(path.stem, phase='error', error={'message': '网关重启，原任务无法恢复；未重复提交'})

    return tasks
