import { flushPromises, mount } from '@vue/test-utils';
import { createMemoryHistory, createRouter } from 'vue-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { opsApi } from '../api/client';
import WorkerLogsPage from './WorkerLogsPage.vue';

afterEach(() => {
  vi.restoreAllMocks();
  document.body.innerHTML = '';
});

async function render(path = '/worker-logs') {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/worker-logs', component: WorkerLogsPage }],
  });
  await router.push(path);
  await router.isReady();
  const wrapper = mount(WorkerLogsPage, { global: { plugins: [router] }, attachTo: document.body });
  await flushPromises();
  return { wrapper, router };
}

const verifyFailed = {
  id: '01930000-0000-7000-8000-000000000001',
  deviceId: 'dev_1',
  appVersion: '5.0.11',
  occurredAt: '2026-11-29T08:00:00+00:00',
  receivedAt: '2026-11-29T08:00:05+00:00',
  level: 'error',
  phase: 'MODEL',
  eventCode: 'model.verify.failed',
  outcome: 'failure',
  message: 'Model artifact failed verification and was quarantined',
  errorType: null,
  errorCode: 'MODEL_INTEGRITY_SHA_MISMATCH',
  stackTrace: '#0 ResumableModelDownload._verify',
  assignmentId: null,
  taskType: null,
  durationMs: 1830,
  attributes: { expectedBytes: 100, actualBytes: 99, hashPrefix: '1eb7b4f7' },
  sequence: 4,
};

describe('WorkerLogsPage', () => {
  it('lists events, passes route filters to the API and opens the detail drawer', async () => {
    const workerLogs = vi.spyOn(opsApi, 'workerLogs').mockResolvedValue({
      items: [verifyFailed],
      page: { limit: 100, hasMore: false, nextBeforeId: null },
    });
    const { wrapper } = await render('/worker-logs?deviceId=dev_1&level=error');

    expect(workerLogs).toHaveBeenCalledWith(
      expect.objectContaining({ deviceId: 'dev_1', level: 'error', limit: 100 }),
    );
    const rows = wrapper.findAll('[data-table="worker-logs"] tbody tr');
    expect(rows).toHaveLength(1);
    expect(rows[0].text()).toContain('model.verify.failed');
    expect(rows[0].text()).toContain('MODEL_INTEGRITY_SHA_MISMATCH');
    expect(rows[0].text()).toContain('1.8 s');

    await rows[0].trigger('click');
    const drawer = wrapper.find('[data-section="event-detail"]');
    expect(drawer.exists()).toBe(true);
    expect(drawer.text()).toContain('#0 ResumableModelDownload._verify');
    expect(drawer.text()).toContain('"hashPrefix": "1eb7b4f7"');
    wrapper.unmount();
  });

  it('pages back with the cursor returned by the server', async () => {
    const workerLogs = vi
      .spyOn(opsApi, 'workerLogs')
      .mockResolvedValueOnce({ items: [verifyFailed], page: { hasMore: true, nextBeforeId: verifyFailed.id } })
      .mockResolvedValueOnce({
        items: [{ ...verifyFailed, id: 'older', eventCode: 'model.download.started', level: 'info' }],
        page: { hasMore: false, nextBeforeId: null },
      });
    const { wrapper } = await render();
    await wrapper.findAll('button').find((b) => b.text() === 'Load older events').trigger('click');
    await flushPromises();
    expect(workerLogs).toHaveBeenLastCalledWith(expect.objectContaining({ beforeId: verifyFailed.id }));
    expect(wrapper.findAll('[data-table="worker-logs"] tbody tr')).toHaveLength(2);
    wrapper.unmount();
  });

  it('shows grouped recent errors and the model install funnel, and drills into a group', async () => {
    vi.spyOn(opsApi, 'workerLogs').mockResolvedValue({ items: [], page: { hasMore: false } });
    const summary = vi.spyOn(opsApi, 'workerLogsSummary').mockResolvedValue({
      window: '24h',
      totals: { error: 7, info: 40 },
      groups: [
        {
          phase: 'MODEL',
          code: 'MODEL_DOWNLOAD_HTTP',
          occurrences: 5,
          devices: 3,
          appVersions: ['5.0.10', '5.0.11'],
          firstSeen: '2026-11-29T07:00:00+00:00',
          lastSeen: '2026-11-29T08:00:00+00:00',
          sampleMessage: 'Model download failed',
          sampleEventId: verifyFailed.id,
        },
      ],
      modelFunnel: {
        steps: [
          { step: 'downloadStarted', eventCode: 'model.download.started', devices: 10 },
          { step: 'downloadCompleted', eventCode: 'model.download.completed', devices: 7 },
          { step: 'verifyPassed', eventCode: 'model.verify.passed', devices: 7 },
          { step: 'activateSucceeded', eventCode: 'model.activate.succeeded', devices: 6 },
          { step: 'ready', eventCode: 'model.ready', devices: 6 },
        ],
        failures: { 'model.download.failed': 3 },
      },
    });
    const { wrapper, router } = await render('/worker-logs?tab=errors&window=7d');

    expect(summary).toHaveBeenCalledWith(expect.objectContaining({ window: '7d' }));
    const funnel = wrapper.find('[data-section="model-funnel"]');
    expect(funnel.text()).toContain('Download started');
    expect(funnel.text()).toContain('10');
    expect(funnel.text()).toContain('model.download.failed · 3 device(s)');
    const group = wrapper.find('[data-table="worker-log-groups"] tbody tr');
    expect(group.text()).toContain('MODEL_DOWNLOAD_HTTP');
    expect(group.text()).toContain('5.0.10, 5.0.11');

    await group.trigger('click');
    await flushPromises();
    expect(router.currentRoute.value.query).toMatchObject({ tab: 'events', phase: 'MODEL', errorCode: 'MODEL_DOWNLOAD_HTTP' });
    expect(opsApi.workerLogs).toHaveBeenLastCalledWith(
      expect.objectContaining({ phase: 'MODEL', errorCode: 'MODEL_DOWNLOAD_HTTP' }),
    );
    wrapper.unmount();
  });

  it('shows the API error', async () => {
    vi.spyOn(opsApi, 'workerLogs').mockRejectedValue(new Error('Authentication required'));
    const { wrapper } = await render();
    expect(wrapper.find('[role="alert"]').text()).toBe('Authentication required');
    wrapper.unmount();
  });
});
