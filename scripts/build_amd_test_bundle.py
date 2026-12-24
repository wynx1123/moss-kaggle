"""Build an executable AMD Notebook ZIP for upload to a private Jupyter directory.

Run python koma-amd.zip on the AMD instance. Add --connect for remote access.
Use --llm-preset ID or --template-file ./model.template.json to deploy an LLM.
The separate measurement command requires extracting the ZIP first.
Pass --web-dist DIR to use a separate production Vite build without changing panel/.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
from pathlib import Path
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from colab.build_bundle import source_path


PLATFORMS = json.loads((ROOT / 'notebooks/platform_templates.json').read_text(encoding='utf-8'))['platforms']
DEFAULT_PRESET = next(p for p in PLATFORMS if p['id'] == 'amd:gpu')['default_options']['llmPreset']
LICENSE_FILES = (
    'LICENSE', 'docs/THIRD_PARTY_NOTICES.md',
    'third_party/prompts/n714/LICENSE', 'third_party/prompts/twri/LICENSE',
)

# A fixed subset of the Colab source inventory, never a directory scan. The
# checkout can also contain credentials, generated notebooks and user models.
FILES = (
    '__main__.py', *LICENSE_FILES,
    'requirements.txt', 'download_utils.py', 'gateway_jobs.py', 'koma_api.py',
    'koma_cleanup_guard.py', 'koma_power.py', 'koma_progress.py', 'koma_security.py',
    'llm_runtime.py', 'media_runtime.py', 'model_cache.py', 'notebook_channels.py',
    'video_support.py', 'workflow_forms.py', 'workflow_install.py', 'workflow_support.py',
    'colab/build_bundle.py', 'colab/deployment_profile.py', 'colab/model-manifest.json',
    'colab/model-manifest-huggingface.json', 'colab/process_utils.py',
    'colab/runtime_setup.py', 'colab/start_llm.py', 'colab/start_services.py', 'colab/start_tunnel.py',
    'notebooks/bootstrap.py', 'notebooks/channels.json', 'notebooks/llm_presets.py',
    'notebooks/llm_templates.json', 'notebooks/platform_templates.json',
    'panel/__init__.py', 'panel/amd_managed.py', 'panel/artist_library.py', 'panel/callback_tunnel.py',
    'panel/civitai.py', 'panel/civitai_archive.json', 'panel/cloud_gallery.py',
    'panel/colab_control.py', 'panel/colab_oauth.py', 'panel/engine_setup.py',
    'panel/gallery_library.py', 'panel/image_cache.py', 'panel/media_cache.py', 'panel/model_catalog.py',
    'panel/panel.py', 'panel/prompt_cache.py', 'panel/queue_store.py', 'panel/studio.py', 'panel/studio_nodes.py',
    'panel/video_constraints.py', 'panel/workflow_library.py',
    'panel/admin.html', 'panel/index.html', 'panel/login.html', 'panel/manifest.webmanifest',
    'panel/artist_library.js', 'panel/power_controls.js', 'panel/progress.js',
    'panel/prompt_catalog.json', 'panel/prompt_library.js', 'panel/runtime_switch.js',
    'panel/studio-app.css', 'panel/studio-app.js', 'panel/studio.css', 'panel/studio.js',
    'panel/wallpapers/anime.webp', 'panel/wallpapers/dusk.svg', 'panel/wallpapers/mist.svg',
    'panel/workflow_install.js', 'scripts/setup_server.py', 'scripts/verify_deployment.py',
    'scripts/benchmark_llm.py', 'scripts/measure_notebook.py', 'tests/test_measure_notebook.py',
    'workflows/marker_512_test.json', 'workflows/marker_512_amd.json', 'workflows/anime_8step_2x.json',
)
WEB_ASSETS = {'panel/studio-app.js': b'api/studio/loras', 'panel/studio-app.css': b'.civ-caption'}
COMMAND = ('python tests/test_measure_notebook.py -q && '
           'python scripts/measure_notebook.py --work ./private-run --minutes 90 --max-gib 40')


def build_bundle(output=None, *, root=ROOT, web_dist=None):
    root = Path(root).resolve()
    dist = Path(web_dist).resolve() if web_dist is not None else None
    sources = {}
    for name in FILES:
        base, relative = (dist, Path(name).name) if dist and name in WEB_ASSETS else (root, name)
        if name == '__main__.py':
            relative = 'scripts/amd_zip_main.py'
        path = base / relative
        if (source_path(base, relative) != relative or path.resolve() != path
                or path.stat().st_nlink != 1 or not path.stat().st_size):
            raise ValueError(f'必需文件缺失、为空或不是独立源码文件：{name}')
        sources[name] = path
    web_ready = all(marker in sources[name].read_bytes() for name, marker in WEB_ASSETS.items())
    if dist and not web_ready:
        raise ValueError('--web-dist 缺少 Civitai LoRA 前端，请使用最新生产构建')
    if output is None:
        descriptor, name = tempfile.mkstemp(prefix='koma-amd-', suffix='.zip')
        destination = Path(name)
        stream = os.fdopen(descriptor, 'wb')
    else:
        destination = Path(output).expanduser().absolute()
        if destination.suffix.lower() != '.zip':
            raise ValueError('请指定新的 .zip 文件')
        stream = destination.open('xb')
    try:
        with stream, zipfile.ZipFile(stream, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            for name in sorted(FILES):
                info = zipfile.ZipInfo(name)
                info.create_system = 3
                info.external_attr = 0o100600 << 16
                archive.writestr(info, sources[name].read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
        digest = hashlib.sha256(destination.read_bytes()).hexdigest()
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    launch = 'python ' + shlex.quote('./' + destination.name)
    unpacked = './koma-amd-' + digest[:12]
    return {'archive': str(destination), 'files': len(FILES), 'bytes': destination.stat().st_size,
            'sha256': digest, 'launch_command': launch,
            'llm_launch_command': f'{launch} --llm-preset {shlex.quote(DEFAULT_PRESET)} --connect',
            'llm_benchmark_command': f'python {unpacked}/scripts/benchmark_llm.py --work {unpacked}/koma-notebook-runtime',
            'command': COMMAND, 'civitai_web': web_ready}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, help='新 ZIP 路径，默认在系统临时目录生成，不覆盖旧文件')
    parser.add_argument('--web-dist', type=Path, help='独立 Vite 生产构建目录，仅使用 studio-app.js 和 studio-app.css')
    args = parser.parse_args(argv)
    try:
        result = build_bundle(args.output, web_dist=args.web_dist)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if not result['civitai_web']:
        print('当前面板前端缺少 Civitai LoRA，请用 --web-dist 指定新构建后再进行 LoRA 实测。', file=sys.stderr)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
