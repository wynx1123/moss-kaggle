"""SQLite-backed persistent generation job queue for Koma Studio."""
from __future__ import annotations

import json
from pathlib import Path
import secrets
import sqlite3
import threading
import time
from typing import Any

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


def validate_snapshot(raw: object) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise QueueError(400, '任务参数快照必须是 JSON 对象')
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

    def enqueue(self, entries: list[dict[str, Any]], *, provider: str = 'kaggle') -> list[dict[str, Any]]:
        if not isinstance(entries, list) or not entries:
            raise QueueError(400, '至少需要提交一个生成任务')
        if len(entries) > MAX_QUEUE_BATCH:
            raise QueueError(400, f'单次批量入队最多 {MAX_QUEUE_BATCH} 个任务')
        prov = 'colab' if provider == 'colab' else 'kaggle'
        base_ms = _now_ms()
        created: list[dict[str, Any]] = []
        with self._lock, self._connect() as conn:
            for idx, entry in enumerate(entries):
                if not isinstance(entry, dict):
                    raise QueueError(400, '队列任务项格式无效')
                snap = validate_snapshot(entry.get('snapshot') if 'snapshot' in entry else entry)
                raw_title = str(entry.get('title') or snap.get('title') or '').strip()
                title = (raw_title or f"Koma 生图 · {snap['width']}×{snap['height']}")[:120]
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

    def claim_next(self, *, max_running: int = 1) -> dict[str, Any] | None:
        limit = max(1, min(int(max_running), 2))
        now = _now_ms()
        with self._lock, self._connect() as conn:
            running = conn.execute("SELECT COUNT(*) AS cnt FROM generation_queue WHERE status = 'running'").fetchone()['cnt']
            if int(running) >= limit:
                return None
            row = conn.execute(
                "SELECT * FROM generation_queue WHERE status = 'queued' ORDER BY created_at ASC, rowid ASC LIMIT 1"
            ).fetchone()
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
