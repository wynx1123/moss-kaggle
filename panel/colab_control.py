"""Panel-side controller for the separate Colab supervisor and power store."""
import json
import os
from pathlib import Path
import signal
import subprocess
import time
import uuid
from colab.process_utils import lock_is_held, relay_private_log, terminate_tree


class ColabControl:
    def __init__(self, path, python, root, power, env=None):
        self.path, self.python, self.root, self.power = Path(path), python, Path(root), power
        self.worker = None
        self.retry_after = 0.0
        self.env = dict(env) if env is not None else None

    def _stop_pid_file_worker(self):
        pid_path = self.path.with_suffix('.pid')
        if not pid_path.exists():
            return
        try:
            pid = int(pid_path.read_text(encoding='utf-8').strip())
            if pid <= 1 or pid == os.getpid():
                return
            cmdline = Path(f'/proc/{pid}/cmdline').read_bytes()
            if str(self.root / 'colab/manager.py').encode() not in cmdline.split(b'\0'):
                return
            os.kill(pid, signal.SIGTERM)
            deadline = time.monotonic() + 2.5
            while time.monotonic() < deadline and lock_is_held(self.path.with_suffix('.lock')):
                time.sleep(0.1)
        except (ValueError, OSError):
            pass

    def stop_worker(self):
        """Terminate our managed supervisor subprocess before reloading credentials or settings."""
        if self.worker is not None and self.worker.poll() is None:
            try:
                terminate_tree(self.worker)
            except Exception:
                pass
        self._stop_pid_file_worker()
        self.worker = None
        self.retry_after = 0.0

    def ensure_worker(self):
        # Remember a freshly launched process until its PID file is written.
        # The supervisor holds a portable OS lock for its entire lifetime.
        if self.worker is not None and self.worker.poll() is None:
            return
        if lock_is_held(self.path.with_suffix('.lock')):
            return
        pid_path = self.path.with_suffix('.pid')
        if pid_path.exists():
            try:
                pid = int(pid_path.read_text(encoding='utf-8'))
                command = Path(f'/proc/{pid}/cmdline').read_bytes()
                if str(self.root/'colab/manager.py').encode() in command.split(b'\0'):
                    return
            except (ValueError, OSError): pass
        if time.monotonic() < self.retry_after:
            return
        self.retry_after = time.monotonic() + 30
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.worker = subprocess.Popen([self.python, '-u', str(self.root/'colab/manager.py')],
            cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True,
            **({'env': self.env} if self.env is not None else {}))
        relay_private_log(self.worker, self.path.parent/'manager.log', self.env or os.environ)

    def snapshot(self):
        try:
            data = json.loads(self.path.read_text(encoding='utf-8')) if self.path.exists() else {}
            intent = self.power.snapshot() if self.power is not None else {}
            confirmed_off = (intent.get('desired') == 'off' and data.get('phase') == 'off'
                             and bool(data.get('confirmed_at'))
                             and not data.get('endpoint') and not data.get('pending_allocation'))
            if confirmed_off:
                self.power.update(boot_at=0.0, confirmed_at=data.get('confirmed_at', 0.0))
                self.stop_worker()
                return data
            else:
                self.ensure_worker()
        except (OSError, ValueError):
            return {'phase': 'error', 'detail': 'Colab 管理器或状态暂不可用；GPU 状态尚未确认'}
        if data and time.time() - data.get('updated_at', 0) > 90:
            return {**data, 'phase':'error', 'detail':'Colab 管理连接暂不可达；GPU 状态尚未确认'}
        return data

    def request(self, action, reason='手动操作'):
        if action not in {'on', 'off'}: raise ValueError('unknown action')
        now = time.time()
        values = {'desired': action, 'colab_request_id':uuid.uuid4().hex,
                  'stop_reason':reason if action=='off' else '', 'confirmed_at':0.0}
        if action == 'on': values['boot_at'] = now
        self.power.update(**values)
        try:
            self.ensure_worker()
        except OSError:
            # The intent is durable, so a later poll can retry launching it.
            return {'ok': True, 'confirmed': False, 'msg': '开关机请求已保存；管理器启动失败，正在重试'}
        target_acc = ((self.env or os.environ).get('KOMA_COLAB_ACCELERATOR') or 'T4').strip().upper()
        return {'ok': True, 'confirmed': False, 'msg':
                f'正在申请并部署 Colab {target_acc}' if action == 'on' else '停止请求已保存，等待 Colab 确认 GPU 释放'}
