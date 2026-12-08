<script setup>
import { computed, onMounted, ref } from 'vue';

import { opsApi } from '../api/client';
import { useSession } from '../auth/session';

const session = useSession();
const items = ref([]);
const roles = ref([]);
const email = ref('');
const role = ref('operator.approver');
const selectedEmail = ref('');
const error = ref('');
const status = ref('');
const loading = ref(false);

const removableItems = computed(() =>
  items.value.filter((item) => item.email !== session.operatorId),
);

function canRemove(item) {
  return session.hasPermission('operations.approve') && item.email !== session.operatorId;
}

async function load() {
  loading.value = true;
  error.value = '';
  try {
    const body = await opsApi.listAdmins();
    items.value = body.items ?? [];
    roles.value = body.roles ?? [];
    if (!roles.value.includes(role.value) && roles.value.length) {
      role.value = roles.value.includes('operator.approver')
        ? 'operator.approver'
        : roles.value[0];
    }
    if (!removableItems.value.some((item) => item.email === selectedEmail.value)) {
      selectedEmail.value = '';
    }
  } catch (err) {
    error.value = err.message;
  } finally {
    loading.value = false;
  }
}

async function addAdmin() {
  status.value = '';
  error.value = '';
  try {
    await opsApi.addAdmin({ email: email.value, role: role.value });
    email.value = '';
    status.value = 'Admin access granted.';
    await load();
  } catch (err) {
    error.value = err.message;
  }
}

async function removeAdmin(targetEmail) {
  if (!targetEmail || targetEmail === session.operatorId) return;
  const confirmed = window.confirm(
    `Remove admin access for ${targetEmail}? They will no longer be able to open this panel.`,
  );
  if (!confirmed) return;
  status.value = '';
  error.value = '';
  try {
    await opsApi.removeAdmin(targetEmail);
    if (selectedEmail.value === targetEmail) selectedEmail.value = '';
    status.value = `Removed admin access for ${targetEmail}.`;
    await load();
  } catch (err) {
    error.value = err.message;
  }
}

async function removeSelected() {
  await removeAdmin(selectedEmail.value);
}

onMounted(load);
</script>

<template>
  <section v-if="!session.hasPermission('operations.read')" class="panel">
    <p>Read permission required.</p>
  </section>
  <section v-else class="panel">
    <div class="page-header">
      <h1>Admin access</h1>
      <p class="muted">Emails that can open the operations console after portal sign-in.</p>
      <button type="button" class="ghost" :disabled="loading" @click="load">Refresh</button>
    </div>

    <p v-if="error" class="alert" role="alert">{{ error }}</p>
    <p v-if="status" role="status">{{ status }}</p>

    <form
      v-if="session.hasPermission('operations.approve')"
      class="filters admin-form"
      @submit.prevent="addAdmin"
    >
      <label class="admin-email">
        Email
        <input v-model="email" type="email" autocomplete="off" required placeholder="name@company.com" />
      </label>
      <label>
        Role
        <select v-model="role">
          <option v-for="option in roles" :key="option" :value="option">{{ option }}</option>
        </select>
      </label>
      <button type="submit" class="primary">Add admin</button>
    </form>
    <form
      v-if="session.hasPermission('operations.approve') && removableItems.length"
      class="filters admin-form"
      data-form="remove-admin"
      @submit.prevent="removeSelected"
    >
      <label class="admin-email">
        Remove access
        <select v-model="selectedEmail" required>
          <option disabled value="">Select an email</option>
          <option v-for="item in removableItems" :key="item.email" :value="item.email">
            {{ item.email }}
          </option>
        </select>
      </label>
      <button type="submit" class="danger" :disabled="!selectedEmail">Remove access</button>
    </form>
    <p v-else-if="!session.hasPermission('operations.approve')" class="muted">
      Approver permission is required to add or remove admins.
    </p>

    <div class="table-wrap">
      <table data-table="admins">
        <thead>
          <tr>
            <th scope="col">Email</th>
            <th scope="col">Role</th>
            <th scope="col">Source</th>
            <th scope="col">Access</th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="!items.length">
            <td colspan="4" class="muted">No admin emails configured.</td>
          </tr>
          <tr v-for="item in items" :key="item.email">
            <td class="mono">{{ item.email }}</td>
            <td>{{ item.role }}</td>
            <td>
              <span v-if="item.source === 'environment'">Environment</span>
              <span v-else>Managed</span>
              <small v-if="item.overridesEnvironment" class="muted"> · overrides env</small>
            </td>
            <td>
              <button
                v-if="canRemove(item)"
                type="button"
                class="danger"
                @click="removeAdmin(item.email)"
              >
                Remove access
              </button>
              <span v-else-if="item.email === session.operatorId" class="muted">Current account</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>

<style scoped>
.admin-form label {
  display: grid;
}

.admin-email {
  flex: 1 1 16rem;
  max-width: 26rem;
}

.admin-form input,
.admin-form select {
  box-sizing: border-box;
  height: 2.4rem;
}

.admin-form input {
  max-width: none;
}

.table-wrap table[data-table='admins'] {
  min-width: 560px;
}
</style>
