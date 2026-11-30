<script setup>
import { onMounted, reactive, ref } from 'vue';

import { opsApi } from '../api/client';
import { useSession } from '../auth/session';
import { FIBON_ATOMIC_PER_TOKEN, formatFibon, formatUsdMicro, usdToMicro, wholeFibon } from '../formatFibon';

const session = useSession();
const settings = ref(null);
const history = ref([]);
const error = ref('');
const status = ref('');
const saving = ref(false);
const form = reactive({
  price: '',
  monthlyFree: '',
  stripeEnabled: false,
  purchaseMin: '',
  purchaseMax: '',
  taskPrice: '',
  taskReward: '',
  maxGrant: '',
  stripeSecretKey: '',
  stripeWebhookSecret: '',
  stripePublishableKey: '',
});

const SECRET_FIELDS = [
  ['stripeSecretKey', 'Stripe secret key'],
  ['stripeWebhookSecret', 'Stripe webhook secret'],
  ['stripePublishableKey', 'Stripe publishable key'],
];

function usdText(micro) {
  return Number.isInteger(micro) ? formatUsdMicro(micro).slice(1) : '';
}

function fibonText(atomic) {
  return Number.isInteger(atomic) && atomic % FIBON_ATOMIC_PER_TOKEN === 0
    ? String(atomic / FIBON_ATOMIC_PER_TOKEN)
    : '';
}

function fillForm(current) {
  form.price = usdText(current.fibonPriceMicroUsd);
  form.monthlyFree = fibonText(current.monthlyFreeFibonAtomic);
  form.stripeEnabled = current.stripeEnabled === true;
  form.purchaseMin = usdText(current.purchaseMinMicroUsd);
  form.purchaseMax = usdText(current.purchaseMaxMicroUsd);
  form.taskPrice = fibonText(current.taskPriceAtomic);
  form.taskReward = fibonText(current.taskRewardAtomic);
  form.maxGrant = fibonText(current.maxGrantAtomic);
  for (const [key] of SECRET_FIELDS) form[key] = '';
}

async function load() {
  error.value = '';
  try {
    const body = await opsApi.platformSettings();
    settings.value = body.settings;
    history.value = body.history ?? [];
    fillForm(body.settings);
  } catch (err) {
    error.value = err.message;
  }
}

/** Only changed fields are sent. Returns null and sets an error when a field is not a valid amount. */
function changes() {
  const current = settings.value ?? {};
  const patch = {};
  const usdFields = [
    ['price', 'fibonPriceMicroUsd', 'Price of 1 FIBON'],
    ['purchaseMin', 'purchaseMinMicroUsd', 'Minimum purchase'],
    ['purchaseMax', 'purchaseMaxMicroUsd', 'Maximum purchase'],
  ];
  for (const [field, key, label] of usdFields) {
    if (form[field].trim() === '' && current[key] === null) continue;
    const micro = usdToMicro(form[field]);
    if (micro === null) {
      error.value = `${label}: enter a USD amount like 0.01.`;
      return null;
    }
    if (micro !== current[key]) patch[key] = micro;
  }
  const fibonFields = [
    ['monthlyFree', 'monthlyFreeFibonAtomic', 'Monthly free FIBON', true],
    ['taskPrice', 'taskPriceAtomic', 'Task price', false],
    ['taskReward', 'taskRewardAtomic', 'Reward per task', false],
    ['maxGrant', 'maxGrantAtomic', 'Maximum grant', false],
  ];
  for (const [field, key, label, zeroAllowed] of fibonFields) {
    const text = form[field].trim();
    const whole = zeroAllowed && text === '0' ? 0 : wholeFibon(text);
    if (whole === null) {
      error.value = `${label}: enter a whole number of FIBON.`;
      return null;
    }
    const atomic = whole * FIBON_ATOMIC_PER_TOKEN;
    if (atomic !== current[key]) patch[key] = atomic;
  }
  if (form.stripeEnabled !== current.stripeEnabled) patch.stripeEnabled = form.stripeEnabled;
  for (const [key] of SECRET_FIELDS) {
    if (form[key].trim()) patch[key] = form[key].trim();
  }
  return patch;
}

async function save() {
  status.value = '';
  error.value = '';
  const patch = changes();
  if (patch === null) return;
  if (!Object.keys(patch).length) {
    status.value = 'Nothing changed.';
    return;
  }
  saving.value = true;
  try {
    const body = await opsApi.updatePlatformSettings(patch);
    settings.value = body.settings;
    history.value = body.history ?? [];
    fillForm(body.settings);
    status.value = 'Settings saved. New tasks and purchases use them within a few seconds.';
  } catch (err) {
    error.value = err.message;
  } finally {
    saving.value = false;
  }
}

function historyValue(value) {
  if (value === null || value === undefined) return '—';
  if (value.changed) return 'changed';
  return value.value === null || value.value === undefined ? '—' : String(value.value);
}

onMounted(load);
</script>

<template>
  <section v-if="!session.hasPermission('operations.read')" class="panel">
    <p>Read permission required.</p>
  </section>
  <section v-else class="panel">
    <div class="page-header">
      <h1>Settings</h1>
      <p class="muted">FIBON price, free allowance, Stripe and task economics. Changes apply to new tasks and purchases.</p>
      <button type="button" class="ghost" @click="load">Refresh</button>
    </div>

    <p v-if="error" class="alert" role="alert">{{ error }}</p>
    <p v-if="status" role="status">{{ status }}</p>

    <template v-if="settings">
      <p class="muted">
        Stripe is {{ settings.stripeReady ? 'ready' : 'not ready' }}.
        <span v-if="!settings.encryptionConfigured">
          EDGEMINT_SETTINGS_ENCRYPTION_KEY is not set, so Stripe keys cannot be stored.
        </span>
      </p>

      <form class="filters admin-form settings-form" @submit.prevent="save">
        <label>
          Price of 1 FIBON (USD)
          <input v-model="form.price" type="text" inputmode="decimal" autocomplete="off" placeholder="not set" />
        </label>
        <label>
          Monthly free FIBON
          <input v-model="form.monthlyFree" type="text" inputmode="numeric" autocomplete="off" />
        </label>
        <label>
          Minimum purchase (USD)
          <input v-model="form.purchaseMin" type="text" inputmode="decimal" autocomplete="off" />
        </label>
        <label>
          Maximum purchase (USD)
          <input v-model="form.purchaseMax" type="text" inputmode="decimal" autocomplete="off" />
        </label>
        <label>
          Task price for portal users (FIBON)
          <input v-model="form.taskPrice" type="text" inputmode="numeric" autocomplete="off" />
        </label>
        <label>
          Reward per task for app users (FIBON)
          <input v-model="form.taskReward" type="text" inputmode="numeric" autocomplete="off" />
        </label>
        <label>
          Maximum FIBON per grant
          <input v-model="form.maxGrant" type="text" inputmode="numeric" autocomplete="off" />
        </label>
        <label class="settings-check">
          <input v-model="form.stripeEnabled" type="checkbox" />
          Stripe payments on
        </label>
        <label v-for="[key, label] in SECRET_FIELDS" :key="key" class="admin-email">
          {{ label }}
          <small class="muted">
            {{ settings[key]?.configured ? `set · ends in ${settings[key].last4}` : 'not set' }}
          </small>
          <input
            v-model="form[key]"
            type="password"
            autocomplete="new-password"
            :placeholder="settings[key]?.configured ? 'Replace' : 'Enter key'"
          />
        </label>
        <button
          v-if="session.hasPermission('operations.approve')"
          type="submit"
          class="primary"
          :disabled="saving"
        >
          Save settings
        </button>
      </form>
      <p v-if="!session.hasPermission('operations.approve')" class="muted">
        Approver permission is required to change settings.
      </p>

      <p class="muted">
        A task costs {{ formatFibon(settings.taskPriceAtomic) }}; the phone that completes it earns
        {{ formatFibon(settings.taskRewardAtomic) }}.
      </p>

      <div class="table-wrap">
        <table data-table="settings-history">
          <thead>
            <tr>
              <th scope="col">Setting</th>
              <th scope="col">Old</th>
              <th scope="col">New</th>
              <th scope="col">By</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!history.length">
              <td colspan="4" class="muted">No changes yet.</td>
            </tr>
            <tr v-for="(item, index) in history" :key="index">
              <td class="mono">{{ item.key }}</td>
              <td>{{ historyValue(item.oldValue) }}</td>
              <td>{{ historyValue(item.newValue) }}</td>
              <td class="mono">{{ item.changedBy }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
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

.admin-form input:not([type='checkbox']) {
  box-sizing: border-box;
  height: 2.4rem;
  max-width: none;
}

.settings-check {
  display: flex !important;
  align-items: center;
  gap: 0.5rem;
}

.table-wrap table[data-table='settings-history'] {
  min-width: 560px;
}
</style>
