import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { opsApi } from '../api/client';
import { session } from '../auth/session';
import AdminsPage from './AdminsPage.vue';

const admins = {
  items: [
    {
      email: 'me@example.com',
      role: 'operator.approver',
      source: 'environment',
      editable: true,
    },
    {
      email: 'other@example.com',
      role: 'operator.readonly',
      source: 'environment',
      editable: true,
    },
  ],
  roles: ['operator.approver', 'operator.readonly'],
};

beforeEach(() => {
  session.authenticated = true;
  session.operatorId = 'me@example.com';
  session.permissions = ['operations.read', 'operations.approve'];
  vi.spyOn(opsApi, 'listAdmins').mockResolvedValue(admins);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  session.operatorId = null;
  session.permissions = [];
  document.body.innerHTML = '';
});

async function render() {
  const wrapper = mount(AdminsPage, { attachTo: document.body });
  await flushPromises();
  return wrapper;
}

describe('admin access page', () => {
  it('removes the selected email and leaves the signed-in account in place', async () => {
    const remove = vi.spyOn(opsApi, 'removeAdmin').mockResolvedValue({ status: 'removed' });
    vi.stubGlobal('confirm', () => true);
    const wrapper = await render();

    const form = wrapper.get('[data-form="remove-admin"]');
    const options = form.findAll('option').map((option) => option.element.value);
    expect(options).toContain('other@example.com');
    expect(options).not.toContain('me@example.com');
    expect(wrapper.text()).toContain('Current account');

    await form.get('select').setValue('other@example.com');
    await form.trigger('submit');
    await flushPromises();

    expect(remove).toHaveBeenCalledWith('other@example.com');
    expect(wrapper.text()).toContain('Removed admin access for other@example.com.');
  });

  it('does not call the API when removal is cancelled', async () => {
    const remove = vi.spyOn(opsApi, 'removeAdmin').mockResolvedValue({ status: 'removed' });
    vi.stubGlobal('confirm', () => false);
    const wrapper = await render();

    await wrapper.get('tbody button.danger').trigger('click');
    await flushPromises();

    expect(remove).not.toHaveBeenCalled();
  });

  it('hides removal controls without approver permission', async () => {
    session.permissions = ['operations.read'];
    const wrapper = await render();

    expect(wrapper.find('[data-form="remove-admin"]').exists()).toBe(false);
    expect(wrapper.find('button.danger').exists()).toBe(false);
    expect(wrapper.text()).toContain('Approver permission is required to add or remove admins.');
  });
});
