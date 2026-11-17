"""Shared artist strings with SQLite revision checks across runtime panels."""
import json
import sqlite3
from pathlib import Path


class ArtistLibraryConflict(ValueError):
    """A concurrent edit changed the library after the caller read it."""


class ArtistLibrary:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS artist_library "
                       "(id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, entries TEXT NOT NULL)")
            db.execute("INSERT OR IGNORE INTO artist_library VALUES (1, 0, '[]')")

    def _connect(self):
        return sqlite3.connect(self.path, timeout=15)

    @staticmethod
    def validate(entries):
        if not isinstance(entries, list) or len(entries) > 500:
            raise ValueError("画师串库应为数组，最多 500 条")
        output, ids, names = [], set(), set()
        for row in entries:
            if not isinstance(row, dict):
                raise ValueError("每条画师串必须是对象")
            fields = {key: row.get(key) for key in ('id', 'name', 'prompt')}
            for key, limit in [('id', 160), ('name', 120), ('prompt', 10000)]:
                value = fields[key]
                if not isinstance(value, str) or not value.strip() or len(value) > limit:
                    raise ValueError(f"画师串 {key} 应为 1–{limit} 字符")
                fields[key] = value.strip()
            if fields['id'] in ids or fields['name'] in names:
                raise ValueError("画师串名称和标识不能重复")
            ids.add(fields['id'])
            names.add(fields['name'])
            output.append(fields)
        return output

    def snapshot(self):
        with self._connect() as db:
            revision, entries = db.execute("SELECT revision, entries FROM artist_library WHERE id=1").fetchone()
        return {'revision': revision, 'entries': json.loads(entries)}

    def save(self, entries, revision):
        entries = self.validate(entries)
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
            raise ValueError("需要有效的 revision，请先读取画师串库")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT revision FROM artist_library WHERE id=1").fetchone()[0]
            if current != revision:
                raise ArtistLibraryConflict("画师串库已在另一个面板更新，请重新读取后再保存")
            db.execute("UPDATE artist_library SET revision=?, entries=? WHERE id=1",
                       (current + 1, json.dumps(entries, ensure_ascii=False)))
        return {'revision': current + 1, 'entries': entries}
