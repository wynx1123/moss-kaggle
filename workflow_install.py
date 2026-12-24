"""Shared Kaggle/Colab dependency installation with explicit URLs and scoped tokens.

Installs only files required by the supplied graph. Node repositories use HTTPS
GitHub; shell commands and repository install.py scripts are never evaluated.
"""
from __future__ import annotations

import json
import asyncio
import copy
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time
from urllib.parse import urlsplit
import uuid

import httpx
from workflow_support import WorkflowError, safe_url


def _mirror_prefixes(env_var: str) -> list[str]:
    raw = (os.environ.get(env_var) or "").strip()
    if not raw:
        return []
    prefixes = []
    for item in raw.split(","):
        candidate = item.strip().rstrip("/")
        if not candidate:
            continue
        parsed = urlsplit(candidate)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            continue
        if candidate not in prefixes:
            prefixes.append(candidate)
    return prefixes


def _mirror_prefix(env_var: str) -> str:
    prefixes = _mirror_prefixes(env_var)
    return prefixes[0] if prefixes else ""


def _model_candidate_urls(url: str, credentials: dict) -> list[str]:
    """Rewrite public HuggingFace URLs to HF_ENDPOINT when configured, keeping direct fallback.

    Never route requests carrying a private HuggingFace token through a third-party mirror.
    """
    parts = urlsplit(url)
    if parts.scheme == "https" and parts.hostname == "huggingface.co" and not credentials.get("huggingface"):
        endpoint = _mirror_prefix("HF_ENDPOINT")
        if endpoint and urlsplit(endpoint).hostname != "huggingface.co":
            path_and_query = parts.path + ("?" + parts.query if parts.query else "")
            mirrored = endpoint + path_and_query
            return [mirrored, url]
    return [url]


def _github_clone_candidates(repository: str, token: str | None) -> list[str]:
    """Use KOMA_GITHUB_PROXY (single or comma-separated) for public custom-node clones, with direct GitHub fallback.

    Never send a GitHub Bearer token through a third-party proxy.
    """
    if not token:
        proxies = _mirror_prefixes("KOMA_GITHUB_PROXY")
        if proxies:
            return [f"{proxy}/{repository}" for proxy in proxies] + [repository]
    return [repository]


def credentials_clean(value):
    if value is None:
        return {}
    if not isinstance(value, dict) or set(value) - {"huggingface", "civitai", "github"}:
        raise WorkflowError("访问凭据仅支持 huggingface、civitai、github")
    result = {}
    for name, token in value.items():
        if not isinstance(token, str) or len(token) > 4096 or any(c in token for c in "\r\n\x00"):
            raise WorkflowError("访问令牌必须是单行字符串")
        result[name] = token.strip()
    return result


def token_headers(url, credentials):
    host = urlsplit(url).hostname or ""
    provider = ("huggingface" if host == "huggingface.co" else
                "civitai" if host in {"civitai.com", "www.civitai.com"} else
                "github" if host in {"github.com", "api.github.com", "raw.githubusercontent.com"} else None)
    token = credentials.get(provider) if provider else None
    return {"Authorization": "Bearer " + token} if token else {}


def model_destination(root, folder, filename):
    if folder == "unknown" or not re.fullmatch(r"[a-z_]+", folder):
        raise WorkflowError("模型目录无法识别，请先映射到已知模型输入")
    relative = filename.replace("\\", "/")
    if not relative or relative.startswith("/") or re.match(r"^[A-Za-z]:", relative) or ".." in relative.split("/"):
        raise WorkflowError("模型文件必须位于 ComfyUI/models 内")
    base = Path(root).resolve() / "models"
    destination = base / folder / relative
    # Existing read-only dataset symlinks may be reused, but never written through.
    if destination.is_file() and destination.stat().st_size > 128:
        return destination
    if not destination.parent.resolve().is_relative_to(base.resolve()) or destination.is_symlink():
        raise WorkflowError("模型目标路径不能指向 models 目录之外")
    return destination


def _fetch_model_once(url, destination, partial, credentials, progress):
    got = partial.stat().st_size if partial.exists() else 0
    headers = {**token_headers(url, credentials), "Accept-Encoding": "identity", "User-Agent": "KOMA-Workflow/1.0"}
    if got:
        headers["Range"] = "bytes=" + str(got) + "-"
    with httpx.Client(timeout=httpx.Timeout(120, connect=30), follow_redirects=True) as client:
        with client.stream("GET", url, headers=headers) as response:
            if response.status_code in {401, 403}:
                raise WorkflowError("下载需要访问权限，请填写对应平台令牌后重试")
            if response.status_code != 200 and response.status_code != 206:
                raise WorkflowError("下载失败，HTTP " + str(response.status_code) + "，请检查直链和权限")
            if any(kind in response.headers.get("content-type", "").lower() for kind in ("text/html", "application/json", "text/xml", "application/xml")):
                raise WorkflowError("链接返回网页，请提供模型文件直链")
            if response.status_code == 206:
                match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("content-range", ""))
                if not match or int(match[1]) != got:
                    raise WorkflowError("下载续传范围不正确，请更换直链")
                total, mode = int(match[3]), "ab"
            else:
                got, mode = 0, "wb"
                total = int(response.headers.get("content-length") or 0)
            progress(state="downloading", bytes=got, total_bytes=total)
            tick = time.monotonic()
            with partial.open(mode) as stream:
                for block in response.iter_bytes(1 << 20):
                    stream.write(block)
                    got += len(block)
                    if time.monotonic() - tick > 1:
                        progress(state="downloading", bytes=got, total_bytes=total)
                        tick = time.monotonic()
    if got <= 128 or total and got != total:
        raise WorkflowError("模型下载未完成，已保留可续传文件")
    with partial.open("rb") as stream:
        head = stream.read(256).lstrip().lower()
    if head.startswith((b"<!doctype html", b"<html", b"<?xml")):
        partial.unlink()
        raise WorkflowError("下载内容不是模型文件，请检查文件直链")
    partial.replace(destination)
    progress(state="downloaded", bytes=got, total_bytes=got)
    return True


def fetch_model(url, destination, credentials, progress=lambda **_: None):
    safe_url(url)
    if destination.is_file() and destination.stat().st_size > 128:
        progress(state="cached", bytes=destination.stat().st_size)
        return False
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(destination.name + ".koma-part")
    candidates = _model_candidate_urls(url, credentials)
    last_error = None
    for index, candidate in enumerate(candidates):
        try:
            return _fetch_model_once(candidate, destination, partial, credentials, progress)
        except (WorkflowError, httpx.HTTPError) as exc:
            last_error = exc
            if index + 1 < len(candidates):
                continue
            raise
    raise last_error


def reuse_model(root, folder, filename, candidates):
    """Create the requested alias only for one exact basename match.

    Sources may be read-only dataset symlinks. Only the new alias inside the
    writable models tree is created; the source file is never modified.
    """
    root = Path(root).resolve()
    destination = model_destination(root, folder, filename)
    if destination.is_file() and destination.stat().st_size > 128:
        return None
    basename = Path(filename.replace("\\", "/")).name
    matching = list(dict.fromkeys(candidate.replace("\\", "/") for candidate in candidates
                                  if isinstance(candidate, str) and Path(candidate.replace("\\", "/")).name == basename))
    if len(matching) != 1:
        return None
    candidate = matching[0]
    if candidate.startswith("/") or re.match(r"^[A-Za-z]:", candidate) or ".." in candidate.split("/"):
        raise WorkflowError("现有模型候选路径无效")
    source = root / "models" / folder / candidate
    if not source.is_file() or source.stat().st_size <= 128:
        return None
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.symlink_to(source.resolve())
    return candidate


def node_repository(url):
    parts = urlsplit(safe_url(url))
    match = re.fullmatch(r"/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?", parts.path)
    if parts.scheme != "https" or parts.hostname != "github.com" or parts.port not in {None, 443} or parts.query or parts.fragment or not match:
        raise WorkflowError("节点来源请提供 https://github.com/作者/仓库 的仓库链接")
    owner, repo = match.groups()
    if owner in {".", ".."} or repo in {".", ".."}:
        raise WorkflowError("节点仓库名称无效")
    return "https://github.com/" + owner + "/" + repo + ".git", owner + "--" + repo


def install_node(root, url, credentials, log_path):
    repository, name = node_repository(url)
    destination = Path(root) / "custom_nodes" / name
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not destination.parent.resolve().is_relative_to(Path(root).resolve()) or destination.is_symlink():
        raise WorkflowError("节点目标路径无效")
    marker = destination / ".koma-installed"
    if marker.exists():
        if os.environ.get("KOMA_CLEANUP_RAM_GUARD") == "1":
            from koma_cleanup_guard import apply_easy_cleanup_guard
            apply_easy_cleanup_guard(root)
        return True  # The node may have been installed since ComfyUI last started.
    temporary = destination.with_name(destination.name + ".koma-" + uuid.uuid4().hex)
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    token = credentials.get("github")
    if token:
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
                   GIT_CONFIG_VALUE_0="Authorization: Bearer " + token)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("ab") as log:
        log_path.chmod(0o600)
        if not destination.exists():
            cloned = False
            for clone_url in _github_clone_candidates(repository, token):
                if temporary.exists():
                    shutil.rmtree(temporary, ignore_errors=True)
                result = subprocess.run(["git", "clone", "--depth", "1", clone_url, str(temporary)], env=env,
                                        stdout=log, stderr=subprocess.STDOUT, timeout=300)
                if result.returncode == 0:
                    cloned = True
                    break
            if not cloned:
                shutil.rmtree(temporary, ignore_errors=True)
                raise WorkflowError("节点仓库拉取失败，请检查仓库链接与 GitHub 权限")
            temporary.replace(destination)
        requirements = destination / "requirements.txt"
        if requirements.is_file():
            # Prevent node packages from replacing the working GPU torch stack.
            constraints = log_path.with_suffix(".constraints.txt")
            from importlib.metadata import version, PackageNotFoundError
            versions = []
            for package in ("torch", "torchvision", "torchaudio", "numpy"):
                try:
                    versions.append(package + "==" + version(package))
                except PackageNotFoundError:
                    pass
            constraints.write_text("\n".join(versions))
            result = subprocess.run([sys.executable, "-m", "pip", "install", "-r", str(requirements),
                                     "-c", str(constraints)], stdout=log, stderr=subprocess.STDOUT, timeout=600)
            if result.returncode:
                raise WorkflowError("节点 Python 依赖安装失败，请检查运行环境的安装日志")
    marker.write_text(repository)
    if os.environ.get("KOMA_CLEANUP_RAM_GUARD") == "1":
        from koma_cleanup_guard import apply_easy_cleanup_guard
        apply_easy_cleanup_guard(root)
    return True


def restart_comfy(root, pid_file, log_file, remove_flags=()):
    """Only restart a verified main.py process whose cwd is this ComfyUI root."""
    root = Path(root).resolve()
    candidates = []
    if pid_file and Path(pid_file).exists():
        try:
            candidates.append(int(Path(pid_file).read_text().strip()))
        except ValueError:
            pass
    candidates.extend(int(p.name) for p in Path("/proc").glob("[0-9]*") if int(p.name) not in candidates)
    found = None
    for pid in candidates:
        try:
            proc = Path("/proc") / str(pid)
            command = [p.decode() for p in (proc / "cmdline").read_bytes().split(b"\x00") if p]
            if (proc / "cwd").resolve() == root and any(Path(p).name == "main.py" for p in command[1:]):
                found = pid, command
                break
        except (OSError, UnicodeError):
            continue
    if not found:
        raise WorkflowError("无法确认 ComfyUI 进程归属，请重启 GPU 后加载新节点")
    pid, command = found
    command = [part for part in command if part not in remove_flags]
    os.kill(pid, signal.SIGTERM)
    for _ in range(60):
        proc = Path("/proc") / str(pid)
        try:
            exited = not proc.exists() or (proc / "stat").read_text().split()[2] == "Z"
        except FileNotFoundError:
            exited = True
        if exited:
            break
        time.sleep(.5)
    else:
        raise WorkflowError("ComfyUI 没有完成退出，未启动重复进程")
    Path(log_file).parent.mkdir(parents=True, exist_ok=True)
    with Path(log_file).open("ab") as log:
        process = subprocess.Popen(command, cwd=root, env=os.environ.copy(), stdout=log,
                                   stderr=subprocess.STDOUT, start_new_session=True)
    if pid_file:
        Path(pid_file).write_text(str(process.pid))
    return process


class DependencyJob:
    """One background maintenance job per gateway; inference and restart share a lock."""
    def __init__(self, root, report, queue_size, gpu_lock, activity, pid_file=None, log_file=None):
        self.root, self.report, self.queue_size = Path(root), report, queue_size
        self.gpu_lock, self.activity, self.pid_file = gpu_lock, activity, pid_file
        self.log_file = log_file or str(self.root.parent / "comfy.log")
        self.task = None
        self.state = {"state": "idle", "items": []}

    def snapshot(self):
        return copy.deepcopy(self.state)

    def start(self, bundle, credentials=None):
        credentials = credentials_clean(credentials)
        from workflow_support import workflow_hash
        digest = workflow_hash(bundle)
        if self.task and not self.task.done():
            if self.state["workflow_hash"] != digest:
                raise WorkflowError("另一个工作流的依赖正在安装，请等待完成")
            return self.snapshot()
        self.state = {"job_id": uuid.uuid4().hex, "workflow_hash": digest, "state": "queued",
                      "items": [], "started_at": time.time()}
        self.task = asyncio.create_task(self.run(copy.deepcopy(bundle), credentials))
        return self.snapshot()

    async def run(self, bundle, credentials):
        try:
            # Count maintenance as activity, without disabling admission (which
            # the notebook watchdog correctly interprets as a shutdown).
            with self.activity.job():
                async with self.gpu_lock:
                    if await self.queue_size() != 0:
                        raise WorkflowError("ComfyUI 队列尚未空闲，请稍后补齐依赖")
                    self.state["state"] = "installing"
                    report = await self.report(bundle)
                    self.state["report"] = report
                    restart = False
                    repositories = set()
                    for dep in report["node_dependencies"]:
                        item = {"kind": "node", "name": dep["class_type"], "state": "needs_source"}
                        self.state["items"].append(item)
                        url = dep.get("source_url")
                        if not url:
                            continue
                        repository, _ = node_repository(url)
                        if repository in repositories:
                            item["state"] = "installed"
                            continue
                        item["state"] = "installing"
                        await asyncio.to_thread(install_node, self.root, url, credentials,
                                                self.root.parent / "workflow-install.log")
                        repositories.add(repository)
                        item["state"] = "installed"
                        restart = True
                    for dep in report["dependencies"]:
                        if dep["status"] == "available":
                            continue
                        item = {"kind": "model", "name": dep["folder"] + "/" + dep["filename"], "state": "needs_source"}
                        self.state["items"].append(item)
                        if dep["folder"] != "unknown":
                            alias = await asyncio.to_thread(reuse_model, self.root, dep["folder"], dep["filename"], dep.get("candidates", []))
                            if alias:
                                item.update(state="reused", reused_from=alias)
                                continue
                        if not dep.get("source_url") or dep["folder"] == "unknown":
                            continue
                        destination = model_destination(self.root, dep["folder"], dep["filename"])
                        loop = asyncio.get_running_loop()
                        def progress(target=item, **fields):
                            loop.call_soon_threadsafe(target.update, fields)
                        await asyncio.to_thread(fetch_model, dep["source_url"], destination, credentials, progress)
                        # Node lists are refreshed by object_info; a restart is
                        # only necessary for newly installed Python node code.
                    if restart:
                        if await self.queue_size() != 0:
                            raise WorkflowError("发现新的 ComfyUI 任务，暂不重启；稍后重试加载节点")
                        self.state["state"] = "restarting"
                        process = await asyncio.to_thread(restart_comfy, self.root, self.pid_file, self.log_file)
                        for _ in range(120):
                            if process.poll() is not None:
                                raise WorkflowError("新节点加载后 ComfyUI 启动失败，请检查 ComfyUI 日志")
                            await asyncio.sleep(1)
                            try:
                                report = await self.report(bundle)
                                break
                            except (httpx.HTTPError, WorkflowError):
                                pass
                        else:
                            raise WorkflowError("ComfyUI 重启等待超时，请检查运行日志")
                    else:
                        report = await self.report(bundle)
                    self.state["report"] = report
                    self.state["state"] = "ready" if report["ok"] else "needs_input"
        except asyncio.CancelledError:
            self.state.update(state="interrupted", error="依赖安装被中断，请重试")
            raise
        except Exception as exc:
            # Never serialize HTTP URLs/exception repr: those may contain credentials.
            message = str(exc) if isinstance(exc, WorkflowError) else "依赖安装失败，请检查下载权限、磁盘空间或运行日志"
            for token in credentials.values():
                if token:
                    message = message.replace(token, "[隐藏]")
            self.state.update(state="error", error=message)
        finally:
            self.state["finished_at"] = time.time()
