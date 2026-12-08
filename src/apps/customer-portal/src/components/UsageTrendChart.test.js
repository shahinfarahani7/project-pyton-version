import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { portalApi } from '../api/client';
import { session } from '../auth/session';
import DashboardPage from '../pages/DashboardPage.vue';
import UsageTrendChart from './UsageTrendChart.vue';

describe('UsageTrendChart', () => {
  afterEach(() => {
    session.workspaceId = null;
    session.permissions = [];
    vi.restoreAllMocks();
  });

  it('switches the plotted range between day, week, and month', async () => {
    const wrapper = mount(UsageTrendChart, {
      props: {
        taskItems: [{ createdAt: new Date().toISOString() }],
      },
    });

    expect(wrapper.text()).toContain('Last 7 days');
    expect(wrapper.text()).not.toContain('Success Rate');
    expect(wrapper.findAll('circle.em-line-chart__dot')).toHaveLength(7);

    const dayButton = wrapper.findAll('button').find((button) => button.text() === 'Day');
    await dayButton.trigger('click');
    expect(wrapper.text()).toContain('Today');
    expect(wrapper.text()).toContain('Hourly avg');
    expect(wrapper.findAll('circle.em-line-chart__dot')).toHaveLength(24);

    const monthButton = wrapper.findAll('button').find((button) => button.text() === 'Month');
    await monthButton.trigger('click');
    expect(wrapper.text()).toContain('Last 30 days');
    expect(wrapper.find('.em-chart-card__summary').text()).toMatch(/–/);
    expect(wrapper.findAll('circle.em-line-chart__dot')).toHaveLength(0);
    expect(wrapper.find('path.em-line-chart__line').exists()).toBe(false);
    expect(wrapper.findAll('rect.em-bar-chart__bar').length).toBeGreaterThan(0);
    const monthTicks = wrapper.findAll('.em-line-chart__xtick');
    expect(monthTicks.length).toBeGreaterThanOrEqual(4);
    expect(monthTicks.length).toBeLessThanOrEqual(5);
    expect(monthTicks[0].find('.em-line-chart__xlabel').text()).toMatch(/\d/);
    expect(monthTicks.at(-1).find('.em-line-chart__xlabel').text()).toMatch(/\d/);
  });

  it('renders x-axis labels as readable html outside the scaled svg', async () => {
    const wrapper = mount(UsageTrendChart, {
      props: {
        taskItems: [{ createdAt: new Date().toISOString() }],
      },
    });

    const ticks = wrapper.findAll('.em-line-chart__xtick');
    expect(ticks).toHaveLength(7);
    expect(wrapper.findAll('svg .em-line-chart__xlabel')).toHaveLength(0);
    expect(ticks.every((tick) => tick.find('.em-line-chart__xlabel').element.tagName === 'SPAN')).toBe(true);
    expect(ticks.every((tick) => tick.find('.em-line-chart__xsub').exists())).toBe(true);

    const lefts = ticks.map((tick) => Number.parseFloat(tick.attributes('style').match(/left:\s*([\d.]+)%/)[1]));
    expect(lefts[0]).toBeGreaterThan(0);
    expect(lefts.every((value, index) => index === 0 || value > lefts[index - 1])).toBe(true);

    const dayButton = wrapper.findAll('button').find((button) => button.text() === 'Day');
    await dayButton.trigger('click');
    const dayTicks = wrapper.findAll('.em-line-chart__xtick');
    expect(dayTicks.length).toBeGreaterThan(0);
    expect(dayTicks.length).toBeLessThan(24);
  });

  it('shows success rate, failed tasks, and a bar chart', async () => {
    session.workspaceId = null;
    const wrapper = mount(DashboardPage, {
      global: { stubs: { RouterLink: true } },
    });
    await wrapper.vm.$nextTick();

    expect(wrapper.text()).toContain('Success rate');
    expect(wrapper.text()).toContain('Failed rate');
    expect(wrapper.text()).not.toContain('Failed tasks');
    expect(wrapper.text()).toContain('Day');
    expect(wrapper.text()).toContain('Week');
    expect(wrapper.text()).toContain('Month');
    expect(wrapper.findAll('rect.em-bar-chart__bar').length).toBeGreaterThan(0);
    expect(wrapper.find('path.em-line-chart__line').exists()).toBe(false);
    expect(wrapper.text()).not.toContain('Workspace ID');
    expect(wrapper.text()).not.toContain('Session ID');
  });

  it('shows failed rate as a share of loaded tasks', async () => {
    session.workspaceId = 'ws-dashboard';
    session.permissions = ['customer.tasks:read'];
    vi.spyOn(portalApi, 'usage').mockResolvedValue({ period: '2026-12' });
    vi.spyOn(portalApi, 'balance').mockResolvedValue({
      availableFibonAtomic: 0,
      reservedFibonAtomic: 0,
    });
    vi.spyOn(portalApi, 'tasks').mockResolvedValue({
      items: [
        { id: '1', lifecycleStatus: 'succeeded', createdAt: new Date().toISOString() },
        { id: '2', lifecycleStatus: 'failed', createdAt: new Date().toISOString() },
        { id: '3', lifecycleStatus: 'failed', createdAt: new Date().toISOString() },
        { id: '4', lifecycleStatus: 'running', createdAt: new Date().toISOString() },
      ],
    });

    const wrapper = mount(DashboardPage, {
      global: { stubs: { RouterLink: true } },
    });
    await flushPromises();

    const failedCard = wrapper.findAll('.stat-card').find((card) => card.text().includes('Failed rate'));
    expect(failedCard.text()).toContain('50%');
    expect(failedCard.text()).toContain('2 of loaded tasks');
    expect(wrapper.text()).toContain('25%');
  });
});
