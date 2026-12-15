import { reactive } from 'vue';

import { authApi, portalApi, setCsrfToken } from '../api/client';
import { clearWelcomeBonus, markWelcomeBonusPending } from './welcomeBonus';

const initialState = {
  authenticated: false,
  sessionPublicId: null,
  workspaceId: null,
  authorizationGeneration: null,
  workspaces: [],
  permissions: [],
  role: 'customer',
  operationsAdmin: false,
  operationsConsoleError: null,
};

const portalPermissions = [
  'customer.tasks:read',
  'customer.tasks:write',
  'customer.webhooks:read',
  'customer.webhooks:write',
  'customer.apikeys:read',
  'customer.api-keys:read',
  'customer.api-keys:write',
  'customer.billing:read',
  'customer.team:read',
];

async function adoptSession(created, accountKey) {
  const workspacesResponse = await portalApi.workspaces();
  Object.assign(session, {
    authenticated: true,
    sessionPublicId: created.sessionPublicId,
    workspaceId: created.workspaceId,
    authorizationGeneration: created.authorizationGeneration,
    workspaces: workspacesResponse.items ?? [],
    permissions: portalPermissions,
    role: created.role ?? 'customer',
    operationsAdmin: Boolean(created.operationsAdmin),
  });
  markWelcomeBonusPending(accountKey);
}

export function operationsPortalLoginUrl(
  location = window.location,
  configured = import.meta.env.VITE_OPERATIONS_PORTAL_URL,
) {
  const explicit = typeof configured === 'string' ? configured.trim() : '';
  const base = explicit || defaultOperationsPortalUrl(location);
  return base.replace(/\/login\/?$/, '').replace(/\/$/, '');
}

function defaultOperationsPortalUrl(location) {
  if (location.hostname === 'app.fibonai.app') return 'https://admin.fibonai.app';
  return `${location.protocol}//${location.hostname}:5174`;
}

async function openOperationsConsole() {
  const handoff = await authApi.operationsHandoff();
  const target = `${operationsPortalLoginUrl()}/login?handoff=${encodeURIComponent(handoff.handoffCode)}`;
  window.location.assign(target);
}

// A failed admin handoff must not undo the customer sign-in that already succeeded.
async function openOperationsConsoleIfAdmin() {
  session.operationsConsoleError = null;
  if (!session.operationsAdmin) return;
  try {
    await openOperationsConsole();
  } catch (err) {
    session.operationsConsoleError = err instanceof Error ? err.message : String(err);
  }
}

export const session = reactive({
  ...initialState,
  async loginWithEmailOtp({ email, challengeId, code }) {
    await adoptSession(await authApi.verifyEmailOtp({ email, challengeId, code }), email);
    await openOperationsConsoleIfAdmin();
  },
  async loginWithPassword({ email, password }) {
    await adoptSession(await authApi.loginWithPassword({ email, password }), email);
    await openOperationsConsoleIfAdmin();
  },
  requestSignUp({ email }) {
    return authApi.signUp({ email });
  },
  confirmSignUp({ email, challengeId, code }) {
    return authApi.verifySignUp({ email, challengeId, code });
  },
  async completeSignUp({ email, signupToken, password }) {
    await adoptSession(await authApi.completeSignUp({ email, signupToken, password }), email);
  },
  requestPasswordReset({ email }) {
    return authApi.requestPasswordReset({ email });
  },
  confirmPasswordReset({ email, challengeId, code }) {
    return authApi.verifyPasswordReset({ email, challengeId, code });
  },
  async completePasswordReset({ email, resetToken, password }) {
    await adoptSession(await authApi.completePasswordReset({ email, resetToken, password }), email);
    await openOperationsConsoleIfAdmin();
  },
  openOperationsConsole,
  async loginDev(workspaceId) {
    const created = await authApi.login({
      principalId: '00000000-0000-0000-0000-00000000000a',
      workspaceId,
      permissions: portalPermissions,
    });
    await adoptSession(created, '00000000-0000-0000-0000-00000000000a');
  },
  async logout() {
    await authApi.logout();
    setCsrfToken(null);
    clearWelcomeBonus();
    Object.assign(session, initialState);
  },
  async switchWorkspace(workspaceId) {
    const updated = await authApi.login({
      principalId: '00000000-0000-0000-0000-00000000000a',
      workspaceId,
      permissions: session.permissions,
    });
    session.workspaceId = updated.workspaceId;
    session.authorizationGeneration = updated.authorizationGeneration;
    session.sessionPublicId = updated.sessionPublicId;
  },
  hasPermission(permission) {
    return session.permissions.includes(permission);
  },
});

export function useSession() {
  return session;
}
