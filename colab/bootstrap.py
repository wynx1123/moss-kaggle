"""Execute via `colab exec -f colab/bootstrap.py` after uploading the project bundle."""
import pathlib
import subprocess
import sys
import tarfile

root = pathlib.Path('/content/koma-studio')
root.mkdir(parents=True, exist_ok=True)
with tarfile.open('/content/koma-project.tar.gz') as archive:
    archive.extractall(root, filter='data')
secret = pathlib.Path('/content/kaggle.json')
directory = pathlib.Path.home() / '.kaggle'
directory.mkdir(mode=0o700, exist_ok=True)
if secret.exists():
    secret.replace(directory / 'kaggle.json')
    (directory / 'kaggle.json').chmod(0o600)
work = pathlib.Path('/content/koma-runtime')
work.mkdir(parents=True, exist_ok=True)
access = pathlib.Path('/content/koma-access.json')
if access.exists():
    access.replace(work / 'access.json')
    (work / 'access.json').chmod(0o600)
# A retry must not observe a previous deployment's ready or error state.
(work / 'setup-state.json').unlink(missing_ok=True)
log = (work / 'setup.log').open('ab')
process = subprocess.Popen([sys.executable, '-u', str(root / 'colab/runtime_setup.py')],
                           stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
print('Background setup started, PID', process.pid)
