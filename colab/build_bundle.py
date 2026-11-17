"""Build a source-only Colab deployment archive and verified local model manifest."""
import hashlib
import json
from pathlib import Path
import subprocess
import tarfile
import io

ROOT = Path(__file__).resolve().parents[1]
manifest_path = ROOT / 'colab' / 'model-manifest.json'
if not manifest_path.exists():
    models = []
    model_root = ROOT / 'dataset' / 'moss-models'
    for path in sorted(model_root.rglob('*.safetensors')):
        with path.open('rb') as source:
            digest = hashlib.file_digest(source, 'sha256').hexdigest()
        models.append({'path': path.relative_to(model_root).as_posix(),
                       'bytes': path.stat().st_size, 'sha256': digest})
        print('Verified', path.name, flush=True)
    if len(models) != 9:
        raise SystemExit('Expected the nine existing workflow models')
    manifest_path.write_text(json.dumps(models, ensure_ascii=False, indent=2), encoding='utf-8')

try:
    paths = subprocess.check_output(['git', 'ls-files', '--cached', '--others', '--exclude-standard', '-z'], cwd=ROOT, stderr=subprocess.DEVNULL).decode().split('\0')
except subprocess.CalledProcessError:
    paths = json.loads((ROOT / 'colab/source-files.json').read_text())
paths = {path for path in paths if path}
paths.update(path.relative_to(ROOT).as_posix() for path in (ROOT / 'colab').rglob('*')
             if path.is_file() and '__pycache__' not in path.parts)
paths.discard('colab/source-files.json')
output = ROOT / 'output' / 'colab' / 'moss-project.tar.gz'
output.parent.mkdir(parents=True, exist_ok=True)
with tarfile.open(output, 'w:gz') as archive:
    for relative in sorted(paths):
        archive.add(ROOT / relative, arcname=relative, recursive=False)
    manifest = json.dumps(sorted(paths)).encode()
    info = tarfile.TarInfo('colab/source-files.json')
    info.size = len(manifest)
    archive.addfile(info, io.BytesIO(manifest))
print(json.dumps({'archive': str(output), 'files': len(paths), 'bytes': output.stat().st_size}))
