"""Persistent power intent and a stdlib-only, signed notebook stop watchdog."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import pathlib
import re
import secrets
import threading
import time
import urllib.parse
import urllib.request
import contextlib
import functools


def _proof(key, payload):
    raw = json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=True)
    return hmac.new(key.encode(), ('koma-power-v1\n' + raw).encode(), hashlib.sha256).hexdigest()


def power_proof(challenge, kernel, desired, key):
    if not re.fullmatch('[a-f0-9]{32}', challenge) or desired not in {'on', 'off', 'unknown'}:
        raise ValueError('invalid power challenge or state')
    payload = {'challenge': challenge, 'kernel': kernel, 'desired': desired}
    return {**payload, 'proof': _proof(key, payload)}


def verify_power(response, challenge, kernel, key):
    if not isinstance(response, dict) or set(response) != {'challenge', 'kernel', 'desired', 'proof'}:
        return None
    if response['challenge'] != challenge or response['kernel'] != kernel:
        return None
    try:
        expected = power_proof(challenge, kernel, response['desired'], key)['proof']
        return response['desired'] if hmac.compare_digest(response['proof'], expected) else None
    except (ValueError, TypeError):
        return None


class PowerStore:
    def __init__(self, path, kernel):
        self.path, self.kernel = pathlib.Path(path), kernel
        self.lock = threading.Lock()
        self.state = {'kernel': kernel, 'desired': 'unknown', 'awaiting_run': False, 'push_at': 0.0,
                      'idle_minutes': 30, 'auto_start': True, 'startup_minutes': 20,
                      'max_runtime_minutes': 120, 'boot_at': 0.0, 'stop_reason': '', 'confirmed_at': 0.0}
        if self.path.exists():
            # Corruption must never silently discard a saved shutdown request.
            data = json.loads(self.path.read_text(encoding='utf-8'))
            if data.get('kernel') == kernel:
                if data.get('desired') not in {'on', 'off', 'unknown'}:
                    raise ValueError('invalid persistent power state')
                self.state.update(data)

    def snapshot(self):
        with self.lock:
            return dict(self.state)

    def update(self, **values):
        with self.lock:
            data = {**self.state, **values, 'kernel': self.kernel}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(self.path.name + '.' + secrets.token_hex(4) + '.tmp')
            try:
                with temporary.open('w', encoding='utf-8') as out:
                    json.dump(data, out)
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(temporary, self.path)
                self.state = data
            finally:
                temporary.unlink(missing_ok=True)
            return dict(data)


def validate_policy(values):
    allowed = {'idle_minutes', 'auto_start', 'startup_minutes', 'max_runtime_minutes'}
    if not isinstance(values, dict) or set(values) - allowed:
        raise ValueError('未知的自动关机设置')
    for name, value in values.items():
        if name == 'auto_start':
            if type(value) is not bool:
                raise ValueError('自动开机必须为布尔值')
        elif type(value) is not int or not (0 if name == 'idle_minutes' else 1) <= value <= (1440 if name == 'idle_minutes' else 720):
            raise ValueError('分钟数必须为有效整数；空闲 0 表示关闭，其他保护不能关闭')
    return values


def locate_model_dataset(base, mount_name):
    base = pathlib.Path(base)
    candidates = [base / mount_name / 'moss-models',
                  *base.glob('datasets/*/' + mount_name + '/moss-models'),
                  *base.glob('*/' + mount_name + '/moss-models')]
    for path in candidates:
        if path.is_dir():
            return path
    raise RuntimeError('模型数据集没有挂载在预期目录：' + mount_name)


def fetch_bootstrap_key(url, kernel, ticket):
    """Exchange a one-use startup ticket over HTTPS; never log the credential."""
    if not url.startswith('https://'):
        raise ValueError('bootstrap requires HTTPS')
    request = urllib.request.Request(url.rstrip('/') + '/api/bootstrap-key',
        data=json.dumps({'kernel': kernel, 'ticket': ticket}).encode(),
        headers={'Content-Type': 'application/json', 'User-Agent': os.environ.get('KOMA_HTTP_USER_AGENT', 'KOMA-PowerGuard/1.0')})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            data = json.loads(response.read(8192))
        key = data.get('key')
        if not isinstance(key, str) or not key:
            raise ValueError('missing key')
        return key
    except Exception:
        raise RuntimeError('启动凭证领取失败或已过期，请从控制台重新开机') from None


def policy_proof(challenge, kernel, state, key):
    power_proof(challenge, kernel, state['desired'], key)
    policy = {name: state[name] for name in ('idle_minutes', 'auto_start', 'startup_minutes', 'max_runtime_minutes')}
    validate_policy(policy)
    payload = {'challenge': challenge, 'kernel': kernel, 'desired': state['desired'], 'policy': policy}
    return {**payload, 'proof': _proof(key, payload)}


def fetch_policy(url, kernel, key, timeout=8):
    challenge = secrets.token_hex(16)
    query = urllib.parse.urlencode({'challenge': challenge, 'kernel': kernel})
    request = urllib.request.Request(url.rstrip('/') + '/api/power-policy?' + query,
        headers={'Cache-Control': 'no-cache', 'Accept': 'application/json', 'User-Agent': os.environ.get('KOMA_HTTP_USER_AGENT', 'KOMA-PowerGuard/1.0')})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = json.loads(response.read(8192))
    expected = policy_proof(challenge, kernel, {'desired': data['desired'], **data['policy']}, key)
    if set(data) != set(expected) or data['challenge'] != challenge or data['kernel'] != kernel or not hmac.compare_digest(data['proof'], expected['proof']):
        raise RuntimeError('power policy signature failed')
    return data


class ActivityStopping(RuntimeError):
    pass


class ActivityTracker:
    """Count accepted jobs, including queue waits and disconnected SSE jobs."""
    def __init__(self, clock=time.monotonic):
        self.clock, self.lock = clock, threading.Lock()
        self.pending, self.accepting, self.ready = 0, True, False
        self.last = self.clock()

    def mark_ready(self):
        with self.lock:
            if not self.ready:
                self.ready, self.last = True, self.clock()

    @contextlib.contextmanager
    def job(self):
        with self.lock:
            if not self.accepting:
                raise ActivityStopping('实例正在关机，已拒绝新生图任务')
            self.pending += 1
            self.last = self.clock()
        try:
            yield
        finally:
            with self.lock:
                self.pending -= 1
                self.last = self.clock()

    def track(self, fn):
        @functools.wraps(fn)
        async def wrapped(*args, **kwargs):
            with self.job():
                return await fn(*args, **kwargs)
        return wrapped

    def snapshot(self):
        with self.lock:
            return {'pending': self.pending, 'accepting': self.accepting, 'ready': self.ready,
                    'idle_seconds': max(0, self.clock() - self.last)}

    def stop_if_idle(self, seconds):
        with self.lock:
            if not self.accepting:
                return True
            if not self.ready or self.pending or seconds <= 0 or self.clock() - self.last < seconds:
                return False
            self.accepting = False  # Atomic with job admission: no timeout/job-start race.
            return True


def gateway_activity(url, key, stop_after=None):
    endpoint = '/activity' if stop_after is None else '/shutdown-if-idle'
    body = None if stop_after is None else json.dumps({'idle_seconds': stop_after}).encode()
    request = urllib.request.Request(url.rstrip('/') + endpoint, data=body,
        headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read(8192))


def start_lifecycle_guard(url, kernel, key, gateway_url, *, interval=5, unavailable_timeout=120,
                          fetch=fetch_policy, activity=gateway_activity, exit_process=os._exit):
    """Notebook-owned second guard, independent of the VPS scheduler and browser."""
    initial = fetch(url, kernel, key)
    if initial['desired'] == 'off':
        raise SystemExit('已取消开机：控制台保存了停机请求')
    started = last_control = time.monotonic()
    last_gateway = None
    def watch():
        nonlocal last_control, last_gateway
        policy = initial['policy']
        while True:
            time.sleep(interval)
            now = time.monotonic()
            reason = None
            try:
                state = fetch(url, kernel, key)
                policy, last_control = state['policy'], time.monotonic()
                if state['desired'] == 'off':
                    reason = '控制台停机请求'
            except Exception:
                pass
            try:
                info = activity(gateway_url, key)
                if info.get('ready'):
                    last_gateway = time.monotonic()
                if info.get('accepting') is False:
                    reason = '网关已关闭任务入口'
                seconds = policy['idle_minutes'] * 60
                if seconds and info.get('ready') and info.get('pending') == 0 and info.get('idle_seconds', 0) >= seconds:
                    # Recheck under the gateway admission lock before stopping.
                    if activity(gateway_url, key, seconds).get('stopping'):
                        reason = '空闲超时'
            except Exception:
                pass
            if now - last_control >= unavailable_timeout:
                reason = '控制台失联超时'
            if last_gateway is None and now - started >= policy['startup_minutes'] * 60:
                reason = '启动超时'
            if last_gateway is not None and now - last_gateway >= unavailable_timeout:
                reason = '网关失联超时'
            if now - started >= policy['max_runtime_minutes'] * 60:
                reason = '最长运行保护'
            if reason:
                print('LIFECYCLE GUARD: ' + reason + '，退出 notebook 释放 GPU', flush=True)
                exit_process(0)
                return
    thread = threading.Thread(target=watch, name='koma-lifecycle-guard', daemon=True)
    thread.start()
    return thread


def fetch_power(url, kernel, key, timeout=8):
    challenge = secrets.token_hex(16)
    query = urllib.parse.urlencode({'challenge': challenge, 'kernel': kernel})
    request = urllib.request.Request(url.rstrip('/') + '/api/power-state?' + query,
                                     headers={'Cache-Control': 'no-cache',
                                              'Accept': 'application/json',
                                              'User-Agent': os.environ.get('KOMA_HTTP_USER_AGENT', 'KOMA-PowerGuard/1.0')})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = json.loads(response.read(4096))
    desired = verify_power(data, challenge, kernel, key)
    if desired is None:
        raise RuntimeError('power response signature failed')
    return desired


def start_power_guard(url, kernel, key, *, interval=5, unavailable_timeout=120,
                      max_runtime=7200, fetch=fetch_power, exit_process=os._exit):
    """Start before dependency/model downloads; stop the kernel even without a tunnel.

    Initial control failure aborts startup. Later failures are tolerated briefly,
    then stop rather than leaving a GPU unattended indefinitely.
    """
    if not url or not key:
        raise RuntimeError('power guard requires a control URL and gateway key')
    desired = fetch(url, kernel, key)
    if desired == 'off':
        raise SystemExit('已取消开机：控制台保存了停机请求')
    started = last_confirmed = time.monotonic()

    def watch():
        nonlocal last_confirmed
        while True:
            time.sleep(interval)
            try:
                state = fetch(url, kernel, key)
                last_confirmed = time.monotonic()
                if state == 'off':
                    print('POWER GUARD: 收到已验证的停机请求，立即退出', flush=True)
                    exit_process(0)
                    return
            except Exception:
                pass
            now = time.monotonic()
            if now - last_confirmed >= unavailable_timeout or now - started >= max_runtime:
                print('POWER GUARD: 控制台失联或达到运行时限，停止以释放 GPU', flush=True)
                exit_process(0)
                return

    thread = threading.Thread(target=watch, name='koma-power-guard', daemon=True)
    thread.start()
    return thread
