"""生成一份可直接上传至 AMD JupyterLab 的独立 LLM 启动笔记本。"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from notebooks.llm_presets import PRESETS
from scripts.build_amd_test_bundle import DEFAULT_PRESET, build_bundle

AMD_PRESETS = tuple(key for key, spec in PRESETS.items() if 'amd:gpu' in spec['platforms'])
ZIP_NAME = 'koma-amd-llm.zip'

# This cell runs on a fresh Jupyter kernel without a checkout or extra packages.
LAUNCHER = '''
import base64
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile


def deploy(encoded):
    if sys.version_info < (3, 11):
        raise RuntimeError('请选择 Python 3.11 或更高版本的 ROCm 内核')
    if PRESET not in AMD_PRESETS:
        raise ValueError('请选择内置 AMD 预设')
    data = base64.b64decode(encoded, validate=True)
    if hashlib.sha256(data).hexdigest() != ZIP_SHA256:
        raise ValueError('内嵌 ZIP 的 SHA256 校验失败，请重新上传原始笔记本')

    archive = Path.cwd() / ZIP_NAME
    if not os.path.lexists(archive):
        # Publish without replacing a concurrent upload. Some mounted filesystems
        # disable hard links, so fall back to an exclusive create at the target.
        tmp = tempfile.NamedTemporaryFile(dir=archive.parent, delete=False)
        try:
            with tmp:
                tmp.write(data)
            try:
                os.link(tmp.name, archive)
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
            if os.path.lexists(tmp.name):
                os.unlink(tmp.name)
    info = archive.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or archive.resolve() != archive
            or info.st_size != len(data) or archive.read_bytes() != data):
        raise FileExistsError(f'已保留同名文件或链接 {ZIP_NAME}，请在独立的私人目录中运行')

    # Jupyter saves cell output. Keep tunnel addresses and bootstrap logs private.
    command = [sys.executable, str(archive), '--llm-preset', PRESET,
               '--download-connections', '128', '--tunnel']
    with tempfile.NamedTemporaryFile(dir=archive.parent, prefix='koma-amd-', suffix='.log', delete=False) as log:
        print(f'正在部署 {PRESET}，可在当前目录查看私有日志 {Path(log.name).name}', flush=True)
        try:
            subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, check=True)
        except subprocess.CalledProcessError:
            print('部署未完成。详细信息已保留在此目录的私有日志中。确认实例未释放后，可重新运行此单元。')
            raise
    print(f'部署就绪。请私下下载 koma-amd-{ZIP_SHA256[:12]}/koma-notebook-runtime/node.json')


'''


def _document(payload: bytes, digest: str, preset: str) -> dict:
    connector = 'connect_amd_rp.cmd' if preset == 'qwen4-35b-a3b-rp-uncensored-q5' else 'connect_amd_llm.cmd'
    instructions = f'''# Koma Studio · AMD 云端对话

本次部署 **{preset}**。在已开机实例的私人目录中使用带 ROCm 的 Python 3.11+ 内核，确认平台允许公网调用，再点击 **Run All**。
启动器会校验内嵌 ZIP，以最多 128 路下载模型，完成推理自检并为认证网关生成临时公网连接。内嵌 ZIP 中的 `LICENSE` 和 `docs/THIRD_PARTY_NOTICES.md` 说明了项目与第三方资源的许可。

1. 部署就绪后，右键下载提示路径下的 `node.json`，拖到本机的 `scripts/{connector}`，或在「GPU 引擎 → AMD → 对话 → 接入已有网关」导入。
2. 在「创作台 → 对话 → 搜索换模型」搜索名称或粘贴 Hugging Face 链接。选择推荐版本，点击「下载并部署」，测试通过后可试聊和复制 API 地址。切换公开单文件 GGUF 文本模型无需修改笔记本。
3. **节点文件含密钥。** 请保密公网地址、运行目录和启动日志。分享笔记本时使用未运行的原始文件。
4. 断线后先检查原服务。仅在需要重新部署初始预设时，确认没有其他模型在运行后再重跑。若地址变化，请下载新的 `node.json` 并选择原节点重新接入。请留意计费和自动销毁期限。
'''
    encoded = base64.b64encode(payload).decode('ascii')
    chunks = ''.join(f'    b"{encoded[i:i + 4096]}"\n' for i in range(0, len(encoded), 4096))
    code = (f'PRESET = {preset!r}\nAMD_PRESETS = {AMD_PRESETS!r}\n'
            f'ZIP_NAME = {ZIP_NAME!r}\nZIP_SHA256 = {digest!r}\n'
            + LAUNCHER + 'BUNDLE = (\n' + chunks + ')\n\ndeploy(BUNDLE)\n')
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


def build_notebook(output, *, preset=DEFAULT_PRESET, web_dist=None):
    destination = Path(output).expanduser().absolute()
    if destination.suffix.lower() != '.ipynb':
        raise ValueError('请指定新的 .ipynb 文件')
    if os.path.lexists(destination):
        raise FileExistsError(f'输出已存在，未覆盖 {destination}')
    if preset not in AMD_PRESETS:
        raise ValueError('请选择内置 AMD 预设')
    with tempfile.TemporaryDirectory() as work:
        archive = Path(work) / ZIP_NAME
        report = build_bundle(archive, web_dist=web_dist)
        document = _document(archive.read_bytes(), report['sha256'], preset)
    data = (json.dumps(document, ensure_ascii=False, indent=1) + '\n').encode('utf-8')
    with destination.open('xb') as stream:
        stream.write(data)
    return {'notebook': str(destination), 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
            'bundle_sha256': report['sha256'], 'llm_preset': preset}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='新 .ipynb 路径，不覆盖已有文件')
    parser.add_argument('--llm-preset', choices=AMD_PRESETS, default=DEFAULT_PRESET,
                        help=f'选择内置 AMD 预设，默认 {DEFAULT_PRESET}')
    parser.add_argument('--web-dist', type=Path, help='可选的独立 Vite 生产构建目录')
    args = parser.parse_args(argv)
    try:
        result = build_notebook(args.output, preset=args.llm_preset, web_dist=args.web_dist)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
