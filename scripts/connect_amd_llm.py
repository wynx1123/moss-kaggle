"""Verify an existing AMD LLM or H3 gateway and start an isolated local Koma panel.

The panel listens on loopback only. It uses a dedicated work directory and does
not provision, stop, or otherwise change the AMD machine.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import sys

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from koma_security import verify_identity
from notebooks.llm_presets import panel_env_for, startup_lock
from scripts.verify_deployment import PUBLIC_TUNNEL, VerificationError, verify_public_llm

DEFAULT_WORK = ROOT / 'server-data' / 'amd-llm'
H3_WORK = ROOT / 'output' / 'amd-h3' / 'private' / 'studio'
H3_MODEL = 'MiniMax H3 FL2VA'
WORK_MARKER = '.koma-amd-llm-workspace.json'
MAX_NODE_BYTES = 64 * 1024
IDENTITY_TIMEOUT = 15
STARTUP_TIMEOUT = 30
_MODEL_RE = re.compile(r'[A-Za-z0-9_.:/-]{1,300}')
_ENV_CREDENTIALS = {'ARTIST_LIBRARY_DB', 'GOOGLE_APPLICATION_CREDENTIALS'}


class ConnectError(RuntimeError):
    """An actionable error with no gateway credential or response body."""


def _reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('重复 JSON 字段')
        result[key] = value
    return result


def _read_private_json(path: Path, *, max_bytes: int) -> dict:
    """Read a small, regular private JSON file without following a final symlink."""
    path = Path(path).expanduser()
    try:
        before = path.lstat()
        reparse = getattr(before, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)
        if stat.S_ISLNK(before.st_mode) or reparse or not stat.S_ISREG(before.st_mode):
            raise ConnectError('凭据文件必须是普通文件，且不能是符号链接')
        if before.st_size > max_bytes:
            raise ConnectError('凭据文件过大')
        if os.name == 'posix' and (before.st_uid != os.geteuid() or before.st_mode & 0o077):
            raise ConnectError('凭据文件权限过宽，请设置为仅当前用户可读写')
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, 'rb') as source:
            after = os.fstat(source.fileno())
            if (not stat.S_ISREG(after.st_mode) or after.st_dev != before.st_dev
                    or after.st_ino != before.st_ino or after.st_size > max_bytes):
                raise ConnectError('凭据文件在读取时发生变化')
            raw = source.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise ConnectError('凭据文件过大')
        value = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_reject_duplicate_keys)
    except (OSError, UnicodeError, ValueError, RecursionError):
        raise ConnectError('无法安全读取凭据 JSON 文件') from None
    if not isinstance(value, dict):
        raise ConnectError('凭据文件必须是 JSON 对象')
    return value


def load_node(path: Path, *, h3: bool = False) -> dict:
    """Validate the AMD bootstrap receipt before making any network request."""
    node = _read_private_json(Path(path), max_bytes=MAX_NODE_BYTES)
    if node.get('provider') != 'amd' or node.get('instance_type') != 'gpu':
        raise ConnectError('node.json 必须来自 AMD Radeon Cloud GPU 启动器')
    if node.get('managed') is not False:
        raise ConnectError('只支持已运行的独立 AMD 节点')
    capabilities = node.get('capabilities')
    required = 'video' if h3 else 'llm'
    if not isinstance(capabilities, list) or required not in capabilities:
        raise ConnectError(f'node.json 未声明 {required} 能力')

    url, key = node.get('url'), node.get('api_key')
    if not isinstance(url, str) or not PUBLIC_TUNNEL.fullmatch(url):
        raise ConnectError('AMD 网关地址必须是受支持的 HTTPS 公网隧道地址')
    if not isinstance(key, str) or not re.fullmatch(r'[!-~]{16,512}', key) or key in url:
        raise ConnectError('node.json 的网关密钥无效')
    instance_id = node.get('instance_id')
    if instance_id is not None and (not isinstance(instance_id, str) or not re.fullmatch(r'[a-f0-9]{32}', instance_id)):
        raise ConnectError('node.json 的实例标识无效')
    return {'url': url.rstrip('/'), 'api_key': key, 'instance_id': instance_id}


def _public_json(client, path, **kwargs):
    with client.stream('GET', path, **kwargs) as response:
        response.raise_for_status()
        raw = bytearray()
        for block in response.iter_bytes():
            raw.extend(block)
            if len(raw) > 2 * 1024 * 1024:
                raise ConnectError('AMD 网关响应过大')
    return json.loads(raw)


def _verify_h3(client, health, key, timeout):
    if (not isinstance(health, dict) or health.get('status') != 'ok' or health.get('comfy_ready') is not True
            or not isinstance(health.get('capabilities'), list) or 'video' not in health['capabilities']):
        raise ConnectError('AMD 网关身份有效，但视频服务尚未就绪')
    path = '/video/capabilities'
    with client.stream('GET', path) as response:
        if response.status_code not in (401, 403):
            raise ConnectError('视频网关未通过匿名访问限制检查')
    report = _public_json(client, path, headers={'Authorization': 'Bearer ' + key}, timeout=timeout)
    workflows = report.get('media_workflows') if isinstance(report, dict) else None
    if not isinstance(workflows, list) or not any(
            isinstance(item, dict) and item.get('ready') is True
            and isinstance(item.get('profiles'), list) and 'minimax-h3' in item['profiles']
            and isinstance(item.get('modes'), list) and 't2v' in item['modes'] for item in workflows):
        raise ConnectError('未检测到可用的 MiniMax H3 文生视频工作流')
    return {'model': H3_MODEL, 'verification': {'t2v': True}}


def verify_node(node: dict, *, timeout: float = 180, h3: bool = False) -> dict:
    """Prove gateway identity before sending any credentials."""
    url, key = node['url'], node['api_key']
    challenge = secrets.token_hex(16)
    try:
        with httpx.Client(base_url=url, trust_env=False, follow_redirects=False, timeout=IDENTITY_TIMEOUT) as client:
            proof = _public_json(client, '/identity', params={'challenge': challenge})
            if not verify_identity(proof, challenge, 'amd:gpu', key, node.get('instance_id')):
                raise ConnectError('网关身份与 AMD 实例密钥不匹配')
            health = _public_json(client, '/health')
            if h3:
                return _verify_h3(client, health, key, timeout)
    except (httpx.HTTPError, ValueError, RecursionError):
        raise ConnectError('无法连接 AMD 网关，请检查公网隧道和网络状态') from None

    model = health.get('loaded_llm') if isinstance(health, dict) else None
    if (not isinstance(health, dict) or health.get('status') != 'ok' or health.get('llm_ready') is not True
            or not isinstance(health.get('capabilities'), list) or 'llm' not in health['capabilities']
            or not isinstance(model, str) or not _MODEL_RE.fullmatch(model) or key in model):
        raise ConnectError('AMD 网关身份有效，但大模型尚未就绪')
    try:
        report = verify_public_llm(url, key, model, timeout=timeout)
    except VerificationError as exc:
        raise ConnectError(f'大模型鉴权或推理验收失败（{exc}）') from None
    return {'model': model, 'verification': report}


def prepare_work(path: Path) -> Path:
    """Create or reuse only a marked, private workspace owned by this connector."""
    requested = Path(path).expanduser().absolute()
    try:
        requested.mkdir(parents=True, exist_ok=True, mode=0o700)
        info = requested.lstat()
        reparse = getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)
        if not stat.S_ISDIR(info.st_mode) or reparse:
            raise ConnectError('工作路径必须是普通目录')
        if os.name == 'posix' and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
            raise ConnectError('工作目录权限过宽，请设置为仅当前用户可访问')
        work = requested.resolve(strict=True)
        marker = work / WORK_MARKER
        if marker.exists() or marker.is_symlink():
            state = _read_private_json(marker, max_bytes=1024)
            if state != {'version': 1, 'provider': 'amd', 'instance_type': 'gpu'}:
                raise ConnectError('工作目录标记无效，拒绝覆盖现有数据')
        else:
            if any(work.iterdir()):
                raise ConnectError('工作目录非空且不是本工具创建的，请指定一个空目录')
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
            descriptor = os.open(marker, flags, 0o600)
            with os.fdopen(descriptor, 'w', encoding='utf-8') as output:
                json.dump({'version': 1, 'provider': 'amd', 'instance_type': 'gpu'}, output)
        for path in (work / 'llm-bootstrap.lock', work / 'panel-data', work / '.panel-secret', work / 'panel-access.json'):
            if os.path.lexists(path) and path.resolve() != path:
                raise ConnectError('工作目录含外部链接，请检查后重试')
        access = work / 'panel-access.json'
        if access.exists():
            password = _read_private_json(access, max_bytes=4096).get('password')
            if not isinstance(password, str) or len(password) < 8:
                raise ConnectError('本地登录凭据损坏，已保留原文件')
    except OSError:
        raise ConnectError('无法创建安全的工作目录') from None
    return work


def panel_environment(node: dict, work: Path, *, source_env: dict[str, str] | None = None,
                      h3: bool = False) -> tuple[dict[str, str], str]:
    """Construct a local-only panel environment with no inherited cloud settings."""
    source = os.environ if source_env is None else source_env
    base_env = {
        key: value for key, value in source.items()
        if not key.upper().startswith(('KOMA_', 'COLAB_', 'KAGGLE_')) and key.upper() not in _ENV_CREDENTIALS
    }
    env, _ = panel_env_for(work, node['url'], node['api_key'], provider='amd', base_env=base_env,
                           disable_queue_worker=not h3)
    # Match the direct route already used to verify this node. Keep the user's
    # proxies for Hub searches and other hosts, including other AMD tunnels.
    host = httpx.URL(node['url']).host
    bypass = [part.strip() for name in ('NO_PROXY', 'no_proxy')
              for part in env.pop(name, '').split(',') if part.strip()]
    env['NO_PROXY'] = ','.join(dict.fromkeys([*bypass, host]))
    panel_data = work / 'panel-data'
    if h3:
        env['KOMA_VIDEO_MODEL'] = H3_MODEL
    env.update({
        'KOMA_KERNEL': 'amd:gpu',
        'KOMA_FORCE_PROVIDER': '1',
        'KOMA_API_KEY': '',  # Browser access uses the isolated login session only.
        'PYTHONUTF8': '1',
        'KAGGLE_CONFIG_DIR': str(panel_data / 'credentials'),
        'KOMA_BATCH_DIR': str(panel_data / 'batch'),
        'KOMA_ENGINE_SETUP_FILE': str(panel_data / 'engine-setup.json'),
        'KOMA_CLOUD_GALLERY_CONFIG': str(panel_data / 'cloud_gallery.json'),
        'KOMA_STUDIO_DB': str(panel_data / 'studio.sqlite3'),
    })
    return env, str(work / 'panel-access.json')


async def _wait_ready(server, task, url, password, model):
    # A bound socket and /healthz alone don't prove that this panel can see the LLM.
    async with httpx.AsyncClient(base_url=url, timeout=5, trust_env=False, follow_redirects=False) as client:
        while not server.started:
            if task.done():
                raise ConnectError('本地工作台启动失败')
            await asyncio.sleep(.1)
        login = await client.post('/login', data={'password': password})
        if login.status_code != 302 or 'koma_session' not in client.cookies:
            raise ConnectError('本地工作台登录自检失败')
        while not task.done():
            response = await client.get('/api/status')
            response.raise_for_status()
            state = response.json()
            if (state.get('runtime_provider') != 'amd' or state.get('runtime_managed') is not False
                    or state.get('kernel') != 'amd:gpu'):
                raise ConnectError('本地工作台运行模式不符')
            ready = (state.get('comfy_ready') is True if model == H3_MODEL else
                     state.get('llm_ready') is True and state.get('loaded_llm') == model)
            if state.get('phase') == 'ready' and ready:
                return
            await asyncio.sleep(.25)
        raise ConnectError('本地工作台意外退出')


async def _serve(listener, model, password, access_file):
    # Panel assets and project modules are rooted in the checked-out project,
    # independent of the directory from which this CLI was invoked.
    os.chdir(ROOT)
    import uvicorn

    port = listener.getsockname()[1]
    url = f'http://127.0.0.1:{port}'
    config = uvicorn.Config('panel.panel:app', host='127.0.0.1', port=port, log_level='warning',
                            access_log=False, proxy_headers=False)
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve(sockets=[listener]))
    try:
        try:
            await asyncio.wait_for(_wait_ready(server, task, url, password, model), STARTUP_TIMEOUT)
        except (asyncio.TimeoutError, httpx.HTTPError):
            raise ConnectError('本地工作台未能确认 AMD 模型就绪，请检查网络和实例状态') from None
        check = '文生视频工作流' if model == H3_MODEL else '推理结果'
        print(f'AMD 网关已验证身份、匿名访问限制和{check}，{model} 已接入。\n'
              f'在本机打开 {url}，登录凭据保存在 {access_file}。\n'
              '按 Ctrl+C 停止本地工作台，AMD 机器继续运行。', flush=True)
        await task
    finally:
        server.should_exit = True
        await task


def _run(args) -> int:
    node = load_node(args.node_file, h3=args.h3)
    if 'panel.panel' in sys.modules:
        raise ConnectError('请在独立的 Python 进程中运行接入脚本')
    with socket.socket() as listener:
        try:
            listener.bind(('127.0.0.1', args.port))
        except OSError:
            raise ConnectError(f'无法绑定本地端口 {args.port}，请指定其他端口') from None
        work = prepare_work(args.work)
        with startup_lock(work):
            verified = verify_node(node, timeout=args.timeout, h3=args.h3)
            env, access_file = panel_environment(node, work, h3=args.h3)
            # panel.panel reads its configuration and starts a poller on import.
            # Serve it in this foreground process, so closing it leaves no worker behind.
            inherited = os.environ.copy()
            try:
                os.environ.clear()
                os.environ.update(env)
                asyncio.run(_serve(listener, verified['model'], env['KOMA_PANEL_PASSWORD'], access_file))
            finally:
                os.environ.clear()
                os.environ.update(inherited)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--node-file', type=Path, required=True, help='AMD 启动器生成的私有 node.json')
    parser.add_argument('--h3', action='store_true', help='接入 MiniMax H3 文生视频节点并启动队列')
    parser.add_argument('--port', type=int, help='本机回环端口，大模型默认 8766，H3 默认 8767')
    parser.add_argument('--work', type=Path, help='独立工作目录')
    parser.add_argument('--timeout', type=float, default=180, help='模型鉴权推理验收总超时秒数')
    args = parser.parse_args(argv)
    if args.port is None:
        args.port = 8767 if args.h3 else 8766
    if args.work is None:
        args.work = H3_WORK if args.h3 else DEFAULT_WORK
    if not 1 <= args.port <= 65535:
        parser.error('--port 必须在 1..65535 范围内')
    if not 0 < args.timeout < float('inf'):
        parser.error('--timeout 必须是正的有限秒数')
    try:
        return _run(args)
    except KeyboardInterrupt:
        return 0
    except ConnectError as exc:
        print(f'AMD 本地接入失败，{exc}', file=sys.stderr)
    except (OSError, RuntimeError):
        print('无法启动本地工作台，请检查目录权限和其他正在运行的接入进程。', file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
