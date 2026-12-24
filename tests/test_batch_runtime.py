"""The batch notebook must retain the memory-safe large-model loader policy."""
import ast
import json
from pathlib import Path


def test_generated_kaggle_runtime_preserves_mmap_for_nine_gb_text_encoder():
    notebook = json.loads((Path(__file__).resolve().parents[1]/'batch/koma_batch.ipynb').read_text(encoding='utf-8'))
    assignments = [node for cell in notebook['cells'] if cell['cell_type'] == 'code' and 'COMFY_ARGS =' in ''.join(cell['source'])
                   for node in ast.walk(ast.parse(''.join(cell['source'])))
                   if isinstance(node, ast.Assign)
                   and any(isinstance(target, ast.Name) and target.id == 'COMFY_ARGS' for target in node.targets)]
    assert len(assignments) == 1
    arguments = ast.literal_eval(assignments[0].value)
    # Eager checkpoint copies increase the peak RAM before CLIP is moved to GPU;
    # low VRAM would instead leave this text encoder running slowly on the CPU.
    assert '--disable-mmap' not in arguments and '--lowvram' not in arguments
    assert '--disable-dynamic-vram' in arguments and '--disable-async-offload' in arguments


def test_batch_gateway_local_dependencies_are_packaged():
    notebook = json.loads((Path(__file__).resolve().parents[1]/'batch/koma_batch.ipynb').read_text(encoding='utf-8'))
    modules = {}
    for cell in notebook['cells']:
        source = ''.join(cell['source'])
        if source.startswith('%%writefile /kaggle/working/'):
            header, source = source.split('\n', 1)
            modules[Path(header.split()[-1]).stem] = ast.parse(source)
    assert 'koma_api' in modules
    for tree in modules.values():
        for node in ast.walk(tree):
            dependencies = [node.module] if isinstance(node, ast.ImportFrom) else [alias.name for alias in node.names] if isinstance(node, ast.Import) else []
            for name in dependencies:
                if name and name.startswith(('koma_', 'workflow_')):
                    assert name in modules, f'Gateway dependency {name} is missing from the notebook'


def test_batch_embeds_the_current_media_and_llm_runtime():
    root = Path(__file__).resolve().parents[1]
    notebook = json.loads((root / 'batch/koma_batch.ipynb').read_text(encoding='utf-8'))
    license_text = (root / 'LICENSE').read_text(encoding='utf-8').strip()
    assert any(license_text in ''.join(cell['source']) for cell in notebook['cells'] if cell['cell_type'] == 'markdown')
    embedded = {}
    for cell in notebook['cells']:
        text = ''.join(cell.get('source', []))
        if text.startswith('%%writefile /kaggle/working/'):
            header, source = text.split('\n', 1)
            embedded[Path(header.split()[-1]).name] = source
    for name in ('koma_power.py', 'koma_security.py', 'workflow_support.py', 'workflow_install.py',
                 'koma_cleanup_guard.py', 'koma_progress.py', 'koma_api.py', 'gateway_jobs.py',
                 'media_runtime.py', 'video_support.py', 'model_cache.py', 'llm_runtime.py',
                 'workflow_forms.py', 'video_constraints.py'):
        source = root / ('panel/' + name if name == 'video_constraints.py' else name)
        assert embedded.get(name) == source.read_text(encoding='utf-8'), (
            f'{name} is missing or stale in Kaggle notebook; run python build_batch.py')
