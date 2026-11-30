import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { opsApi } from '../api/client';
import { session } from '../auth/session';
import { formatUsdMicro, usdToMicro, wholeFibon } from '../formatFibon';
import AppFibonPage from './AppFibonPage.vue';
import PortalCreditPage from './PortalCreditPage.vue';
import SettingsPage from './SettingsPage.vue';

beforeEach(() => {
  session.permissions = ['operations.read', 'operations.approve'];
});

afterEach(() => {
  vi.restoreAllMocks();
  session.permissions = [];
  document.body.innerHTML = '';
});

async function render(component) {
  const wrapper = mount(component, { attachTo: document.body });
  await flushPromises();
  return wrapper;
}

const portalUser = {
  email: 'buyer@example.com',
  principalId: 'prn_1',
  workspaceId: '00000000-0000-0000-0000-000000000111',
  workspaceName: 'Buyer',
  freeAvailableAtomic: 15_000_000,
  freePeriodMonth: '2026-11',
  paidAvailableAtomic: 2_500,
  reservedAtomic: 0,
};

const baseSettings = {
  fibonPriceMicroUsd: null,
  monthlyFreeFibonAtomic: 15_000_000,
  stripeEnabled: false,
  purchaseMinMicroUsd: 5_000_000,
  purchaseMaxMicroUsd: 500_000_000,
  taskPriceAtomic: 400_000,
  taskRewardAtomic: 300_000,
  maxGrantAtomic: 1_000_000_000,
  stripeSecretKey: { configured: true, last4: 'abcd' },
  stripeWebhookSecret: { configured: false, last4: null },
  stripePublishableKey: { configured: false, last4: null },
  stripeReady: false,
  encryptionConfigured: true,
  fibonAtomicPerToken: 10_000,
};

describe('FIBON amount helpers', () => {
  it('parses USD into integer micro-USD and rejects malformed text', () => {
    expect(usdToMicro('0.03')).toBe(30_000);
    expect(usdToMicro('10')).toBe(10_000_000);
    expect(usdToMicro('0.000001')).toBe(1);
    expect(usdToMicro('0.0000001')).toBeNull();
    expect(usdToMicro('-1')).toBeNull();
    expect(usdToMicro('1e3')).toBeNull();
    expect(formatUsdMicro(30_000)).toBe('$0.03');
    expect(formatUsdMicro(12_500)).toBe('$0.0125');
  });

  it('accepts only whole positive FIBON', () => {
    expect(wholeFibon('100')).toBe(100);
    expect(wholeFibon('1.5')).toBeNull();
    expect(wholeFibon('0')).toBeNull();
    expect(wholeFibon('-3')).toBeNull();
  });
});

describe('portal credit page', () => {
  it('lists free and paid balances and grants whole FIBON with an idempotency key', async () => {
    vi.spyOn(opsApi, 'portalUsers').mockResolvedValue({ items: [portalUser] });
    const grant = vi
      .spyOn(opsApi, 'grantPortalFibon')
      .mockResolvedValue({ id: 'g1', amountAtomic: 1_000_000, reason: 'Support' });
    const wrapper = await render(PortalCreditPage);

    const row = wrapper.find('table[data-table="portal-credit"] tbody tr');
    expect(row.text()).toContain('buyer@example.com');
    expect(row.text()).toContain('1500 FIBON');
    expect(row.text()).toContain('0.25 FIBON');

    const inputs = wrapper.findAll('form input');
    await inputs[0].setValue('1.5');
    await inputs[1].setValue('Support');
    await wrapper.find('form').trigger('submit');
    await flushPromises();
    expect(grant).not.toHaveBeenCalled();
    expect(wrapper.find('[role="alert"]').text()).toContain('whole number');

    await inputs[0].setValue('100');
    await wrapper.find('form').trigger('submit');
    await flushPromises();
    expect(grant).toHaveBeenCalledTimes(1);
    const [workspaceId, body, key] = grant.mock.calls[0];
    expect(workspaceId).toBe(portalUser.workspaceId);
    expect(body).toEqual({ amountFibon: 100, reason: 'Support' });
    expect(key.length).toBeGreaterThanOrEqual(16);
    expect(wrapper.find('[role="status"]').text()).toContain('100 FIBON');
  });

  it('hides the grant form without approve permission', async () => {
    session.permissions = ['operations.read'];
    vi.spyOn(opsApi, 'portalUsers').mockResolvedValue({ items: [portalUser] });
    const wrapper = await render(PortalCreditPage);
    expect(wrapper.find('form').exists()).toBe(false);
    expect(wrapper.text()).toContain('Approver permission');
  });
});

describe('app FIBON page', () => {
  it('shows task earnings plus grants and grants to the selected app account', async () => {
    vi.spyOn(opsApi, 'appAccounts').mockResolvedValue({
      items: [
        {
          principalId: 'prn_app',
          email: 'phone@example.com',
          deviceCount: 2,
          taskCreditsAtomic: 600_000,
          grantsAtomic: 1_000_000,
          balanceAtomic: 1_600_000,
        },
      ],
    });
    const grant = vi.spyOn(opsApi, 'grantAppFibon').mockResolvedValue({ amountAtomic: 50_000 });
    const wrapper = await render(AppFibonPage);
    expect(wrapper.find('tbody tr').text()).toContain('160 FIBON');

    const inputs = wrapper.findAll('form input');
    await inputs[0].setValue('5');
    await inputs[1].setValue('Bonus');
    await wrapper.find('form').trigger('submit');
    await flushPromises();
    expect(grant.mock.calls[0][0]).toBe('prn_app');
    expect(grant.mock.calls[0][1]).toEqual({ amountFibon: 5, reason: 'Bonus' });
  });
});

describe('settings page', () => {
  it('sends only changed settings as integers and never shows stored secrets', async () => {
    vi.spyOn(opsApi, 'platformSettings').mockResolvedValue({ settings: baseSettings, history: [] });
    const update = vi.spyOn(opsApi, 'updatePlatformSettings').mockImplementation(async (patch) => ({
      settings: { ...baseSettings, ...patch, stripeSecretKey: baseSettings.stripeSecretKey },
      history: [
        { key: 'fibon_price_micro_usd', oldValue: { value: null }, newValue: { value: 30_000 }, changedBy: 'ops' },
        { key: 'stripe_webhook_secret', oldValue: null, newValue: { changed: true }, changedBy: 'ops' },
      ],
    }));
    const wrapper = await render(SettingsPage);
    expect(wrapper.text()).toContain('ends in abcd');
    expect(wrapper.find('input[type="password"]').element.value).toBe('');

    const field = (label) =>
      wrapper.findAll('label').find((item) => item.text().startsWith(label)).find('input');
    await field('Price of 1 FIBON').setValue('0.03');
    await field('Reward per task').setValue('35');
    await field('Stripe webhook secret').setValue('whsec_test');
    await wrapper.find('form').trigger('submit');
    await flushPromises();

    expect(update).toHaveBeenCalledWith({
      fibonPriceMicroUsd: 30_000,
      taskRewardAtomic: 350_000,
      stripeWebhookSecret: 'whsec_test',
    });
    const history = wrapper.find('table[data-table="settings-history"]').text();
    expect(history).toContain('30000');
    expect(history).toContain('changed');
    expect(history).not.toContain('whsec_test');
  });

  it('rejects a fractional FIBON amount before calling the API', async () => {
    vi.spyOn(opsApi, 'platformSettings').mockResolvedValue({ settings: baseSettings, history: [] });
    const update = vi.spyOn(opsApi, 'updatePlatformSettings');
    const wrapper = await render(SettingsPage);
    const input = wrapper.findAll('label').find((item) => item.text().startsWith('Task price')).find('input');
    await input.setValue('40.5');
    await wrapper.find('form').trigger('submit');
    await flushPromises();
    expect(update).not.toHaveBeenCalled();
    expect(wrapper.find('[role="alert"]').text()).toContain('Task price');
  });
});
