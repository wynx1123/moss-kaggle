"""Koma Studio AMD 启动包。默认部署生图，选择模型预设或 JSON 模板可独立部署大模型并自检。"""
import argparse
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import zipfile


BOOTSTRAP = 'notebooks/bootstrap.py'
RUNTIME = 'koma-notebook-runtime'


def _members(archive):
    names = set()
    for item in archive.infolist():
        name = item.filename
        parts = name.split('/')
        if (name != item.orig_filename or '\\' in name or ':' in name
                or any(not part or part.startswith('.') or part.endswith((' ', '.')) for part in parts)
                or parts[0].casefold() == RUNTIME or name.casefold() in names
                or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG)):
            raise ValueError('启动包包含非法路径、重复条目或特殊文件')
        names.add(name.casefold())
    if BOOTSTRAP not in archive.namelist():
        raise ValueError('启动包缺少 Notebook 启动器')
    return archive.infolist()


def _check_directory(path):
    if not path.is_dir() or path.resolve() != path:
        raise ValueError(f'工作目录不是独立目录，已保留原文件 {path}')
    if os.name == 'posix':
        info = path.stat()
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError(f'工作目录的所有者或私有权限不符 {path}')


def _verify(path, expected):
    if (not path.is_file() or path.resolve() != path or path.stat().st_nlink != 1
            or path.stat().st_size != len(expected) or path.read_bytes() != expected):
        raise ValueError(f'已有文件缺失或内容发生变化，未覆盖。请换到空目录执行 {path}')


def prepare(bundle):
    # Pin a workspace to one exact upload. A changed release must not replace a live service.
    with bundle.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        root = Path.cwd() / ('koma-amd-' + digest[:12])
        marker = root / '.koma-amd-sha256'
        with zipfile.ZipFile(stream) as archive:
            members = _members(archive)
            try:
                root.mkdir(mode=0o700)
            except FileExistsError:
                _check_directory(root)
                _verify(marker, digest.encode('ascii'))
                for item in members:
                    _verify(root / item.filename, archive.read(item))
            else:
                for item in members:
                    path = root / item.filename
                    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    with path.open('xb') as output:
                        output.write(archive.read(item))
                # Only complete extractions may be used by a second invocation.
                with marker.open('xb') as output:
                    output.write(digest.encode('ascii'))
    if os.path.lexists(root / RUNTIME):
        _check_directory(root / RUNTIME)
    return root


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
        epilog='示例：python koma-amd.zip --llm-preset qwen35-35b-a3b-uncensored-q5 --connect')
    model = parser.add_mutually_exclusive_group()
    model.add_argument('--llm-preset', metavar='ID', help='使用启动包内置的大模型预设')
    model.add_argument('--template-file', type=Path, metavar='FILE', help='使用外部大模型模板 JSON 文件')
    parser.add_argument('--llm-source', choices=('modelscope', 'hf-mirror', 'huggingface', 'url'),
                        help='覆盖大模型模板首选下载源')
    panel = parser.add_mutually_exclusive_group()
    panel.add_argument('--with-panel', action='store_true', default=True, help='启动实例内工作台（默认）')
    panel.add_argument('--no-panel', dest='with_panel', action='store_false', help='仅启动网关，跳过工作台')
    connection = parser.add_mutually_exclusive_group()
    connection.add_argument('--connect', action='store_true', help='开启公网网关隧道并显示含密钥的连接码，仅在私人终端使用')
    connection.add_argument('--tunnel', action='store_true', help='开启公网网关隧道，仅将连接信息保存到私有文件')
    parser.add_argument('--download-connections', type=int, default=128, choices=range(1, 129),
                        metavar='1..128', help='模型下载并发上限，默认 128')
    args = parser.parse_args()
    if args.llm_preset is not None and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}', args.llm_preset):
        parser.error('大模型预设 ID 无效')
    if args.llm_source and not (args.llm_preset or args.template_file):
        parser.error('--llm-source 需要 --llm-preset 或 --template-file')
    os.umask(0o077)
    try:
        if args.template_file:
            # Resolve before switching to the extracted checkout. Keep the original file external.
            args.template_file = args.template_file.expanduser().resolve()
            if args.template_file.suffix.lower() != '.json' or not args.template_file.is_file():
                parser.error('--template-file 需要已存在的 JSON 文件')
        root = prepare(Path(sys.argv[0]))
    except (ValueError, OSError, zipfile.BadZipFile) as exc:
        parser.error(str(exc))
    command = [sys.executable, '-u', BOOTSTRAP, '--provider', 'amd', '--instance-type', 'gpu']
    if args.with_panel:
        command.append('--with-panel')
    if args.llm_preset:
        command.extend(['--llm-preset', args.llm_preset])
    elif args.template_file:
        command.extend(['--template-file', str(args.template_file)])
    else:
        command.extend(['--builtin-models', '--model-source', 'huggingface'])
    if args.llm_source:
        command.extend(['--llm-source', args.llm_source])
    command.extend(['--download-connections', str(args.download_connections)])
    if not (args.llm_preset or args.template_file):
        command.append('--smoke-image')
    if args.connect:
        command.extend(['--tunnel', '--print-token'])
    elif args.tunnel:
        command.append('--tunnel')
    elif (root / RUNTIME / 'tunnel.json').exists():
        parser.error('此目录已有公网隧道记录，已保留原服务。请核对平台隧道状态，继续远程接入请使用 --connect 或 --tunnel')
    print(f'Koma Studio 工作目录 {root}', flush=True)
    return subprocess.run(command, cwd=root).returncode


if __name__ == '__main__':
    sys.exit(main())
