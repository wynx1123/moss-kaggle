"""Run two bounded, sequential smoke tests on a dedicated Linux AMD Notebook.

The receive counter includes other traffic in this network namespace. Sampling
with headroom is a best-effort guard, not a hard network quota. No power or
tunnel API is called. Keep the new work directory and its logs private.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parents[1]
GIB = 1024 ** 3
PORTS = (8000, 8081, 8188, 8090)
LLM_PRESET = 'qwen3.5-4b-vision-q4'
LLM_TESTS = {'math', 'chinese', 'coding', 'vision'}
STAGES = {
    'image': ['--builtin-models', '--model-source', 'huggingface', '--smoke-image'],
    'llm': ['--llm-preset', LLM_PRESET],
}


class StopRun(RuntimeError):
    """A fixed error code, safe for the public report."""


def received(path=Path('/proc/net/dev')):
    counters = {}
    try:
        for row in path.read_text().splitlines()[2:]:
            name, values = row.strip().split(':', 1)
            if name and name != 'lo':
                counters[name] = int(values.split()[0])
    except (OSError, ValueError, IndexError):
        raise StopRun('network_counter_unavailable') from None
    if not counters or min(counters.values()) < 0:
        raise StopRun('network_counter_unavailable')
    return counters


class Budget:
    def __init__(self, work, minutes, max_gib):
        if minutes < 1 or max_gib < 3:
            raise StopRun('invalid_limits')
        self.work = work
        self.started = time.monotonic()
        self.last = received()
        self.rx = 0
        self.stop_after = minutes * 60 - 30
        self.stop_at = (max_gib - 2) * GIB
        self.cancelled = False

    def cancel(self, *_):
        self.cancelled = True

    def check(self, *, reserve_gib=0, disk_gib=3):
        current = received()
        if current.keys() != self.last.keys() or any(current[k] < self.last[k] for k in current):
            raise StopRun('network_counter_changed')
        self.rx += sum(current.values()) - sum(self.last.values())
        self.last = current
        if self.cancelled:
            raise StopRun('cancelled')
        if time.monotonic() - self.started >= self.stop_after:
            raise StopRun('time_limit')
        if self.rx + reserve_gib * GIB >= self.stop_at:
            raise StopRun('receive_limit')
        if shutil.disk_usage(self.work).free < disk_gib * GIB:
            raise StopRun('low_disk')

    def totals(self):
        return {'seconds': round(time.monotonic() - self.started, 2), 'received_bytes': self.rx}


def require_ports_free():
    for port in PORTS:
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(('127.0.0.1', port))
                sock.listen()
            except OSError:
                raise StopRun(f'port_{port}_busy') from None


def children():
    # Dedicated single-threaded CLI. Only its own direct children can be here.
    return [int(pid) for pid in Path(f'/proc/self/task/{os.getpid()}/children').read_text().split()]


def enable_supervision():
    # ComfyUI, the panel, the gateway and llama-server use separate sessions.
    # Linux adopts orphaned descendants here even when their session changes.
    if sys.platform != 'linux':
        raise StopRun('linux_required')
    if children() or ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        raise StopRun('supervision_unavailable')
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)


def stop_children():
    # Sole reaper. A child cannot have its PID reused before waitpid reaps it.
    # Repeat for newly adopted grandchildren, including detached llama-server.
    start = time.monotonic()
    while True:
        try:
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass
        except ChildProcessError:
            return
        elapsed = time.monotonic() - start
        if elapsed >= 12:
            raise StopRun('cleanup_incomplete')
        for pid in children():
            try:
                os.kill(pid, signal.SIGTERM if elapsed < 6 else signal.SIGKILL)
            except ProcessLookupError:
                pass
        time.sleep(0.1)


def smoke_passed(work, stage):
    if not (work / 'node.json').is_file():
        return False
    try:
        data = json.loads((work / f'{stage}-smoke.json').read_text(encoding='utf-8'))
        if data['phase'] != 'ready':
            return False
        if stage == 'image':
            return data['ok'] is True and data['width'] == data['height'] == 256
        results = data['results']
        return (data['preset'] == LLM_PRESET and {r['test'] for r in results} == LLM_TESTS
                and all(r['passed'] is True for r in results))
    except (KeyError, ValueError, TypeError, OSError):
        return False


def progress(stage, budget, state):
    print(json.dumps({'stage': stage, 'state': state, **budget.totals()}), file=sys.stderr, flush=True)


def run_stage(stage, budget):
    require_ports_free()
    budget.check(reserve_gib=16 if stage == 'image' else 5, disk_gib=24 if stage == 'image' else 12)
    work = budget.work / stage
    work.mkdir(mode=0o700)
    command = [sys.executable, str(ROOT / 'notebooks/bootstrap.py'), '--provider', 'amd',
               '--instance-type', 'gpu', '--with-panel', '--work', str(work), *STAGES[stage]]
    env = {k: v for k, v in os.environ.items() if not k.startswith(('KOMA_', 'COMFY_URL'))}
    env.update(PYTHONUNBUFFERED='1', PYTHONUTF8='1')
    started = time.monotonic()
    before = budget.rx
    next_update = started + 15
    progress(stage, budget, 'starting')
    try:
        with (work / 'bootstrap.log').open('xb') as log:
            proc = subprocess.Popen(command, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            while proc.poll() is None:
                budget.check()
                if time.monotonic() >= next_update:
                    progress(stage, budget, 'running')
                    next_update = time.monotonic() + 15
                time.sleep(0.2)
            passed = proc.returncode == 0 and smoke_passed(work, stage)
    finally:
        stop_children()
    budget.check()
    progress(stage, budget, 'passed' if passed else 'failed')
    return {'stage': stage, 'ok': passed, 'exit_code': proc.returncode,
            'seconds': round(time.monotonic() - started, 2), 'received_bytes': budget.rx - before}


def main(argv=None):
    parser = argparse.ArgumentParser(description=f'在独立 AMD Linux 实例依次实测 MOSS 生图和 {LLM_PRESET} 对话，结束后停止本次服务。')
    parser.add_argument('--work', type=Path, required=True, help='必须是尚不存在的私有工作目录')
    parser.add_argument('--minutes', type=int, default=90, help='两轮总时长，提前 30 秒停止')
    parser.add_argument('--max-gib', type=int, default=40, help='本实例非回环接收流量，预留 2 GiB，采样限制可能有偏差')
    args = parser.parse_args(argv)
    report = {'ok': False, 'results': []}
    budget = None
    work = None
    try:
        enable_supervision()
        os.umask(0o077)
        destination = args.work.expanduser().absolute()
        destination.mkdir(mode=0o700)
        work = destination
        (work / '.gitignore').write_text('*\n', encoding='utf-8')
        budget = Budget(work, args.minutes, args.max_gib)
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, budget.cancel)
        budget.check(reserve_gib=21, disk_gib=32)
        for stage in STAGES:
            report['results'].append(run_stage(stage, budget))
        report['ok'] = all(item['ok'] for item in report['results'])
    except FileExistsError:
        report['error'] = 'work_exists'
    except StopRun as exc:
        report['error'] = str(exc)
    except OSError:
        report['error'] = 'local_io_error'
    if budget:
        report.update(budget.totals())
    if work:
        try:
            (work / 'result.json').write_text(json.dumps(report), encoding='utf-8')
        except OSError:
            report.update(ok=False, error='report_write_failed')
    print(json.dumps(report), flush=True)
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
