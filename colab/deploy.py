"""Deploy from the local machine into an already registered Colab CLI session."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--session', default='koma-colab')
parser.add_argument('--kaggle-config', type=Path)
parser.add_argument('--notebook-url', default='')
parser.add_argument('--verify', action='store_true', help='Generate and validate one image through each API protocol')
parser.add_argument('--access-file', type=Path, help='Private persistent runtime credentials for server management')
parser.add_argument('--tunnel', action='store_true', help='Create an authenticated HTTPS gateway tunnel')
parser.add_argument('--refresh-gateway', action='store_true')
args = parser.parse_args()
cli = shutil.which('colab')
cli = os.environ.get('KOMA_COLAB_CLI') or cli
if not cli:
    raise SystemExit('Install google-colab-cli and authenticate first')
dataset = os.environ.get('KOMA_COLAB_MODEL_DATASET') or 'huggingface'
model_source = 'huggingface' if dataset == 'huggingface' else 'kaggle'
PROFILE = (os.environ.get('KOMA_DEPLOY_PROFILE') or ('image-lite' if model_source == 'huggingface' else 'hybrid')).strip().lower()
llm_only = PROFILE == 'llm-only'
needs_kaggle = model_source == 'kaggle' and (PROFILE not in {'llm-only', 'video'} or bool(os.environ.get('KOMA_DEPLOY_MODELS')))
if needs_kaggle and (not args.kaggle_config or not args.kaggle_config.is_file()):
    raise SystemExit('Kaggle credential file does not exist')
env = dict(os.environ, PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
OUTPUT = Path(os.environ.get('KOMA_COLAB_OUTPUT_DIR', str(ROOT / 'output/colab')))
OUTPUT.mkdir(parents=True, exist_ok=True, mode=0o700)


def command(*arguments, code=None, capture=False):
    arguments = list(arguments)
    marker = None
    if arguments[0] == 'exec':
        if '-f' in arguments:
            index = arguments.index('-f')
            # Run the uploaded file so __file__ and project-relative imports
            # work inside the notebook kernel, including start_tunnel.py.
            script = Path(arguments[index + 1]).relative_to(ROOT).as_posix()
            code = 'import runpy\n_ = runpy.run_path(' + repr('/content/koma-studio/' + script) + ', run_name="__main__")'
            del arguments[index:index + 2]
        marker = 'KOMA_EXEC_OK_' + uuid.uuid4().hex
        # The CLI can return zero for remote Python errors. Require a marker
        # executed after the entire script instead of trusting its exit code.
        code = 'exec(compile(' + repr(code) + ', "<koma-deploy>", "exec"), {"__name__": "__main__"})\nprint(' + repr(marker) + ')'
    prefix = ['--auth', os.environ['KOMA_COLAB_AUTH']] if os.environ.get('KOMA_COLAB_AUTH') else []
    if os.environ.get('KOMA_COLAB_CLI_CONFIG'):
        prefix += ['--config', os.environ['KOMA_COLAB_CLI_CONFIG']]
    result = subprocess.run([cli, *prefix, *arguments], cwd=ROOT, input=code, text=True, encoding='utf-8',
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, check=True)
    if marker and marker not in result.stdout.splitlines():
        raise RuntimeError('Remote Colab execution failed:\n' + result.stdout)
    output = result.stdout.replace(marker + '\n', '') if marker else result.stdout
    if not capture:
        print(output, end='', flush=True)
    return output


subprocess.run([sys.executable, str(ROOT / 'colab/build_bundle.py')], cwd=ROOT, check=True)
command('upload', '-s', args.session, str(Path(os.environ.get('KOMA_COLAB_BUNDLE_PATH') or str(OUTPUT / 'koma-project.tar.gz'))), '/content/koma-project.tar.gz')
if needs_kaggle:
    command('upload', '-s', args.session, str(args.kaggle_config.resolve()), '/content/kaggle.json')
llm_config = os.environ.get('KOMA_COLAB_LLM_CONFIG', '')
if llm_only:
    if not llm_config or not Path(llm_config).is_file():
        raise SystemExit('llm-only deployment requires KOMA_COLAB_LLM_CONFIG')
    command('upload', '-s', args.session, str(Path(llm_config).resolve()), '/content/koma-llm-config.json')
if args.access_file:
    command('upload', '-s', args.session, str(args.access_file.resolve()), '/content/koma-access.json')
bootstrap = (ROOT / 'colab/bootstrap.py').read_text(encoding='utf-8')
remote_env = {
    'KOMA_COLAB_MODEL_DATASET': dataset,
    'KOMA_MODEL_SOURCE': model_source,
    'KOMA_DEPLOY_PROFILE': PROFILE,
    'KOMA_DEPLOY_MODELS': os.environ.get('KOMA_DEPLOY_MODELS', ''),
    'KOMA_DEPLOY_ASSETS': os.environ.get('KOMA_DEPLOY_ASSETS', ''),
    'KOMA_SKIP_COMFY_TEMPLATES': os.environ.get('KOMA_SKIP_COMFY_TEMPLATES', '1'),
    # Colab VMs run in overseas Google datacenters: never inherit domestic mirror env vars.
    'HF_ENDPOINT': '',
    'KOMA_GITHUB_PROXY': '',
}
command('exec', '-s', args.session, code='import os\nos.environ.update(' + repr(remote_env) + ')\n' + bootstrap)
for _ in range(180):
    output = command('exec', '-s', args.session, code="import pathlib; p = pathlib.Path('/content/koma-runtime/setup-state.json'); print(p.read_text() if p.exists() else '{}')", capture=True)
    state = next((json.loads(line) for line in output.splitlines() if line.startswith('{')), {})
    done_models = state.get('verified_models') or state.get('downloaded_models') or 0
    total_models = state.get('model_count', 0)
    extra = ''
    if state.get('downloaded_bytes') and state.get('model_bytes'):
        pct = min(100, int(100 * state['downloaded_bytes'] / max(1, state['model_bytes'])))
        extra = f" ({state.get('downloading_model', '')} {pct}%)"
    print('Setup:', state.get('status'), state.get('models'), done_models, '/', total_models, 'verified' + extra, flush=True)
    if state.get('status') == 'error':
        raise SystemExit(state.get('error'))
    if state.get('status') == 'ready':
        break
    time.sleep(10)
else:
    raise SystemExit('Setup timed out; inspect /content/koma-runtime/setup.log')
if args.refresh_gateway:
    command('exec', '-s', args.session, '--timeout', '1900', '-f', str(ROOT / 'colab/reload_gateway.py'))
service_env = {**remote_env, 'KOMA_COLAB_NOTEBOOK_URL': args.notebook_url,
               'KOMA_DUAL_PORT': os.environ.get('KOMA_DUAL_PORT', '0'),
               'KOMA_DEPLOY_PROFILE': PROFILE}
code = 'import os, runpy\nos.environ.update(' + repr(service_env) + ')\n_ = runpy.run_path("/content/koma-studio/colab/start_services.py",run_name="__main__")'
command('exec', '-s', args.session, '--timeout', '180', code=code)
command('download', '-s', args.session, '/content/koma-runtime/access.json', str(OUTPUT / 'access.json'))
if args.tunnel:
    command('exec', '-s', args.session, '--timeout', '180', '-f', str(ROOT / 'colab/start_tunnel.py'))
    command('download', '-s', args.session, '/content/koma-runtime/tunnel.json', str(OUTPUT / 'tunnel.json'))
if args.verify:
    command('exec', '-s', args.session, '--timeout', '1800', '-f', str(ROOT / 'colab/smoke_test.py'))
    for name in ['openai-smoke.png', 'novelai-smoke.png', 'browser-smoke.png', 'smoke-receipt.json']:
        command('download', '-s', args.session, '/content/koma-runtime/' + name, str(OUTPUT / name))
print('Open the notebook and run output.serve_kernel_port_as_iframe(8081, height=1000)')
