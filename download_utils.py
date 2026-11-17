"""Resumable downloads that never append an HTTP 200 body to a partial file."""
from __future__ import annotations

import hashlib
import pathlib
import re
import urllib.error
import urllib.request


def _digest(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 22), b""):
            h.update(block)
    return h.hexdigest().upper()


def _complete(path: pathlib.Path, size: int, sha: str) -> bool:
    return (bool(size) and path.is_file() and path.stat().st_size == size
            and (not sha or _digest(path) == sha.upper()))


def download(url: str, dest: pathlib.Path, expected_size: int = 0,
             expected_sha: str = "", headers: dict | None = None, timeout: int = 120) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_suffix(dest.suffix + ".part")
    if _complete(partial, expected_size, expected_sha):
        partial.replace(dest)
        return
    got = partial.stat().st_size if partial.exists() else 0
    if expected_size and got >= expected_size:
        partial.unlink()
        got = 0
    request_headers = dict(headers or {})
    request_headers["Accept-Encoding"] = "identity"
    if got:
        request_headers["Range"] = f"bytes={got}-"
    request = urllib.request.Request(url, headers=request_headers)
    try:
        response = urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code != 416:
            raise
        match = re.fullmatch(r"bytes \*/([0-9]+)", exc.headers.get("Content-Range", ""))
        total = int(match[1]) if match else expected_size
        if _complete(partial, total, expected_sha):
            partial.replace(dest)
            return
        partial.unlink(missing_ok=True)
        request_headers.pop("Range", None)
        response = urllib.request.urlopen(urllib.request.Request(url, headers=request_headers), timeout=timeout)
        got = 0
    with response as stream:
        status = stream.status
        total = expected_size
        if status == 206:
            match = re.fullmatch(r"bytes ([0-9]+)-([0-9]+)/([0-9]+|\*)",
                                 stream.headers.get("Content-Range", ""))
            if not match or int(match[1]) != got or int(match[2]) < got:
                raise ValueError("invalid Content-Range; partial file preserved")
            if match[3] != "*":
                remote_total = int(match[3])
                if total and remote_total != total:
                    raise ValueError("remote size changed; restart the download")
                total = remote_total
            mode = "ab" if got else "wb"
        elif status == 200:
            mode = "wb"
            if not total:
                total = int(stream.headers.get("Content-Length") or 0)
        else:
            raise ValueError(f"unexpected download status {status}")
        with partial.open(mode) as output:
            for block in iter(lambda: stream.read(1 << 22), b""):
                output.write(block)
    if total and partial.stat().st_size != total:
        raise ValueError(f"size {partial.stat().st_size} != {total}")
    if expected_sha and _digest(partial) != expected_sha.upper():
        partial.unlink()
        raise ValueError("SHA256 mismatch; discarded corrupt partial file")
    partial.replace(dest)
