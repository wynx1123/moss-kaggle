"""Build a shareable AMD MiniMax H3 FL2VA deployment package."""
from __future__ import annotations

import argparse
import ast
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from colab.build_bundle import source_path
from scripts.build_amd_test_bundle import build_bundle

NOTEBOOK = 'koma-amd-h3.ipynb'
ZIP_NAME = 'koma-amd-h3.zip'
SHARE = 'koma-amd-h3-share.zip'
WORKFLOW = 'workflows/minimax-h3-t2v.json'
MANIFEST = 'workflows/minimax-h3-t2v.manifest.json'
H3_RUNTIME = 'notebooks/amd_h3.py'
LAUNCHER = 'scripts/amd_h3_zip_main.py'
ZIP_CORE = 'scripts/amd_zip_main.py'
CONNECTORS = ('scripts/connect_amd_h3.cmd', 'scripts/connect_amd_llm.cmd', 'scripts/connect_amd_llm.py')

GUIDE = '''Koma Studio · AMD MiniMax H3 FL2VA 自托管模板

本包使用 Comfy-Org/MiniMax-H3 发布的 FL2VA INT8 ConvRot 和 FP32 音频 VAE。模板验证状态为 {status}，实测范围、权重摘要及版本详见 workflows/minimax-h3-t2v.manifest.json。请在使用、分享和查看成片时遵守权重及上游代码的许可条件。

1. 核对分享包的 SHA256，解压到本机私人目录。在 Linux 下可执行 sha256sum -c SHA256SUMS 核验文件。
2. 在已启动的 AMD 实例私人 JupyterLab 目录上传 koma-amd-h3.ipynb，选择带 ROCm 版 PyTorch 的 Python 3.11+ 内核。确认平台允许公网调用后点击 Run All。首次下载约 51.5 GB 权重，支持最多 128 路并发和断点续传。每次运行默认使用 GPU 生成 256×256、22 帧、24 fps、2 步的短片，解码检查画面和音轨，验证公网网关身份及访问限制。
3. 成功后私下下载 /workspace/koma-h3/node.json。本机需 Python 3.10+。Windows 可把 node.json 拖到 scripts/connect_amd_h3.cmd，缺少依赖时脚本会自动在独立虚拟环境安装。也可将文件保存为 output/amd-h3/private/node.json 后双击脚本。其他平台可在解压目录安装依赖 python -m pip install -r requirements.txt，再运行 python scripts/connect_amd_llm.py --h3 --node-file ./node.json。工作台默认监听本机 127.0.0.1:8767，登录文件在 output/amd-h3/private/studio/panel-access.json。打开“视频”页面，输入提示词生成视频。

内核需预装匹配的 torch、torchvision 和 torchaudio。首次部署请在没有同名 ZIP 的私人目录运行。升级时请使用新目录，保持 WORK 不变以复用权重。正在运行的服务会继续使用原版本。

在视频页可切换两组实测参数，或导入同名配置文件。快速预览使用 koma-minimax-h3-preview.video.json，默认画质使用 koma-minimax-h3.video.json。参数文件不含提示词、随机种子、节点地址或密钥。

部分云实例无法回连自己的公网地址。此时 node.json 中 public_verified 为 false，公网接入待本机验证。连接器会校验网关身份、匿名拒绝和授权访问，只有验证成功才启动本机工作台。

也可将 koma-amd-h3.zip 上传到实例私人目录后执行
python koma-amd-h3.zip --download-connections 128 --tunnel

可在首次部署时使用 --template-file ./koma-minimax-h3.video.json 或设置 Notebook 的 TEMPLATE_FILE，导入网页导出的 H3 文生视频参数。默认工作目录 /workspace/koma-h3 可用 --work 或 Notebook 的 WORK 更改。已存在不同的同名工作流时启动器会保留原文件。部署后可直接在网页导入参数，无需重新部署。仅在已经验证过实例且需要跳过生成时使用 --no-smoke。

分享时使用原始 koma-amd-h3-share.zip 或网页导出的视频参数 JSON。项目许可见 LICENSE，第三方资源声明见 docs/THIRD_PARTY_NOTICES.md。不要分享运行后的文件夹、含密钥的 node.json、连接码、实例地址、日志、模型权重或生成视频。

保留已启动实例和缓存，避免不必要的释放和重新排队。注意云平台费用及自动释放时限。
'''


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_bytes(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8')


def _share_zip(files: dict[str, bytes]) -> bytes:
    result = io.BytesIO()
    with zipfile.ZipFile(result, 'w') as archive:
        for name, data in sorted(files.items()):
            entry = zipfile.ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED)
    return result.getvalue()


def _read_files(root, names):
    result = {}
    for name in names:
        path = root / name
        if (source_path(root, name) != name or path.resolve() != path
                or path.stat().st_nlink != 1 or not path.stat().st_size):
            raise ValueError(f'必需 H3 文件缺失、为空或不是独立源码文件：{name}')
        result[name] = path.read_bytes()
    return result


def _read_h3_sources(root: Path) -> dict[str, bytes]:
    result = _read_files(root, (H3_RUNTIME, WORKFLOW, MANIFEST, ZIP_CORE))
    try:
        workflow = json.loads(result[WORKFLOW])
        manifest = json.loads(result[MANIFEST])
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError('H3 工作流或 manifest 不是有效 JSON') from exc
    if manifest.get('schema') != 'koma-video-template/v1' or manifest.get('id') != 'minimax-h3-t2v':
        raise ValueError('H3 manifest ID 或 schema 不受支持')
    if not isinstance(workflow, dict) or not workflow:
        raise ValueError('H3 工作流为空或格式无效')
    return result


def _entrypoint_bytes() -> bytes:
    return (f"from {LAUNCHER[:-3].replace('/', '.')} import main\n"
            "raise SystemExit(main())\n").encode('utf-8')


def _h3_launcher_bytes() -> bytes:
    return b'''"""Safely extract the pinned H3 package and launch its notebook runtime."""
import os
from pathlib import Path
import subprocess
import sys

from scripts.amd_zip_main import prepare


def _absolute_args(arguments):
    result = list(arguments)
    for index, value in enumerate(result):
        flag, equals, filename = value.partition('=')
        if flag not in ('--template-file', '--work'):
            continue
        if equals and filename:
            result[index] = flag + '=' + str(Path(filename).expanduser().resolve())
        elif not equals and index + 1 < len(result) and not result[index + 1].startswith('-'):
            result[index + 1] = str(Path(result[index + 1]).expanduser().resolve())
    return result


def main():
    os.umask(0o077)
    arguments = _absolute_args(sys.argv[1:])
    root = prepare(Path(sys.argv[0]).expanduser().resolve())
    script = root / 'notebooks' / 'amd_h3.py'
    command = [sys.executable, '-u', str(script), *arguments]
    return subprocess.run(command, cwd=root).returncode


if __name__ == '__main__':
    raise SystemExit(main())
'''


def build_h3_bundle(output=None, *, root=ROOT, web_dist=None):
    root = Path(root).resolve()
    if output is None:
        descriptor, name = tempfile.mkstemp(prefix='koma-amd-h3-', suffix='.zip')
        os.close(descriptor)
        destination = Path(name)
        destination.unlink()
    else:
        destination = Path(output).expanduser().absolute()
        if destination.suffix.lower() != '.zip':
            raise ValueError('请指定新的 .zip 文件')
    if os.path.lexists(destination):
        raise FileExistsError(f'输出已存在，未覆盖 {destination}')
    h3_sources = _read_h3_sources(root)
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory) / 'base.zip'
        build_bundle(base, root=root, web_dist=web_dist)
        with zipfile.ZipFile(base) as original:
            contents = {item.filename: original.read(item) for item in original.infolist()}
        contents['__main__.py'] = _entrypoint_bytes()
        for package in ('scripts', 'notebooks', 'colab'):
            contents[package + '/__init__.py'] = b'"""Koma AMD H3 launcher package."""\n'
        contents[LAUNCHER] = _h3_launcher_bytes()
        contents.update(h3_sources)
        stream = destination.open('xb')
        try:
            with stream, zipfile.ZipFile(stream, 'w') as archive:
                for name, data in sorted(contents.items()):
                    info = zipfile.ZipInfo(name)
                    info.create_system = 3
                    info.external_attr = 0o100600 << 16
                    archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
            digest = _sha(destination.read_bytes())
        except BaseException:
            destination.unlink(missing_ok=True)
            raise
    return {'archive': str(destination), 'files': len(contents), 'bytes': destination.stat().st_size,
            'sha256': digest,
            'launch_command': f'python {destination.name} --download-connections 128 --tunnel'}


def _video_config(defaults: dict) -> dict:
    settings = {'profile': 'minimax-h3', 'mode': 't2v'}
    for key in ('width', 'height', 'frames', 'fps', 'steps'):
        settings[key] = defaults[key]
    return {'format': 'koma-video-config', 'version': 1, 'settings': settings}


LAUNCHER_CELL = r'''
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile


def deploy(encoded):
    if sys.version_info < (3, 11):
        raise RuntimeError('请选择 Python 3.11 或更高版本的 ROCm 内核')
    data = base64.b64decode(encoded, validate=True)
    if hashlib.sha256(data).hexdigest() != ZIP_SHA256:
        raise ValueError('内嵌 ZIP 的 SHA256 校验失败，请重新上传原始笔记本')
    archive = Path.cwd() / ZIP_NAME
    if not os.path.lexists(archive):
        temporary = tempfile.NamedTemporaryFile(dir=archive.parent, delete=False)
        try:
            with temporary:
                temporary.write(data)
            try:
                os.link(temporary.name, archive)
            except FileExistsError:
                pass
            except OSError:
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
                try:
                    descriptor = os.open(archive, flags, 0o600)
                except FileExistsError:
                    pass
                else:
                    created = os.fstat(descriptor)
                    try:
                        with os.fdopen(descriptor, 'wb') as output:
                            output.write(data)
                    except BaseException:
                        try:
                            current = archive.lstat()
                            if (current.st_dev, current.st_ino) == (created.st_dev, created.st_ino):
                                archive.unlink()
                        except OSError:
                            pass
                        raise
        finally:
            if os.path.lexists(temporary.name):
                os.unlink(temporary.name)
    info = archive.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or archive.resolve() != archive
            or info.st_size != len(data) or archive.read_bytes() != data):
        raise FileExistsError(f'已保留同名文件或链接 {ZIP_NAME}，请在独立的私人目录中运行')

    work = Path(WORK).expanduser().resolve()
    command = [sys.executable, str(archive), '--download-connections', '128', '--tunnel', '--work', str(work)]
    if TEMPLATE_FILE:
        command.extend(['--template-file', str(Path(TEMPLATE_FILE).expanduser().resolve())])
    if PRINT_TOKEN:
        command.append('--print-token')
    with tempfile.NamedTemporaryFile(dir=archive.parent, prefix='koma-amd-h3-', suffix='.log', delete=False) as log:
        print(f'正在部署 MiniMax H3 FL2VA，可在当前目录查看私有日志 {Path(log.name).name}', flush=True)
        try:
            result = subprocess.run(command, stdout=subprocess.PIPE, stderr=log, check=True, text=True)
        except subprocess.CalledProcessError:
            print('部署未完成。详细信息已保留在此目录的私有日志中。确认实例未释放后，可重新运行此单元。')
            raise
    if PRINT_TOKEN:
        tokens = [line for line in result.stdout.splitlines() if re.fullmatch('koma-node://[a-zA-Z0-9_-]+', line)]
        if len(tokens) != 1:
            raise RuntimeError('部署完成，但没有收到连接码。请检查私有日志和节点文件。')
        print(tokens[0])
    state = work / 'h3-bootstrap.json'
    if state.is_file() and not json.loads(state.read_text(encoding='utf-8')).get('public_verified'):
        print('云端无法回连公网网关，待本机连接器验证实例身份和访问权限。')
    print('部署完成，请私下下载', work / 'node.json')


'''


def _document(payload: bytes, digest: str) -> dict:
    instructions = '''# Koma Studio · AMD MiniMax H3 FL2VA 视频部署

在已启动的 AMD 实例上进入新的私人 JupyterLab 目录，选择预装匹配的 torch、torchvision 和 torchaudio 的 Python 3.11+ ROCm 内核。确认平台支持该工作负载并允许公网访问，然后点击 Run All。内嵌 ZIP 经 SHA256 校验后将启动 H3 FL2VA INT8 ConvRot 自托管部署，模型文件最多 128 路下载。

首次下载约 51.5 GB 权重。每次运行都会使用 GPU 生成一段 256×256、22 帧、24 fps、2 步的自检视频，解码验证画面及音轨，并校验公网网关身份与访问限制。自检只确认流程可运行，画质取决于实际生成参数。

首次部署可设置 TEMPLATE_FILE 指向网页导出的 H3 文生视频参数 JSON。默认工作目录 WORK 为 /workspace/koma-h3，请重用原目录以保留缓存。默认 PRINT_TOKEN = False，需要在私人会话查看连接码时可显式改为 True。连接码、node.json、实例地址和运行日志都应保密。

部署完成后私下下载提示路径中的 node.json。在装有 Python 3.10+ 的本机解压分享包。Windows 可把 node.json 拖到 scripts/connect_amd_h3.cmd，缺少依赖时脚本会自动在独立虚拟环境安装。其他平台先运行 python -m pip install -r requirements.txt，再运行 python scripts/connect_amd_llm.py --h3 --node-file ./node.json。云端无法回连自己的公网地址时，公网接入待本机验证。连接器始终先核对实例身份、匿名拒绝和授权访问。登录本机 127.0.0.1:8767 的工作台，在“视频”页选择预设或导入参数，输入提示词即可生成。

分享时使用未经运行的原始 Notebook 或 share ZIP。内嵌 ZIP 附有 LICENSE 和 docs/THIRD_PARTY_NOTICES.md。不要分享节点密钥、运行日志或生成视频。请遵守所用权重及上游代码的许可条件。'''
    encoded = base64.b64encode(payload).decode('ascii')
    chunks = ''.join(f'    b"{encoded[i:i + 4096]}"\n' for i in range(0, len(encoded), 4096))
    code = (f'ZIP_NAME = {ZIP_NAME!r}\nZIP_SHA256 = {digest!r}\n'
            'WORK = "/workspace/koma-h3"\nTEMPLATE_FILE = None\nPRINT_TOKEN = False\n' + LAUNCHER_CELL +
            'BUNDLE = (\n' + chunks + ')\ndeploy(BUNDLE)\n')
    return {
        'nbformat': 4, 'nbformat_minor': 5,
        'metadata': {'kernelspec': {'name': 'python3', 'display_name': 'Python 3', 'language': 'python'}},
        'cells': [
            {'id': 'instructions', 'cell_type': 'markdown', 'metadata': {},
             'source': instructions.splitlines(keepends=True)},
            {'id': 'deploy', 'cell_type': 'code', 'metadata': {'jupyter': {'source_hidden': True}},
             'execution_count': None, 'outputs': [], 'source': code.splitlines(keepends=True)},
        ],
    }


def _verify_notebook(notebook: bytes, archive: bytes) -> None:
    cells = json.loads(notebook)['cells']
    source, = (''.join(cell['source']) for cell in cells if cell['cell_type'] == 'code')
    constants = {node.targets[0].id: node.value.value for node in ast.parse(source).body
                 if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                 and isinstance(node.value, ast.Constant)}
    if (constants.get('ZIP_SHA256') != _sha(archive)
            or base64.b64decode(constants.get('BUNDLE', b''), validate=True) != archive):
        raise ValueError('Notebook 中的 H3 启动包与独立 ZIP 不一致')


def build_notebook(output, *, root=ROOT, web_dist=None):
    destination = Path(output).expanduser().absolute()
    if destination.suffix.lower() != '.ipynb':
        raise ValueError('请指定新的 .ipynb 文件')
    if os.path.lexists(destination):
        raise FileExistsError(f'输出已存在，未覆盖 {destination}')
    with tempfile.TemporaryDirectory() as directory:
        bundle_path = Path(directory) / ZIP_NAME
        report = build_h3_bundle(bundle_path, root=root, web_dist=web_dist)
        payload = bundle_path.read_bytes()
    document = _document(payload, report['sha256'])
    data = (json.dumps(document, ensure_ascii=False, indent=1) + '\n').encode('utf-8')
    with destination.open('xb') as stream:
        stream.write(data)
    return {'notebook': str(destination), 'bytes': len(data), 'sha256': _sha(data), 'bundle_sha256': report['sha256']}


def build_release(output_dir, *, root=ROOT, web_dist=None):
    destination = Path(output_dir).expanduser().absolute()
    if os.path.lexists(destination):
        raise FileExistsError(f'请指定尚不存在的输出目录，已保留 {destination}')
    connectors = _read_files(Path(root).resolve(), CONNECTORS)
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        bundle_path = work / ZIP_NAME
        bundle_report = build_h3_bundle(bundle_path, root=root, web_dist=web_dist)
        payload = bundle_path.read_bytes()
        document = _document(payload, bundle_report['sha256'])
        notebook_data = (json.dumps(document, ensure_ascii=False, indent=1) + '\n').encode('utf-8')
        files = {ZIP_NAME: payload, NOTEBOOK: notebook_data}
        _verify_notebook(files[NOTEBOOK], files[ZIP_NAME])
        # The connector needs the same panel and assets as the deployed node.
        with zipfile.ZipFile(bundle_path) as package:
            for name in package.namelist():
                if name not in {'__main__.py', LAUNCHER, ZIP_CORE, H3_RUNTIME} and not name.startswith('tests/'):
                    files[name] = package.read(name)
    files.update(connectors)
    manifest = json.loads(files[MANIFEST])
    files['koma-minimax-h3.video.json'] = _json_bytes(_video_config(manifest['default_parameters']))
    preview = manifest['model_profiles']['int8_convrot_candidate']['runtime_check']['preview_render']
    files['koma-minimax-h3-preview.video.json'] = _json_bytes(_video_config(preview))
    files['README.txt'] = GUIDE.format(status=manifest['status']).encode('utf-8')
    files['SHA256SUMS'] = ''.join(f'{_sha(data)}  {name}\n' for name, data in sorted(files.items())).encode('ascii')
    files[SHARE] = _share_zip(files)
    destination.mkdir(parents=True, exist_ok=False)
    for name, data in files.items():
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open('xb') as stream:
            stream.write(data)
    return {'archive': str(destination / SHARE), 'sha256': _sha(files[SHARE]), 'bytes': len(files[SHARE]),
            'notebook_sha256': _sha(files[NOTEBOOK]), 'bundle_sha256': _sha(files[ZIP_NAME]),
            'video_config': str(destination / 'koma-minimax-h3.video.json'),
            'manifest_status': manifest.get('status')}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', '--output', type=Path, required=True, help='新的输出目录，拒绝覆盖')
    parser.add_argument('--web-dist', type=Path, help='可选的独立 Vite 生产构建目录')
    args = parser.parse_args(argv)
    try:
        result = build_release(args.output_dir, web_dist=args.web_dist)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
