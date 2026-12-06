import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { portalApi } from '../api/client';
import { session } from '../auth/session';
import FilesPage from './FilesPage.vue';

const receipt = {
  id: 'fil_input_tsk_receipt',
  name: 'receipt.png',
  status: 'ready',
  sizeBytes: 2048,
  contentType: 'image/png',
  role: 'input',
  taskId: 'tsk_receipt',
  createdAt: '2026-07-28T16:00:00+00:00',
};

const storage = { usedBytes: 2048, limitBytes: 500 * 1024 * 1024 };

describe('files page', () => {
  afterEach(() => {
    session.authenticated = false;
    session.workspaceId = null;
    session.permissions = [];
    vi.restoreAllMocks();
  });

  it('lists files returned by the server', async () => {
    session.workspaceId = 'ws-files';
    vi.spyOn(portalApi, 'files').mockResolvedValue({ items: [receipt], storage });

    const wrapper = mount(FilesPage);
    await flushPromises();

    expect(portalApi.files).toHaveBeenCalledWith('ws-files');
    expect(wrapper.text()).toContain('receipt.png');
    expect(wrapper.text()).toContain('Upload');
    expect(wrapper.text()).toContain('2.0 KB');
    expect(wrapper.text()).toContain('Storage: 2.0 KB of 500.0 MB');
    expect(wrapper.text()).not.toContain('invoice-batch-q3.pdf');
    expect(wrapper.text()).not.toContain('vision-model-v2.onnx');
  });

  it('deletes a server file only after confirmation', async () => {
    session.workspaceId = 'ws-files';
    vi.spyOn(portalApi, 'files')
      .mockResolvedValueOnce({ items: [receipt], storage })
      .mockResolvedValueOnce({ items: [], storage: { usedBytes: 0, limitBytes: storage.limitBytes } });
    vi.spyOn(portalApi, 'deleteFile').mockResolvedValue({ id: receipt.id, status: 'deleted' });

    const wrapper = mount(FilesPage);
    await flushPromises();

    await wrapper.get(`[data-testid="file-delete-${receipt.id}"]`).trigger('click');
    expect(wrapper.text()).toContain('Delete receipt.png?');
    expect(portalApi.deleteFile).not.toHaveBeenCalled();

    await wrapper.get(`[data-testid="file-delete-confirm-${receipt.id}"]`).trigger('click');
    await flushPromises();

    expect(portalApi.deleteFile).toHaveBeenCalledWith('ws-files', receipt.id);
    expect(wrapper.text()).toContain('No files');
    expect(wrapper.text()).not.toContain('receipt.png');
  });

  it('keeps the file when delete is cancelled', async () => {
    session.workspaceId = 'ws-files';
    vi.spyOn(portalApi, 'files').mockResolvedValue({ items: [receipt], storage });
    const deleteFile = vi.spyOn(portalApi, 'deleteFile');

    const wrapper = mount(FilesPage);
    await flushPromises();

    await wrapper.get(`[data-testid="file-delete-${receipt.id}"]`).trigger('click');
    const cancel = wrapper.findAll('button').find((button) => button.text() === 'Cancel');
    await cancel.trigger('click');

    expect(deleteFile).not.toHaveBeenCalled();
    expect(wrapper.text()).toContain('receipt.png');
    expect(wrapper.text()).not.toContain('Delete receipt.png?');
  });

  it('shows the server error instead of sample files', async () => {
    session.workspaceId = 'ws-files';
    vi.spyOn(portalApi, 'files').mockRejectedValue(new Error('Server unavailable'));

    const wrapper = mount(FilesPage);
    await flushPromises();

    expect(wrapper.text()).toContain('Server unavailable');
    expect(wrapper.text()).not.toContain('invoice-batch-q3.pdf');
    expect(wrapper.find('table').exists()).toBe(false);
  });
});
