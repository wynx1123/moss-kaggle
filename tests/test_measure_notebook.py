"""Test the AMD runner without downloading software, using a GPU, or calling a cloud API."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import measure_notebook as runner


class TestRunner(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_network_counter_excludes_loopback_and_requires_data(self):
        path = self.root / 'dev'
        path.write_text('head\nhead\n lo: 500 9\n eth0: 42 8\n eth1: 24 0\n')
        self.assertEqual(runner.received(path), {'eth0': 42, 'eth1': 24})
        for value in ('', 'head\nhead\n lo: 42 1\n', 'head\nhead\n eth0: invalid'):
            path.write_text(value)
            with self.assertRaisesRegex(runner.StopRun, 'network_counter_unavailable'):
                runner.received(path)

    def test_limits_and_no_silent_counter_reset(self):
        cases = [({'eth0': 9}, 'network_counter_changed'), ({'eth1': 123}, 'network_counter_changed'),
                 ({'eth0': 10 + 38 * runner.GIB}, 'receive_limit')]
        for sample, code in cases:
            with patch.object(runner, 'received', side_effect=[{'eth0': 10}, sample]):
                budget = runner.Budget(self.root, 90, 40)
                with self.assertRaisesRegex(runner.StopRun, code):
                    budget.check()
        with patch.object(runner, 'received', return_value={'eth0': 10}):
            budget = runner.Budget(self.root, 90, 40)
            with patch.object(runner.shutil, 'disk_usage', return_value=SimpleNamespace(free=0)):
                with self.assertRaisesRegex(runner.StopRun, 'low_disk'):
                    budget.check()
            with patch.object(runner.time, 'monotonic', return_value=budget.started + 89 * 60 + 30):
                with self.assertRaisesRegex(runner.StopRun, 'time_limit'):
                    budget.check()
            budget.cancel()
            with self.assertRaisesRegex(runner.StopRun, 'cancelled'):
                budget.check()

    def test_occupied_port_blocks_launch(self):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            sock.listen()
            port = sock.getsockname()[1]
            with patch.object(runner, 'PORTS', (port,)):
                with self.assertRaisesRegex(runner.StopRun, f'port_{port}_busy'):
                    runner.require_ports_free()

    def test_only_verified_outputs_count(self):
        path = self.root / 'image-smoke.json'
        path.write_text(json.dumps({'phase': 'ready', 'ok': True, 'width': 256, 'height': 256}))
        self.assertFalse(runner.smoke_passed(self.root, 'image'))
        (self.root / 'node.json').write_text('{}')
        self.assertTrue(runner.smoke_passed(self.root, 'image'))
        (self.root / 'llm-smoke.json').write_text(json.dumps({'phase': 'ready', 'preset': runner.LLM_PRESET, 'results': [
            {'test': name, 'passed': True} for name in ('chinese', 'coding', 'math')]}))
        self.assertFalse(runner.smoke_passed(self.root, 'llm'))

    def test_measurement_preset_exists_and_uses_the_catalog_smoke_suite(self):
        catalog = json.loads((runner.ROOT / 'notebooks/llm_templates.json').read_text(encoding='utf-8'))
        template = catalog['templates'][runner.LLM_PRESET]
        self.assertIn('amd:gpu', template['platforms'])
        self.assertEqual(set(template['smoke_tests']), runner.LLM_TESTS)
        size = sum(f['size'] for f in template['files']) + template.get('mmproj', {}).get('size', 0)
        self.assertLessEqual(size, 5 * runner.GIB)

    def test_failed_stage_continues_to_next_and_keeps_logs_private(self):
        # Run two real subprocesses against a disposable bootstrap substitute.
        (self.root / 'notebooks').mkdir()
        (self.root / 'notebooks/bootstrap.py').write_text('''
import json, sys
from pathlib import Path
args = sys.argv
directory = Path(args[args.index('--work')+1])
print('private bootstrap output')
assert '--with-panel' in args and '--tunnel' not in args and '--print-token' not in args
if directory.name == 'image':
    assert '--builtin-models' in args and '--smoke-image' in args and 'huggingface' in args
    raise SystemExit(9)
assert '--llm-preset' in args and 'qwen3.5-4b-vision-q4' in args
(directory / 'node.json').write_text('{}')
(directory / 'llm-smoke.json').write_text(json.dumps({'phase': 'ready', 'preset': 'qwen3.5-4b-vision-q4',
    'results': [{'test': name, 'passed': True, 'response': 'private reply'} for name in ('chinese', 'coding', 'math', 'vision')]}))
''', encoding='utf-8')
        work = self.root / 'dedicated'
        out, err = io.StringIO(), io.StringIO()
        with (patch.object(runner, 'ROOT', self.root), patch.object(runner, 'PORTS', ()),
              patch.object(runner, 'received', return_value={'eth0': 5}),
              patch.object(runner.shutil, 'disk_usage', return_value=SimpleNamespace(free=40 * runner.GIB)),
              patch.object(runner, 'enable_supervision'), patch.object(runner, 'stop_children') as cleanup,
              patch.object(runner, 'signal'), patch.object(runner.os, 'umask'),
              redirect_stderr(err), redirect_stdout(out)):
            self.assertEqual(runner.main(['--work', str(work)]), 1)
            result = json.loads(out.getvalue())
            self.assertNotIn('private', out.getvalue() + err.getvalue())
            self.assertEqual(cleanup.call_count, 2)
            self.assertFalse(result['ok'])
            self.assertEqual([r['exit_code'] for r in result['results']], [9, 0])
            self.assertTrue(result['results'][1]['ok'])
            self.assertIn('private', (work / 'image/bootstrap.log').read_text())
            self.assertEqual(runner.main(['--work', str(work)]), 1)
            self.assertEqual(json.loads((work / 'result.json').read_text()), result)
            self.assertEqual(cleanup.call_count, 2)

    def test_budget_failure_still_stops_children(self):
        with (patch.object(runner, 'PORTS', ()), patch.object(runner, 'received', return_value={'eth0': 0}),
              patch.object(runner.shutil, 'disk_usage', return_value=SimpleNamespace(free=40 * runner.GIB)),
              patch.object(runner, 'stop_children') as cleanup, patch.object(runner.subprocess, 'Popen') as popen,
              redirect_stderr(io.StringIO())):
            budget = runner.Budget(self.root, 90, 40)
            def running():
                budget.cancel()
                return None
            popen.return_value.poll.side_effect = running
            with self.assertRaisesRegex(runner.StopRun, 'cancelled'):
                runner.run_stage('image', budget)
            cleanup.assert_called_once()

    @unittest.skipUnless(sys.platform == 'linux', 'Linux subreaper required')
    def test_cleanup_includes_detached_descendants_and_spares_sibling(self):
        # Exercise adoption in an isolated CLI process, never the test runner.
        source = '''
import subprocess, sys
from scripts import measure_notebook as runner
runner.enable_supervision()
child = "import subprocess,sys; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'], start_new_session=True)"
subprocess.run([sys.executable, '-c', child], check=True, start_new_session=True)
assert runner.children()
runner.stop_children()
assert not runner.children()
'''
        sibling = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'])
        try:
            subprocess.run([sys.executable, '-c', source], cwd=runner.ROOT, check=True, timeout=16)
            self.assertIsNone(sibling.poll())
        finally:
            sibling.terminate()
            sibling.wait(timeout=5)


if __name__ == '__main__':
    unittest.main()
