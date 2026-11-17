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
parser.add_argument('--session', default='moss-colab')
parser.add_argument('--kaggle-config', type=Path, required=True)
parser.add_argument('--notebook-url', default='')
parser.add_argument('--verify', action='store_true', help='Generate and validate one image through each API protocol')
args = parser.parse_args()
cli = shutil.which('colab')
if not cli:
    raise SystemExit('Install google-colab-cli and authenticate first')
if not args.kaggle_config.is_file():
    raise SystemExit('Kaggle credential file does not exist')
env = dict(os.environ, PYTHONUTF8='1', PYTHONIOENCODING='utf-8')


def command(*arguments, code=None, capture=False):
    arguments = list(arguments)
    marker = None
    if arguments[0] == 'exec':
        if '-f' in arguments:
            index = arguments.index('-f')
            code = Path(arguments[index + 1]).read_text(encoding='utf-8')
            del arguments[index:index + 2]
        marker = 'MOSS_EXEC_OK_' + uuid.uuid4().hex
        # The CLI can return zero for remote Python errors. Require a marker
        # executed after the entire script instead of trusting its exit code.
        code = 'exec(compile(' + repr(code) + ', "<moss-deploy>", "exec"), {"__name__": "__main__"})\nprint(' + repr(marker) + ')'
    result = subprocess.run([cli, *arguments], cwd=ROOT, input=code, text=True, encoding='utf-8',
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, check=True)
    if marker and marker not in result.stdout.splitlines():
        raise RuntimeError('Remote Colab execution failed:\n' + result.stdout)
    output = result.stdout.replace(marker + '\n', '') if marker else result.stdout
    if not capture:
        print(output, end='', flush=True)
    return output


subprocess.run([sys.executable, str(ROOT / 'colab/build_bundle.py')], cwd=ROOT, check=True)
command('upload', '-s', args.session, str(ROOT / 'output/colab/moss-project.tar.gz'), '/content/moss-project.tar.gz')
command('upload', '-s', args.session, str(args.kaggle_config.resolve()), '/content/kaggle.json')
command('exec', '-s', args.session, '-f', str(ROOT / 'colab/bootstrap.py'))
for _ in range(180):
    output = command('exec', '-s', args.session, code="import pathlib; print(pathlib.Path('/content/moss-runtime/setup-state.json').read_text())", capture=True)
    state = next((json.loads(line) for line in output.splitlines() if line.startswith('{')), {})
    print('Setup:', state.get('status'), state.get('models'), state.get('verified_models', 0), '/9 verified', flush=True)
    if state.get('status') == 'error':
        raise SystemExit(state.get('error'))
    if state.get('status') == 'ready':
        break
    time.sleep(10)
else:
    raise SystemExit('Setup timed out; inspect /content/moss-runtime/setup.log')
code = 'import os, runpy\nos.environ["MOSS_COLAB_NOTEBOOK_URL"] = ' + repr(args.notebook_url) + '\nrunpy.run_path("/content/moss-kaggle/colab/start_services.py",run_name="__main__")'
command('exec', '-s', args.session, '--timeout', '180', code=code)
command('download', '-s', args.session, '/content/moss-runtime/access.json', str(ROOT / 'output/colab/access.json'))
if args.verify:
    command('exec', '-s', args.session, '--timeout', '1800', '-f', str(ROOT / 'colab/smoke_test.py'))
    for name in ['openai-smoke.png', 'novelai-smoke.png', 'browser-smoke.png', 'smoke-receipt.json']:
        command('download', '-s', args.session, '/content/moss-runtime/' + name, str(ROOT / 'output/colab' / name))
print('Open the notebook and run output.serve_kernel_port_as_iframe(8081, height=1000)')
