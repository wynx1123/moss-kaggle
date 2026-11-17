"""Gateway failure signals and dependency maintenance through the panel guard."""
import asyncio
import time
from unittest.mock import Mock

import httpx
from fastapi.testclient import TestClient

from test_colab_panel import setup_managed
from test_regressions import KEY, services


def connect_activity(gateway, panel, monkeypatch):
    async def not_ready():
        return False
    async def missing_queue():
        return None
    monkeypatch.setattr(gateway, 'comfy_ready', not_ready)
    monkeypatch.setattr(gateway, 'comfy_queue_size', missing_queue)
    client = TestClient(gateway.app)
    monkeypatch.setattr(panel, 'health', lambda url: client.get('/health').json())
    def activity(url):
        result = client.get('/activity', headers={'authorization':'Bearer '+KEY})
        result.raise_for_status()
        return result.json()
    fetch = Mock(side_effect=activity)
    monkeypatch.setattr(panel, 'fetch_activity', fetch)
    monkeypatch.setattr(panel.WORKFLOW_LIBRARY, 'sync', lambda *_: None)
    return fetch


def test_failed_engine_cleanup_requests_colab_vm_release_before_startup_deadline(services, monkeypatch, tmp_path):
    gateway, panel = services
    control = setup_managed(panel, monkeypatch)
    panel.POWER.update(boot_at=time.time(), startup_minutes=20)
    monkeypatch.setenv('MOSS_STOP_FILE', str(tmp_path/'STOP'))
    real_client = httpx.AsyncClient
    def unavailable(request):
        raise httpx.ConnectError('ComfyUI died after OOM', request=request)
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: real_client(
        transport=httpx.MockTransport(unavailable), **kwargs))
    # Exercise the real cancellation fallback, not a fabricated activity flag.
    asyncio.run(gateway._cancel_comfy_prompt('owned-job'))
    assert not gateway.ACTIVITY.accepting and (tmp_path/'STOP').exists()
    fetch = connect_activity(gateway, panel, monkeypatch)
    panel.poll_colab()
    fetch.assert_called_once()
    control.request.assert_called_once_with('off', '实例已开始关机')
    assert panel.STATE['phase'] == 'stopping'


def test_dependency_restart_after_original_boot_deadline_keeps_vm_running(services, monkeypatch, tmp_path):
    gateway, panel = services
    import workflow_install as installer
    from workflow_support import inspect_workflow, normalize_workflow
    control = setup_managed(panel, monkeypatch)
    # The deployment was already complete. A long-lived VM later installs a
    # missing node; this is not another platform startup from the old boot_at.
    panel.POWER.update(boot_at=time.time()-1800, startup_minutes=20, max_runtime_minutes=240)
    fetch = connect_activity(gateway, panel, monkeypatch)
    bundle = normalize_workflow({'1': {'class_type':'easy cleanGpuUsed', 'inputs':{}}})
    reports = [inspect_workflow(bundle, {}), inspect_workflow(bundle, {'easy cleanGpuUsed':{'input':{}}})]
    async def report(value):
        return reports.pop(0)
    async def queue():
        return 0
    class Process:
        def poll(self):
            return None
    def restart(*args):
        assert gateway.ACTIVITY.snapshot()['pending'] == 1
        assert gateway.ACTIVITY.snapshot()['accepting'] is True
        panel.poll_colab()
        return Process()
    monkeypatch.setattr(installer, 'install_node', lambda *_: None)
    monkeypatch.setattr(installer, 'restart_comfy', restart)
    job = installer.DependencyJob(tmp_path, report, queue, asyncio.Lock(), gateway.ACTIVITY)
    asyncio.run(job.run(bundle, {}))
    assert job.state['state'] == 'ready'
    fetch.assert_called_once()
    control.request.assert_not_called()
    assert gateway.ACTIVITY.snapshot()['accepting'] is True


def test_unavailable_gateway_does_not_release_from_one_failed_probe(services, monkeypatch):
    gateway, panel = services
    control = setup_managed(panel, monkeypatch)
    panel.POWER.update(boot_at=time.time(), startup_minutes=20)
    monkeypatch.setattr(panel, 'health', lambda _: None)
    def unavailable(url):
        raise httpx.ConnectError('temporary tunnel outage')
    monkeypatch.setattr(panel, 'fetch_activity', unavailable)
    panel.poll_colab()
    control.request.assert_not_called()


def test_actual_initial_deployment_still_obeys_startup_deadline(services, monkeypatch):
    gateway, panel = services
    control = setup_managed(panel, monkeypatch, phase='deploying')
    panel.POWER.update(boot_at=time.time()-1800, startup_minutes=20, max_runtime_minutes=240)
    connect_activity(gateway, panel, monkeypatch)
    panel.poll_colab()
    control.request.assert_called_once_with('off', '启动 / 排队超时')


def test_previously_ready_degraded_runtime_still_obeys_maximum_runtime(services, monkeypatch):
    gateway, panel = services
    control = setup_managed(panel, monkeypatch)
    panel.POWER.update(boot_at=time.time()-15000, startup_minutes=20, max_runtime_minutes=240)
    connect_activity(gateway, panel, monkeypatch)
    panel.poll_colab()
    control.request.assert_called_once_with('off', '达到最长运行时间')
