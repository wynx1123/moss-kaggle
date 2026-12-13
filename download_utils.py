"""Resumable downloads that never append an HTTP 200 body to a partial file."""
from __future__ import annotations

import concurrent.futures
import hashlib
import http.client
import json
import pathlib
import re
import threading
import time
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


RANGE_BYTES = 8 * 1024**2
PARALLEL_MIN_BYTES = 64 * 1024**2


class _RangeIgnored(Exception):
    pass


def download_ranges(url, dest, size, sha, pool, progress=None):
    """Fetch a pinned public weight using a pool shared by all manifest files."""
    if not size or not re.fullmatch('[a-fA-F0-9]{64}', sha):
        raise ValueError('Parallel downloads require an expected size and SHA256')
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + '.ranges.part')
    state = dest.with_name(dest.name + '.ranges.json')
    identity = [size, sha.lower(), RANGE_BYTES]
    starts = range(0, size, RANGE_BYTES)
    done = set()
    if partial.is_file() and partial.stat().st_size == size and state.is_file():
        try:
            meta, offsets = json.loads(state.read_text(encoding='ascii'))
            if meta == identity and isinstance(offsets, list):
                done = {n for n in offsets if type(n) is int and n in starts}
        except (ValueError, OSError, TypeError):
            pass
    if not done:
        state.unlink(missing_ok=True)
        with partial.open('wb') as stream:
            stream.truncate(size)

    lock = threading.Lock()
    stopped = threading.Event()
    active = peak = retries = 0
    resumed = sum(min(RANGE_BYTES, size - start) for start in done)
    received = resumed
    last_report = started = time.monotonic()

    def transfer(start):
        nonlocal active, peak, retries, received, last_report
        end = min(start + RANGE_BYTES, size) - 1
        offset = start
        for attempt in range(5):
            if stopped.is_set():
                return
            with lock:
                active += 1
                peak = max(peak, active)
                retries += int(attempt > 0)
            try:
                request = urllib.request.Request(url, headers={
                    'Range': f'bytes={offset}-{end}', 'Accept-Encoding': 'identity'})
                with urllib.request.urlopen(request, timeout=30) as response:
                    if response.status == 200:
                        raise _RangeIgnored()
                    if (response.status != 206 or response.headers.get('Content-Range') !=
                            f'bytes {offset}-{end}/{size}'):
                        raise ValueError('Unexpected range or remote model size')
                    with partial.open('r+b') as output:
                        output.seek(offset)
                        for block in iter(lambda: response.read(256 * 1024), b''):
                            if stopped.is_set():
                                return
                            if offset + len(block) > end + 1:
                                raise ValueError('Oversized range')
                            output.write(block)
                            offset += len(block)
                        if offset != end + 1:
                            raise EOFError('Incomplete range')
                break
            except (OSError, EOFError, http.client.HTTPException) as error:
                if (attempt == 4 or offset > end or
                        isinstance(error, urllib.error.HTTPError) and error.code in (401, 403, 404)):
                    raise
            finally:
                with lock:
                    active -= 1
            stopped.wait(attempt + 1)
        with lock:
            done.add(start)
            received += end - start + 1
            tmp = state.with_suffix('.tmp')
            tmp.write_text(json.dumps([identity, sorted(done)]), encoding='ascii')
            tmp.replace(state)
            now = time.monotonic()
            if progress and (now - last_report >= 5 or received == size):
                progress(downloaded_bytes=received, model_bytes=size, resumed_bytes=resumed,
                         peak_connections=peak, retries=retries, elapsed_s=round(now - started, 2))
                last_report = now

    pending = [start for start in starts if start not in done]
    if pending:
        # A single real chunk probes Range support before opening the rest.
        try:
            pool.submit(transfer, pending[0]).result()
            futures = [pool.submit(transfer, start) for start in pending[1:]]
            try:
                for result in concurrent.futures.as_completed(futures):
                    result.result()
            except BaseException:
                stopped.set()
                for result in futures:
                    result.cancel()
                concurrent.futures.wait(futures)
                raise
        except _RangeIgnored:
            partial.unlink(missing_ok=True)
            state.unlink(missing_ok=True)
            if progress:
                progress(peak_connections=peak, fallback_connections=1)
            return pool.submit(download, url, dest, size, sha).result()
    if not _complete(partial, size, sha):
        state.unlink(missing_ok=True)
        partial.unlink(missing_ok=True)
        raise ValueError('SHA256 mismatch; discarded corrupt parallel download')
    partial.replace(dest)
    state.unlink(missing_ok=True)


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
