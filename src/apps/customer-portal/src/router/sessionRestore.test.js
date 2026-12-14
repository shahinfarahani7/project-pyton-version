import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { session } from '../auth/session';
import router from './index';

const workspaceId = '00000000-0000-0000-0000-00000000000b';

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function sessionBody(overrides = {}) {
  return {
    sessionPublicId: 'ses_restored',
    workspaceId,
    authorizationGeneration: 4,
    expiresAt: '2026-12-31T00:00:00Z',
    role: 'customer',
    operationsAdmin: false,
    ...overrides,
  };
}

function mockPortalFetch({ sessionStatus = 200, sessionOverrides = {}, workspacesStatus = 200 } = {}) {
  return vi.fn(async (input) => {
    const url = String(input);
    if (url.includes('/auth/sessions/current')) {
      if (sessionStatus !== 200) {
        return json({ title: 'Unauthorized', status: sessionStatus }, sessionStatus);
      }
      return json(sessionBody(sessionOverrides));
    }
    if (url.includes('/v1/workspaces')) {
      if (workspacesStatus !== 200) {
        return json({ title: 'Unavailable', status: workspacesStatus }, workspacesStatus);
      }
      return json({ items: [{ id: workspaceId, name: 'Primary' }] });
    }
    return json({ title: 'Not found' }, 404);
  });
}

let navigation = 0;

function freshPath(path) {
  navigation += 1;
  const joiner = path.includes('?') ? '&' : '?';
  return `${path}${joiner}nav=${navigation}`;
}

beforeEach(() => {
  Object.assign(session, {
    authenticated: false,
    sessionPublicId: null,
    workspaceId: null,
    authorizationGeneration: null,
    workspaces: [],
    permissions: [],
    role: 'customer',
    operationsAdmin: false,
    operationsConsoleError: null,
  });
});

describe('customer portal session restore', () => {
  it('keeps the current page when a refresh still has a valid session cookie', async () => {
    vi.stubGlobal('fetch', mockPortalFetch());
    await router.push(freshPath('/tasks'));
    expect(router.currentRoute.value.name).toBe('tasks');
    expect(session.authenticated).toBe(true);
    expect(session.sessionPublicId).toBe('ses_restored');
    expect(session.workspaceId).toBe(workspaceId);
    expect(session.authorizationGeneration).toBe(4);
    expect(session.workspaces).toEqual([{ id: workspaceId, name: 'Primary' }]);
    expect(session.hasPermission('customer.tasks:read')).toBe(true);
  });

  it('sends the user to login when a refresh has no session cookie', async () => {
    vi.stubGlobal('fetch', mockPortalFetch({ sessionStatus: 401 }));
    const target = freshPath('/billing');
    await router.push(target);
    expect(router.currentRoute.value.name).toBe('login');
    expect(router.currentRoute.value.query.redirect).toBe(target);
    expect(session.authenticated).toBe(false);
  });

  it('leaves the login page when a refresh still has a valid session cookie', async () => {
    vi.stubGlobal('fetch', mockPortalFetch());
    await router.push(freshPath('/login'));
    expect(router.currentRoute.value.name).toBe('dashboard');
    expect(session.authenticated).toBe(true);
  });

  it('stays signed in when the session cookie is valid and the workspace list fails', async () => {
    vi.stubGlobal('fetch', mockPortalFetch({ workspacesStatus: 503 }));
    await router.push(freshPath('/files'));
    expect(router.currentRoute.value.name).toBe('files');
    expect(session.authenticated).toBe(true);
    expect(session.workspaceId).toBe(workspaceId);
    expect(session.workspaces).toEqual([]);
  });

  it('does not open the operations console again while restoring an admin', async () => {
    const fetchMock = mockPortalFetch({ sessionOverrides: { operationsAdmin: true } });
    vi.stubGlobal('fetch', fetchMock);
    await router.push(freshPath('/account'));
    expect(router.currentRoute.value.name).toBe('account');
    expect(session.authenticated).toBe(true);
    expect(session.operationsAdmin).toBe(true);
    const urls = fetchMock.mock.calls.map((call) => String(call[0]));
    expect(urls.some((url) => url.includes('operations-handoff'))).toBe(false);
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});
