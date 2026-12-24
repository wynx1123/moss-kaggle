"""Supervise one owned Colab CLI session; never release another assignment."""
from __future__ import annotations
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
import traceback
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from colab.process_utils import exclusive_lock, terminate_tree, relay_private_log
ALLOCATION_HEARTBEAT_SECONDS = 10

ACCELERATOR_VRAM_GB: dict[str, float] = {
    'T4': 15.0,
    'V100': 16.0,
    'L4': 22.5,
    'G4': 24.0,
    'A100': 40.0,
    'H100': 80.0,
}


def _normalize_accelerator_name(raw) -> str:
    if raw is None:
        return ''
    val = getattr(raw, 'value', raw)
    return str(val or '').strip().upper()


def assigned_accelerator_vram_gb(assignment) -> tuple[str, float | None]:
    acc = _normalize_accelerator_name(getattr(assignment, 'accelerator', ''))
    if not acc:
        return '', None
    return acc, ACCELERATOR_VRAM_GB.get(acc)


def read(path):
    path = Path(path)
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}


class Supervisor:
    def __init__(self, client, store, state_path, power_path, session='koma-colab',
                 allocate=None, register=None, deploy=None, sleep=time.sleep, reconcile=None,
                 accelerator='T4', high_ram=False, auto_queue=False, min_vram_gb=0.0):
        self.client, self.store = client, store
        self.state_path, self.power_path = Path(state_path), Path(power_path)
        self.session, self.sleep = session, sleep
        self.allocate, self.register = allocate, register
        self.reconcile = reconcile
        self.deploy = deploy or self.deployment
        self.accelerator = _normalize_accelerator_name(accelerator) or 'T4'
        self.high_ram = bool(high_ram)
        self.auto_queue = bool(auto_queue)
        self.min_vram_gb = max(0.0, float(min_vram_gb or 0.0))

    def save(self, **values):
        data = {**read(self.state_path), **values, 'updated_at': time.time()}
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.state_path.with_suffix('.tmp')
        temp.write_text(json.dumps(data), encoding='utf-8')
        try:
            temp.chmod(0o600)
        except OSError:
            pass
        # Windows can momentarily raise PermissionError if a reader holds state.json open.
        for attempt in range(5):
            try:
                temp.replace(self.state_path)
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.02 * (attempt + 1))

    def owned_endpoint(self):
        state = read(self.state_path)
        # Recover only when no ownership record exists yet. Once the endpoint
        # key exists, its (possibly empty) value is authoritative. A replacement
        # CLI session must not cause an unrelated VM to be released.
        if 'endpoint' not in state:
            current = self.store.get(self.session)
            endpoint = current.endpoint if current else ''
            self.save(endpoint=endpoint)
            return endpoint
        return state.get('endpoint', '')

    def allocate_with_heartbeat(self, allocation_id):
        # Assignment can wait several minutes. Keep the persisted pending UUID
        # visible as booting without issuing a second allocation request.
        stopped = threading.Event()
        def heartbeat():
            while not stopped.wait(ALLOCATION_HEARTBEAT_SECONDS):
                self.save()
        worker = threading.Thread(target=heartbeat, daemon=True)
        worker.start()
        try:
            return self.allocate(allocation_id)
        finally:
            stopped.set()
            # The main thread writes ownership only after all heartbeat writes
            # finish; save() uses one temporary path and must stay serialized.
            worker.join()

    def confirmed_release(self, endpoint):
        """Record off only after the API confirms the owned endpoint absent."""
        assignments = self.client.list_assignments()
        if endpoint and any(a.endpoint == endpoint for a in assignments):
            self.client.unassign(endpoint)
        for attempt in range(20):
            if not any(a.endpoint == endpoint for a in self.client.list_assignments()):
                current = self.store.get(self.session)
                if endpoint and current and current.endpoint == endpoint:
                    self.store.remove(self.session)
                self.save(endpoint='', url='', phase='off', cleanup_required=False,
                          detail='Colab 已释放运行时，已确认 GPU 停止', confirmed_at=time.time())
                return
            if attempt < 19: self.sleep(2)
        raise RuntimeError('release not confirmed')

    def deployment(self):
        command = [sys.executable, str(ROOT/'colab/deploy.py'), '--session', self.session,
                   '--access-file', os.environ['KOMA_COLAB_ACCESS_FILE'],
                   '--tunnel', '--refresh-gateway']
        if os.environ.get('KOMA_COLAB_KAGGLE_CONFIG'):
            command += ['--kaggle-config', os.environ['KOMA_COLAB_KAGGLE_CONFIG']]
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   start_new_session=True)
        log_worker = relay_private_log(process, self.state_path.parent/'deploy.log', os.environ)
        now = time.monotonic()
        deadline = now + 1800
        heartbeat_at = now
        while process.poll() is None:
            cancel = read(self.power_path).get('desired') == 'off'
            if cancel or time.monotonic() > deadline:
                terminate_tree(process)
                log_worker.join(timeout=5)
                if cancel: return False
                raise RuntimeError('deployment timed out')
            now = time.monotonic()
            if now - heartbeat_at >= 10:
                self.save()
                heartbeat_at = now
            self.sleep(1)
        log_worker.join(timeout=5)
        if process.returncode: raise RuntimeError('deployment failed')
        tunnel = read(Path(os.environ.get('KOMA_COLAB_OUTPUT_DIR', str(ROOT/'output/colab')))/'tunnel.json')
        if not str(tunnel.get('url', '')).startswith('https://'):
            raise RuntimeError('missing HTTPS gateway')
        self.save(url=tunnel['url'], phase='ready',
                  detail='Colab 引擎就绪；服务器管理 GPU 开关机')
        return True

    def stop_owned(self, endpoint, cleanup=False):
        state = read(self.state_path)
        already_off = not endpoint and not state.get('pending_allocation') and state.get('phase') == 'off' and state.get('confirmed_at')
        if not already_off:
            self.save(phase='stopping', detail='正在请求 Colab 释放运行时', cleanup_required=cleanup)
        try:
            pending = read(self.state_path).get('pending_allocation')
            if pending:
                # POST may have allocated a VM even when its response was lost.
                # GET by the persisted notebook UUID only reconciles our request.
                if self.reconcile is None:
                    raise RuntimeError('allocation ownership not yet confirmed')
                assignment = self.reconcile(uuid.UUID(pending))
                endpoint = assignment.endpoint if assignment is not None else endpoint
                self.save(endpoint=endpoint, pending_allocation='')
            self.confirmed_release(endpoint)
        except Exception:
            # Keep ownership even after API/network errors, and retry next tick.
            self.save(phase='stopping', cleanup_required=cleanup,
                      detail='Colab 尚未确认 GPU 释放；正在继续核实')
            return False
        return True

    def tick(self):
        intent = read(self.power_path)
        desired, request_id = intent.get('desired', 'unknown'), intent.get('colab_request_id', '')
        endpoint = self.owned_endpoint()
        state = read(self.state_path)
        if state.get('cleanup_required'):
            if self.stop_owned(endpoint, cleanup=True) and desired != 'off':
                self.save(phase='error', detail='部署失败后的运行时已释放，点击开机可重试')
            return
        if desired == 'off':
            # Even an off state needs API confirmation, not a gateway exit.
            self.stop_owned(endpoint)
            return
        if desired != 'on':
            self.save(detail='等待明确的 Colab 开关机请求')
            return
        if state.get('pending_allocation'):
            try:
                if self.reconcile is None:
                    raise RuntimeError('allocation ownership not yet confirmed')
                recovered = self.reconcile(uuid.UUID(state['pending_allocation']))
                endpoint = recovered.endpoint if recovered is not None else endpoint
                self.save(endpoint=endpoint, pending_allocation='')
                state = read(self.state_path)
            except Exception:
                self.save(detail='正在核实此前的 Colab 分配请求；确认前不会重复申请 GPU')
                return
        try:
            assignment = next((a for a in self.client.list_assignments()
                               if a.endpoint == endpoint), None)
        except Exception:
            # Status failures never release or redeploy a ready user's GPU.
            self.save(detail='Colab 管理连接暂不可达；保留当前 GPU，正在重试查询')
            return
        if endpoint and assignment is None:
            current = self.store.get(self.session)
            if current and current.endpoint == endpoint: self.store.remove(self.session)
            self.save(endpoint='', url='', phase='error', failed_request=request_id,
                      detail='Colab 运行时已结束；点击开机可重新部署')
            return
        if state.get('phase') == 'error' and state.get('failed_request') == request_id:
            self.save()  # Allocation refusal needs an explicit new request.
            return
        if assignment is not None and state.get('phase') == 'ready' and state.get('url'):
            self.save(phase='ready', detail='Colab 引擎就绪；服务器管理 GPU 开关机')
            return
        if assignment is None and self.auto_queue and float(state.get('next_retry_at') or 0) > time.time():
            self.save()
            return
        allocated_fresh = False
        try:
            if assignment is None:
                target_desc = f'{self.accelerator}（High-RAM）' if self.high_ram else self.accelerator
                self.save(
                    phase='booting',
                    url='',
                    next_retry_at=0,
                    gpu_accelerator=self.accelerator,
                    gpu_vram_gb=ACCELERATOR_VRAM_GB.get(self.accelerator) or 0.0,
                    detail=f'正在申请 Colab {target_desc} 运行时',
                )
                allocation_id = uuid.uuid4()
                self.save(pending_allocation=str(allocation_id))
                assignment = self.allocate_with_heartbeat(allocation_id)
                allocated_fresh = True
                endpoint = assignment.endpoint
                actual_acc, actual_vram = assigned_accelerator_vram_gb(assignment)
                # Record ownership before VRAM guard or registration/deployment can fail.
                self.save(endpoint=endpoint, pending_allocation='', confirmed_at=0, phase='deploying',
                          gpu_accelerator=actual_acc or self.accelerator,
                          gpu_vram_gb=actual_vram, queue_attempt=0, next_retry_at=0)
                if self.min_vram_gb > 0 and actual_vram is not None and actual_vram < self.min_vram_gb:
                    released = self.stop_owned(endpoint, cleanup=True)
                    reason = f'Colab 降级分配了 {actual_acc}（约 {actual_vram:g} GB < 显存下限 {self.min_vram_gb:g} GB）'
                    if released and self.auto_queue and self._within_queue_budget(intent):
                        attempt = int(state.get('queue_attempt') or 0) + 1
                        delay = min(60, 20 + 10 * (attempt - 1))
                        self.save(phase='booting', queue_attempt=attempt, next_retry_at=time.time() + delay,
                                  detail=f'{reason}，已自动释放并继续排队抢卡（第 {attempt} 次，约 {delay}s 后重试）')
                    elif released:
                        self.save(phase='error', failed_request=request_id,
                                  detail=f'{reason}，已自动释放 GPU；可放宽显存下限或重试')
                    return
            if read(self.power_path).get('desired') == 'off':
                self.stop_owned(endpoint)
                return
            current = self.store.get(self.session)
            kernel_id = current.kernel_id if current and current.endpoint == endpoint else None
            self.register(assignment, kernel_id)
            self.save(phase='deploying', detail='正在部署 Colab 引擎和鉴权网关')
            if self.deploy() is False or read(self.power_path).get('desired') == 'off':
                self.stop_owned(endpoint)
        except Exception as exc:
            # Only allocation/registration/deployment failures trigger cleanup.
            # SDK exception text can contain tokens, so never publish raw text.
            exc_name = type(exc).__name__
            status_code = getattr(getattr(exc, 'response', None), 'status_code', None)
            print(f'Colab allocation/registration/deployment failed ({exc_name}, status={status_code}); details omitted to protect credentials', flush=True)
            has_ownership = bool(endpoint or read(self.state_path).get('pending_allocation'))
            released = True
            if has_ownership:
                released = self.stop_owned(endpoint, cleanup=True)
            target_desc = f'{self.accelerator}（High-RAM）' if self.high_ram else self.accelerator
            if not allocated_fresh and released and self.auto_queue and read(self.power_path).get('desired') == 'on' and self._within_queue_budget(intent):
                attempt = int(state.get('queue_attempt') or 0) + 1
                delay = min(60, 20 + 10 * (attempt - 1))
                self.save(phase='booting', queue_attempt=attempt, next_retry_at=time.time() + delay,
                          detail=f'Colab {target_desc} 暂无可用卡，自动排队抢卡中（第 {attempt} 次，约 {delay}s 后重试）')
                return
            if not allocated_fresh:
                if 'TooManyAssignments' in exc_name or status_code == 412:
                    detail = f'Colab 申请 {target_desc} 失败：账号已有运行中的 GPU 会话（达到上限），请先释放旧会话再试'
                elif self.accelerator != 'T4' or self.high_ram:
                    detail = f'Colab 拒绝分配 {target_desc}：免费账号（0 计算单元）通常仅支持 T4，或该机型当前无余量；请切回 T4 或确认账号有计算单元后重试'
                else:
                    detail = f'Colab 申请 {target_desc} 失败（可能暂时无卡或额度受限）；点击开机可重试'
                self.save(
                    phase='error',
                    failed_request=request_id,
                    gpu_accelerator='',
                    gpu_vram_gb=0.0,
                    detail=detail,
                )
                return
            self.save(phase='error', failed_request=request_id,
                      detail='Colab 部署失败，GPU 已释放；点击开机可重试' if has_ownership and released else 'Colab 部署失败，请查看服务器私有 deploy.log')

    def _within_queue_budget(self, intent: dict) -> bool:
        boot_at = float(intent.get('boot_at') or 0)
        startup_min = max(1, int(intent.get('startup_minutes') or 30))
        if not boot_at:
            return True
        return (time.time() - boot_at) < (startup_min * 60)


def _env_bool(name: str, default: bool = False) -> bool:
    raw = (os.environ.get(name) or '').strip().lower()
    if raw in ('1', 'true', 'yes', 'on'):
        return True
    if raw in ('0', 'false', 'no', 'off'):
        return False
    return default


def sdk_dependencies(session):
    from colab_cli.auth import AuthProvider, get_credentials
    from colab_cli.client import Accelerator, Assignment, Client, Prod, Variant, resolve_assign_shape
    from colab_cli.state import SessionState, StateStore
    client = Client(Prod(), get_credentials(provider=AuthProvider.ADC))
    store = StateStore(os.environ.get('KOMA_COLAB_CLI_CONFIG'))
    acc_name = _normalize_accelerator_name(os.environ.get('KOMA_COLAB_ACCELERATOR', 'T4')) or 'T4'
    try:
        accelerator = Accelerator(acc_name)
    except ValueError:
        accelerator = Accelerator.T4
    high_ram = _env_bool('KOMA_COLAB_HIGH_RAM', False)
    assign_shape = resolve_assign_shape(accelerator, high_mem=high_ram)
    machine_shape_label = 'HIGH_RAM' if (assign_shape is not None or acc_name == 'L4') else 'STANDARD'

    def register(assignment, kernel_id):
        info = assignment.runtime_proxy_info
        actual_acc = _normalize_accelerator_name(getattr(assignment, 'accelerator', None)) or accelerator.value
        store.add(SessionState(name=session, endpoint=assignment.endpoint, token=info.token,
                               url=info.url, token_expires_at=info.expires_at(), variant='GPU',
                               accelerator=actual_acc, machine_shape=machine_shape_label, kernel_id=kernel_id))

    def reconcile(allocation_id):
        result = client._get_assignment(allocation_id, variant=Variant.GPU, accelerator=accelerator, shape=assign_shape)
        return result if isinstance(result, Assignment) else None

    return (
        client,
        store,
        lambda allocation_id: client.assign(allocation_id, variant=Variant.GPU, accelerator=accelerator, shape=assign_shape),
        register,
        reconcile,
    )


def supervise():
    state_path = Path(os.environ['KOMA_COLAB_STATE'])
    power_path = Path(os.environ['KOMA_POWER_STATE_FILE'])
    session = os.environ.get('KOMA_COLAB_SESSION', 'koma-colab')
    state_path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_lock(state_path.with_suffix('.lock')) as acquired:
        if not acquired: return
        pid_path = state_path.with_suffix('.pid')
        pid_path.write_text(str(os.getpid()), encoding='utf-8')
        manager = None
        try:
            while True:
                try:
                    if manager is None:
                        client, store, allocate, register, reconcile = sdk_dependencies(session)
                        acc = _normalize_accelerator_name(os.environ.get('KOMA_COLAB_ACCELERATOR', 'T4')) or 'T4'
                        high_ram = _env_bool('KOMA_COLAB_HIGH_RAM', False)
                        auto_queue = _env_bool('KOMA_COLAB_AUTO_QUEUE', False)
                        try:
                            min_vram_gb = float(os.environ.get('KOMA_COLAB_MIN_VRAM_GB', '0') or 0)
                        except ValueError:
                            min_vram_gb = 0.0
                        manager = Supervisor(client, store, state_path, power_path, session,
                                             allocate=allocate, register=register, reconcile=reconcile,
                                             accelerator=acc, high_ram=high_ram,
                                             auto_queue=auto_queue, min_vram_gb=min_vram_gb)
                    manager.tick()
                    state = read(state_path)
                    if (_env_bool('KOMA_COLAB_EXIT_WHEN_OFF') and read(power_path).get('desired') == 'off'
                            and state.get('phase') == 'off' and state.get('confirmed_at')
                            and not state.get('endpoint') and not state.get('pending_allocation')):
                        break
                except Exception:
                    print('Colab credentials/state operation failed; private exception details omitted', flush=True)
                    # Keep one worker alive on auth/state errors rather than
                    # repeatedly launching workers or falsely claiming off.
                    if manager is None:
                        Supervisor(None, None, state_path, power_path, session).save(
                            phase='error', detail='Colab 管理凭据或状态不可用，请检查服务器私有配置')
                    else:
                        manager.save(detail='Colab 管理状态暂不可读；保留 GPU 所有权并重试')
                time.sleep(5)
        finally:
            if pid_path.exists() and pid_path.read_text(encoding='utf-8') == str(os.getpid()):
                pid_path.unlink()


if __name__ == '__main__':
    supervise()
