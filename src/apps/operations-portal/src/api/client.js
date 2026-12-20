const CSRF_HEADER = 'X-CSRF-Token';
let csrfToken = null;

export class ApiClientError extends Error {
  constructor(problem) {
    super(problem.detail ?? problem.title);
    this.problem = problem;
  }
}

export function setCsrfToken(token) {
  csrfToken = token;
}

export async function fetchJson(path, options = {}) {
  const headers = { Accept: 'application/json' };
  if (options.body !== undefined) headers['Content-Type'] = 'application/json';
  if (options.etag) headers['If-Match'] = options.etag;
  if (options.idempotencyKey) headers['Idempotency-Key'] = options.idempotencyKey;
  if (csrfToken && options.method && options.method !== 'GET') headers[CSRF_HEADER] = csrfToken;

  const response = await fetch(`${import.meta.env.VITE_API_BASE_URL ?? ''}${path}`, {
    method: options.method ?? (options.body ? 'POST' : 'GET'),
    credentials: 'include',
    cache: 'no-store',
    headers,
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  const csrf = response.headers.get(CSRF_HEADER);
  if (csrf) csrfToken = csrf;
  let payload;
  try {
    payload = await response.json();
  } catch {
    throw new ApiClientError({
      status: response.status,
      code: 'SERVICE_UNAVAILABLE',
      title: `Service unavailable (HTTP ${response.status}). Is the backend running?`,
    });
  }
  if (!response.ok) throw new ApiClientError(payload);
  return payload;
}

export const authApi = {
  loginWithPassword: (body) => fetchJson('/auth/email-password', { method: 'POST', body }),
  requestEmailOtp: (email) => fetchJson('/auth/email-otp/challenges', { method: 'POST', body: { email } }),
  verifyEmailOtp: (body) => fetchJson('/auth/email-otp/verify', { method: 'POST', body }),
};

export const opsApi = {
  devLogin: (body) => fetchJson('/internal/operations/session:dev-login', { method: 'POST', body }),
  portalLogin: () => fetchJson('/internal/operations/session:portal', { method: 'POST' }),
  handoffLogin: (body) => fetchJson('/internal/operations/session:handoff', { method: 'POST', body }),
  currentSession: () => fetchJson('/internal/operations/session'),
  logout: () => fetchJson('/internal/operations/session:logout', { method: 'POST' }),
  search: (view) => fetchJson(`/internal/operations/views/${view}`),
  workerDevices: () => fetchJson('/internal/operations/worker-devices'),
  taskMonitor: () => fetchJson('/internal/operations/task-monitor'),
  cancelTask: (taskId) => fetchJson(`/internal/operations/tasks/${encodeURIComponent(taskId)}:cancel`, { method: 'POST' }),
  overview: () => fetchJson('/internal/operations/overview'),
  submitAction: (body) => fetchJson('/internal/operations/actions:submit', { method: 'POST', body }),
  approve: (approvalId, body) =>
    fetchJson(`/internal/operations/approvals/${approvalId}:approve`, { method: 'POST', body }),
  activateBreakGlass: (body) => fetchJson('/internal/operations/break-glass:activate', { method: 'POST', body }),
  exportView: (body) => fetchJson('/internal/operations/exports:audited', { method: 'POST', body }),
  listAdmins: () => fetchJson('/internal/operations/admins'),
  addAdmin: (body) => fetchJson('/internal/operations/admins', { method: 'POST', body }),
  removeAdmin: (email) =>
    fetchJson(`/internal/operations/admins/${encodeURIComponent(email)}`, { method: 'DELETE' }),
  portalUsers: () => fetchJson('/internal/operations/portal-users'),
  grantPortalFibon: (workspaceId, body, idempotencyKey) =>
    fetchJson(`/internal/operations/portal-users/${encodeURIComponent(workspaceId)}/fibon-grants`, {
      method: 'POST',
      body,
      idempotencyKey,
    }),
  appAccounts: () => fetchJson('/internal/operations/app-accounts'),
  grantAppFibon: (principalId, body, idempotencyKey) =>
    fetchJson(`/internal/operations/app-accounts/${encodeURIComponent(principalId)}/fibon-grants`, {
      method: 'POST',
      body,
      idempotencyKey,
    }),
  platformSettings: () => fetchJson('/internal/operations/settings'),
  updatePlatformSettings: (body) => fetchJson('/internal/operations/settings', { method: 'PUT', body }),
  workerLogs: (filters = {}) => fetchJson(`/internal/operations/worker-logs${queryString(filters)}`),
  workerLogsSummary: (filters = {}) =>
    fetchJson(`/internal/operations/worker-logs/summary${queryString(filters)}`),
  consensusLogs: (filters = {}) => fetchJson(`/internal/operations/consensus-logs${queryString(filters)}`),
  consensusLogsSummary: (filters = {}) =>
    fetchJson(`/internal/operations/consensus-logs/summary${queryString(filters)}`),
  consensusExperimentStatus: (runId) =>
    fetchJson(`/internal/operations/consensus-experiment/status${queryString({ runId })}`),
  consensusExperimentReport: (runId) =>
    fetchJson(`/internal/operations/consensus-experiment/report${queryString({ runId })}`),
  consensusExperimentRuns: () => fetchJson('/internal/operations/consensus-experiment/runs'),
  startConsensusExperiment: (body) =>
    fetchJson('/internal/operations/consensus-experiment/start', { method: 'POST', body }),
  stopConsensusExperiment: () =>
    fetchJson('/internal/operations/consensus-experiment/stop', { method: 'POST' }),
};

function queryString(filters) {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) {
    if (value !== undefined && value !== null && value !== '') params.set(key, String(value));
  }
  const text = params.toString();
  return text ? `?${text}` : '';
}

export function newIdempotencyKey() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  return `idem-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}
