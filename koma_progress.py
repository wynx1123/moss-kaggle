"""Observe ComfyUI's real node events. Never estimate whole-workflow progress."""
from __future__ import annotations

import asyncio
import json
import math
import uuid
from urllib.parse import urlencode, urlsplit, urlunsplit

from websockets.asyncio.client import connect


def node_phase(class_type: str) -> str:
    name = class_type.lower()
    if 'sampler' in name:
        return 'sampling'
    if 'upscale' in name:
        return 'upscaling'
    if 'vaedecode' in name:
        return 'decoding'
    if 'saveimage' in name:
        return 'saving'
    if 'loader' in name or 'load' in name:
        return 'loading'
    if 'textencode' in name:
        return 'encoding'
    return 'executing'


class ComfyProgress:
    """A separate client ID per generation prevents concurrent jobs mixing events."""
    def __init__(self, base_url, workflow, emit):
        self.client_id = uuid.uuid4().hex
        parts = urlsplit(base_url)
        self.url = urlunsplit(('wss' if parts.scheme == 'https' else 'ws', parts.netloc,
                              parts.path.rstrip('/') + '/ws', urlencode({'clientId': self.client_id}), ''))
        self.workflow = workflow
        self.emit = emit
        self.prompt_id = None
        self.current_node = None
        self.pending = []
        self.first_attempt = asyncio.Event()
        self.task = None
        self.connected = False

    async def start(self):
        self.task = asyncio.create_task(self._listen())
        await self.first_attempt.wait()

    async def stop(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    def bind(self, prompt_id):
        self.prompt_id = prompt_id
        pending, self.pending = self.pending, []
        for message in pending:
            self.accept(message)

    def accept(self, message):
        if not isinstance(message, dict) or not isinstance(message.get('data'), dict):
            return
        kind, data = message.get('type'), message['data']
        if kind not in {'execution_start', 'executing', 'progress', 'execution_cached',
                        'execution_success', 'execution_error', 'execution_interrupted'}:
            return
        if self.prompt_id is None:
            self.pending.append(message)
            self.pending = self.pending[-128:]
            return
        if data.get('prompt_id') is not None and data['prompt_id'] != self.prompt_id:
            return
        # Older ComfyUI versions omit prompt_id in some messages. They are still
        # scoped to this request's unique WebSocket client ID, never a shared ID.
        node = data.get('node', self.current_node)
        graph_node = self.workflow.get(str(node), {})
        class_type = str(graph_node.get('class_type', ''))
        meta = graph_node.get('_meta') or {}
        title = str(meta.get('title') or class_type or node or '')[:120] if isinstance(meta, dict) else class_type
        event = {'source': 'comfy-websocket', 'prompt_id': self.prompt_id,
                 'node': node, 'node_name': title, 'current': None, 'total': None, 'percent': None}
        if kind == 'progress':
            current, total = data.get('value'), data.get('max')
            try:
                invalid = any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
                              for v in (current, total))
            except OverflowError:
                return
            if invalid or total <= 0 or current < 0 or current > total:
                return
            event.update(phase=node_phase(class_type), current=current, total=total,
                         percent=round(current / total * 100, 1))
        elif kind == 'executing':
            self.current_node = node
            event['phase'] = node_phase(class_type) if node is not None else 'finishing'
        elif kind == 'execution_start':
            event['phase'] = 'executing'
        elif kind == 'execution_cached':
            if not isinstance(data.get('nodes'), list):
                return
            event.update(phase='cached', cached_nodes=len(data['nodes']))
        elif kind == 'execution_success':
            event['phase'] = 'finishing'
        else:
            event.update(phase='failed', message=str(data.get('exception_message') or 'ComfyUI 执行中断')[:500])
        self.emit(event)

    async def _listen(self):
        delay = .5
        while True:
            try:
                async with connect(self.url, proxy=None, open_timeout=2, close_timeout=1,
                                   ping_interval=15, ping_timeout=15, max_size=8 * 1024 * 1024,
                                   max_queue=16, compression=None) as socket:
                    self.connected = True
                    delay = .5
                    self.emit({'source': 'comfy-websocket', 'transport': 'connected'})
                    self.first_attempt.set()
                    async for raw in socket:
                        if not isinstance(raw, str):
                            continue  # Preview bitmaps are intentionally not sent through the panel.
                        try:
                            self.accept(json.loads(raw))
                        except (ValueError, TypeError):
                            continue
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            self.connected = False
            self.first_attempt.set()
            self.emit({'source': 'comfy-websocket', 'transport': 'reconnecting',
                       'message': '采样进度连接暂不可用，正在重连；仍在检查实际执行结果。'})
            await asyncio.sleep(delay)
            delay = min(delay * 2, 5)
