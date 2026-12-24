import test from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { buildBootstrapCommand, notebookChannels } from './notebookChannels.js';

function gitBash() {
  if (process.platform !== 'win32') return 'bash';
  const gitPath = spawnSync('git', ['--exec-path'], { encoding: 'utf8' }).stdout?.trim();
  if (!gitPath) return null;
  const path = join(gitPath, '../../..', 'bin', 'bash.exe');
  return existsSync(path) ? path : null;
}
const bash = process.env.KOMA_TEST_BASH || gitBash();
const amd = notebookChannels.find(x => x.provider === 'amd');

test('the deployment command syncs a clean checkout and preserves files across repeats and failures', {
  skip: !bash && 'Set KOMA_TEST_BASH to the Git Bash executable',
}, t => {
  const root = mkdtempSync(join(tmpdir(), 'koma-sync-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const repo = join(root, 'origin');
  const run = join(root, 'runtime');
  const execute = (cmd, args, cwd) => spawnSync(cmd, args, { cwd, encoding: 'utf8', timeout: 30_000 });
  const ok = result => assert.equal(result.status, 0, result.error?.message || result.stdout + result.stderr);
  for (const dir of [repo, run]) mkdirSync(dir);
  for (const [name, content] of Object.entries({
    'notebooks/bootstrap.py': 'import pathlib, sys\np = pathlib.Path("runs.txt")\nwith p.open("a") as f:\n    f.write(pathlib.Path(sys.argv[-1]).name + "\\n")\n',
    'scripts/setup_server.py': '# panel',
    'scripts/verify_deployment.py': '# verify',
    'notebooks/llm_presets.py': '# presets',
    'panel/__init__.py': '# init',
    'panel/video_constraints.py': '# video',
    'panel/panel.py': '# panel',
    'panel/civitai.py': '# civitai',
    'panel/civitai_archive.json': '{}',
    'panel/studio-app.js': '// app',
    'panel/workflow_data/local.db': 'private sample',
  })) {
    mkdirSync(join(repo, name, '..'), { recursive: true });
    writeFileSync(join(repo, name), content);
  }
  const git = (...args) => ok(execute('git', args, repo));
  git('init', '-q', '-b', 'main');
  git('add', '.');
  git('-c', 'user.email=test@example.invalid', '-c', 'user.name=Test', 'commit', '-qm', 'fixture');
  const command = options => buildBootstrapCommand(amd, { autoSync: true, repoUrl: '../origin', repoDir: 'check out', ...options });
  const shell = (cmd, cwd = run) => execute(bash, ['-c', cmd], cwd);
  const checkout = join(run, 'check out');
  ok(shell(command({ builtinModels: true, printToken: false })));
  assert.ok(!existsSync(join(checkout, 'panel/panel.py')));
  assert.ok(existsSync(join(checkout, 'panel/video_constraints.py')));
  ok(shell(command({ withPanel: true, printToken: false })));
  assert.ok(existsSync(join(checkout, 'panel/studio-app.js')));
  assert.ok(existsSync(join(checkout, 'panel/panel.py')));
  assert.ok(existsSync(join(checkout, 'panel/civitai.py')));
  assert.ok(existsSync(join(checkout, 'panel/civitai_archive.json')));
  assert.ok(existsSync(join(checkout, 'scripts/setup_server.py')));
  assert.ok(existsSync(join(checkout, 'scripts/verify_deployment.py')));
  assert.ok(!existsSync(join(checkout, 'panel/workflow_data/local.db')));
  writeFileSync(join(run, 'example.template.json'), '{}');
  ok(shell(command({ llmPreset: 'example', customTemplate: true, printToken: false })));
  const runs = readFileSync(join(checkout, 'runs.txt'), 'utf8');
  assert.equal(runs.replaceAll('\r', ''), '128\n--with-panel\n128\n');
  const panelRun = join(root, 'panel-run');
  mkdirSync(panelRun);
  const deploy = command({ builtinModels: true, smokeImage: true, withPanel: true, printToken: false });
  ok(shell(deploy + ' && ' + deploy, panelRun));
  const panelDir = join(panelRun, 'check out');
  assert.equal(readFileSync(join(panelDir, 'runs.txt'), 'utf8').replaceAll('\r', ''), '--smoke-image\n--smoke-image\n');
  assert.ok(!existsSync(join(panelDir, 'panel/workflow_data/local.db')));
  const sparseRules = join(panelDir, '.git/info/sparse-checkout');
  const initialRules = readFileSync(sparseRules, 'utf8');
  ok(shell(deploy, panelDir));
  assert.equal(readFileSync(sparseRules, 'utf8'), initialRules);
  ok(execute('git', ['remote', 'set-url', 'origin', '../no-such-origin'], checkout));
  assert.notEqual(shell(command({})).status, 0);
  assert.equal(readFileSync(join(checkout, 'runs.txt'), 'utf8'), runs);
  const other = join(root, 'other');
  mkdirSync(join(other, 'check out'), { recursive: true });
  writeFileSync(join(other, 'check out', 'keep.txt'), 'keep');
  assert.notEqual(shell(command({}), other).status, 0);
  assert.equal(readFileSync(join(other, 'check out', 'keep.txt'), 'utf8'), 'keep');
});

test('inline AMD commands pass a private temporary template through Python and clean it up even on failure', {
  skip: !bash && 'Set KOMA_TEST_BASH to the Git Bash executable',
}, t => {
  const dir = mkdtempSync(join(tmpdir(), 'koma-template-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  mkdirSync(join(dir, 'notebooks'));
  writeFileSync(join(dir, 'notebooks/bootstrap.py'), [
    'import json, pathlib, sys',
    'template = pathlib.Path(sys.argv[sys.argv.index("--template-file") + 1])',
    'with open("result.json", "w", encoding="utf-8") as f:',
    '    json.dump({"path": str(template), "data": json.loads(template.read_text(encoding="utf-8"))}, f)',
    'sys.exit(3 if "--no-smoke" in sys.argv else 0)',
  ].join('\n'));
  const template = {
    id: 'shared', title: "中文 ' \" $(touch injected) ; echo", repo: 'user/model',
    files: [{ filename: 'model.gguf', size: 123 }], _custom: true, api_key: 'private',
  };
  for (const noSmoke of [false, true]) {
    const cmd = buildBootstrapCommand(amd, { template, noSmoke, printToken: false });
    const result = spawnSync(bash, ['-c', cmd], { cwd: dir, encoding: 'utf8', timeout: 10_000 });
    assert.equal(result.status, noSmoke ? 3 : 0, result.error?.message || result.stderr);
    const { path, data } = JSON.parse(readFileSync(join(dir, 'result.json'), 'utf8'));
    assert.equal(data.title, template.title);
    assert.equal(data.api_key, undefined);
    assert.ok(!existsSync(path));
    assert.ok(!existsSync(join(dir, 'injected')));
  }
});
