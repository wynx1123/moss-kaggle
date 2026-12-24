"""Isolated owned Colab supervisors for studio compute nodes."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time

from koma_power import PowerStore

if __package__:
    from .colab_control import ColabControl
    from .engine_setup import _write_private_json, ACCELERATORS, DEFAULT_MODEL_DATASET
    from .studio import StudioError
else:
    from colab_control import ColabControl
    from engine_setup import _write_private_json, ACCELERATORS, DEFAULT_MODEL_DATASET
    from studio import StudioError


class StudioNodes:
    def __init__(self, service):
        self.service, self.panel = service, service.panel
        self.controls = {}
        self.lock = threading.RLock()

    def directory(self, node):
        root = self.service.store.path.parent / 'studio-nodes'
        target = root / node['id']
        if target.is_symlink() or not target.resolve().is_relative_to(root.resolve()):
            raise StudioError(400, '节点数据路径无效')
        target.mkdir(parents=True, exist_ok=True)
        target.chmod(0o700)
        return target

    @staticmethod
    def interpreter():
        explicit = os.environ.get('KOMA_COLAB_PYTHON')
        if explicit and Path(explicit).is_file():
            return explicit
        if importlib.util.find_spec('colab_cli'):
            return sys.executable
        try:
            result = subprocess.run(['uv', 'tool', 'dir'], capture_output=True, text=True, timeout=10)
            if result.returncode == 0:
                python = Path(result.stdout.strip()) / 'google-colab-cli' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
                if python.is_file():
                    return str(python)
        except (OSError, subprocess.SubprocessError):
            pass
        raise StudioError(409, '请先安装 google-colab-cli 或配置 KOMA_COLAB_PYTHON')

    def account(self, account_id):
        setup = self.panel.ENGINE_SETUP
        with setup._lock:
            vault = setup._load_colab_vault_unlocked()
            account = next((entry for entry in vault['accounts'] if entry['id'] == account_id), None)
            if not account:
                raise StudioError(409, '节点绑定的 Colab 账号不存在，请重新选择账号')
            return dict(account['credentials'])

    def controller(self, node, *, create=False):
        if not node.get('managed') or node.get('provider') != 'colab':
            raise StudioError(400, '此节点未启用 Colab 生命周期管理')
        with self.lock:
            cached = self.controls.get(node['id'])
            if cached:
                return cached
            directory = self.directory(node)
            state = directory / 'state.json'
            power_path = directory / 'power.json'
            if not create and not power_path.exists():
                return None
            power = PowerStore(power_path, 'colab:koma-node-' + node['id'])
            cli = self.panel.ENGINE_SETUP.find_colab_cli()
            if not cli:
                raise StudioError(409, '请先安装 google-colab-cli')
            python = self.interpreter()
            credentials_path = directory / 'google-authorized-user.json'
            if create:
                # Account identity is snapshotted per node; changing the main
                # active account cannot retarget an already owned runtime.
                _write_private_json(credentials_path, self.account(node.get('account_id')))
                _write_private_json(directory / 'binding.json', {'account_id': node['account_id']})
            elif not credentials_path.is_file():
                raise StudioError(409, '节点账号快照缺失，保留所有权并等待恢复凭据')
            secret = self.service.store.private('nodes', node['id'])
            access_path = directory / 'access.json'
            if access_path.exists():
                try:
                    access = json.loads(access_path.read_text(encoding='utf-8'))
                    access_key = access['api_key']
                    if not isinstance(access_key, str) or not 16 <= len(access_key) <= 4096:
                        raise ValueError()
                except (OSError, ValueError, KeyError, TypeError):
                    raise StudioError(409, '节点访问凭据损坏，保留所有权并等待恢复凭据') from None
                # The deployed access file is the durable gateway authority.
                # Recover it after a companion-secret restore instead of
                # inventing a key that the existing runtime cannot accept.
                secret['api_key'] = access_key
            if not secret.get('api_key'):
                secret['api_key'] = secrets.token_urlsafe(32)
            with self.service.store.lock:
                private = self.service.store._secrets()
                private['nodes:' + node['id']] = secret
                self.service.store._save_secrets(private)
            if not access_path.exists():
                _write_private_json(access_path, {'password': secrets.token_urlsafe(24),
                    'api_key': secret['api_key'], 'session_secret': secrets.token_urlsafe(32)})
            dataset = (node.get('model_dataset') or self.panel.ENGINE_SETUP.load_state().get('model_dataset')
                       or os.environ.get('KOMA_MODEL_DATASET') or DEFAULT_MODEL_DATASET)
            public_models = dataset == DEFAULT_MODEL_DATASET
            deploy_profile = node.get('deploy_profile') or ('image-lite' if public_models else 'hybrid')
            needs_kaggle = not public_models and (deploy_profile not in ('llm-only', 'video') or bool(os.environ.get('KOMA_DEPLOY_MODELS')))
            kaggle = self.panel.ENGINE_SETUP.creds_dir / 'kaggle.json'
            if not kaggle.is_file():
                kaggle = Path(self.panel.CFG['kaggle_cfg']) / 'kaggle.json'
            if create and needs_kaggle and not kaggle.is_file():
                raise StudioError(409, '私有模型数据集需要 Kaggle 凭据，可切换为公开模型')
            if create and deploy_profile == 'llm-only' and not Path(os.environ.get('KOMA_COLAB_LLM_CONFIG', '')).is_file():
                raise StudioError(409, '纯 LLM 节点需要先设置 KOMA_COLAB_LLM_CONFIG')
            env = dict(os.environ)
            env.update(GOOGLE_APPLICATION_CREDENTIALS=str(credentials_path),
                KOMA_COLAB_STATE=str(state), KOMA_POWER_STATE_FILE=str(power_path),
                KOMA_COLAB_SESSION='koma-node-' + node['id'], KOMA_COLAB_CLI_CONFIG=str(directory / 'sessions.json'),
                KOMA_COLAB_OUTPUT_DIR=str(directory / 'deployment'), KOMA_COLAB_ACCESS_FILE=str(access_path),
                KOMA_COLAB_KAGGLE_CONFIG=str(kaggle) if needs_kaggle else '', KOMA_COLAB_CLI=cli, KOMA_COLAB_AUTH='adc',
                KOMA_GATEWAY_KEY=secret['api_key'], KOMA_COLAB_ACCELERATOR=node.get('accelerator', 'T4'),
                KOMA_COLAB_HIGH_RAM='1' if node.get('high_ram') else '0',
                KOMA_COLAB_AUTO_QUEUE='1' if node.get('auto_queue') else '0',
                KOMA_COLAB_MIN_VRAM_GB=str(node.get('min_vram_gb', 0)),
                KOMA_DUAL_PORT='1' if node.get('dual_port') else '0',
                KOMA_DEPLOY_PROFILE=deploy_profile,
                KOMA_DEPLOY_MODELS=os.environ.get('KOMA_DEPLOY_MODELS', ''),
                KOMA_DEPLOY_ASSETS=os.environ.get('KOMA_DEPLOY_ASSETS', ''),
                KOMA_COLAB_LLM_CONFIG=os.environ.get('KOMA_COLAB_LLM_CONFIG', ''),
                KOMA_COLAB_MODEL_DATASET=dataset)
            env['KOMA_COLAB_EXIT_WHEN_OFF'] = '1'
            control = ColabControl(state, python, Path(__file__).resolve().parents[1], power, env=env)
            self.controls[node['id']] = control
            return control

    def snapshot(self, node):
        control = self.controller(node)
        if control is None:
            return {'phase': 'off', 'confirmed': False, 'configured': True, 'managed': True, 'node_id': node['id']}
        raw = control.snapshot()
        intent = control.power.snapshot()
        phase = raw.get('phase', 'checking')
        if intent['desired'] == 'off' and (phase != 'off' or not raw.get('confirmed_at')):
            phase = 'stopping'
        elif intent['desired'] == 'on' and phase == 'off':
            phase = 'booting'
        output = {'node_id': node['id'], 'managed': True, 'phase': phase,
            'boot_at': intent.get('boot_at', 0),
            'desired': intent['desired'], 'confirmed': phase == 'off' and bool(raw.get('confirmed_at')),
            'confirmed_at': raw.get('confirmed_at', 0), 'detail': raw.get('detail', ''),
            'vram_gb': raw.get('gpu_vram_gb', node.get('vram_gb', 0)),
            'accelerator': raw.get('gpu_accelerator', node.get('accelerator', 'T4')),
            'queue_attempt': raw.get('queue_attempt', 0), 'next_retry_at': raw.get('next_retry_at', 0)}
        if phase == 'ready' and intent['desired'] == 'on' and raw.get('url'):
            output['url'] = raw['url']
        return output

    def power(self, node, action):
        if action not in ('on', 'off'):
            raise StudioError(400, '节点 power action 应为 on 或 off')
        if action == 'on' and self.service.budget_tripped:
            raise StudioError(409, 'CU 预算已达到上限，请调整预算后再继续')
        with self.lock:
            control = self.controller(node, create=action == 'on')
            if control is None:
                return {'ok': True, 'confirmed': False, 'phase': 'off', 'message': '此节点尚未创建过运行时'}
            # A repeated on while ownership/allocation is pending must not
            # generate another lifecycle request or allocation UUID.
            intent = control.power.snapshot()
            if action == 'on' and intent.get('desired') == 'on':
                return {'ok': True, 'confirmed': False, **self.snapshot(node)}
            result = control.request(action, '工作室节点手动开机' if action == 'on' else '工作室节点请求释放')
            return {**result, 'node_id': node['id'], 'phase': 'booting' if action == 'on' else 'stopping'}

    def check_change(self, node, replacement=None):
        if not node.get('managed'):
            return
        directory = self.directory(node)
        try:
            state = json.loads((directory / 'state.json').read_text()) if (directory / 'state.json').exists() else {}
            power = json.loads((directory / 'power.json').read_text()) if (directory / 'power.json').exists() else {}
        except (ValueError, OSError):
            raise StudioError(409, '节点所有权状态未确认，请先恢复管理状态') from None
        active = bool(state.get('endpoint') or state.get('pending_allocation') or power.get('desired') == 'on' or state.get('phase') in ('booting', 'deploying', 'ready', 'stopping'))
        if active and (replacement is None or any(key in replacement and replacement[key] != node.get(key)
                for key in ('account_id', 'provider', 'managed', 'accelerator', 'high_ram', 'api_key', 'model_dataset'))):
            raise StudioError(409, '节点仍拥有或正在申请 GPU，请先关机并等待官方确认释放后再改绑定或删除')
        if not active and node['id'] in self.controls:
            self.controls.pop(node['id']).stop_worker()

    def guard_account_delete(self, account_id):
        for node in self.service.store.listing('nodes'):
            if node.get('managed') and node.get('account_id') == account_id:
                self.check_change(node)

    def tick(self):
        for node in self.service.store.listing('nodes'):
            if not node.get('managed'):
                continue
            try:
                if node.get('runtime_phase') == 'off' and node['id'] not in self.controls:
                    directory = self.directory(node)
                    power_path = directory / 'power.json'
                    state_path = directory / 'state.json'
                    intent = json.loads(power_path.read_text(encoding='utf-8')) if power_path.exists() else {}
                    stopped = json.loads(state_path.read_text(encoding='utf-8')) if state_path.exists() else {}
                    if (not intent or intent.get('desired') == 'off' and stopped.get('phase') == 'off'
                            and stopped.get('confirmed_at') and not stopped.get('endpoint')
                            and not stopped.get('pending_allocation')):
                        continue
                state = self.snapshot(node)
                previous = node.get('runtime_phase')
                if previous != state.get('phase'):
                    self.service.store.put('nodes', node['id'], {**node, 'runtime_phase': state.get('phase')})
                if state.get('phase') == 'off' and state.get('confirmed'):
                    control = self.controls.pop(node['id'], None)
                    if control:
                        control.stop_worker()
                    continue
                if state.get('phase') == 'ready':
                    if previous != 'ready':
                        self.service.emit('gpu_ready', '工作室节点「' + node['name'] + '」已就绪')
                control = self.controls.get(node['id'])
                if control:
                    policy = control.power.snapshot()
                    boot_at = policy.get('boot_at', 0)
                    if policy.get('desired') == 'on' and boot_at and time.time() - boot_at >= policy['max_runtime_minutes'] * 60:
                        control.request('off', '工作室节点达到最长运行时间')
                    elif policy.get('desired') == 'on' and state.get('phase') in ('booting', 'deploying') and boot_at and time.time() - boot_at >= policy['startup_minutes'] * 60:
                        control.request('off', '工作室节点启动或排队超时')
                    elif state.get('phase') == 'ready' and policy.get('desired') == 'on' and policy.get('idle_minutes'):
                        import httpx
                        key = self.service.store.private('nodes', node['id']).get('api_key', '')
                        try:
                            with httpx.Client(timeout=5, follow_redirects=False) as client:
                                response = client.get(state['url'] + '/activity', headers={'Authorization': 'Bearer ' + key})
                            info = response.json() if response.status_code == 200 else {}
                            if (type(info.get('pending')) is int and info['pending'] == 0
                                    and type(info.get('idle_seconds')) in (int, float)
                                    and info['idle_seconds'] >= policy['idle_minutes'] * 60):
                                control.request('off', '工作室节点达到空闲期限')
                                self.service.emit('idle_shutdown', '工作室节点「' + node['name'] + '」达到空闲期限，已请求官方释放')
                        except (httpx.HTTPError, ValueError):
                            pass
            except (StudioError, OSError, ValueError):
                continue
