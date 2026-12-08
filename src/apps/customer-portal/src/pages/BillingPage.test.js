import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { portalApi } from '../api/client';
import { session } from '../auth/session';
import BillingPage from './BillingPage.vue';

describe('billing page', () => {
  afterEach(() => {
    session.authenticated = false;
    session.workspaceId = null;
    session.permissions = [];
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('shows credit cards from API money without wallet tiles or invoice rows', async () => {
    session.workspaceId = 'ws-billing';
    session.permissions = ['customer.billing:read'];
    vi.spyOn(portalApi, 'wallets').mockRejectedValue(new Error('missing'));
    vi.spyOn(portalApi, 'fibonPurchaseConfig').mockResolvedValue({ enabled: false });
    vi.spyOn(portalApi, 'balance').mockResolvedValue({
      availableFibonAtomic: 1_284_000,
      reservedFibonAtomic: 48_000,
    });
    vi.spyOn(portalApi, 'usage').mockResolvedValue({
      period: '2026-07',
      computeFibonAtomic: 186_000,
    });
    vi.spyOn(portalApi, 'invoices').mockResolvedValue({
      items: [
        { id: 'inv_dev_open_001', status: 'open', amountFibonAtomic: 420_000 },
        { id: 'inv_dev_paid_002', status: 'paid', amountFibonAtomic: 862_000 },
      ],
    });

    const wrapper = mount(BillingPage);
    await flushPromises();

    expect(wrapper.text()).toContain('Available credit');
    expect(wrapper.text()).toContain('Credit at work');
    expect(wrapper.text()).toContain('128.4 FIBON');
    expect(wrapper.text()).toContain('Frozen');
    expect(wrapper.text()).toContain('4.8 FIBON');
    expect(wrapper.text()).toContain('Held when a task is sent. Charged on success, returned if it fails.');
    expect(wrapper.text()).toContain('18.6 FIBON');
    expect(wrapper.text()).toContain('FIBON');
    expect(wrapper.text()).toContain('2026-07');
    expect(wrapper.text()).toContain('Open invoices');
    expect(wrapper.text()).toContain('Held on open tasks');
    expect(wrapper.text()).not.toContain('Amount due');
    expect(wrapper.text()).toContain('42 FIBON');
    expect(wrapper.text()).not.toContain('86.2 FIBON');
    expect(wrapper.text()).not.toContain('€');
    expect(wrapper.text()).not.toContain('EUR');
    expect(wrapper.text()).not.toContain('inv_dev_open_001');
    expect(wrapper.text()).toContain('Open invoices');
    expect(wrapper.text()).not.toContain('Paid');
    expect(wrapper.text()).not.toContain('Your wallets');
    expect(wrapper.text()).not.toContain('Invoices');
    expect(wrapper.text()).not.toContain('No invoices for this workspace yet.');
    expect(wrapper.find('table').exists()).toBe(false);
    expect(wrapper.text()).not.toContain('Purchased');
    expect(wrapper.text()).not.toContain('Monthly free');
    expect(wrapper.text()).not.toContain('Enterprise');
    expect(wrapper.text()).not.toContain('October 2026');
    expect(wrapper.text()).not.toContain('Add wallet');
    expect(wrapper.text()).not.toContain('Buy FIBON');
  });

  it('buys FIBON in whole cents at the admin price and opens Stripe checkout', async () => {
    session.workspaceId = 'ws-billing';
    session.permissions = ['customer.billing:read'];
    vi.spyOn(portalApi, 'wallets').mockResolvedValue({
      items: [
        {
          id: 'wal_free_monthly',
          kind: 'free_monthly',
          availableFibonAtomic: 15_000_000,
          reservedFibonAtomic: 0,
          periodMonth: '2026-11',
          expires: true,
          builtin: true,
        },
        {
          id: 'wal_paid',
          kind: 'paid',
          availableFibonAtomic: 0,
          reservedFibonAtomic: 0,
          expires: false,
          builtin: true,
        },
      ],
    });
    vi.spyOn(portalApi, 'usage').mockResolvedValue({ period: '2026-11', computeFibonAtomic: 0 });
    vi.spyOn(portalApi, 'invoices').mockResolvedValue({ items: [] });
    vi.spyOn(portalApi, 'fibonPurchaseConfig').mockResolvedValue({
      enabled: true,
      priceMicroUsdPerFibon: 30_000,
      minMicroUsd: 5_000_000,
      maxMicroUsd: 500_000_000,
      currency: 'usd',
    });
    vi.spyOn(portalApi, 'buyFibon').mockResolvedValue({
      id: 'pur_1',
      status: 'pending',
      checkoutUrl: 'https://checkout.stripe.test/cs_1',
    });
    const assign = vi.fn();
    vi.stubGlobal('location', { search: '', assign });

    const wrapper = mount(BillingPage);
    await flushPromises();

    expect(wrapper.text()).toContain('1500 FIBON');
    expect(wrapper.text()).not.toContain('Monthly free');
    expect(wrapper.text()).not.toContain('Your wallets');
    expect(wrapper.text()).not.toContain('Resets monthly');
    expect(wrapper.text()).not.toContain('Never expires');
    expect(wrapper.text()).not.toContain('Invoices');
    expect(wrapper.text()).toContain('$0.03 per FIBON');
    expect(wrapper.text()).not.toContain('Add wallet');

    await wrapper.get('form input').setValue('4.99');
    expect(wrapper.get('form button[type="submit"]').attributes('disabled')).toBeDefined();
    await wrapper.get('form input').setValue('10');
    expect(wrapper.text()).toContain('You get 333.3333 FIBON');
    await wrapper.get('form').trigger('submit');
    await flushPromises();

    expect(portalApi.buyFibon).toHaveBeenCalledWith('ws-billing', 10_000_000, expect.any(String));
    expect(assign).toHaveBeenCalledWith('https://checkout.stripe.test/cs_1');
  });

  it('shows reserved fibon and the open-invoice total from settlement', async () => {
    session.workspaceId = 'ws-billing';
    session.permissions = ['customer.billing:read'];
    vi.spyOn(portalApi, 'fibonPurchaseConfig').mockResolvedValue({ enabled: false });
    vi.spyOn(portalApi, 'wallets').mockResolvedValue({
      items: [
        {
          id: 'wal_primary',
          name: 'Primary',
          availableFibonAtomic: 10_000_000,
          reservedFibonAtomic: 400_000,
          builtin: true,
        },
      ],
    });
    vi.spyOn(portalApi, 'usage').mockResolvedValue({
      period: '2026-11',
      taskCount: 2,
      computeFibonAtomic: 400_000,
    });
    vi.spyOn(portalApi, 'invoices').mockResolvedValue({
      items: [
        {
          id: 'inv_open',
          status: 'open',
          amountFibonAtomic: 400_000,
          period: '2026-11',
          dueDate: '2026-11-14',
        },
        { id: 'inv_paid', status: 'paid', amountFibonAtomic: 400_000, period: '2026-11' },
        { id: 'inv_void', status: 'void', amountFibonAtomic: 400_000, period: '2026-11' },
      ],
    });

    const wrapper = mount(BillingPage);
    await flushPromises();

    expect(wrapper.text()).toContain('1000 FIBON');
    expect(wrapper.text()).toContain('Frozen');
    expect(wrapper.text()).toContain('40 FIBON');
    expect(wrapper.text()).toContain('FIBON');
    expect(wrapper.text()).toContain('2026-11');
    expect(wrapper.text()).toContain('Open invoices');
    expect(wrapper.text()).not.toContain('Paid');
    expect(wrapper.text()).not.toContain('Void');
    expect(wrapper.text()).not.toContain('inv_open');
    expect(wrapper.text()).not.toContain('Your wallets');
    expect(wrapper.text()).not.toContain('€');
  });
});
