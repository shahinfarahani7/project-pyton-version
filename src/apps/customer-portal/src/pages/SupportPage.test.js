import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { portalApi } from '../api/client';
import { session } from '../auth/session';
import SupportPage from './SupportPage.vue';

describe('support page', () => {
  afterEach(() => {
    session.authenticated = false;
    vi.restoreAllMocks();
  });

  it('asks for a subject before calling the API', async () => {
    session.authenticated = true;
    vi.spyOn(portalApi, 'currentPrincipal').mockResolvedValue({ email: 'ada@example.com' });
    const send = vi.spyOn(portalApi, 'sendSupportMessage').mockResolvedValue({ accepted: true });
    const wrapper = mount(SupportPage);
    await flushPromises();

    expect(wrapper.text()).toContain('support@fibonai.app');
    expect(wrapper.text()).toContain('ada@example.com');
    await wrapper.get('[data-testid="support-form"]').trigger('submit');
    expect(wrapper.get('[data-testid="support-error"]').text()).toContain('Enter a subject');
    expect(send).not.toHaveBeenCalled();
  });

  it('sends the message and shows that it was accepted', async () => {
    session.authenticated = true;
    vi.spyOn(portalApi, 'currentPrincipal').mockResolvedValue({ email: 'ada@example.com' });
    const send = vi.spyOn(portalApi, 'sendSupportMessage').mockResolvedValue({ accepted: true });
    const wrapper = mount(SupportPage);
    await flushPromises();

    await wrapper.get('[data-testid="support-subject"]').setValue('Invoice question');
    await wrapper.get('[data-testid="support-message"]').setValue('The March invoice looks wrong.');
    await wrapper.get('[data-testid="support-form"]').trigger('submit');
    await flushPromises();

    expect(send).toHaveBeenCalledWith({
      subject: 'Invoice question',
      message: 'The March invoice looks wrong.',
    });
    expect(wrapper.get('[data-testid="support-sent"]').text()).toContain('Message sent');
  });

  it('explains when support email is not configured', async () => {
    session.authenticated = true;
    vi.spyOn(portalApi, 'currentPrincipal').mockResolvedValue({ email: 'ada@example.com' });
    vi.spyOn(portalApi, 'sendSupportMessage').mockRejectedValue(new Error('SUPPORT_EMAIL_UNAVAILABLE'));
    const wrapper = mount(SupportPage);
    await flushPromises();

    await wrapper.get('[data-testid="support-subject"]').setValue('Hello');
    await wrapper.get('[data-testid="support-message"]').setValue('Is anyone there?');
    await wrapper.get('[data-testid="support-form"]').trigger('submit');
    await flushPromises();

    expect(wrapper.get('[data-testid="support-error"]').text()).toContain('Support email is not configured');
  });
});
