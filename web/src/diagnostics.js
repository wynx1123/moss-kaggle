import web from '../package.json' with { type: 'json' };

const DEPLOYMENTS = new Set(['python', 'cloudflare', 'demo']);
const PHASES = new Set(['checking', 'booting', 'deploying', 'ready', 'stopping', 'off', 'error']);

function probeErrorCode({ name, status }) {
  if (name === 'TimeoutError' || status === 408 || status === 504) return 'PROBE_TIMEOUT';
  if (status === 401 || status === 403) return 'PROBE_AUTH_REJECTED';
  if (status === 429) return 'PROBE_RATE_LIMITED';
  if (Number.isInteger(status) && status >= 500 && status < 600) return 'PROBE_SERVER_ERROR';
  return 'PROBE_FAILED';
}

function nodeSummary(node, fallbackPhase) {
  if (node?.enabled === false) return { phase: 'disabled' };
  const health = node?.health;
  const phase = [node?.phase, node?.runtime_phase, fallbackPhase].find(value => PHASES.has(value))
    ?? (health?.online === true ? 'ready' : health?.online === false ? 'offline' : 'unknown');
  const summary = { phase };
  if (health?.auth_status === 'rejected') summary.error_code = 'AUTH_REJECTED';
  else if (phase === 'error') summary.error_code = 'RUNTIME_ERROR';
  else if (health?.online === false && ['ready', 'offline'].includes(phase)) summary.error_code = 'NODE_OFFLINE';
  const ms = health?.latency_ms;
  if (Number.isFinite(ms) && ms >= 0 && ms <= 60_000) summary.latency_ms = Math.round(ms);
  return summary;
}

// Build from an allowlist. Never serialize a raw status, node, error, or log.
export function buildDiagnostics({ deployment = 'python', phase, primary, nodes, probeFailure } = {}) {
  const report = {
    web_version: web.version,
    deployment: DEPLOYMENTS.has(deployment) ? deployment : 'unknown',
    primary: nodeSummary(probeFailure ? null : primary, phase),
    nodes: [],
  };
  if (probeFailure) {
    // Last successful results can be stale after a failed refresh.
    report.probe_error = probeErrorCode(probeFailure);
  } else if (Array.isArray(nodes)) {
    report.nodes = nodes.map(node => nodeSummary(node));
  }
  return report;
}
