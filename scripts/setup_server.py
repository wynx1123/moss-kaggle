"""Interactive, local-only installation for the independent MOSS server mode."""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
import venv

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA = ROOT / 'server-data'
SLUG = re.compile(r'[A-Za-z0-9_-]+/[A-Za-z0-9_-]+')
PUBLIC_MODELS = 'huggingface'


class SetupError(ValueError):
    pass


def read_json(path):
    try:
        value = json.loads(Path(path).read_text(encoding='utf-8-sig'))
        if not isinstance(value, dict):
            raise ValueError()
        return value
    except (OSError, ValueError):
        raise SetupError('配置文件无法读取或不是有效 JSON 对象；原配置未覆盖') from None


def validate_text(value, label):
    if not isinstance(value, str) or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise SetupError(f'{label} 不能包含控制字符')
    return value


def private_directory(path):
    Path(path).mkdir(parents=True, exist_ok=True, mode=0o700)
    Path(path).chmod(0o700)


def write_json(path, values):
    path = Path(path)
    private_directory(path.parent)
    descriptor, name = tempfile.mkstemp(prefix='.' + path.name + '-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as output:
            json.dump(values, output, ensure_ascii=False, indent=2)
            output.flush()
            os.fsync(output.fileno())
        Path(name).chmod(0o600)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def credential_values(path, kind):
    values = read_json(path)
    required = ('username', 'key') if kind == 'kaggle' else ('client_id', 'client_secret', 'refresh_token')
    if kind == 'google' and values.get('type') != 'authorized_user':
        raise SetupError('Google 凭据必须是 authorized_user JSON，不能是服务账号或 OAuth 客户端配置')
    if any(not isinstance(values.get(key), str) or not values[key].strip() for key in required):
        raise SetupError(f'{kind} 凭据缺少必填字段；未打印或覆盖凭据')
    for key in required:
        validate_text(values[key], f'{kind} 凭据字段')
    # Drop short-lived tokens and unrelated account information.
    return {**({'type': 'authorized_user'} if kind == 'google' else {}), **{k: values[k] for k in required}}


def executables(directory, windows=None):
    windows = os.name == 'nt' if windows is None else windows
    directory = Path(directory)
    return (directory / ('Scripts/python.exe' if windows else 'bin/python'),
            directory / ('Scripts/colab.exe' if windows else 'bin/colab'))


def checked(command, cwd=None):
    # Package indexes, SDKs and subprocess exceptions can echo credentials.
    # Show the stage, never raw process output or the command arguments.
    result = subprocess.run([str(x) for x in command], cwd=cwd, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, env={**os.environ, 'PYTHONUTF8': '1'})
    if result.returncode:
        raise SetupError('安装或构建失败；请检查 Python、网络和包源配置后重试（未输出私有日志）')


def install_dependencies(directory, providers):
    if sys.version_info < ((3, 12) if 'colab' in providers else (3, 10)):
        raise SetupError('Colab 需要 Python 3.12+；Kaggle 服务器需要 Python 3.10+')
    python, _ = executables(directory)
    if not python.is_file():
        venv.EnvBuilder(with_pip=True).create(directory)
    print('正在安装独立虚拟环境依赖…', flush=True)
    checked([python, '-m', 'pip', 'install', '-r', ROOT / 'requirements.txt', 'kaggle>=1.6,<2',
             *(['google-colab-cli==0.8.0'] if 'colab' in providers else [])])


def public_url(value, required=False):
    value = validate_text(value.strip().rstrip('/'), '公网地址')
    if not value:
        if required:
            raise SetupError('Kaggle 自动开机需要可从 GPU 访问的服务器 HTTP(S) 公网地址')
        return ''
    parsed = urlsplit(value)
    try:
        parsed.port
    except ValueError:
        raise SetupError('公网地址端口无效') from None
    if (parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.path not in {'', '/'} or '\\' in value):
        raise SetupError('公网地址应为 https://你的域名 或 http://公网IP:端口，不带路径、查询或凭据')
    if required and parsed.hostname in {'localhost', '127.0.0.1', '::1'}:
        raise SetupError('Kaggle 不能访问服务器的本机回环地址，请填写公网地址')
    return value


def prepare_batch(root, directory, kernel, dataset, control_url, topic):
    """Build from current sources in isolation; never alter the checked-in notebook."""
    validate_text(kernel, 'Kernel')
    if not SLUG.fullmatch(kernel) or (dataset != PUBLIC_MODELS and not SLUG.fullmatch(dataset)):
        raise SetupError('Kernel 需采用 账户/名称 格式，模型来源可用 huggingface 或 账户/数据集名')
    with tempfile.TemporaryDirectory(prefix='koma-server-build-') as stage:
        stage = Path(stage)
        for name in ('build_batch.py', 'download_utils.py', 'koma_api.py', 'gateway_jobs.py', 'media_runtime.py', 'video_support.py', 'model_cache.py', 'llm_runtime.py', 'workflow_forms.py', 'koma_security.py', 'workflow_support.py',
                     'workflow_install.py', 'koma_cleanup_guard.py', 'koma_progress.py', 'koma_power.py', 'LICENSE'):
            shutil.copy2(root / name, stage / name)
        (stage / 'panel').mkdir()
        shutil.copy2(root / 'panel/video_constraints.py', stage / 'panel/video_constraints.py')
        (stage / 'colab').mkdir()
        shutil.copy2(root / 'colab/model-manifest-huggingface.json', stage / 'colab/model-manifest-huggingface.json')
        checked([sys.executable, stage / 'build_batch.py'], stage)
        notebook = read_json(stage / 'batch/koma_batch.ipynb')
        found = 0
        for cell in notebook['cells']:
            source = ''.join(cell.get('source', []))
            if source.startswith('# ===== 配置 =====') or '\n# ===== 配置 =====' in source:
                replacements = {'KERNEL_ID': kernel, 'NTFY_TOPIC': topic, 'DATASET_SLUG': dataset,
                                'DATASET_MOUNT': '' if dataset == PUBLIC_MODELS else dataset.split('/')[1]}
                for name, value in replacements.items():
                    source, count = re.subn(r'^' + name + r' = .+$', name + ' = ' + repr(value), source,
                                           count=1, flags=re.M)
                    if count != 1:
                        raise SetupError('Notebook 配置格式已改变，无法安全生成服务器版本')
                source, count = re.subn(r'^CONTROL_URL = .+$', 'CONTROL_URL = ' + repr(control_url),
                                       source, count=1, flags=re.M)
                if count != 1:
                    raise SetupError('Notebook 缺少控制台地址配置')
                cell['source'] = source.splitlines(keepends=True)
                found += 1
        if found != 1:
            raise SetupError('Notebook 缺少唯一的配置代码格')
        metadata = read_json(stage / 'batch/kernel-metadata.json')
        metadata.update(id=kernel, title=kernel.split('/')[1],
                        dataset_sources=[] if dataset == PUBLIC_MODELS else [dataset], is_private=True)
        write_json(directory / 'koma_batch.ipynb', notebook)
        write_json(directory / 'kernel-metadata.json', metadata)


def prepare_config(data_dir, providers, *, password=None, kaggle_file=None, google_file=None,
                   kernel=None, dataset=None, url=None, host=None, port=None, root=ROOT, build=True):
    data_dir, root = Path(data_dir).resolve(), Path(root).resolve()
    config_path = data_dir / 'server.json'
    old = read_json(config_path) if config_path.exists() else {}
    if old and old.get('version') != 1:
        raise SetupError('服务器配置版本无法识别，原文件未修改')
    providers = tuple(dict.fromkeys(providers))
    if not providers or set(providers) - {'kaggle', 'colab'}:
        raise SetupError('请至少选择 Kaggle 或 Colab')
    previous = old.get('providers', {})
    kaggle_target = data_dir / 'credentials/kaggle.json'
    google_target = data_dir / 'credentials/google-authorized-user.json'
    dataset = dataset or old.get('model_dataset') or PUBLIC_MODELS
    if dataset != PUBLIC_MODELS and not SLUG.fullmatch(dataset):
        raise SetupError('模型来源可用 huggingface 或 账户/数据集名')
    needs_kaggle = 'kaggle' in providers or dataset != PUBLIC_MODELS
    if needs_kaggle and not kaggle_file and not kaggle_target.is_file():
        raise SetupError('Kaggle 引擎或私有数据集需要 kaggle.json，单独使用 Colab 可选择 huggingface')
    kaggle = credential_values(kaggle_file or kaggle_target, 'kaggle') if needs_kaggle else None
    google = credential_values(google_file or google_target, 'google') if 'colab' in providers else None
    shared = dict(old.get('shared', {}))
    if password is not None:
        if not validate_text(password, '登录密码').strip():
            raise SetupError('登录密码不能为空')
        shared['KOMA_PANEL_PASSWORD'] = password
    if not shared.get('KOMA_PANEL_PASSWORD'):
        raise SetupError('请设置控制台登录密码')
    # Repeated setup preserves keys, sessions and every existing state file.
    for key in ('KOMA_SECRET', 'KOMA_API_KEY'):
        shared.setdefault(key, secrets.token_urlsafe(32))
    shared.update(ARTIST_LIBRARY_DB=str(data_dir / 'shared/artist-library.sqlite3'),
                  KOMA_GALLERY_DB=str(data_dir / 'shared/gallery.sqlite3'))
    shared['KOMA_PROVIDER_LINKS'] = json.dumps({p: '/koma/' if p == 'kaggle' else '/koma-colab/'
                                             for p in providers}, separators=(',', ':'))
    url = public_url(old.get('public_url', '') if url is None else url, 'kaggle' in providers)
    if 'kaggle' in providers:
        kernel = kernel or previous.get('kaggle', {}).get('env', {}).get('KOMA_KERNEL') or kaggle['username'] + '/koma-studio'
        if not SLUG.fullmatch(kernel):
            raise SetupError('Kernel 必须采用 账户/名称 格式')
    host = validate_text(host if host is not None else old.get('host', '127.0.0.1'), '监听地址')
    port = port if port is not None else old.get('port', 8765)
    if type(port) is not int or not 1 <= port <= 65535:
        raise SetupError('监听端口必须为 1–65535 的整数')
    python, colab = executables(data_dir / '.venv')
    entries = dict(previous)  # Disabled providers remain available on a later rerun.
    access_to_save = None
    for provider in providers:
        private = data_dir / provider
        env = dict(entries.get(provider, {}).get('env', {}))
        env.setdefault('KOMA_GATEWAY_KEY', secrets.token_urlsafe(32))
        env.update(KOMA_RUNTIME_PROVIDER=provider, KOMA_BASE_PATH='/koma' if provider == 'kaggle' else '/koma-colab',
                   KOMA_MODEL_DATASET=dataset,
                   KOMA_POWER_STATE_FILE=str(private / 'power.json'), KOMA_WORKFLOW_LIBRARY=str(private / 'library.json'),
                   KOMA_IMAGE_CACHE=str(private / 'images'), KAGGLE_CONFIG_DIR=str(kaggle_target.parent))
        if provider == 'kaggle':
            env.setdefault('KOMA_NTFY', 'koma-' + secrets.token_hex(16))
            env.update(KOMA_KERNEL=kernel, KOMA_BATCH_DIR=str(private / 'batch'))
        else:
            session = env.get('KOMA_COLAB_SESSION', 'koma-colab')
            access_path = private / 'access.json'
            access = read_json(access_path) if access_path.exists() else {}
            if access and any(not isinstance(access.get(key), str) or not access[key].strip()
                              for key in ('password', 'api_key', 'session_secret')):
                raise SetupError('已有 Colab access.json 无效；原配置未覆盖')
            if access:
                # Runtime gateway auth is access.api_key, NOT the public client key.
                if env.get('KOMA_GATEWAY_KEY') != access['api_key'] and entries.get(provider):
                    raise SetupError('Colab 网关密钥与 access.json 不一致；请先核对已有配置')
                env['KOMA_GATEWAY_KEY'] = access['api_key']
            else:
                access_to_save = (access_path, {'password': shared['KOMA_PANEL_PASSWORD'],
                                  'api_key': env['KOMA_GATEWAY_KEY'], 'session_secret': shared['KOMA_SECRET']})
            env.update(KOMA_KERNEL='colab:' + session, KOMA_COLAB_SESSION=session,
                       KOMA_COLAB_STATE=str(private / 'state.json'), KOMA_COLAB_PYTHON=str(python),
                       KOMA_COLAB_CLI=str(colab), KOMA_COLAB_AUTH='adc',
                       GOOGLE_APPLICATION_CREDENTIALS=str(google_target),
                       KOMA_COLAB_KAGGLE_CONFIG=str(kaggle_target), KOMA_COLAB_ACCESS_FILE=str(access_path),
                       KOMA_COLAB_CLI_CONFIG=str(private / 'sessions.json'),
                       KOMA_COLAB_MODEL_DATASET=dataset, KOMA_COLAB_OUTPUT_DIR=str(private / 'deployment'))
        entries[provider] = {**entries.get(provider, {}), 'env': env}
    config = {**old, 'version': 1, 'root': str(root), 'data_dir': str(data_dir), 'python': str(python),
              'enabled': list(providers), 'providers': entries, 'shared': shared, 'public_url': url,
              'model_dataset': dataset, 'host': host, 'port': port}
    # All validation completes before any persistent settings are changed.
    private_directory(data_dir)
    private_directory(data_dir / 'shared')
    for provider in providers:
        private_directory(data_dir / provider)
        private_directory(data_dir / provider / 'images')
    if build and 'kaggle' in providers:
        env = entries['kaggle']['env']
        prepare_batch(root, data_dir / 'kaggle/batch', kernel, dataset, url + '/koma', env['KOMA_NTFY'])
    if kaggle is not None:
        write_json(kaggle_target, kaggle)
    if google is not None:
        write_json(google_target, google)
    if access_to_save:
        write_json(*access_to_save)
    write_json(config_path, config)
    return config_path, config


def systemd_argument(value):
    value = validate_text(str(value), '服务路径')
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%').replace('$', '$$') + '"'


def systemd_unit(config_path, config):
    path = validate_text(str(Path(config['root']).resolve()), '项目路径').replace('\\', '\\\\').replace('%', '%%')
    command = ' '.join(systemd_argument(v) for v in (config['python'], Path(config['root']) / 'scripts/run_server.py',
                                                   '--config', Path(config_path).resolve(), '--in-venv'))
    return f'''[Unit]
Description=Koma Studio server
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory={path}
ExecStart={command}
Environment=PYTHONUTF8=1
Restart=on-failure
RestartSec=5
TimeoutStopSec=30
UMask=0077

[Install]
WantedBy=default.target
'''


def install_systemd(config_path, config):
    if not sys.platform.startswith('linux'):
        raise SetupError('systemd 仅适用于 Linux；其他系统使用前台启动命令')
    directory = Path.home() / '.config/systemd/user'
    directory.mkdir(parents=True, exist_ok=True)
    name = 'koma-studio-' + hashlib.sha256(str(Path(config_path).resolve()).encode()).hexdigest()[:8] + '.service'
    unit = directory / name
    unit.write_text(systemd_unit(config_path, config), encoding='utf-8')
    checked(['systemctl', '--user', 'daemon-reload'])
    checked(['systemctl', '--user', 'enable', '--now', name])
    return name


def ask(label, default=''):
    answer = input(label + (f' [{default}]' if default else '') + ': ').strip()
    return answer or default


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', type=Path, default=DEFAULT_DATA)
    parser.add_argument('--providers', choices=['kaggle', 'colab', 'both'])
    parser.add_argument('--kaggle-json', type=Path)
    parser.add_argument('--google-json', type=Path)
    parser.add_argument('--password-file', type=Path, help='Read password from a private file; never pass it in argv')
    parser.add_argument('--kernel')
    parser.add_argument('--model-dataset', help='huggingface (default for new installs) or Kaggle owner/dataset')
    parser.add_argument('--public-url')
    parser.add_argument('--host')
    parser.add_argument('--port', type=int)
    parser.add_argument('--no-install', action='store_true', help='Prepare config only, e.g. offline transfer')
    parser.add_argument('--systemd', action='store_true', help='Install and start a Linux current-user service')
    args = parser.parse_args(argv)
    try:
        previous_path = args.data_dir.resolve() / 'server.json'
        old = read_json(previous_path) if previous_path.exists() else {}
        interactive = args.providers is None
        choice = args.providers or ask('引擎 kaggle / colab / both', ','.join(old.get('enabled', [])) if len(old.get('enabled', [])) == 1 else 'both')
        providers = ['kaggle', 'colab'] if choice == 'both' else [choice]
        kaggle_file, google_file = args.kaggle_json, args.google_json
        model_source = args.model_dataset or old.get('model_dataset') or PUBLIC_MODELS
        if interactive and not kaggle_file and ('kaggle' in providers or model_source != PUBLIC_MODELS):
            default = args.data_dir.resolve() / 'credentials/kaggle.json'
            kaggle_file = Path(ask('Kaggle JSON 文件路径', str(default) if default.exists() else ''))
        if interactive and 'colab' in providers and not google_file:
            default = args.data_dir.resolve() / 'credentials/google-authorized-user.json'
            google_file = Path(ask('Google authorized_user JSON 文件路径', str(default) if default.exists() else ''))
        password = None
        if args.password_file:
            password = args.password_file.read_text(encoding='utf-8').rstrip('\r\n')
        elif interactive:
            password = getpass.getpass('控制台登录密码（已有配置时回车保留）: ')
            if not password and old:
                password = None
            elif getpass.getpass('再次输入密码: ') != password:
                raise SetupError('两次密码不一致')
        url = args.public_url
        if interactive and 'kaggle' in providers and url is None:
            url = ask('服务器公网地址，不带 /koma 路径', old.get('public_url', ''))
        kernel = args.kernel
        if interactive and 'kaggle' in providers and not kernel:
            values = credential_values(kaggle_file or args.data_dir / 'credentials/kaggle.json', 'kaggle')
            kernel = ask('自己的 Kaggle Kernel', old.get('providers', {}).get('kaggle', {}).get('env', {}).get('KOMA_KERNEL', values['username'] + '/koma-studio'))
        # Validate and generate entirely without network or GPU allocation first.
        path, config = prepare_config(args.data_dir, providers, password=password, kaggle_file=kaggle_file,
                                      google_file=google_file, kernel=kernel, dataset=args.model_dataset,
                                      url=url, host=args.host, port=args.port)
        if not args.no_install:
            install_dependencies(Path(config['python']).parents[1], providers)
        print('服务器配置已保存；没有申请、停止或生成 GPU 任务。')
        print('启动命令（从项目目录运行）：')
        if path == DEFAULT_DATA.resolve() / 'server.json':
            print('python scripts/run_server.py')
        else:
            import shlex
            print(subprocess.list2cmdline(['python', 'scripts/run_server.py', '--config', str(path)]) if os.name == 'nt'
                  else shlex.join(['python', 'scripts/run_server.py', '--config', str(path)]))
        print(f'本机入口：http://127.0.0.1:{config["port"]}' + ('/koma/' if providers[0] == 'kaggle' else '/koma-colab/'))
        systemd = args.systemd or (interactive and sys.platform.startswith('linux') and ask('安装当前用户 systemd 后台服务？y/n', 'n') == 'y')
        if systemd:
            print('已启用当前用户服务：' + install_systemd(path, config))
            print('如需退出登录后继续运行或开机启动，请管理员为当前用户启用 linger。')
    except (SetupError, OSError, EOFError, KeyboardInterrupt) as error:
        # Exception objects may contain a credential path or a subprocess payload.
        print(str(error) if isinstance(error, SetupError) else '设置未完成；请检查输入文件、权限和运行环境后重试。', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
