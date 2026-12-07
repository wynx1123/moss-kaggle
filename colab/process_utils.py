"""Portable process ownership helpers; they never contact or release a GPU."""
from contextlib import contextmanager
import os
from pathlib import Path
import signal
import subprocess
import json
import re
import threading


@contextmanager
def exclusive_lock(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as stream:
        acquired = False
        try:
            try:
                import fcntl
            except ImportError:
                import msvcrt
                # Windows locks a byte range, so create one stable byte first.
                if path.stat().st_size == 0:
                    stream.write(b'\0')
                    stream.flush()
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except OSError:
            pass
        try:
            yield acquired
        finally:
            # Closing releases either operating system's lock.
            pass


def lock_is_held(path):
    with exclusive_lock(path) as acquired:
        return not acquired


def log_redactor(env):
    values = set()
    def collect(data):
        if isinstance(data, dict):
            for key, value in data.items():
                if isinstance(value, str) and re.search(r'(?i)password|secret|(?:api|gateway)_key|token|^key$', key) and value:
                    values.add(value)
                else:
                    collect(value)
        elif isinstance(data, list):
            for value in data: collect(value)
    collect(env)
    paths = [env.get(name) for name in ('GOOGLE_APPLICATION_CREDENTIALS', 'KOMA_COLAB_ACCESS_FILE',
                                       'KOMA_COLAB_KAGGLE_CONFIG', 'KOMA_COLAB_CLI_CONFIG')]
    for path in paths:
        if path:
            try: collect(json.loads(Path(path).read_text(encoding='utf-8')))
            except (OSError, ValueError): pass
    def clean(text):
        for value in sorted(values, key=len, reverse=True):
            text = text.replace(value, '<redacted>')
        return re.sub(r'(?i)(Bearer\s+)[^\s"\']+', r'\1<redacted>', text)
    return clean


def relay_private_log(process, path, env):
    clean = log_redactor(env)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    def relay():
        if getattr(process, 'stdout', None) is None:
            return
        with path.open('a', encoding='utf-8') as output:
            path.chmod(0o600)
            for line in iter(process.stdout.readline, b''):
                if not isinstance(line, bytes):
                    break
                output.write(clean(line.decode('utf-8', errors='replace')))
                output.flush()
    worker = threading.Thread(target=relay, daemon=True)
    worker.start()
    return worker


def terminate_tree(process):
    if process.poll() is not None:
        return
    if os.name == 'nt':
        # Process IDs come directly from Popen; no shell or computed command.
        subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        if process.poll() is None:
            process.terminate()
    else:
        os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        if os.name != 'nt':
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
        process.wait(timeout=10)
