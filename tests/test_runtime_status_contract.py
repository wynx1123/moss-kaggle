"""Every runtime phase a backend can publish has a label in every status UI.

Runtime phases are shared by the VPS panel (panel/panel.py) and the standalone
Cloudflare runtime (runtime-core.js). Kaggle queueing is not a phase: both
backends report it through the `kaggle` status field (QUEUED).
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
PHASES = {'checking', 'off', 'booting', 'deploying', 'ready', 'stopping', 'error'}


def emitted(text, pattern):
    return set(re.findall(pattern, text))


def test_backends_only_publish_the_shared_phase_vocabulary():
    panel = (ROOT / 'panel' / 'panel.py').read_text(encoding='utf-8')
    panel_phases = emitted(panel, r"""phase\s*=\s*['"]([a-z_]+)['"]""") | \
        emitted(panel, r"""\[['"]phase['"]\]\s*=\s*['"]([a-z_]+)['"]""") | \
        emitted(panel, r"""['"]phase['"]\s*:\s*['"]([a-z_]+)['"]""")
    assert panel_phases <= PHASES, panel_phases - PHASES
    assert 'queued' not in panel_phases
    core = (ROOT / 'cloudflare' / 'src' / 'standalone' / 'runtime-core.js').read_text(encoding='utf-8')
    # Runtime state writes only; generation jobs (job.phase: 'queued' …) have their own vocabulary.
    runtime = '\n'.join(line for line in core.splitlines()
                        if ('this.update(' in line or "put('runtime'" in line or 'const state = {' in line)
                        and 'job' not in line)
    core_phases = emitted(runtime, r"""phase:\s*'([a-z_]+)'""")
    assert core_phases <= PHASES, core_phases - PHASES
    assert {'off', 'booting', 'deploying', 'ready', 'stopping', 'error'} <= core_phases


def test_every_status_ui_labels_every_phase_and_the_kaggle_queue():
    for name in ('index.html', 'admin.html'):
        page = (ROOT / 'panel' / name).read_text(encoding='utf-8')
        table = re.search(r'const PHASES = \{(.*?)\};', page, re.S)[1]
        assert set(re.findall(r'^\s*([a-z]+):', table, re.M)) == PHASES, name
        assert 'runtimeView.queued' in page, name
    controls = (ROOT / 'panel' / 'power_controls.js').read_text(encoding='utf-8')
    labels = re.search(r'const PHASE_LABELS = \{(.*?)\};', controls, re.S)[1]
    assert set(re.findall(r'([a-z]+):', labels)) == PHASES
    assert "state.kaggle === 'QUEUED'" in controls
    edge = (ROOT / 'cloudflare' / 'ui' / 'cloudflare.js').read_text(encoding='utf-8')
    names = re.search(r'const phaseNames = \{(.*?)\};', edge, re.S)[1]
    assert set(re.findall(r'([a-z]+):', names)) == PHASES
    assert "status.kaggle === 'QUEUED'" in edge


def test_power_settings_expose_kaggle_status_on_both_backends():
    panel = (ROOT / 'panel' / 'panel.py').read_text(encoding='utf-8')
    settings = panel[panel.index("def power_settings"):panel.index("async def save_power_settings")]
    assert "'kaggle': kaggle" in settings
    runtime = (ROOT / 'cloudflare' / 'src' / 'standalone' / 'runtime.js').read_text(encoding='utf-8')
    assert 'kaggle: state.kaggle' in runtime
