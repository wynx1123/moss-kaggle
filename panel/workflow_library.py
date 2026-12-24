"""VPS workflow library. Serialize edits/restores, atomically persist portable bundles."""
from __future__ import annotations

import copy
import json
import threading
import uuid
import os
from pathlib import Path
from urllib.parse import quote

from workflow_support import PLACEHOLDERS, is_ui_workflow, normalize_workflow, inspect_workflow, safe_name, apply_mappings, workflow_hash
from workflow_install import credentials_clean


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
        self.runtime = None
        self.install_attempt = None
        self.observed = None
        self.credentials_path = self.path.with_name(self.path.stem + ".credentials.json")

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
            active = data["active"]
            digest = workflow_hash(data["workflows"][active]) if active else None
            remote = self.runtime or {}
            verified = bool(url and self.runtime is not None and remote.get("active") == active and
                            (active is None or remote.get("workflow_hash") == digest))
            state = "offline" if not url else "blocked" if self.last_error else ("active" if active else "builtin") if verified else "pending"
            return {"active": active, "names": sorted(data["workflows"]), "persistent": True,
                "online": bool(url), "sync_error": self.last_error, "placeholders": list(PLACEHOLDERS),
                "workflow_hash": digest, "runtime_hash": remote.get("workflow_hash"),
                "runtime_active": remote.get("active"), "runtime_verified": verified, "sync_state": state}

    def _credentials(self, update=None):
        result = {}
        if self.credentials_path.exists():
            try:
                result = credentials_clean(json.loads(self.credentials_path.read_text(encoding="utf-8")))
            except (ValueError, OSError):
                raise LibraryError("下载凭据读取失败，请重新配置访问令牌", 500) from None
        if update is not None:
            result.update(credentials_clean(update))
            result = {key: value for key, value in result.items() if value}
            self.credentials_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.credentials_path.with_name(self.credentials_path.name + "." + uuid.uuid4().hex + ".tmp")
            try:
                with temporary.open("w", encoding="utf-8") as stream:
                    os.chmod(temporary, 0o600)
                    json.dump(result, stream)
                temporary.replace(self.credentials_path)
                os.chmod(self.credentials_path, 0o600)
            finally:
                temporary.unlink(missing_ok=True)
        return result

    def install(self, body, url):
        with self.lock:
            if not url:
                raise LibraryError("请先启动当前 GPU，再下载工作流依赖", 503)
            data = self._load()
            name, bundle = self._get(data, body.get("name") or data["active"] or "")
            credentials = self._credentials(body.get("credentials"))
            result = self.call(url, "POST", "workflow/install", {"workflow": bundle, "credentials": credentials})
            return {**result, "name": name}

    def install_status(self, url):
        if not url:
            return {"state": "offline", "items": []}
        return self.call(url, "GET", "workflow/install")

    def _automatic_install(self, bundle, report, url, token):
        if self.install_attempt == token or not url:
            return False
        fetchable = any(dep.get("source_url") for dep in report.get("node_dependencies", [])) or any(
            (dep.get("source_url") or len(dep.get("candidates", [])) == 1) and dep["status"] != "available" and dep["folder"] != "unknown"
            for dep in report.get("dependencies", []))
        if not fetchable:
            return False
        self.install_attempt = token
        try:
            self.call(url, "POST", "workflow/install", {"workflow": bundle, "credentials": self._credentials()})
            return True
        except Exception:
            return False

    def export(self, name):
        with self.lock:
            return copy.deepcopy(self._get(self._load(), name)[1])

    def _prepare_bundle(self, raw_workflow, sources, url):
        converted = False
        if is_ui_workflow(raw_workflow):
            if not url:
                raise LibraryError("检测到 ComfyUI 界面格式（UI JSON）；请先开机以自动转换，或使用 Export (API) 导出", 400)
            res = self.call(url, "POST", "workflow/convert", {"workflow": raw_workflow, "sources": sources})
            bundle = normalize_workflow(res.get("bundle") or res)
            converted = True
            return bundle, converted
        return normalize_workflow(raw_workflow, sources), converted

    def upload(self, body, url=None):
        with self.lock:
            data = self._load()
            name = safe_name(body.get("name") or "imported")
            bundle, converted = self._prepare_bundle(body.get("workflow"), body.get("sources"), url)
            if type(body.get("overwrite", False)) is not bool:
                raise LibraryError("overwrite 必须是布尔值")
            if type(body.get("auto_install", True)) is not bool:
                raise LibraryError("auto_install 必须是布尔值")
            if len(data["workflows"]) >= 100 and name not in data["workflows"]:
                raise LibraryError("工作流库最多保存 100 个工作流，请导出并清理旧流程", 409)
            if name in data["workflows"] and not body.get("overwrite", False):
                raise LibraryError("同名工作流已存在；请改名，或明确勾选覆盖", 409)
            if name == data["active"]:
                raise LibraryError("正在使用的工作流请先切回内置，或改名保存", 409)
            data["workflows"][name] = bundle
            self._save(data)
            report = self._check(bundle, url)
            installing = (body.get("auto_install", True) and not report["ok"]
                          and self._automatic_install(bundle, report, url, (url, None, data["revision"])))
            return {"ok": True, "name": name, "active": data["active"], "nodes": len(bundle["workflow"]),
                "placeholders": report["placeholders"], "report": report, "persistent": True,
                "installing": installing, "converted_from_ui": converted}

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
                bundle, _ = self._prepare_bundle(body["workflow"], body.get("sources"), url)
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
                if self._automatic_install(bundle, report, url, (url, None, data["revision"])):
                    raise LibraryError("已保存，正在自动补齐依赖；完成后可启用工作流", 409, report)
                raise LibraryError("依赖未就绪，未切换工作流", 409, report)
            # A single gateway upload validates before replacing/switching; previous selection survives errors.
            self.call(url, "POST", "workflow", {"name": name, "workflow": bundle, "use": True})
            data["active"] = name
            self._save(data)
            self.last_error = None
            self.runtime = self.call(url, "GET", "workflow")
            return {"ok": True, "active": name, "report": report}

    def off(self, url):
        with self.lock:
            if url:
                self.call(url, "POST", "workflow/off", {})
            data = self._load()
            data["active"] = None
            self._save(data)
            self.last_error = None
            self.runtime = {"active": None, "workflow_hash": None} if url else None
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

    def observe(self, url, instance=None):
        """Mirror a standalone Colab runtime without changing its selection.

        Only the managing VPS restores its persisted choice automatically.
        Unmanaged Colab panels read the runtime and keep local copies for
        export and explicit edits. Active hashes detect same-name changes.
        """
        with self.lock:
            try:
                remote = self.call(url, "GET", "workflow")
                names = remote.get("names", [])
                if not isinstance(names, list) or len(names) > 100:
                    raise LibraryError("GPU 工作流目录响应无效", 502)
                names = [safe_name(name) for name in names]
                active = remote.get("active")
                if active is not None:
                    active = safe_name(active)
                    if active not in names:
                        raise LibraryError("GPU 当前工作流不在目录中，请稍后重试", 409)
                data = self._load()
                changed = data["active"] != active
                token = (url, instance, tuple(sorted(names)))
                hashes = remote.get("workflow_hashes") or {}
                for name in names:
                    expected = remote.get("workflow_hash") if name == active else hashes.get(name)
                    local = data["workflows"].get(name)
                    if (local is not None and self.observed == token and
                            (expected is None or workflow_hash(local) == expected)):
                        continue
                    bundle = normalize_workflow(self.call(url, "GET", "workflow/export/" + quote(name, safe="")))
                    if expected and workflow_hash(bundle) != expected:
                        raise LibraryError("GPU 工作流在读取期间已改变，请稍后重试", 409)
                    if local != bundle:
                        data["workflows"][name] = bundle
                        changed = True
                data["active"] = active
                if changed:
                    self._save(data)
                self.runtime = remote
                self.observed = token
                self.last_error = None
                return True
            except Exception as exc:
                self.last_error = str(exc)[:300]
                raise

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
                self.runtime = remote
                if (remote.get("active") == data["active"] and
                        (data["active"] is None or data["active"] in remote.get("names", [])) and
                        (data["active"] is None or not remote.get("workflow_hash") or remote["workflow_hash"] == workflow_hash(data["workflows"][data["active"]]))):
                    return True
            try:
                # Unselected workflows need no upload: the authoritative library lives on the VPS.
                if data["active"]:
                    name, bundle = self._get(data, data["active"])
                    report = self._check(bundle, url)
                    self.reports[name] = report
                    if not report["ok"]:
                        self.call(url, "POST", "workflow/off", {})
                        self.runtime = {"active": None}
                        if self._automatic_install(bundle, report, url, token):
                            raise LibraryError("工作流已保存，正在自动补齐依赖；安装完成后自动恢复", 409, report)
                        raise LibraryError("已保存的工作流缺少依赖，请在工作流卡片检查并补齐，或切回内置", 409, report)
                    self.call(url, "POST", "workflow", {"name": name, "workflow": bundle, "use": True})
                else:
                    self.call(url, "POST", "workflow/off", {})
                self.runtime = self.call(url, "GET", "workflow")
                self.synced, self.last_error = token, None
                return True
            except Exception as exc:
                self.last_error = str(exc)[:300]
                raise
