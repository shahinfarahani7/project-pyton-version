<script setup>
import { onMounted, ref } from 'vue';

import { newIdempotencyKey, opsApi } from '../api/client';
import { useSession } from '../auth/session';
import { FIBON_ATOMIC_PER_TOKEN, formatFibon, wholeFibon } from '../formatFibon';

const session = useSession();
const items = ref([]);
const workspaceId = ref('');
const amount = ref('');
const reason = ref('');
const error = ref('');
const status = ref('');
const loading = ref(false);
const granting = ref(false);

async function load() {
  loading.value = true;
  error.value = '';
  try {
    const body = await opsApi.portalUsers();
    items.value = body.items ?? [];
    if (!items.value.some((item) => item.workspaceId === workspaceId.value)) {
      workspaceId.value = items.value[0]?.workspaceId ?? '';
    }
  } catch (err) {
    error.value = err.message;
  } finally {
    loading.value = false;
  }
}

async function grant() {
  status.value = '';
  error.value = '';
  const amountFibon = wholeFibon(amount.value);
  if (amountFibon === null) {
    error.value = 'Enter a whole number of FIBON.';
    return;
  }
  granting.value = true;
  try {
    const body = await opsApi.grantPortalFibon(
      workspaceId.value,
      { amountFibon, reason: reason.value.trim() },
      newIdempotencyKey(),
    );
    const target = items.value.find((item) => item.workspaceId === workspaceId.value);
    status.value = `Granted ${formatFibon(body.amountAtomic ?? amountFibon * FIBON_ATOMIC_PER_TOKEN)} to ${target?.email ?? workspaceId.value}.`;
    amount.value = '';
    reason.value = '';
    await load();
  } catch (err) {
    error.value = err.message;
  } finally {
    granting.value = false;
  }
}

onMounted(load);
</script>

<template>
  <section v-if="!session.hasPermission('operations.read')" class="panel">
    <p>Read permission required.</p>
  </section>
  <section v-else class="panel">
    <div class="page-header">
      <h1>Portal credit</h1>
      <p class="muted">FIBON of customer-portal accounts. Grants go to the paid wallet and never expire.</p>
      <button type="button" class="ghost" :disabled="loading" @click="load">Refresh</button>
    </div>

    <p v-if="error" class="alert" role="alert">{{ error }}</p>
    <p v-if="status" role="status">{{ status }}</p>

    <form
      v-if="session.hasPermission('operations.approve') && items.length"
      class="filters admin-form"
      @submit.prevent="grant"
    >
      <label class="admin-email">
        Account
        <select v-model="workspaceId" required>
          <option v-for="item in items" :key="item.workspaceId" :value="item.workspaceId">{{ item.email }}</option>
        </select>
      </label>
      <label>
        Amount (FIBON)
        <input v-model="amount" type="text" inputmode="numeric" autocomplete="off" required placeholder="100" />
      </label>
      <label class="admin-email">
        Reason
        <input v-model="reason" type="text" maxlength="500" autocomplete="off" required placeholder="Support credit" />
      </label>
      <button type="submit" class="primary" :disabled="granting">Grant FIBON</button>
    </form>
    <p v-else-if="!session.hasPermission('operations.approve')" class="muted">
      Approver permission is required to grant FIBON.
    </p>

    <div class="table-wrap">
      <table data-table="portal-credit">
        <thead>
          <tr>
            <th scope="col">Email</th>
            <th scope="col">Workspace</th>
            <th scope="col">Monthly free</th>
            <th scope="col">Paid</th>
            <th scope="col">Held</th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="!items.length">
            <td colspan="5" class="muted">No portal accounts yet.</td>
          </tr>
          <tr v-for="item in items" :key="item.workspaceId">
            <td class="mono">{{ item.email }}</td>
            <td>{{ item.workspaceName }}</td>
            <td>
              {{ formatFibon(item.freeAvailableAtomic) }}
              <small v-if="item.freePeriodMonth" class="muted"> · {{ item.freePeriodMonth }}</small>
            </td>
            <td>{{ formatFibon(item.paidAvailableAtomic) }}</td>
            <td>{{ formatFibon(item.reservedAtomic) }}</td>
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

.table-wrap table[data-table='portal-credit'] {
  min-width: 640px;
}
</style>
