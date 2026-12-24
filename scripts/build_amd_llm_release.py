"""构建可分享的 AMD 对话笔记本、启动包、模型模板和校验清单。"""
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
from notebooks.llm_presets import export_template
from scripts.build_amd_llm_notebook import AMD_PRESETS, DEFAULT_PRESET, ZIP_NAME, build_notebook
from scripts.build_amd_test_bundle import LICENSE_FILES, build_bundle

NOTEBOOK = 'koma-amd-llm.ipynb'
SHARE = 'koma-amd-share.zip'
TEMPLATES = {
    'koma-default.template.json': DEFAULT_PRESET,
    'koma-rp-q5.template.json': 'qwen4-35b-a3b-rp-uncensored-q5',
    'koma-vision.template.json': 'qwen3.5-4b-vision-q4',
}
GUIDE = f'''Koma Studio · AMD 对话快速上手

1. 从可信来源核对分享包的 SHA256。解压后可在 Linux 终端执行 sha256sum -c SHA256SUMS 校验文件。
2. 在已开机的 AMD 实例上，将 {NOTEBOOK} 上传到 JupyterLab 私人目录，选择带 ROCm 版 PyTorch 的 Python 3.11+ 内核。确认平台允许公网调用后点击 Run All。
3. 默认部署 {DEFAULT_PRESET}，建议使用 48 GiB 显存。模型在实例上以最多 128 路下载。就绪后私下下载提示路径中的 node.json，在工作台「GPU 引擎 → AMD → 对话 → 接入已有网关」导入。
4. 断线时保留机器和缓存，回到原目录重跑笔记本。若地址变化，下载新节点文件并重新接入原节点。注意平台计费和自动销毁期限。

也可将启动 ZIP 和一份模板上传到同一私人目录，在该目录的终端运行
python {ZIP_NAME} --template-file ./koma-default.template.json --download-connections 128 --tunnel

在「创作台 → 对话 → 搜索换模型」选择公开的单文件 GGUF 文本模型。下载校验完成后工作台会自动切换并测试回答。改用模板启动前请确认没有任务并停止原 LLM。Qwen4 RP 可用 koma-rp-q5.template.json，4B 视觉模型可用 koma-vision.template.json。一次导入三份配置请在「部署模板库」选择 koma-amd-templates.json。
项目许可见 LICENSE，第三方资源声明见 docs/THIRD_PARTY_NOTICES.md。模型权重按需下载，使用前请核对上游许可。
分享时使用原始分享包。节点文件含密钥，公网地址、凭据、日志和运行目录请保密。
'''


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _verify_notebook(notebook: bytes, archive: bytes) -> None:
    # Read the generated literals without executing any notebook code.
    cells = json.loads(notebook)['cells']
    source, = (''.join(cell['source']) for cell in cells if cell['cell_type'] == 'code')
    constants = {node.targets[0].id: node.value.value for node in ast.parse(source).body
                 if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                 and isinstance(node.value, ast.Constant)}
    if (constants.get('ZIP_SHA256') != _sha(archive)
            or base64.b64decode(constants.get('BUNDLE', b''), validate=True) != archive):
        raise ValueError('笔记本内嵌 ZIP 与独立启动包不一致，请确认源码稳定后重试')


def _share_zip(files: dict[str, bytes]) -> bytes:
    result = io.BytesIO()
    with zipfile.ZipFile(result, 'w') as archive:
        for name, data in sorted(files.items()):
            entry = zipfile.ZipInfo(name)  # Fixed timestamp and platform for repeatable builds.
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED)
    return result.getvalue()


def build_release(output_dir, *, web_dist=None):
    destination = Path(output_dir).expanduser().absolute()
    if os.path.lexists(destination):
        raise FileExistsError(f'请指定尚不存在的输出目录，已保留 {destination}')

    # Only explicitly named products enter the release. Never scan the workspace.
    with tempfile.TemporaryDirectory() as temporary:
        work = Path(temporary)
        build_bundle(work / ZIP_NAME, web_dist=web_dist)
        build_notebook(work / NOTEBOOK, web_dist=web_dist)
        files = {name: (work / name).read_bytes() for name in (ZIP_NAME, NOTEBOOK)}
        _verify_notebook(files[NOTEBOOK], files[ZIP_NAME])
        with zipfile.ZipFile(work / ZIP_NAME) as runtime:
            files.update({name: runtime.read(name) for name in LICENSE_FILES})
        templates = {}
        for name, model_id in TEMPLATES.items():
            if model_id not in AMD_PRESETS:
                raise ValueError(f'分享模板 {name} 缺少内置 AMD 预设 {model_id}')
            template = json.loads(export_template(model_id, work / name).read_bytes())
            templates[model_id] = template
            files[name] = _json_bytes(template)
    files['koma-amd-templates.json'] = _json_bytes({'templates': templates})
    files['README.txt'] = GUIDE.encode('utf-8')
    files['SHA256SUMS'] = ''.join(f'{_sha(data)}  {name}\n' for name, data in sorted(files.items())).encode('ascii')
    files[SHARE] = _share_zip(files)

    destination.mkdir(parents=True, exist_ok=False)
    for name, data in files.items():
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open('xb') as stream:
            stream.write(data)
    return {'archive': str(destination / SHARE), 'sha256': _sha(files[SHARE]), 'bytes': len(files[SHARE]),
            'notebook_sha256': _sha(files[NOTEBOOK]), 'bundle_sha256': _sha(files[ZIP_NAME])}


def _json_bytes(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8')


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
