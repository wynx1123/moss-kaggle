"""Persistent image metadata shared by the Kaggle and Colab panels.

The caller owns PNG validation and controlled image URLs. This module stores
only image identities and generation parameters; it never fetches a URL.
"""
from contextlib import contextmanager
import json
import math
from pathlib import Path
import re
import sqlite3
import time
import urllib.parse


IMAGE_NAME = re.compile(r"koma_([0-9]{1,13})_[0-9a-f]{8}\.(png|mp4|webm)", re.ASCII)
POSTER_NAME = re.compile(r"koma_[0-9]{1,13}_[0-9a-f]{8}\.png", re.ASCII)
OPERATIONS = ('txt2img', 'img2img', 'inpaint', 'upscale', 'seedvr2', 'ref2v',
              't2v', 'storyboard', 'continuation', 'import', 'extract', 'stitch')
MAX_TIMESTAMP = 32503680000000  # Unix milliseconds, year 3000.
MAX_SEED = 2**64 - 1
TEXT_LIMITS = {"prompt": 20000, "basePrompt": 20000, "neg": 20000, "wf": 160}
MAX_PROJECT_NAME_LEN = 80
MAX_TAGS = 30
MAX_TAG_LEN = 40
MAX_CLOUD_URL_LEN = 2048
CLOUD_PROVIDERS = ("", "jsimages", "custom")
_UNSET = object()


class GalleryError(ValueError):
    """Invalid image identity, parameters, or pagination."""


class GalleryNotFoundError(GalleryError):
    """Requested gallery project or item was not found."""
    status = 404


class GalleryConflictError(GalleryError):
    """Target gallery project name already exists."""
    status = 409


def validate_project_name(value):
    if not isinstance(value, str) or any(ord(ch) < 32 for ch in value):
        raise GalleryError("项目名称应为 1–80 字符的有效文字")
    cleaned = value.strip()
    if (not 1 <= len(cleaned) <= MAX_PROJECT_NAME_LEN
            or "/" in cleaned or "\\" in cleaned
            or cleaned in (".", "..", "__none__")):
        raise GalleryError("项目名称应为 1–80 字符，不能包含 /、\\ 或保留名称")
    return cleaned


def _validate_tags(value):
    if not isinstance(value, list) or len(value) > MAX_TAGS:
        raise GalleryError(f"图库 tags 应为最多 {MAX_TAGS} 个标签的列表")
    result = []
    seen = set()
    for raw in value:
        if not isinstance(raw, str) or any(ord(ch) < 32 for ch in raw):
            raise GalleryError(f"图库标签应为 1–{MAX_TAG_LEN} 字符的有效文字")
        cleaned = raw.strip()
        if not 1 <= len(cleaned) <= MAX_TAG_LEN:
            raise GalleryError(f"图库标签应为 1–{MAX_TAG_LEN} 字符")
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            result.append(cleaned)
    return result


def _validate_cloud_url(value):
    if not isinstance(value, str):
        raise GalleryError("图库 cloud_url 应为有效的 http/https 地址")
    if value == "":
        return ""
    if len(value) > MAX_CLOUD_URL_LEN or any(ord(ch) <= 32 for ch in value):
        raise GalleryError("图库 cloud_url 应为有效的 http/https 地址")
    try:
        parsed = urllib.parse.urlsplit(value)
    except ValueError:
        raise GalleryError("图库 cloud_url 应为有效的 http/https 地址") from None
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or "@" in parsed.netloc):
        raise GalleryError("图库 cloud_url 应为有效的 http/https 地址（不含凭据）")
    return value


def _truthy(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _text(value, key, maximum):
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > maximum or "\x00" in value:
        raise GalleryError(f"图库 {key} 应为不超过 {maximum} 字符的文字")
    return value if value.strip() else None


def _artist(value):
    if value is None:
        return None
    if isinstance(value, str):
        return _text(value, "artist", 10000)
    if not isinstance(value, dict):
        raise GalleryError("图库 artist 应为画师串文字或对象")
    result = {}
    for key, maximum in (("id", 160), ("name", 120), ("prompt", 10000)):
        if key in value:
            text = _text(value[key], "artist." + key, maximum)
            if text is not None:
                result[key] = text
    return result or None


def _metadata(value):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise GalleryError("图库参数应为对象")
    result = {}
    for key, maximum in TEXT_LIMITS.items():
        if key in value:
            text = _text(value[key], key, maximum)
            if text is not None:
                result[key] = text
    if "artist" in value:
        artist = _artist(value["artist"])
        if artist is not None:
            result["artist"] = artist
    for key in ("upscale", "favorite"):
        if value.get(key) is not None:
            if type(value[key]) is not bool:
                raise GalleryError(f"图库 {key} 应为布尔值")
            result[key] = value[key]
    if value.get("steps") is not None:
        steps = value["steps"]
        if type(steps) is not int or not 1 <= steps <= 1000:
            raise GalleryError("图库 steps 应为 1–1000 的整数")
        result["steps"] = steps
    if value.get("seed") not in (None, "", "-1"):
        seed = value["seed"]
        if type(seed) is int:
            valid = 0 <= seed <= MAX_SEED
        elif isinstance(seed, str):
            valid = bool(re.fullmatch(r"[0-9]{1,20}", seed)) and int(seed) <= MAX_SEED
        else:
            valid = False
        if not valid:
            raise GalleryError("图库 seed 应为 0–18446744073709551615 的整数或十进制字符串")
        result["seed"] = str(int(seed))  # Preserve precision in browser JSON.
    if value.get("size") not in (None, ""):
        size = value["size"]
        match = re.fullmatch(r"([0-9]{1,5})x([0-9]{1,5})", size) if isinstance(size, str) else None
        if not match or any(not 1 <= int(part) <= 32768 for part in match.groups()):
            raise GalleryError("图库 size 应为有效的 PNG 宽x高，最大 32768")
        result["size"] = f"{int(match[1])}x{int(match[2])}"
    if value.get("t") is not None:
        timestamp = value["t"]
        if type(timestamp) is not int or not 0 <= timestamp <= MAX_TIMESTAMP:
            raise GalleryError("图库 t 应为有效的 Unix 毫秒整数")
        result["t"] = timestamp
    if "project" in value and value["project"] is not None:
        raw_project = value["project"]
        if not isinstance(raw_project, str):
            raise GalleryError("图库 project 应为字符串")
        result["project"] = "" if raw_project == "" else validate_project_name(raw_project)
    if "tags" in value and value["tags"] is not None:
        result["tags"] = _validate_tags(value["tags"])
    if "cloud_url" in value and value["cloud_url"] is not None:
        result["cloud_url"] = _validate_cloud_url(value["cloud_url"])
    if "cloud_provider" in value and value["cloud_provider"] is not None:
        raw_cp = value["cloud_provider"]
        if not isinstance(raw_cp, str) or raw_cp not in CLOUD_PROVIDERS:
            raise GalleryError("图库 cloud_provider 应为 jsimages 或 custom")
        result["cloud_provider"] = raw_cp
    if value.get("cloud_synced_at") is not None:
        synced_at = value["cloud_synced_at"]
        if type(synced_at) is not int or not 0 <= synced_at <= MAX_TIMESTAMP:
            raise GalleryError("图库 cloud_synced_at 应为有效的 Unix 毫秒整数")
        result["cloud_synced_at"] = synced_at
    for key, choices in (("media_type", ('image', 'video')),
                         ("mime_type", ('image/png', 'video/mp4', 'video/webm')),
                         ("operation", OPERATIONS)):
        if key in value:
            if not isinstance(value[key], str) or value[key] not in choices:
                raise GalleryError(f'图库 {key} 无效')
            result[key] = value[key]
    for key, maximum in (("duration_sec", 86400), ("fps", 240)):
        if key in value:
            number = value[key]
            if type(number) not in (int, float) or not math.isfinite(number) or not 0 < number <= maximum:
                raise GalleryError(f'图库 {key} 应为有效正数')
            result[key] = number
    if "frame_count" in value:
        count = value['frame_count']
        if type(count) is not int or not 1 <= count <= 20736000:
            raise GalleryError('图库 frame_count 应为有效正整数')
        result['frame_count'] = count
    if "poster_name" in value:
        poster = value['poster_name']
        if not isinstance(poster, str) or not POSTER_NAME.fullmatch(poster):
            raise GalleryError('图库 poster_name 应为安全 PNG 文件名')
        result['poster_name'] = poster
    if "parent_id" in value:
        parent = value['parent_id']
        if not isinstance(parent, str) or ':' not in parent:
            raise GalleryError('图库 parent_id 无效')
        provider, name = parent.split(':', 1)
        if provider not in ('colab', 'kaggle') or not IMAGE_NAME.fullmatch(name):
            raise GalleryError('图库 parent_id 无效')
        result['parent_id'] = parent
    # Old HIST includes url/src, and imports may include private fields. Never
    # persist these: image download paths are generated by the panel itself.
    return result


def _identity(provider, name):
    if provider not in ("colab", "kaggle"):
        raise GalleryError("图库 provider 应为 colab 或 kaggle")
    match = IMAGE_NAME.fullmatch(name) if isinstance(name, str) and len(name) <= 128 else None
    if not match:
        raise GalleryError("图库图片名称无效")
    return match


def _normalize_item_keys(items):
    if not isinstance(items, list) or len(items) > 500:
        raise GalleryError("图库批量操作 items 应为不超过 500 项的列表")
    normalized = []
    seen = set()
    for entry in items:
        if isinstance(entry, (tuple, list)) and len(entry) == 2:
            provider, name = entry
        elif isinstance(entry, dict):
            provider, name = entry.get("provider"), entry.get("name")
        else:
            raise GalleryError("图库批量项格式无效")
        _identity(provider, name)
        key = (provider, name)
        if key not in seen:
            seen.add(key)
            normalized.append(key)
    return normalized


class GalleryLibrary:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS gallery_images ("
                       "provider TEXT NOT NULL CHECK(provider IN ('colab','kaggle')), "
                       "name TEXT NOT NULL, t INTEGER NOT NULL, metadata TEXT NOT NULL, "
                       "PRIMARY KEY(provider,name))")
            db.execute("CREATE INDEX IF NOT EXISTS gallery_order ON gallery_images(t DESC,provider,name)")
            db.execute("CREATE TABLE IF NOT EXISTS gallery_deleted ("
                       "provider TEXT NOT NULL CHECK(provider IN ('colab','kaggle')), "
                       "name TEXT NOT NULL, deleted_at INTEGER NOT NULL, PRIMARY KEY(provider,name))")
            db.execute("CREATE TABLE IF NOT EXISTS gallery_projects ("
                       "name TEXT PRIMARY KEY, created_at INTEGER NOT NULL)")
        self.path.chmod(0o600)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _item(provider, name, timestamp, metadata):
        return {"provider": provider, "name": name, **metadata, "t": timestamp}

    @staticmethod
    def _projects_in_tx(db, image_rows=None):
        projects = {}
        for proj_name, created_at in db.execute(
                "SELECT name, created_at FROM gallery_projects ORDER BY name").fetchall():
            projects[proj_name] = {"name": proj_name, "count": 0, "created_at": created_at}
        if image_rows is None:
            image_rows = db.execute("SELECT t, metadata FROM gallery_images").fetchall()
            parsed_rows = ((t, json.loads(meta)) for t, meta in image_rows)
        else:
            parsed_rows = ((t, meta) for _, _, t, meta in image_rows)
        for ts, meta in parsed_rows:
            proj = meta.get("project")
            if isinstance(proj, str) and proj:
                entry = projects.get(proj)
                if entry is None:
                    projects[proj] = {"name": proj, "count": 1, "created_at": ts}
                else:
                    entry["count"] += 1
                    if ts < entry["created_at"] and entry["created_at"] == 0:
                        entry["created_at"] = ts
        return sorted(projects.values(), key=lambda p: (p["name"].lower(), p["name"]))

    def record(self, provider, name, metadata=None):
        match = _identity(provider, name)
        incoming = _metadata(metadata)
        extension = name.rsplit('.', 1)[-1]
        expected_type = 'image' if extension == 'png' else 'video'
        expected_mime = {'png': 'image/png', 'mp4': 'video/mp4', 'webm': 'video/webm'}[extension]
        if (incoming.get('media_type', expected_type) != expected_type
                or incoming.get('mime_type', expected_mime) != expected_mime):
            raise GalleryError('媒体类型与文件扩展名不匹配')
        if expected_type == 'video':
            incoming.update(media_type=expected_type, mime_type=expected_mime)
        timestamp = incoming.pop("t", None)
        with self._connect() as db:
            # The read and merge must hold one write transaction, including
            # records from the other panel process or simultaneous cache scans.
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM gallery_deleted WHERE provider=? AND name=?", (provider, name)).fetchone():
                raise GalleryError("作品已从图库删除")
            previous = db.execute("SELECT t,metadata FROM gallery_images WHERE provider=? AND name=?",
                                  (provider, name)).fetchone()
            merged = json.loads(previous[1]) if previous else {}
            artist = incoming.get("artist")
            if isinstance(artist, dict) and isinstance(merged.get("artist"), dict):
                incoming["artist"] = {**merged["artist"], **artist}
            merged.update(incoming)
            if "cloud_url" in incoming and incoming["cloud_url"] == "":
                if "cloud_provider" not in incoming and "cloud_provider" in merged:
                    merged["cloud_provider"] = ""
                if "cloud_synced_at" not in incoming:
                    merged.pop("cloud_synced_at", None)
            if timestamp is None:
                if previous:
                    timestamp = previous[0]
                else:
                    epoch = int(match[1]) * 1000
                    timestamp = epoch if 0 <= epoch <= MAX_TIMESTAMP else int(time.time() * 1000)
            db.execute("INSERT INTO gallery_images(provider,name,t,metadata) VALUES (?,?,?,?) "
                       "ON CONFLICT(provider,name) DO UPDATE SET t=excluded.t,metadata=excluded.metadata",
                       (provider, name, timestamp, json.dumps(merged, ensure_ascii=False)))
        return self._item(provider, name, timestamp, merged)

    def get_item(self, provider, name):
        _identity(provider, name)
        with self._connect() as db:
            row = db.execute("SELECT t, metadata FROM gallery_images WHERE provider=? AND name=?",
                             (provider, name)).fetchone()
        if not row:
            return None
        return self._item(provider, name, row[0], json.loads(row[1]))

    def delete(self, provider, name):
        """Delete once and permanently reject stale imports or cache scans."""
        _identity(provider, name)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO gallery_deleted(provider,name,deleted_at) VALUES (?,?,?)",
                       (provider, name, int(time.time() * 1000)))
            removed = db.execute("DELETE FROM gallery_images WHERE provider=? AND name=?", (provider, name)).rowcount
        return bool(removed)

    def is_deleted(self, provider, name):
        _identity(provider, name)
        with self._connect() as db:
            return db.execute("SELECT 1 FROM gallery_deleted WHERE provider=? AND name=?", (provider, name)).fetchone() is not None

    def list_projects(self):
        with self._connect() as db:
            db.execute("BEGIN")
            return self._projects_in_tx(db)

    def create_project(self, name):
        cleaned = validate_project_name(name)
        now = int(time.time() * 1000)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO gallery_projects(name, created_at) VALUES (?, ?)", (cleaned, now))
            row = db.execute("SELECT created_at FROM gallery_projects WHERE name=?", (cleaned,)).fetchone()
            created_at = row[0] if row else now
            count = 0
            for (meta_raw,) in db.execute("SELECT metadata FROM gallery_images").fetchall():
                if json.loads(meta_raw).get("project") == cleaned:
                    count += 1
        return {"name": cleaned, "count": count, "created_at": created_at}

    def rename_project(self, old_name, new_name):
        old_clean = validate_project_name(old_name)
        new_clean = validate_project_name(new_name)
        now = int(time.time() * 1000)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old_row = db.execute("SELECT created_at FROM gallery_projects WHERE name=?", (old_clean,)).fetchone()
            rows = db.execute("SELECT provider, name, metadata FROM gallery_images").fetchall()
            matching = []
            new_in_images = False
            for provider, img_name, meta_raw in rows:
                meta = json.loads(meta_raw)
                proj = meta.get("project")
                if proj == old_clean:
                    matching.append((provider, img_name, meta))
                elif proj == new_clean:
                    new_in_images = True
            if old_row is None and not matching:
                raise GalleryNotFoundError("项目不存在")
            if new_clean == old_clean:
                created_at = old_row[0] if old_row else now
                if old_row is None:
                    db.execute("INSERT OR IGNORE INTO gallery_projects(name, created_at) VALUES (?, ?)",
                               (new_clean, created_at))
                return {"name": new_clean, "count": len(matching), "created_at": created_at, "updated": 0}
            new_row = db.execute("SELECT 1 FROM gallery_projects WHERE name=?", (new_clean,)).fetchone()
            if new_row is not None or new_in_images:
                raise GalleryConflictError("目标项目名称已存在")
            created_at = old_row[0] if old_row else now
            db.execute("DELETE FROM gallery_projects WHERE name=?", (old_clean,))
            db.execute("INSERT INTO gallery_projects(name, created_at) VALUES (?, ?)", (new_clean, created_at))
            updated = 0
            for provider, img_name, meta in matching:
                meta["project"] = new_clean
                db.execute("UPDATE gallery_images SET metadata=? WHERE provider=? AND name=?",
                           (json.dumps(meta, ensure_ascii=False), provider, img_name))
                updated += 1
        return {"name": new_clean, "count": updated, "created_at": created_at, "updated": updated}

    def delete_project(self, name):
        cleaned = validate_project_name(name)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            deleted_row = db.execute("DELETE FROM gallery_projects WHERE name=?", (cleaned,)).rowcount
            cleared = 0
            for provider, img_name, meta_raw in db.execute(
                    "SELECT provider, name, metadata FROM gallery_images").fetchall():
                meta = json.loads(meta_raw)
                if meta.get("project") == cleaned:
                    meta["project"] = ""
                    db.execute("UPDATE gallery_images SET metadata=? WHERE provider=? AND name=?",
                               (json.dumps(meta, ensure_ascii=False), provider, img_name))
                    cleared += 1
        return {"name": cleaned, "deleted": bool(deleted_row or cleared), "cleared": cleared, "updated": cleared}

    def batch_update(self, items, project=_UNSET, tags=_UNSET, favorite=_UNSET):
        keys = _normalize_item_keys(items)
        patch = {}
        if project is not _UNSET:
            patch["project"] = project
        if tags is not _UNSET:
            patch["tags"] = tags
        if favorite is not _UNSET:
            patch["favorite"] = favorite
        incoming = _metadata(patch)
        if not keys or not incoming:
            return 0
        updated = 0
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for provider, img_name in keys:
                row = db.execute("SELECT metadata FROM gallery_images WHERE provider=? AND name=?",
                                 (provider, img_name)).fetchone()
                if not row:
                    continue
                merged = json.loads(row[0])
                merged.update(incoming)
                db.execute("UPDATE gallery_images SET metadata=? WHERE provider=? AND name=?",
                           (json.dumps(merged, ensure_ascii=False), provider, img_name))
                updated += 1
        return updated

    def clear_cloud_urls(self, urls):
        target_set = {u for u in (urls or []) if isinstance(u, str) and u}
        if not target_set:
            return 0
        cleared = 0
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for provider, img_name, meta_raw in db.execute(
                    "SELECT provider, name, metadata FROM gallery_images").fetchall():
                meta = json.loads(meta_raw)
                if meta.get("cloud_url") in target_set:
                    meta["cloud_url"] = ""
                    meta["cloud_provider"] = ""
                    meta.pop("cloud_synced_at", None)
                    db.execute("UPDATE gallery_images SET metadata=? WHERE provider=? AND name=?",
                               (json.dumps(meta, ensure_ascii=False), provider, img_name))
                    cleared += 1
        return cleared

    @staticmethod
    def _matches(row_provider, meta, project_filter, tag_filter, provider_filter,
                 favorite_filter, cloud_filter, q_filter):
        if provider_filter and row_provider != provider_filter:
            return False
        if project_filter == "__none__":
            if meta.get("project"):
                return False
        elif project_filter:
            if meta.get("project") != project_filter:
                return False
        if favorite_filter and not bool(meta.get("favorite")):
            return False
        if cloud_filter and not bool(meta.get("cloud_url")):
            return False
        if tag_filter:
            tags = meta.get("tags") or []
            if not any(isinstance(t, str) and t.lower() == tag_filter for t in tags):
                return False
        if q_filter:
            haystacks = [
                meta.get("prompt"),
                meta.get("basePrompt"),
                meta.get("wf"),
                meta.get("seed"),
                meta.get("project"),
            ]
            tags = meta.get("tags") or []
            matched = any(h is not None and q_filter in str(h).lower() for h in haystacks)
            if not matched:
                matched = any(isinstance(t, str) and q_filter in t.lower() for t in tags)
            if not matched:
                return False
        return True

    def listing(self, limit=200, offset=0, project=None, tag=None, provider=None,
                favorite=None, cloud=None, q=None, include_projects=False):
        if type(limit) is not int or not 1 <= limit <= 500 or type(offset) is not int or not 0 <= offset <= 10**9:
            raise GalleryError("图库分页 limit 应为 1–500，offset 应为非负整数")
        project_filter = project.strip() if isinstance(project, str) and project.strip() else None
        tag_filter = tag.strip().lower() if isinstance(tag, str) and tag.strip() else None
        provider_filter = provider if provider in ("kaggle", "colab") else None
        favorite_filter = _truthy(favorite) if favorite is not None else False
        cloud_filter = _truthy(cloud) if cloud is not None else False
        q_filter = q.strip().lower() if isinstance(q, str) and q.strip() else None
        any_filter_arg = any(v is not None for v in (project, tag, provider, favorite, cloud, q))
        has_active_filter = bool(project_filter or tag_filter or provider_filter
                                 or favorite_filter or cloud_filter or q_filter)
        with self._connect() as db:
            # Keep the count, page, and project counts consistent if another process inserts.
            db.execute("BEGIN")
            all_rows = db.execute("SELECT provider,name,t,metadata FROM gallery_images "
                                  "ORDER BY t DESC,provider,name").fetchall()
            parsed = [(prov, name, ts, json.loads(meta_raw)) for prov, name, ts, meta_raw in all_rows]
            projects = self._projects_in_tx(db, parsed)
            if has_active_filter:
                matched = [row for row in parsed
                           if self._matches(row[0], row[3], project_filter, tag_filter,
                                            provider_filter, favorite_filter, cloud_filter, q_filter)]
            else:
                matched = parsed
            total = len(matched)
            page_rows = matched[offset:offset + limit]
        items = [self._item(prov, name, ts, meta) for prov, name, ts, meta in page_rows]
        result = {"items": items, "total": total}
        if include_projects or any_filter_arg or projects:
            result["projects"] = projects
        return result
