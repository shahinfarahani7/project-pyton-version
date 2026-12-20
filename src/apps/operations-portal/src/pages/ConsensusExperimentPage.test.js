import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { opsApi } from '../api/client';
import { session } from '../auth/session';
import ConsensusExperimentPage from './ConsensusExperimentPage.vue';

const idle = { run: null, progress: null, running: false, eligibleWorkers: 3 };

const runningStatus = {
  run: {
    runId: 'cex_1',
    status: 'running',
    workspaceId: 'ws',
    totalCases: 100,
    maxOpenTasks: 6,
    startedBy: 'me@example.com',
    stopRequested: false,
    reasonCode: null,
    createdAt: '2026-12-20T08:00:00+00:00',
    finishedAt: null,
  },
  progress: {
    total: 100,
    pending: 80,
    open: 6,
    decided: 12,
    failed: 1,
    cancelled: 1,
    verdicts: { correct_agreement: 10, false_disagreement: 2 },
  },
  running: true,
};

const report = {
  notes: ['Judged lexically against known answers; this is not a semantic accuracy measurement.'],
  categories: {
    arithmetic: { cases: 20, status_decided: 5, correct_agreement: 4, false_disagreement: 1 },
  },
  cases: [
    {
      caseId: 'C021',
      category: 'arithmetic',
      expectedConsensus: 'agree',
      status: 'decided',
      verdict: 'correct_agreement',
      outcome: 'CONSENSUS_REACHED',
      taskId: 'tsk_1',
    },
  ],
};

beforeEach(() => {
  session.authenticated = true;
  session.operatorId = 'me@example.com';
  session.permissions = ['operations.read', 'operations.mutate.low', 'operations.approve'];
  vi.spyOn(opsApi, 'consensusExperimentReport').mockResolvedValue(report);
});

afterEach(() => {
  vi.restoreAllMocks();
  session.operatorId = null;
  session.permissions = [];
  document.body.innerHTML = '';
});

async function render() {
  const wrapper = mount(ConsensusExperimentPage, { attachTo: document.body });
  await flushPromises();
  return wrapper;
}

describe('ConsensusExperimentPage', () => {
  it('starts an experiment from the Start button', async () => {
    vi.spyOn(opsApi, 'consensusExperimentStatus').mockResolvedValue(idle);
    const start = vi.spyOn(opsApi, 'startConsensusExperiment').mockResolvedValue(runningStatus);
    const wrapper = await render();

    expect(wrapper.text()).toContain('No experiment has been run yet.');
    expect(wrapper.find('[data-action="stop"]').attributes('disabled')).toBeDefined();
    await wrapper.find('[data-action="start"]').trigger('click');
    await flushPromises();

    expect(start).toHaveBeenCalledWith({ maxOpenTasks: 6 });
    expect(wrapper.find('[data-section="run-status"]').text()).toContain('cex_1');
    expect(wrapper.find('[data-action="start"]').attributes('disabled')).toBeDefined();
    wrapper.unmount();
  });

  it('shows progress and verdicts, and stops a running experiment', async () => {
    vi.spyOn(opsApi, 'consensusExperimentStatus').mockResolvedValue(runningStatus);
    const stop = vi.spyOn(opsApi, 'stopConsensusExperiment').mockResolvedValue({
      ...runningStatus,
      run: { ...runningStatus.run, status: 'stopping', stopRequested: true },
    });
    const wrapper = await render();

    expect(wrapper.find('[data-field="progress"]').text()).toContain('Decided 12');
    expect(wrapper.find('[data-field="verdicts"]').text()).toContain('False disagreement 2');
    expect(wrapper.find('[data-table="experiment-categories"]').text()).toContain('arithmetic');
    expect(wrapper.find('[data-table="experiment-cases"]').text()).toContain('C021');

    await wrapper.find('[data-action="stop"]').trigger('click');
    await flushPromises();
    expect(stop).toHaveBeenCalledOnce();
    expect(wrapper.find('[data-section="run-status"]').text()).toContain('stopping');
    wrapper.unmount();
  });

  it('explains why a run stopped on its own', async () => {
    vi.spyOn(opsApi, 'consensusExperimentStatus').mockResolvedValue({
      ...runningStatus,
      run: { ...runningStatus.run, status: 'stopped', reasonCode: 'INSUFFICIENT_FUNDS' },
      running: false,
    });
    const wrapper = await render();
    expect(wrapper.find('[data-field="reason"]').text()).toContain('ran out of FIBON');
    wrapper.unmount();
  });

  it('hides Start and Stop without permission and shows the API error', async () => {
    session.permissions = ['operations.read'];
    vi.spyOn(opsApi, 'consensusExperimentStatus').mockRejectedValue(new Error('Upstream service unavailable'));
    const wrapper = await render();
    expect(wrapper.find('[data-action="start"]').exists()).toBe(false);
    expect(wrapper.find('[data-action="stop"]').exists()).toBe(false);
    expect(wrapper.find('[role="alert"]').text()).toBe('Upstream service unavailable');
    wrapper.unmount();
  });

  it('shows that no eligible workers are connected and surfaces a rejected Start', async () => {
    vi.spyOn(opsApi, 'consensusExperimentStatus').mockResolvedValue({
      run: null,
      progress: null,
      running: false,
      eligibleWorkers: 0,
    });
    const start = vi.spyOn(opsApi, 'startConsensusExperiment').mockRejectedValue(
      Object.assign(new Error('No eligible workers connected'), {
        problem: { code: 'NO_ELIGIBLE_WORKERS', detail: 'No eligible workers connected' },
      }),
    );
    const wrapper = await render();
    expect(wrapper.find('[data-field="no-workers"]').text()).toBe('No eligible workers connected');
    await wrapper.find('[data-action="start"]').trigger('click');
    await flushPromises();
    expect(start).toHaveBeenCalledOnce();
    expect(wrapper.find('[role="alert"]').text()).toBe('No eligible workers connected');
    wrapper.unmount();
  });

  it('lists the logs of the run with its filters', async () => {
    vi.spyOn(opsApi, 'consensusExperimentStatus').mockResolvedValue(runningStatus);
    const logs = vi.spyOn(opsApi, 'consensusLogs').mockResolvedValue({
      items: [
        {
          id: 'e1',
          occurredAt: '2026-12-20T08:01:00+00:00',
          level: 'warn',
          component: 'engine',
          eventCode: 'decision.no_consensus',
          message: 'no pair reached the threshold',
          errorCode: 'NO_CONSENSUS',
          taskId: 'tsk_1',
          attributes: { pairs: 3 },
        },
      ],
      page: { hasMore: false },
    });
    const wrapper = await render();
    await wrapper.findAll('[role="tab"]').find((tab) => tab.text() === 'Logs').trigger('click');
    await flushPromises();

    expect(logs).toHaveBeenCalledWith(expect.objectContaining({ runId: 'cex_1', limit: 100 }));
    const row = wrapper.find('[data-table="consensus-logs"] tbody tr');
    expect(row.text()).toContain('decision.no_consensus');
    await row.trigger('click');
    expect(wrapper.find('[data-section="event-detail"]').text()).toContain('"pairs": 3');
    wrapper.unmount();
  });
});
