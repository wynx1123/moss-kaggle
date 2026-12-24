"""SQLite-backed persistent generation job queue for Koma Studio."""
from __future__ import annotations

import json
import copy
import math
import re
from pathlib import Path
import secrets
import sqlite3
import threading
import time
from typing import Any

if __package__:
    from .video_constraints import validate_h3_text_video, validate_video_request
    from .media_cache import MEDIA_NAME
    from .gallery_library import _metadata
else:
    from video_constraints import validate_h3_text_video, validate_video_request
    from media_cache import MEDIA_NAME
    from gallery_library import _metadata

MAX_QUEUE_BATCH = 40
MAX_QUEUE_HISTORY = 200
VALID_STATUSES = ('queued', 'running', 'done', 'failed', 'cancelled')
TERMINAL_STATUSES = ('done', 'failed', 'cancelled')


class QueueError(ValueError):
    """Actionable queue validation or state error."""

    def __init__(self, status: int, message: str):
        self.status = status
        self.message = message
        super().__init__(message)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _safe_json_loads(raw: str | None, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except ValueError:
        return fallback


def _validate_studio_fields(value):
    if 'route_requirements' in value:
        if __package__:
            from .studio import validate_requirements, StudioError
        else:
            from studio import validate_requirements, StudioError
        try:
            value['route_requirements'] = validate_requirements(value['route_requirements'])
        except StudioError as exc:
            raise QueueError(exc.status, exc.message) from None
    if 'workflow_values' in value:
        fields = value['workflow_values']
        if not isinstance(fields, dict) or len(fields) > 500:
            raise QueueError(400, '工作流表单参数过多或格式无效')
        for key, primitive in fields.items():
            if (not isinstance(key, str) or not re.fullmatch(r'[0-9A-Za-z_.-]{1,80}\.[0-9A-Za-z_.-]{1,80}', key)
                    or type(primitive) not in (str, int, float, bool)
                    or (isinstance(primitive, str) and (len(primitive) > 100000 or '\x00' in primitive))
                    or (type(primitive) in (int, float) and not math.isfinite(primitive))):
                raise QueueError(400, '工作流表单仅允许有效的节点字段与基础值')
        value['workflow_values'] = copy.deepcopy(fields)


def validate_snapshot(raw: object) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise QueueError(400, '任务参数快照必须是 JSON 对象')
    if raw.get('job_type') in ('video', 'seedvr2'):
        return validate_media_snapshot(raw)
    if 'job_type' in raw and raw['job_type'] != 'image':
        raise QueueError(400, '不支持的任务类型')
    prompt = str(raw.get('prompt') or '').strip()
    if not prompt:
        raise QueueError(400, '任务正向提示词不能为空')
    if len(prompt) > 20000:
        raise QueueError(400, '提示词过长（上限 20000 字符）')
    mode = str(raw.get('mode') or 'txt2img').strip().lower()
    if mode not in ('txt2img', 'img2img', 'inpaint'):
        raise QueueError(400, '不支持的生成模式，仅支持 txt2img / img2img / inpaint')
    try:
        width = int(raw.get('width') or 1024)
        height = int(raw.get('height') or 1024)
        steps = int(raw.get('steps') or 8)
        cfg_scale = float(raw.get('cfg_scale') if raw.get('cfg_scale') is not None else 1.0)
        lora_strength = float(raw.get('lora_strength') if raw.get('lora_strength') is not None else 1.0)
    except (TypeError, ValueError):
        raise QueueError(400, '任务宽高、步数或权重参数格式无效') from None
    if width < 256 or width > 2048 or height < 256 or height > 2048:
        raise QueueError(400, '图片宽高必须在 256–2048 之间')
    if steps < 1 or steps > 50:
        raise QueueError(400, '采样步数必须在 1–50 之间')
    if cfg_scale < 0 or cfg_scale > 12:
        raise QueueError(400, 'CFG 必须在 0–12 之间')
    if lora_strength < -4 or lora_strength > 4:
        raise QueueError(400, 'LoRA 权重必须在 -4 到 4 之间')
    out = dict(raw)
    _validate_studio_fields(out)
    out.update(
        mode=mode,
        prompt=prompt,
        negative_prompt=str(raw.get('negative_prompt') or '').strip()[:20000],
        width=width,
        height=height,
        steps=steps,
        cfg_scale=cfg_scale,
        lora_strength=lora_strength,
        upscale=bool(raw.get('upscale', False)),
    )
    return out


def validate_media_asset(value):
    if (not isinstance(value, dict) or set(value) != {'provider', 'name'}
            or value.get('provider') not in ('colab', 'kaggle')
            or not isinstance(value.get('name'), str) or not MEDIA_NAME.fullmatch(value['name'])):
        raise QueueError(400, '来源媒体应为当前图库的 provider / name 标识')
    return {'provider': value['provider'], 'name': value['name']}


def validate_media_snapshot(raw):
    job_type = raw['job_type']
    common = {'job_type', 'wf', 'bindings', 'prompt', 'negative_prompt', 'seed', 'steps',
              'cfg_scale', 'reference_images', 'source_media', 'parent_id', 'operation',
              'title', 'project', 'tags', 'favorite', 'workflow_bundle', 'workflow_values', 'route_requirements', 'loras'}
    video = {'profile', 'width', 'height', 'frames', 'fps', 'vram_gb', 'vae_tiling', 'offload',
             'mode', 'keyframe_prompts', 'tail_frames', 'overlap_frames', 'motion_strength'}
    refinement = {'media_type', 'scale', 'target_short_edge', 'denoise', 'color_correction',
                  'tile_size', 'batch_size'}
    if any(key not in common | (video if job_type == 'video' else refinement) for key in raw):
        raise QueueError(400, '媒体任务包含未支持的字段')
    preflight_keys = ({'job_type', 'profile', 'width', 'height', 'frames', 'fps', 'vram_gb', 'vae_tiling', 'offload'}
                      if job_type == 'video' else {'job_type'} | refinement)
    checked = validate_video_request({key: value for key, value in raw.items() if key in preflight_keys})
    if not checked['ok']:
        raise QueueError(400, checked['errors'][0]['message'])
    out = {**checked['parameters'], 'job_type': job_type}
    studio_fields = {key: raw[key] for key in ('route_requirements', 'workflow_values') if key in raw}
    _validate_studio_fields(studio_fields)
    out.update(studio_fields)
    if 'loras' in raw:
        from workflow_forms import validate_loras
        try:
            out['loras'] = validate_loras(raw['loras'])
        except ValueError as error:
            raise QueueError(400, str(error)) from None
    out.pop('duration_sec', None)
    wf = raw.get('wf')
    if not isinstance(wf, str) or not re.fullmatch(r'[0-9A-Za-z_.\-\u4e00-\u9fff]{1,60}', wf) or wf in ('.', '..'):
        raise QueueError(400, '请先选择已保存的视频或 SeedVR2 工作流')
    out['wf'] = wf
    bindings = raw.get('bindings', {})
    if not isinstance(bindings, dict) or len(bindings) > 40:
        raise QueueError(400, 'bindings 应为最多 40 个参数映射')
    normalized = {}
    for semantic, targets in bindings.items():
        if not isinstance(semantic, str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,39}', semantic):
            raise QueueError(400, '工作流参数映射名称无效')
        targets = [targets] if isinstance(targets, dict) else targets
        if not isinstance(targets, list) or not 1 <= len(targets) <= 64:
            raise QueueError(400, '工作流参数映射目标无效')
        normalized[semantic] = []
        for target in targets:
            if (not isinstance(target, dict) or set(target) != {'node_id', 'input'}
                    or not isinstance(target['node_id'], (str, int)) or type(target['node_id']) is bool
                    or not re.fullmatch(r'[0-9A-Za-z_.-]{1,80}', str(target['node_id']))
                    or not isinstance(target['input'], str) or not re.fullmatch(r'[0-9A-Za-z_.-]{1,80}', target['input'])):
                raise QueueError(400, '工作流参数映射目标无效')
            normalized[semantic].append({'node_id': str(target['node_id']), 'input': target['input']})
    out['bindings'] = normalized
    if 'workflow_bundle' in raw:
        bundle = raw['workflow_bundle']
        if not isinstance(bundle, dict) or not isinstance(bundle.get('workflow'), dict):
            raise QueueError(400, '冻结工作流格式无效')
        out['workflow_bundle'] = copy.deepcopy(bundle)
    for key in ('prompt', 'negative_prompt'):
        value = raw.get(key, '')
        if not isinstance(value, str) or len(value) > 20000 or '\x00' in value:
            raise QueueError(400, '媒体提示词格式无效或超过 20000 字符')
        out[key] = value.strip()
    if job_type == 'video' and not out['prompt']:
        raise QueueError(400, '视频任务正向提示词不能为空')
    if raw.get('seed') not in (None, ''):
        value = raw['seed']
        if type(value) is int:
            seed = value
        elif isinstance(value, str) and re.fullmatch(r'[0-9]{1,20}', value):
            seed = int(value)
        else:
            raise QueueError(400, 'seed 应为十进制非负整数')
        if not 0 <= seed <= 2**64 - 1:
            raise QueueError(400, 'seed 超出允许范围')
        out['seed'] = str(seed)
    for key, default, minimum, maximum, integer in [('steps', 20, 1, 1000, True), ('cfg_scale', 1, 0, 100, False)]:
        value = raw.get(key, default)
        if (type(value) not in (int, float) or not math.isfinite(value)
                or not minimum <= value <= maximum or (integer and value != int(value))):
            raise QueueError(400, f'{key} 超出允许范围')
        out[key] = int(value) if integer else value
    references = raw.get('reference_images', [])
    if not isinstance(references, list) or len(references) > 6:
        raise QueueError(400, '参考图应为最多 6 张图库图片')
    out['reference_images'] = [validate_media_asset(asset) for asset in references]
    if any(not asset['name'].endswith('.png') for asset in out['reference_images']):
        raise QueueError(400, '参考帧仅支持图库 PNG 图片')
    if 'source_media' in raw:
        out['source_media'] = validate_media_asset(raw['source_media'])
    if job_type == 'video':
        mode = raw.get('mode', 'ref2v')
        mode = 'continuation' if mode == 'tail' else mode
        if mode not in ('t2v', 'ref2v', 'storyboard', 'continuation'):
            raise QueueError(400, '不支持的视频模式')
        out['mode'] = mode
        if mode == 't2v':
            try:
                validate_h3_text_video(raw)
            except ValueError as exc:
                raise QueueError(400, str(exc)) from None
        if mode == 'ref2v' and len(references) != 1:
            raise QueueError(400, 'Ref2V 需要一张参考帧')
        if mode == 'storyboard' and not 2 <= len(references) <= 6:
            raise QueueError(400, '分镜视频需要 2–6 张关键帧')
        if mode == 'continuation' and (not out.get('source_media') or out['source_media']['name'].endswith('.png')):
            raise QueueError(400, '续写需要图库 MP4 / WebM 视频')
        prompts = raw.get('keyframe_prompts', [])
        if (not isinstance(prompts, list) or len(prompts) > 5
                or any(not isinstance(text, str) or len(text) > 20000 or '\x00' in text for text in prompts)
                or (prompts and len(prompts) != max(0, len(references) - 1))):
            raise QueueError(400, '过渡提示词应与关键帧接缝数量一致')
        out['keyframe_prompts'] = list(prompts)
        for key, default, minimum, maximum, integer in [('tail_frames', 5, 5, 9, True),
                ('overlap_frames', 0, 0, out['frames'] - 1, True), ('motion_strength', 0.5, 0, 1, False)]:
            if key == 'overlap_frames' and raw.get(key) is None:
                continue
            value = raw.get(key, default)
            if (type(value) not in (int, float) or not math.isfinite(value)
                    or not minimum <= value <= maximum or (integer and value != int(value))):
                raise QueueError(400, f'{key} 超出允许范围')
            out[key] = int(value) if integer else value
    elif not out.get('source_media'):
        raise QueueError(400, 'SeedVR2 精修需要来源图片或视频')
    if job_type == 'seedvr2':
        source_type = 'image' if out['source_media']['name'].endswith('.png') else 'video'
        if source_type != out['media_type']:
            raise QueueError(400, 'SeedVR2 媒体类型与来源不一致')
    metadata = _metadata({key: raw[key] for key in ('parent_id', 'operation', 'project', 'tags', 'favorite') if key in raw})
    out.update(metadata)
    out.setdefault('operation', mode if job_type == 'video' else 'seedvr2')
    if 'parent_id' not in out:
        parent = out.get('source_media') or (out['reference_images'][0] if out['reference_images'] else None)
        if parent:
            out['parent_id'] = parent['provider'] + ':' + parent['name']
    return out


class QueueStore:
    """Thread-safe SQLite persistent job queue surviving page refreshes and restarts."""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA synchronous=NORMAL')
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS generation_queue (
                    id TEXT PRIMARY KEY,
                    provider TEXT NOT NULL DEFAULT 'kaggle',
                    title TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued',
                    snapshot_json TEXT NOT NULL,
                    progress_json TEXT,
                    result_json TEXT,
                    error TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL,
                    started_at INTEGER NOT NULL DEFAULT 0,
                    completed_at INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_queue_status_created
                    ON generation_queue(status, created_at ASC);
                CREATE INDEX IF NOT EXISTS idx_queue_created
                    ON generation_queue(created_at DESC);
                CREATE TABLE IF NOT EXISTS queue_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                INSERT OR IGNORE INTO queue_meta(key, value) VALUES ('concurrency', '1');
                """
            )

    def _row_to_item(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            'id': row['id'],
            'provider': row['provider'],
            'title': row['title'],
            'status': row['status'],
            'snapshot': _safe_json_loads(row['snapshot_json'], {}),
            'progress': _safe_json_loads(row['progress_json'], None),
            'result': _safe_json_loads(row['result_json'], None),
            'error': row['error'] or '',
            'created_at': int(row['created_at'] or 0),
            'started_at': int(row['started_at'] or 0),
            'completed_at': int(row['completed_at'] or 0),
            'updated_at': int(row['updated_at'] or 0),
        }

    def get_concurrency(self) -> int:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value FROM queue_meta WHERE key = 'concurrency'").fetchone()
            try:
                val = int(row['value']) if row else 1
            except (TypeError, ValueError):
                val = 1
            return 2 if val >= 2 else 1

    def set_concurrency(self, concurrency: object) -> int:
        if isinstance(concurrency, bool):
            raise QueueError(400, '并发数必须为 1 或 2')
        try:
            val = int(concurrency)
        except (TypeError, ValueError):
            raise QueueError(400, '并发数必须为 1 或 2') from None
        if val not in (1, 2):
            raise QueueError(400, '并发数仅支持 1（单路）或 2（双端口并发）')
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO queue_meta(key, value) VALUES ('concurrency', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(val),),
            )
        return val

    def recover_orphaned_running(self) -> int:
        now = _now_ms()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE generation_queue SET status = 'failed', "
                "error = '控制台已重启，中断任务未重复提交，可点击重跑', "
                "completed_at = ?, updated_at = ? WHERE status = 'running'",
                (now, now),
            )
            return int(cur.rowcount or 0)

    def _prune_history_unlocked(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            DELETE FROM generation_queue
            WHERE status IN ('done', 'failed', 'cancelled')
              AND id NOT IN (
                SELECT id FROM generation_queue
                WHERE status IN ('done', 'failed', 'cancelled')
                ORDER BY created_at DESC
                LIMIT ?
              )
            """,
            (MAX_QUEUE_HISTORY,),
        )

    def list_jobs(self, limit: int = 100) -> dict[str, Any]:
        capped = max(1, min(int(limit), MAX_QUEUE_HISTORY))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                'SELECT * FROM generation_queue ORDER BY created_at DESC, rowid DESC LIMIT ?',
                (capped,),
            ).fetchall()
            counts = {s: 0 for s in VALID_STATUSES}
            for crow in conn.execute('SELECT status, COUNT(*) AS cnt FROM generation_queue GROUP BY status'):
                st = crow['status']
                if st in counts:
                    counts[st] = int(crow['cnt'])
            row_meta = conn.execute("SELECT value FROM queue_meta WHERE key = 'concurrency'").fetchone()
            conc = 2 if row_meta and str(row_meta['value']) == '2' else 1
        return {
            'ok': True,
            'durable': True,
            'concurrency': conc,
            'stats': counts,
            'items': [self._row_to_item(r) for r in rows],
        }

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute('SELECT * FROM generation_queue WHERE id = ?', (job_id,)).fetchone()
            return self._row_to_item(row) if row else None

    def enqueue(self, entries: list[dict[str, Any]], *, provider: str = 'kaggle', workflow_resolver=None) -> list[dict[str, Any]]:
        if not isinstance(entries, list) or not entries:
            raise QueueError(400, '至少需要提交一个生成任务')
        if len(entries) > MAX_QUEUE_BATCH:
            raise QueueError(400, f'单次批量入队最多 {MAX_QUEUE_BATCH} 个任务')
        prov = 'colab' if provider == 'colab' else 'kaggle'
        # A selected node may host the only copy of a workflow. Fetch each
        # version once per batch, before acquiring the SQLite writer lock.
        snapshots = []
        for entry in entries:
            if not isinstance(entry, dict):
                raise QueueError(400, '队列任务项格式无效')
            snap = validate_snapshot(entry.get('snapshot') if 'snapshot' in entry else entry)
            if snap.get('wf') and not isinstance(snap['wf'], str):
                raise QueueError(400, '工作流名称必须是字符串')
            if snap.get('wf') and workflow_resolver is not None and 'workflow_bundle' in snap:
                raise QueueError(400, '命名工作流内容由服务端冻结，请只提交已保存的工作流名称')
            snapshots.append(snap)
        frozen = {}
        for snap in snapshots:
            if snap.get('wf') and workflow_resolver is not None:
                node_id = (snap.get('route_requirements') or {}).get('node_id')
                key = (snap['wf'], snap.get('mode'), node_id)
                if key not in frozen:
                    frozen[key] = workflow_resolver(snap)
                snap['workflow_bundle'] = copy.deepcopy(frozen[key])
            if snap.get('workflow_bundle') and snap.get('_locked_values'):
                snap['workflow_bundle']['locked_values'] = snap.pop('_locked_values')
        base_ms = _now_ms()
        created: list[dict[str, Any]] = []
        with self._lock, self._connect() as conn:
            for idx, (entry, snap) in enumerate(zip(entries, snapshots)):
                raw_title = str(entry.get('title') or snap.get('title') or '').strip()
                default_title = (f"Koma SeedVR2 · {snap['media_type']}" if snap.get('job_type') == 'seedvr2'
                                 else f"Koma {'视频' if snap.get('job_type') == 'video' else '生图'} · {snap['width']}×{snap['height']}")
                title = (raw_title or default_title)[:120]
                jid = f"job_{secrets.token_hex(8)}"
                ts = base_ms + idx
                conn.execute(
                    """
                    INSERT INTO generation_queue(
                        id, provider, title, status, snapshot_json, progress_json, result_json, error,
                        created_at, started_at, completed_at, updated_at
                    ) VALUES (?, ?, ?, 'queued', ?, NULL, NULL, '', ?, 0, 0, ?)
                    """,
                    (jid, prov, title, json.dumps(snap, ensure_ascii=False), ts, ts),
                )
                row = conn.execute('SELECT * FROM generation_queue WHERE id = ?', (jid,)).fetchone()
                created.append(self._row_to_item(row))
            self._prune_history_unlocked(conn)
        return created

    def claim_next(self, *, max_running: int = 1, federation: bool = False,
                   node_slots: dict[str, int] | None = None) -> dict[str, Any] | None:
        # The primary runtime has two ports at most. A federated pool may use
        # every declared node slot; the dispatcher supplies that aggregate.
        limit = max(1, int(max_running)) if federation else max(1, min(int(max_running), 2))
        now = _now_ms()
        with self._lock, self._connect() as conn:
            running = conn.execute("SELECT COUNT(*) AS cnt FROM generation_queue WHERE status = 'running'").fetchone()['cnt']
            if int(running) >= limit:
                return None
            # A managed LoRA is pinned to the node where its file was verified.
            # Keep a second shot pending until a slot on that specific node is free.
            available = dict(node_slots or {}) if federation else {}
            if available and running:
                for active in conn.execute("SELECT snapshot_json, progress_json FROM generation_queue WHERE status = 'running'"):
                    snap = _safe_json_loads(active['snapshot_json'], {})
                    target = (snap.get('route_requirements') or {}).get('node_id')
                    target = target or _safe_json_loads(active['progress_json'], {}).get('node_id')
                    if target in available:
                        available[target] -= 1
            row = None
            for candidate in conn.execute("SELECT * FROM generation_queue WHERE status = 'queued' ORDER BY created_at ASC, rowid ASC"):
                if available and running:
                    snap = _safe_json_loads(candidate['snapshot_json'], {})
                    target = (snap.get('route_requirements') or {}).get('node_id')
                    if target and available.get(target, 1) <= 0:
                        continue
                row = candidate
                break
            if row is None:
                return None
            progress = json.dumps({'phase': '正在提交至 GPU…', 'percent': 5}, ensure_ascii=False)
            conn.execute(
                "UPDATE generation_queue SET status = 'running', started_at = ?, updated_at = ?, progress_json = ? WHERE id = ? AND status = 'queued'",
                (now, now, progress, row['id']),
            )
            fresh = conn.execute('SELECT * FROM generation_queue WHERE id = ?', (row['id'],)).fetchone()
            return self._row_to_item(fresh) if fresh else None

    def has_queued(self) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT 1 FROM generation_queue WHERE status = 'queued' LIMIT 1").fetchone()
            return row is not None

    def running_count(self) -> int:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM generation_queue WHERE status = 'running'").fetchone()
            return int(row['cnt'] or 0)

    def update_progress(self, job_id: str, progress: dict[str, Any] | None) -> None:
        now = _now_ms()
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE generation_queue SET progress_json = ?, updated_at = ? WHERE id = ? AND status IN ('queued', 'running')",
                (json.dumps(progress, ensure_ascii=False) if progress is not None else None, now, job_id),
            )

    def mark_done(self, job_id: str, result: dict[str, Any]) -> dict[str, Any] | None:
        now = _now_ms()
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE generation_queue SET status = 'done', result_json = ?, error = '', "
                "progress_json = ?, completed_at = ?, updated_at = ? WHERE id = ?",
                (
                    json.dumps(result, ensure_ascii=False),
                    json.dumps({'phase': '已完成', 'percent': 100}, ensure_ascii=False),
                    now,
                    now,
                    job_id,
                ),
            )
            self._prune_history_unlocked(conn)
            row = conn.execute('SELECT * FROM generation_queue WHERE id = ?', (job_id,)).fetchone()
            return self._row_to_item(row) if row else None

    def mark_failed(self, job_id: str, error: str, *, cancelled: bool = False) -> dict[str, Any] | None:
        now = _now_ms()
        status = 'cancelled' if cancelled else 'failed'
        msg = '' if cancelled else str(error or '生成失败')[:500]
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE generation_queue SET status = ?, error = ?, completed_at = ?, updated_at = ? "
                "WHERE id = ? AND status != 'done'",
                (status, msg, now, now, job_id),
            )
            self._prune_history_unlocked(conn)
            row = conn.execute('SELECT * FROM generation_queue WHERE id = ?', (job_id,)).fetchone()
            return self._row_to_item(row) if row else None

    def cancel_job(self, job_id: str) -> tuple[dict[str, Any], bool]:
        """Cancel a queued or running job. Returns (item, was_running)."""
        now = _now_ms()
        with self._lock, self._connect() as conn:
            row = conn.execute('SELECT * FROM generation_queue WHERE id = ?', (job_id,)).fetchone()
            if row is None:
                raise QueueError(404, '未找到指定的队列任务')
            st = row['status']
            if st in TERMINAL_STATUSES:
                return self._row_to_item(row), False
            was_running = st == 'running'
            conn.execute(
                "UPDATE generation_queue SET status = 'cancelled', error = '', "
                "progress_json = ?, completed_at = ?, updated_at = ? WHERE id = ?",
                (json.dumps({'phase': '已取消'}, ensure_ascii=False), now, now, job_id),
            )
            fresh = conn.execute('SELECT * FROM generation_queue WHERE id = ?', (job_id,)).fetchone()
            return self._row_to_item(fresh), was_running

    def retry_job(self, job_id: str, *, provider: str | None = None) -> dict[str, Any]:
        orig = self.get_job(job_id)
        if orig is None:
            raise QueueError(404, '未找到指定的队列任务')
        created = self.enqueue(
            [{'title': orig['title'], 'snapshot': orig['snapshot']}],
            provider=provider or orig['provider'],
        )
        return created[0]

    def delete_job(self, job_id: str) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute('SELECT status FROM generation_queue WHERE id = ?', (job_id,)).fetchone()
            if row is None:
                raise QueueError(404, '未找到指定的队列任务')
            if row['status'] == 'running':
                raise QueueError(409, '任务正在执行中，请先取消后再删除')
            conn.execute('DELETE FROM generation_queue WHERE id = ?', (job_id,))
            return True

    def clear_finished(self) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM generation_queue WHERE status IN ('done', 'failed', 'cancelled')")
            return int(cur.rowcount or 0)
