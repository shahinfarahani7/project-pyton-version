import { flushPromises, mount } from '@vue/test-utils';
import { createRouter, createMemoryHistory } from 'vue-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import App from './App.vue';
import { session } from './auth/session';
import AppShell from './components/AppShell.vue';
import AccountPage from './pages/AccountPage.vue';
import ApiKeysPage from './pages/ApiKeysPage.vue';
import BillingPage from './pages/BillingPage.vue';
import DashboardPage from './pages/DashboardPage.vue';
import FilesPage from './pages/FilesPage.vue';
import LoginPage from './pages/LoginPage.vue';
import MorePage from './pages/MorePage.vue';
import SupportPage from './pages/SupportPage.vue';
import TaskDetailPage from './pages/TaskDetailPage.vue';
import TaskChatPage from './pages/TaskChatPage.vue';
import UsagePage from './pages/UsagePage.vue';

function resetSession() {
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
}

function createTestRouter(initialRoute = '/login') {
  return createRouter({
    history: createMemoryHistory(initialRoute),
    routes: [
      {
        path: '/login',
        name: 'login',
        component: LoginPage,
        meta: { guest: true },
      },
      {
        path: '/',
        component: AppShell,
        meta: { requiresAuth: true },
        children: [
          { path: '', name: 'dashboard', component: DashboardPage },
          { path: 'tasks', name: 'tasks', component: TaskChatPage },
          { path: 'tasks/:id', name: 'task-detail', component: TaskDetailPage },
          { path: 'usage', name: 'usage', component: UsagePage },
          { path: 'billing', name: 'billing', component: BillingPage },
          { path: 'more', name: 'more', component: MorePage },
          { path: 'files', name: 'files', component: FilesPage },
          { path: 'api-keys', name: 'api-keys', component: ApiKeysPage },
          { path: 'wallet', redirect: { name: 'billing' } },
          { path: 'account', name: 'account', component: AccountPage },
          { path: 'support', name: 'support', component: SupportPage },
        ],
      },
    ],
  });
}

async function renderApp(initialRoute = '/login') {
  const router = createTestRouter(initialRoute);
  router.beforeEach((to) => {
    const requiresAuth = to.matched.some((record) => record.meta.requiresAuth);
    if (requiresAuth && !session.authenticated) {
      return { name: 'login' };
    }
    if (to.meta.guest && session.authenticated) {
      return { name: 'dashboard' };
    }
    return true;
  });
  const wrapper = mount(App, {
    global: {
      plugins: [router],
    },
    attachTo: document.body,
  });
  await router.isReady();
  return { wrapper, router };
}

afterEach(() => {
  resetSession();
  sessionStorage.clear();
  localStorage.removeItem('edgemint.welcome-bonus.seen-accounts');
  document.body.classList.remove('fn-bonus-open');
  vi.unstubAllGlobals();
  vi.useRealTimers();
  document.body.innerHTML = '';
});

function otpFetchMock({ rejectCode = null, expiresInSeconds = 120 } = {}) {
  return vi.fn(async (input, init) => {
    const url = String(input);
    if (url.endsWith('/auth/email-otp/challenges')) {
      return new Response(
        JSON.stringify({
          challengeId: 'otp_test',
          expiresInSeconds,
          emailDispatched: false,
          devCode: '123456',
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }
    if (url.endsWith('/auth/email-otp/verify')) {
      const body = JSON.parse(init?.body ?? '{}');
      if (rejectCode && body.code === rejectCode) {
        return new Response(
          JSON.stringify({ detail: { code: 'AUTH_INVALID_CREDENTIAL', title: 'Invalid credentials', detail: 'The code is invalid or expired.' } }),
          { status: 401, headers: { 'Content-Type': 'application/json' } },
        );
      }
      return new Response(
        JSON.stringify({
          sessionPublicId: 'ses_test',
          workspaceId: '00000000-0000-0000-0000-00000000000b',
          authorizationGeneration: 1,
          expiresAt: '2026-12-31T00:00:00Z',
        }),
        {
          status: 200,
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': 'csrf-test' },
        },
      );
    }
    return new Response(JSON.stringify({ items: [], page: { hasMore: false, nextCursor: '' } }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  });
}

async function submitEmailOtp(wrapper, code = '123456', email = 'dev-user@edgemint.local') {
  await wrapper.get('[data-testid="login-method-otp"]').trigger('click');
  await wrapper.get('[data-testid="login-email"]').setValue(email);
  await wrapper.get('[data-testid="login-email-form"]').trigger('submit');
  await vi.waitFor(() => {
    expect(wrapper.find('[data-testid="login-otp"]').exists()).toBe(true);
  });
  await wrapper.get('[data-testid="login-otp"]').setValue(code);
  await wrapper.get('[data-testid="login-otp-form"]').trigger('submit');
}

describe('customer-portal shell', () => {
  it('renders login journey without provider tokens in the DOM', async () => {
    await renderApp('/login');
    expect(document.body.textContent).toMatch(/sign in/i);
    expect(document.querySelector('[data-testid="login-admin-entry"]')).toBeNull();
    expect(document.body.textContent).not.toContain('Admin sign-in');
    expect(document.body.textContent).not.toContain('Admin login');
    expect(document.body.textContent).not.toContain('Continue with SSO');
    expect(document.body.textContent).toContain('Password');
    expect(document.body.textContent).toContain('One-time code');
    expect(document.body.textContent).toContain('opaque BFF cookie');
    expect(document.body.textContent?.toLowerCase()).not.toContain('access_token');
    expect(document.body.textContent?.toLowerCase()).not.toContain('id_token');
    expect(document.querySelector('[data-testid="login-email"]')).toBeTruthy();
  });

  it('tells the user about the 1500 FIBON bonus after sign-in', async () => {
    vi.stubGlobal('fetch', otpFetchMock());
    const { wrapper } = await renderApp('/login');
    await submitEmailOtp(wrapper);
    await vi.waitFor(() => {
      expect(wrapper.find('[data-testid="welcome-bonus"]').exists()).toBe(true);
    });
    expect(wrapper.get('#welcome-bonus-title').text()).toBe('We added 1,500 FIBON to your account');
    expect(wrapper.text()).toContain('1,500');
    expect(wrapper.text()).toContain('FIBON');
    await wrapper.get('[data-testid="welcome-bonus-continue"]').trigger('click');
    expect(wrapper.find('[data-testid="welcome-bonus"]').exists()).toBe(false);
    expect(sessionStorage.getItem('edgemint.welcome-bonus')).toBe('seen');
    expect(document.body.classList.contains('fn-bonus-open')).toBe(false);
    expect(localStorage.getItem('edgemint.welcome-bonus.seen-accounts')).toContain('dev-user@edgemint.local');
  });

  it('shows the welcome bonus only on the first sign-in for that account', async () => {
    vi.stubGlobal('fetch', otpFetchMock());
    const first = await renderApp('/login');
    await submitEmailOtp(first.wrapper);
    await vi.waitFor(() => {
      expect(first.wrapper.find('[data-testid="welcome-bonus"]').exists()).toBe(true);
    });
    await first.wrapper.get('[data-testid="welcome-bonus-continue"]').trigger('click');
    await session.logout();
    first.wrapper.unmount();

    const second = await renderApp('/login');
    await submitEmailOtp(second.wrapper);
    await vi.waitFor(() => {
      expect(session.authenticated).toBe(true);
    });
    expect(second.wrapper.find('[data-testid="welcome-bonus"]').exists()).toBe(false);
    await session.logout();
    second.wrapper.unmount();

    const other = await renderApp('/login');
    await submitEmailOtp(other.wrapper, '123456', 'other@edgemint.local');
    await vi.waitFor(() => {
      expect(other.wrapper.find('[data-testid="welcome-bonus"]').exists()).toBe(true);
    });
    other.wrapper.unmount();
  });

  it('redirects authenticated users away from login after email OTP', async () => {
    vi.stubGlobal('fetch', otpFetchMock());

    const { wrapper } = await renderApp('/login');
    await submitEmailOtp(wrapper);
    await vi.waitFor(() => {
      expect(session.authenticated).toBe(true);
    });
    await vi.waitFor(() => {
      expect(document.body.textContent).toMatch(/overview/i);
    });
  });

  it('signs in with the development password', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input, init) => {
        const url = String(input);
        if (url.endsWith('/auth/email-password')) {
          const body = JSON.parse(init?.body ?? '{}');
          if (body.password !== 'edgemint-dev') {
            return new Response(
              JSON.stringify({
                detail: {
                  code: 'AUTH_INVALID_CREDENTIAL',
                  title: 'Invalid credentials',
                  detail: 'The email or password is incorrect.',
                },
              }),
              { status: 401, headers: { 'Content-Type': 'application/json' } },
            );
          }
          return new Response(
            JSON.stringify({
              sessionPublicId: 'ses_password',
              workspaceId: '00000000-0000-0000-0000-00000000000b',
              authorizationGeneration: 1,
              expiresAt: '2026-12-31T00:00:00Z',
            }),
            {
              status: 200,
              headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': 'csrf-test' },
            },
          );
        }
        return new Response(JSON.stringify({ items: [], page: { hasMore: false, nextCursor: '' } }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }),
    );
    const { wrapper } = await renderApp('/login');
    expect(wrapper.get('[data-testid="login-email"]').element.value).toBe('');
    expect(wrapper.find('[data-testid="login-dev-password"]').exists()).toBe(false);
    expect(document.body.textContent).not.toContain('Development password');
    expect(document.body.textContent).not.toContain('dev-user@edgemint.local');
    await wrapper.get('[data-testid="login-email"]').setValue('dev-user@edgemint.local');
    await wrapper.get('[data-testid="login-password"]').setValue('edgemint-dev');
    await wrapper.get('[data-testid="login-password-form"]').trigger('submit');
    await vi.waitFor(() => {
      expect(session.authenticated).toBe(true);
    });
    await vi.waitFor(() => {
      expect(document.body.textContent).toMatch(/overview/i);
    });
  });

  it('keeps the customer session when the admin console handoff fails', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input) => {
        const url = String(input);
        if (url.endsWith('/auth/email-password')) {
          return new Response(
            JSON.stringify({
              sessionPublicId: 'ses_admin',
              workspaceId: '00000000-0000-0000-0000-00000000000b',
              authorizationGeneration: 1,
              expiresAt: '2026-12-31T00:00:00Z',
              operationsAdmin: true,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': 'csrf-test' } },
          );
        }
        if (url.endsWith('/auth/operations-handoff')) {
          return new Response(
            JSON.stringify({ detail: { code: 'OIDC_BFF_NOT_CONFIGURED', title: 'Unavailable', detail: 'Handoff unavailable.' } }),
            { status: 503, headers: { 'Content-Type': 'application/json' } },
          );
        }
        return new Response(JSON.stringify({ items: [], page: { hasMore: false, nextCursor: '' } }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }),
    );
    const { wrapper } = await renderApp('/login');
    await wrapper.get('[data-testid="login-email"]').setValue('dev-user@edgemint.local');
    await wrapper.get('[data-testid="login-password"]').setValue('edgemint-dev');
    await wrapper.get('[data-testid="login-password-form"]').trigger('submit');
    await vi.waitFor(() => {
      expect(session.authenticated).toBe(true);
    });
    expect(session.operationsAdmin).toBe(true);
    expect(session.operationsConsoleError).toBeTruthy();
    await vi.waitFor(() => {
      expect(document.body.textContent).toMatch(/admin console could not be opened/i);
    });
  });

  it('stays on login when the password is rejected', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input) => {
        const url = String(input);
        if (url.endsWith('/auth/email-password')) {
          return new Response(
            JSON.stringify({
              detail: {
                code: 'AUTH_INVALID_CREDENTIAL',
                title: 'Invalid credentials',
                detail: 'The email or password is incorrect.',
              },
            }),
            { status: 401, headers: { 'Content-Type': 'application/json' } },
          );
        }
        return new Response(JSON.stringify({}), { status: 200, headers: { 'Content-Type': 'application/json' } });
      }),
    );
    const { wrapper } = await renderApp('/login');
    await wrapper.get('[data-testid="login-email"]').setValue('dev-user@edgemint.local');
    await wrapper.get('[data-testid="login-password"]').setValue('wrong-password');
    await wrapper.get('[data-testid="login-password-form"]').trigger('submit');
    await vi.waitFor(() => {
      expect(document.body.textContent).toContain('The email or password is incorrect.');
    });
    expect(session.authenticated).toBe(false);
    expect(wrapper.find('[data-testid="login-password"]').exists()).toBe(true);
  });

  it('splits the sign-in code into two blocks of three cells', async () => {
    vi.stubGlobal('fetch', otpFetchMock());
    const { wrapper } = await renderApp('/login');
    await wrapper.get('[data-testid="login-method-otp"]').trigger('click');
    await wrapper.get('[data-testid="login-email"]').setValue('dev-user@edgemint.local');
    await wrapper.get('[data-testid="login-email-form"]').trigger('submit');
    await vi.waitFor(() => {
      expect(wrapper.find('[data-testid="login-otp"]').exists()).toBe(true);
    });
    const groups = wrapper.findAll('[data-testid="login-otp-group"]');
    expect(groups).toHaveLength(2);
    expect(groups[0].findAll('[data-testid="login-otp-cell"]')).toHaveLength(3);
    expect(groups[1].findAll('[data-testid="login-otp-cell"]')).toHaveLength(3);
    await wrapper.get('[data-testid="login-otp"]').setValue('123456');
    expect(wrapper.findAll('[data-testid="login-otp-cell"]').map((cell) => cell.text())).toEqual([
      '1',
      '2',
      '3',
      '4',
      '5',
      '6',
    ]);
  });

  it('counts down the one-time code and disables sign-in after it expires', async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-07T12:00:00Z'));
    vi.stubGlobal('fetch', otpFetchMock());
    const { wrapper } = await renderApp('/login');
    await wrapper.get('[data-testid="login-method-otp"]').trigger('click');
    await wrapper.get('[data-testid="login-email"]').setValue('dev-user@edgemint.local');
    await wrapper.get('[data-testid="login-email-form"]').trigger('submit');
    await flushPromises();

    expect(wrapper.get('[data-testid="otp-expiry-clock"]').text()).toBe('2:00');
    expect(wrapper.get('[data-testid="login-verify"]').attributes('disabled')).toBeUndefined();

    await vi.advanceTimersByTimeAsync(1000);
    expect(wrapper.get('[data-testid="otp-expiry-clock"]').text()).toBe('1:59');

    await vi.advanceTimersByTimeAsync(119_000);
    expect(wrapper.find('[data-testid="otp-expiry-clock"]').exists()).toBe(false);
    expect(wrapper.get('[data-testid="otp-expiry-timer"]').text()).toContain('This code has expired');
    expect(wrapper.get('[data-testid="login-verify"]').attributes('disabled')).toBeDefined();

    await wrapper.get('[data-testid="login-resend"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-testid="otp-expiry-clock"]').text()).toBe('2:00');
    expect(wrapper.get('[data-testid="login-verify"]').attributes('disabled')).toBeUndefined();
  });

  it('stays on login when the one-time code is rejected', async () => {
    vi.stubGlobal('fetch', otpFetchMock({ rejectCode: '000000' }));
    const { wrapper } = await renderApp('/login');
    await submitEmailOtp(wrapper, '000000');
    await vi.waitFor(() => {
      expect(document.body.textContent).toContain('The code is invalid or expired.');
    });
    expect(session.authenticated).toBe(false);
    const input = wrapper.get('[data-testid="login-otp"]');
    expect(input.element.value).toBe('000000');
    expect(document.activeElement).toBe(input.element);
    expect(input.element.selectionStart).toBe(0);
    expect(input.element.selectionEnd).toBe(6);

    input.element.setSelectionRange(0, 0);
    await input.trigger('keydown', { key: 'Backspace' });
    expect(input.element.value).toBe('00000');
    expect(wrapper.findAll('[data-testid="login-otp-cell"]').map((cell) => cell.text()).join('')).toBe('00000');
    expect(document.body.textContent).not.toContain('The code is invalid or expired.');

    input.element.value = '123456';
    input.element.setSelectionRange(6, 6);
    await input.trigger('input');
    await wrapper.get('[data-testid="login-otp-form"]').trigger('submit');
    await vi.waitFor(() => {
      expect(session.authenticated).toBe(true);
    });
  });

  it('asks for the password only after the emailed code is confirmed', async () => {
    const calls = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input, init) => {
        const url = String(input);
        if (url.endsWith('/auth/email-signup')) {
          const body = JSON.parse(init?.body ?? '{}');
          calls.push('signup');
          if (body.email !== 'new-user@example.com' || 'password' in body) {
            return new Response(
              JSON.stringify({
                detail: {
                  code: 'AUTH_INVALID_CREDENTIAL',
                  title: 'Invalid credentials',
                  detail: 'Could not create the account.',
                },
              }),
              { status: 422, headers: { 'Content-Type': 'application/json' } },
            );
          }
          return new Response(
            JSON.stringify({ challengeId: 'otp_signup', expiresInSeconds: 120, emailDispatched: true }),
            { status: 202, headers: { 'Content-Type': 'application/json' } },
          );
        }
        if (url.endsWith('/auth/email-signup/verify')) {
          const body = JSON.parse(init?.body ?? '{}');
          calls.push(`verify:${body.code}`);
          expect(body.challengeId).toBe('otp_signup');
          expect(body.email).toBe('new-user@example.com');
          if (body.code !== '246810') {
            return new Response(
              JSON.stringify({
                detail: {
                  code: 'AUTH_INVALID_CREDENTIAL',
                  title: 'Invalid credentials',
                  detail: 'The code is invalid or expired.',
                },
              }),
              { status: 401, headers: { 'Content-Type': 'application/json' } },
            );
          }
          return new Response(JSON.stringify({ signupToken: 'grant_token_signup_0001', expiresInSeconds: 900 }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (url.endsWith('/auth/email-signup/complete')) {
          const body = JSON.parse(init?.body ?? '{}');
          calls.push(`complete:${body.password}`);
          expect(body.email).toBe('new-user@example.com');
          expect(body.signupToken).toBe('grant_token_signup_0001');
          return new Response(
            JSON.stringify({
              sessionPublicId: 'ses_signup',
              workspaceId: '00000000-0000-0000-0000-00000000000b',
              authorizationGeneration: 1,
              expiresAt: '2026-12-31T00:00:00Z',
              role: 'customer',
            }),
            {
              status: 201,
              headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': 'csrf-test' },
            },
          );
        }
        return new Response(JSON.stringify({ items: [], page: { hasMore: false, nextCursor: '' } }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }),
    );
    const { wrapper } = await renderApp('/login');
    await wrapper.get('[data-testid="login-show-signup"]').trigger('click');
    expect(document.body.textContent).toContain('Create account');
    expect(wrapper.get('[data-testid="login-email"]').element.value).toBe('');
    expect(wrapper.find('[data-testid="login-password"]').exists()).toBe(false);
    await wrapper.get('[data-testid="login-email"]').setValue('new-user@example.com');
    await wrapper.get('[data-testid="login-signup-form"]').trigger('submit');
    await vi.waitFor(() => {
      expect(wrapper.find('[data-testid="login-signup-otp"]').exists()).toBe(true);
    });
    expect(document.body.textContent).toContain('We sent a 6-digit code to new-user@example.com');
    expect(wrapper.find('[data-testid="login-dev-code"]').exists()).toBe(false);
    expect(session.authenticated).toBe(false);

    await wrapper.get('[data-testid="login-signup-otp"]').setValue('000000');
    await wrapper.get('[data-testid="login-signup-code-form"]').trigger('submit');
    await vi.waitFor(() => {
      expect(document.body.textContent).toContain('The code is invalid or expired.');
    });
    expect(session.authenticated).toBe(false);

    await wrapper.get('[data-testid="login-signup-otp"]').setValue('246810');
    await wrapper.get('[data-testid="login-signup-code-form"]').trigger('submit');
    await vi.waitFor(() => {
      expect(wrapper.find('[data-testid="login-signup-password-form"]').exists()).toBe(true);
    });
    expect(session.authenticated).toBe(false);
    expect(document.body.textContent).toContain('new-user@example.com is confirmed');
    expect(wrapper.get('[data-testid="login-password-rules"]').text()).toContain('At least 8 characters');
    expect(wrapper.get('[data-testid="login-password-rules"] li').classes()).not.toContain('is-met');

    await wrapper.get('[data-testid="login-password"]').setValue('short');
    await wrapper.get('[data-testid="login-confirm-password"]').setValue('short');
    await wrapper.get('[data-testid="login-signup-password-form"]').trigger('submit');
    expect(document.body.textContent).toContain('Use at least 8 characters.');
    expect(calls).toEqual(['signup', 'verify:000000', 'verify:246810']);
    await wrapper.get('[data-testid="login-password"]').setValue('new-password');
    expect(wrapper.get('[data-testid="login-password-rules"] li').classes()).toContain('is-met');
    await wrapper.get('[data-testid="login-confirm-password"]').setValue('other-password');
    await wrapper.get('[data-testid="login-signup-password-form"]').trigger('submit');
    expect(document.body.textContent).toContain('Passwords do not match.');
    expect(session.authenticated).toBe(false);

    await wrapper.get('[data-testid="login-confirm-password"]').setValue('new-password');
    await wrapper.get('[data-testid="login-signup-password-form"]').trigger('submit');
    await vi.waitFor(() => {
      expect(session.authenticated).toBe(true);
    });
    expect(calls).toEqual(['signup', 'verify:000000', 'verify:246810', 'complete:new-password']);
    await vi.waitFor(() => {
      expect(document.body.textContent).toMatch(/overview/i);
    });
  });

  it('resets a password from the sign-in form without showing a default password', async () => {
    const calls = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input, init) => {
        const url = String(input);
        if (url.endsWith('/auth/email-password/reset')) {
          const body = JSON.parse(init?.body ?? '{}');
          calls.push('reset');
          expect(body).toEqual({ email: 'person@example.com' });
          return new Response(
            JSON.stringify({ challengeId: 'otp_reset', expiresInSeconds: 120, emailDispatched: true }),
            { status: 202, headers: { 'Content-Type': 'application/json' } },
          );
        }
        if (url.endsWith('/auth/email-password/reset/verify')) {
          const body = JSON.parse(init?.body ?? '{}');
          calls.push(`verify:${body.code}`);
          expect(body.challengeId).toBe('otp_reset');
          if (body.code !== '135790') {
            return new Response(
              JSON.stringify({
                detail: {
                  code: 'AUTH_INVALID_CREDENTIAL',
                  title: 'Invalid credentials',
                  detail: 'The code is invalid or expired.',
                },
              }),
              { status: 401, headers: { 'Content-Type': 'application/json' } },
            );
          }
          return new Response(JSON.stringify({ resetToken: 'grant_token_reset_0001', expiresInSeconds: 900 }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (url.endsWith('/auth/email-password/reset/complete')) {
          const body = JSON.parse(init?.body ?? '{}');
          calls.push(`complete:${body.password}`);
          expect(body.resetToken).toBe('grant_token_reset_0001');
          return new Response(
            JSON.stringify({
              sessionPublicId: 'ses_reset',
              workspaceId: '00000000-0000-0000-0000-00000000000b',
              authorizationGeneration: 1,
              expiresAt: '2026-12-31T00:00:00Z',
              role: 'customer',
            }),
            {
              status: 200,
              headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': 'csrf-test' },
            },
          );
        }
        return new Response(JSON.stringify({ items: [], page: { hasMore: false, nextCursor: '' } }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }),
    );
    const { wrapper } = await renderApp('/login');
    expect(document.body.textContent).toContain('Forgot password?');
    expect(document.body.textContent).not.toContain('Development password');
    expect(document.body.textContent).not.toContain('edgemint-dev');
    await wrapper.get('[data-testid="login-show-reset"]').trigger('click');
    expect(document.body.textContent).toContain('Reset password');
    expect(wrapper.get('[data-testid="login-email"]').element.value).toBe('');
    expect(wrapper.find('[data-testid="login-password"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="login-dev-password"]').exists()).toBe(false);
    await wrapper.get('[data-testid="login-email"]').setValue('person@example.com');
    await wrapper.get('[data-testid="login-reset-form"]').trigger('submit');
    await vi.waitFor(() => {
      expect(wrapper.find('[data-testid="login-reset-otp"]').exists()).toBe(true);
    });
    expect(document.body.textContent).toContain('We sent a 6-digit code to person@example.com');
    expect(wrapper.find('[data-testid="login-dev-code"]').exists()).toBe(false);
    expect(session.authenticated).toBe(false);
    await wrapper.get('[data-testid="login-reset-otp"]').setValue('135790');
    await wrapper.get('[data-testid="login-reset-code-form"]').trigger('submit');
    await vi.waitFor(() => {
      expect(wrapper.find('[data-testid="login-reset-password-form"]').exists()).toBe(true);
    });
    expect(document.body.textContent).toContain('person@example.com is confirmed');
    expect(document.body.textContent).not.toContain('edgemint-dev');
    await wrapper.get('[data-testid="login-password"]').setValue('fresh-password');
    await wrapper.get('[data-testid="login-confirm-password"]').setValue('fresh-password');
    await wrapper.get('[data-testid="login-reset-password-form"]').trigger('submit');
    await vi.waitFor(() => {
      expect(session.authenticated).toBe(true);
    });
    expect(calls).toEqual(['reset', 'verify:135790', 'complete:fresh-password']);
  });
});
