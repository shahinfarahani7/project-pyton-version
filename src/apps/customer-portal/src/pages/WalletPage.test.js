import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { portalApi } from '../api/client';
import { session } from '../auth/session';
import AccountPage from './AccountPage.vue';

describe('account page', () => {
  afterEach(() => {
    session.authenticated = false;
    session.workspaceId = null;
    session.sessionPublicId = null;
    session.permissions = [];
    vi.restoreAllMocks();
  });

  it('shows the signed-in name and email on the account page', async () => {
    session.authenticated = true;
    session.sessionPublicId = 'ses_portal';
    session.workspaceId = 'ws-account';
    session.permissions = ['customer.tasks:read'];
    vi.spyOn(portalApi, 'currentPrincipal').mockResolvedValue({
      displayName: 'Dev User',
      email: 'dev-user@edgemint.local',
    });

    const wrapper = mount(AccountPage);
    await flushPromises();

    expect(wrapper.text()).toContain('Dev User');
    expect(wrapper.text()).toContain('dev-user@edgemint.local');
    expect(wrapper.text()).not.toContain('ses_portal');
    expect(wrapper.text()).not.toContain('ws-account');
    expect(wrapper.text()).not.toContain('Session ID');
    expect(wrapper.text()).not.toContain('Workspace ID');
    expect(wrapper.text()).not.toContain('Granted permissions');
    expect(wrapper.text()).not.toContain('customer.tasks:read');
    expect(wrapper.text()).toContain('Reset password');
  });

  it('resets the signed-in password after the emailed code', async () => {
    session.authenticated = true;
    vi.spyOn(portalApi, 'currentPrincipal').mockResolvedValue({
      displayName: 'Dev User',
      email: 'dev-user@edgemint.local',
    });
    const requestPasswordReset = vi.spyOn(session, 'requestPasswordReset').mockResolvedValue({
      challengeId: 'ch_reset',
      devCode: '654321',
    });
    const confirmPasswordReset = vi.spyOn(session, 'confirmPasswordReset').mockResolvedValue({
      resetToken: 'rst_reset',
    });
    const completePasswordReset = vi.spyOn(session, 'completePasswordReset').mockResolvedValue(undefined);

    const wrapper = mount(AccountPage);
    await flushPromises();

    await wrapper.get('[data-testid="account-reset-form"]').trigger('submit');
    await flushPromises();

    expect(requestPasswordReset).toHaveBeenCalledWith({ email: 'dev-user@edgemint.local' });
    expect(wrapper.get('[data-testid="account-reset-dev-code"]').text()).toContain('654321');

    await wrapper.get('[data-testid="account-reset-otp"]').setValue('654321');
    await wrapper.get('[data-testid="account-reset-code-form"]').trigger('submit');
    await flushPromises();

    expect(confirmPasswordReset).toHaveBeenCalledWith({
      email: 'dev-user@edgemint.local',
      challengeId: 'ch_reset',
      code: '654321',
    });

    await wrapper.get('[data-testid="account-reset-password"]').setValue('short');
    await wrapper.get('[data-testid="account-reset-confirm"]').setValue('short');
    await wrapper.get('[data-testid="account-reset-password-form"]').trigger('submit');
    expect(completePasswordReset).not.toHaveBeenCalled();
    expect(wrapper.text()).toContain('Use at least 8 characters.');

    await wrapper.get('[data-testid="account-reset-password"]').setValue('new-password');
    await wrapper.get('[data-testid="account-reset-confirm"]').setValue('other-password');
    await wrapper.get('[data-testid="account-reset-password-form"]').trigger('submit');
    expect(completePasswordReset).not.toHaveBeenCalled();
    expect(wrapper.text()).toContain('Passwords do not match.');

    await wrapper.get('[data-testid="account-reset-confirm"]').setValue('new-password');
    await wrapper.get('[data-testid="account-reset-password-form"]').trigger('submit');
    await flushPromises();

    expect(completePasswordReset).toHaveBeenCalledWith({
      email: 'dev-user@edgemint.local',
      resetToken: 'rst_reset',
      password: 'new-password',
    });
    expect(wrapper.get('[data-testid="account-reset-done"]').text()).toContain(
      'Your password is updated. This session stays signed in.',
    );
  });
});
