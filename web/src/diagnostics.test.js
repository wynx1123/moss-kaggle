import assert from 'node:assert/strict';
import test from 'node:test';
import web from '../package.json' with { type: 'json' };
import { buildDiagnostics } from './diagnostics.js';

test('only the build version, deployment and anonymous health summaries are exported', () => {
  const privateFields = {
    id: 'my-account', name: 'private node', provider: 'my provider',
    url: 'https://internal.example.invalid/host', ip: '192.0.2.1',
    api_key: 'private-key', prompt: 'private prompt', image: 'data:image/png;base64,AAAA',
    logs: ['private log'], detail: 'private detail', checked_at: 1789000000000,
    cached_models: ['/home/private/model.bin'], loaded_llm: 'C:/Users/example/model.gguf',
    version: 'private-build', error_code: 'private-error',
  };
  const report = buildDiagnostics({
    ...privateFields,
    deployment: 'cloudflare',
    phase: 'checking',
    primary: { ...privateFields, phase: 'ready', health: { ...privateFields, online: true, latency_ms: 42.8 } },
    nodes: [
      { ...privateFields, health: { ...privateFields, online: false, auth_status: 'rejected', latency_ms: 70 } },
      { ...privateFields, runtime_phase: 'deploying', health: { online: false } },
      { ...privateFields, enabled: false, health: { online: true, latency_ms: 1 } },
    ],
  });
  assert.deepEqual(report, {
    web_version: web.version,
    deployment: 'cloudflare',
    primary: { phase: 'ready', latency_ms: 43 },
    nodes: [
      { phase: 'offline', error_code: 'AUTH_REJECTED', latency_ms: 70 },
      { phase: 'deploying' },
      { phase: 'disabled' },
    ],
  });
});

test('demo, primary status fallback and missing probes require no network or credentials', () => {
  assert.deepEqual(buildDiagnostics(), {
    web_version: web.version, deployment: 'python', primary: { phase: 'unknown' }, nodes: [],
  });
  assert.deepEqual(buildDiagnostics({ deployment: 'demo', phase: 'off', nodes: null }), {
    web_version: web.version, deployment: 'demo', primary: { phase: 'off' }, nodes: [],
  });
  const report = buildDiagnostics({
    primary: { phase: 'ready', health: { online: false } },
    nodes: [{ health: { online: true, latency_ms: 0 } }, { phase: 'error' }],
  });
  assert.deepEqual(report.primary, { phase: 'ready', error_code: 'NODE_OFFLINE' });
  assert.deepEqual(report.nodes, [{ phase: 'ready', latency_ms: 0 }, { phase: 'error', error_code: 'RUNTIME_ERROR' }]);
});

test('invalid enum and timing fields cannot carry free text, objects or timestamps into JSON', () => {
  const disguised = { toString: () => 'ready', toJSON: () => 'private data' };
  const values = [null, true, '150', ['ready'], disguised, 'ready\nprivate data', '__proto__', -1, NaN, Infinity, 1789000000000];
  for (const value of values) {
    const report = buildDiagnostics({
      deployment: value, phase: value, primary: { phase: value },
      nodes: [{ phase: value, runtime_phase: value, health: { auth_status: value, latency_ms: value } }],
    });
    assert.deepEqual(report, {
      web_version: web.version, deployment: 'unknown', primary: { phase: 'unknown' }, nodes: [{ phase: 'unknown' }],
    });
  }
});

test('probe failures use fixed codes and drop stale results and raw server errors', () => {
  for (const [failure, code] of [
    [{ name: 'TimeoutError' }, 'PROBE_TIMEOUT'],
    [{ status: 504 }, 'PROBE_TIMEOUT'],
    [{ status: 403 }, 'PROBE_AUTH_REJECTED'],
    [{ status: 429 }, 'PROBE_RATE_LIMITED'],
    [{ status: 503 }, 'PROBE_SERVER_ERROR'],
    [{ name: 'private host', status: '403' }, 'PROBE_FAILED'],
  ]) {
    const report = buildDiagnostics({
      phase: 'checking', primary: { phase: 'ready' }, nodes: [{ health: { online: true } }],
      probeFailure: { ...failure, message: 'private server error', data: { logs: ['private data'] } },
    });
    assert.deepEqual(report, {
      web_version: web.version, deployment: 'python', primary: { phase: 'checking' }, nodes: [], probe_error: code,
    });
  }
});

test('later polling cannot mutate the captured report', () => {
  const source = { primary: { phase: 'booting' }, nodes: [{ health: { online: false, latency_ms: 13 } }] };
  const report = buildDiagnostics(source);
  const before = JSON.stringify(report);
  source.primary.phase = 'ready';
  source.nodes[0].health.latency_ms = 22;
  source.nodes.push({ health: { online: true } });
  assert.equal(JSON.stringify(report), before);
  assert.notEqual(JSON.stringify(buildDiagnostics(source)), before);
});
