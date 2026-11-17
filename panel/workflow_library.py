"""VPS workflow library. Serialize edits/restores, atomically persist portable bundles."""
from __future__ import annotations

import copy
import json
import threading
import uuid
from pathlib import Path
from urllib.parse import quote

from workflow_support import PLACEHOLDERS, normalize_workflow, inspect_workflow, safe_name, apply_mappings


class LibraryError(Exception):
    def __init__(self, message, status=400, report=None):
        super().__init__(message)
        self.status, self.report = status, report


class WorkflowLibrary:
    def __init__(self, path, call):
        self.path, self.call = Path(path), call
        self.lock = threading.RLock()
        self.synced = None
        self.last_error = None
        self.reports = {}

    def _load(self):
        if not self.path.exists():
            return {"version": 1, "revision": 0, "active": None, "workflows": {}}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if (not isinstance(data, dict) or data.get("version") != 1 or
                    not isinstance(data.get("workflows"), dict) or type(data.get("revision")) is not int or
                    "active" not in data or (data["active"] is not None and data["active"] not in data["workflows"])):
                raise ValueError()
            return data
        except (ValueError, OSError, TypeError):
            raise LibraryError("工作流库读取失败，请检查或恢复 VPS 的 library.json，原文件未覆盖", 500) from None

    def _save(self, data):
        data["revision"] += 1
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + "." + uuid.uuid4().hex + ".tmp")
        try:
            temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(self.path)
        except OSError:
            raise LibraryError("工作流库写入失败，请检查 VPS 目录权限和磁盘空间", 500) from None
        finally:
            temporary.unlink(missing_ok=True)
        self.synced = None

    def _get(self, data, name):
        name = safe_name(name)
        if name not in data["workflows"]:
            raise LibraryError("没有这个工作流", 404)
        return name, data["workflows"][name]

    def listing(self, url=None):
        with self.lock:
            data = self._load()
            return {"active": data["active"], "names": sorted(data["workflows"]), "persistent": True,
                "online": bool(url), "sync_error": self.last_error, "placeholders": list(PLACEHOLDERS)}

    def export(self, name):
        with self.lock:
            return copy.deepcopy(self._get(self._load(), name)[1])

    def upload(self, body, url=None):
        with self.lock:
            data = self._load()
            name = safe_name(body.get("name") or "imported")
            bundle = normalize_workflow(body.get("workflow"), body.get("sources"))
            if type(body.get("overwrite", False)) is not bool:
                raise LibraryError("overwrite 必须是布尔值")
            if len(data["workflows"]) >= 100 and name not in data["workflows"]:
                raise LibraryError("工作流库最多保存 100 个工作流，请导出并清理旧流程", 409)
            if name in data["workflows"] and not body.get("overwrite", False):
                raise LibraryError("同名工作流已存在；请改名，或明确勾选覆盖", 409)
            if name == data["active"]:
                raise LibraryError("正在使用的工作流请先切回内置，或改名保存", 409)
            data["workflows"][name] = bundle
            self._save(data)
            report = self._check(bundle, url)
            return {"ok": True, "name": name, "active": data["active"], "nodes": len(bundle["workflow"]),
                "placeholders": report["placeholders"], "report": report, "persistent": True}

    def _check(self, bundle, url):
        if url:
            try:
                report = self.call(url, "POST", "workflow/check", {"workflow": bundle})
                if "verified" not in report:
                    raise LibraryError("上游网关版本过旧，请更新 Kaggle notebook", 502)
                return report
            except Exception as exc:
                return {**inspect_workflow(bundle), "check_error": str(exc)[:300]}
        return inspect_workflow(bundle)

    def check(self, body, url):
        with self.lock:
            if "workflow" in body:
                bundle = normalize_workflow(body["workflow"], body.get("sources"))
            else:
                data = self._load()
                _, bundle = self._get(data, body.get("name") or data["active"] or "")
            return self._check(bundle, url)

    def use(self, name, url):
        with self.lock:
            data = self._load()
            name, bundle = self._get(data, name)
            if not url:
                raise LibraryError("已保存。机器启动后校验依赖，再启用工作流", 503)
            report = self._check(bundle, url)
            if not report["ok"]:
                raise LibraryError("依赖未就绪，未切换工作流", 409, report)
            # A single gateway upload validates before replacing/switching; previous selection survives errors.
            self.call(url, "POST", "workflow", {"name": name, "workflow": bundle, "use": True})
            data["active"] = name
            self._save(data)
            self.last_error = None
            return {"ok": True, "active": name, "report": report}

    def off(self, url):
        with self.lock:
            if url:
                self.call(url, "POST", "workflow/off", {})
            data = self._load()
            data["active"] = None
            self._save(data)
            self.last_error = None
            return {"ok": True, "active": None}

    def delete(self, name, url):
        with self.lock:
            data = self._load()
            name, _ = self._get(data, name)
            if data["active"] == name and url:
                self.call(url, "POST", "workflow/off", {})
            if data["active"] == name:
                data["active"] = None
            del data["workflows"][name]
            self._save(data)
            return {"ok": True, "names": sorted(data["workflows"])}

    def map_models(self, body, url):
        with self.lock:
            data = self._load()
            name, bundle = self._get(data, body.get("name") or "")
            if name == data["active"]:
                raise LibraryError("请先切回内置再修改正在使用的工作流", 409)
            bundle = apply_mappings(bundle, body.get("mappings"))
            # Preserve the original download hint when moving a filename between subdirectories.
            for item in body["mappings"]:
                old = data["workflows"][name]["workflow"][item["node_id"]]["inputs"][item["input"]]
                for key, link in list(bundle["sources"]["models"].items()):
                    if key == old or key.endswith("/" + old):
                        bundle["sources"]["models"][key[:-len(old)] + item["filename"]] = link
            data["workflows"][name] = bundle
            self._save(data)
            return {"ok": True, "name": name, "report": self._check(bundle, url)}

    def update_sources(self, body, url):
        with self.lock:
            data = self._load()
            name, bundle = self._get(data, body.get("name") or "")
            bundle = normalize_workflow(bundle, body.get("sources"))
            data["workflows"][name] = bundle
            self._save(data)
            return {"ok": True, "name": name, "report": self._check(bundle, url)}

    def sync(self, url, instance=None):
        with self.lock:
            if not self.path.exists():
                # Adopt workflows saved by the previous panel, when the gateway supports portable export.
                remote = self.call(url, "GET", "workflow")
                if not remote.get("names"):
                    return True
                data = self._load()
                for name in remote["names"]:
                    bundle = self.call(url, "GET", "workflow/export/" + quote(name, safe=""))
                    data["workflows"][safe_name(name)] = normalize_workflow(bundle)
                data["active"] = remote.get("active")
                self._save(data)
            data = self._load()
            if instance is None and self.synced and self.synced[0] == url:
                instance = self.synced[1]
            token = (url, instance, data["revision"])
            if self.synced == token:
                remote = self.call(url, "GET", "workflow")
                if (remote.get("active") == data["active"] and
                        (data["active"] is None or data["active"] in remote.get("names", []))):
                    return True
            try:
                # Unselected workflows need no upload: the authoritative library lives on the VPS.
                if data["active"]:
                    name, bundle = self._get(data, data["active"])
                    report = self._check(bundle, url)
                    self.reports[name] = report
                    if not report["ok"]:
                        self.call(url, "POST", "workflow/off", {})
                        raise LibraryError("已保存的工作流缺少依赖，请在工作流卡片检查并补齐，或切回内置", 409, report)
                    self.call(url, "POST", "workflow", {"name": name, "workflow": bundle, "use": True})
                else:
                    self.call(url, "POST", "workflow/off", {})
                self.synced, self.last_error = token, None
                return True
            except Exception as exc:
                self.last_error = str(exc)[:300]
                raise
