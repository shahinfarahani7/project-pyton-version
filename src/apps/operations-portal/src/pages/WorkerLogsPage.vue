<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';

import { opsApi } from '../api/client';

const route = useRoute();
const router = useRouter();

const LEVELS = ['debug', 'info', 'warn', 'error', 'fatal'];
const PHASES = ['MODEL', 'ASSIGN', 'EXEC', 'HEARTBEAT', 'ENROLL', 'API', 'NETWORK', 'DEVICE', 'CRASH', 'BOOT'];
const WINDOWS = [
  { value: '1h', label: 'Last hour' },
  { value: '24h', label: 'Last 24 hours' },
  { value: '7d', label: 'Last 7 days' },
  { value: '30d', label: 'Last 30 days' },
];
const FUNNEL_LABELS = {
  downloadStarted: 'Download started',
  downloadCompleted: 'Download completed',
  verifyPassed: 'Verified',
  activateSucceeded: 'Activated',
  ready: 'Ready',
};

function queryValue(name) {
  const value = route.query[name];
  return typeof value === 'string' ? value : '';
}

const tab = ref(queryValue('tab') === 'errors' ? 'errors' : 'events');
const filters = reactive({
  deviceId: queryValue('deviceId'),
  level: queryValue('level'),
  phase: queryValue('phase'),
  eventCode: queryValue('eventCode'),
  errorCode: queryValue('errorCode'),
  assignmentId: queryValue('assignmentId'),
  appVersion: queryValue('appVersion'),
});
const windowFilter = ref(queryValue('window') || '24h');

const events = ref([]);
const page = ref(null);
const summary = ref(null);
const error = ref('');
const loading = ref(false);
const selected = ref(null);
let timer = null;

const funnelSteps = computed(() => summary.value?.modelFunnel?.steps ?? []);
const funnelFailures = computed(() => Object.entries(summary.value?.modelFunnel?.failures ?? {}));
const funnelTop = computed(() => Math.max(1, ...funnelSteps.value.map((step) => step.devices)));

async function loadEvents({ append = false } = {}) {
  const body = await opsApi.workerLogs({
    ...filters,
    beforeId: append ? page.value?.nextBeforeId : undefined,
    limit: 100,
  });
  events.value = append ? [...events.value, ...(body.items ?? [])] : body.items ?? [];
  page.value = body.page ?? null;
}

async function loadSummary() {
  summary.value = await opsApi.workerLogsSummary({
    window: windowFilter.value,
    phase: filters.phase || undefined,
  });
}

async function refresh() {
  loading.value = true;
  try {
    if (tab.value === 'errors') {
      await loadSummary();
    } else {
      await loadEvents();
    }
    error.value = '';
  } catch (err) {
    error.value = err?.message ?? 'Request failed';
  } finally {
    loading.value = false;
  }
}

async function loadMore() {
  try {
    await loadEvents({ append: true });
  } catch (err) {
    error.value = err?.message ?? 'Request failed';
  }
}

function applyFilters() {
  router.replace({
    query: Object.fromEntries(
      Object.entries({ ...filters, tab: tab.value, window: windowFilter.value }).filter(([, value]) => value),
    ),
  });
  refresh();
}

function clearFilters() {
  for (const key of Object.keys(filters)) filters[key] = '';
  applyFilters();
}

function showEvents() {
  if (tab.value === 'events') {
    applyFilters();
  } else {
    tab.value = 'events';
  }
}

function showGroup(group) {
  filters.phase = group.phase;
  filters.errorCode = group.code;
  filters.eventCode = '';
  showEvents();
}

function filterDevice(deviceId) {
  filters.deviceId = deviceId;
  showEvents();
}

function when(iso) {
  if (!iso) return '—';
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString();
}

function duration(ms) {
  if (ms === null || ms === undefined) return '';
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`;
}

watch(tab, () => applyFilters());

onMounted(() => {
  refresh();
  timer = setInterval(refresh, 15_000);
});
onBeforeUnmount(() => clearInterval(timer));
</script>

<template>
  <section class="panel">
    <div class="page-header">
      <h1>Worker logs</h1>
      <p class="muted">Events and errors reported by the worker app · kept for 30 days</p>
      <button type="button" class="ghost" :disabled="loading" @click="refresh">Refresh</button>
    </div>

    <div class="tabs" role="tablist">
      <button type="button" role="tab" :aria-selected="tab === 'events'" @click="tab = 'events'">Events</button>
      <button type="button" role="tab" :aria-selected="tab === 'errors'" @click="tab = 'errors'">Recent errors</button>
    </div>

    <p v-if="error" class="alert" role="alert">{{ error }}</p>

    <form class="filters" @submit.prevent="applyFilters">
      <label v-if="tab === 'events'">Device <input v-model.trim="filters.deviceId" placeholder="dev_…" /></label>
      <label v-if="tab === 'events'">
        Level
        <select v-model="filters.level">
          <option value="">All</option>
          <option v-for="level in LEVELS" :key="level" :value="level">{{ level }}</option>
        </select>
      </label>
      <label>
        Phase
        <select v-model="filters.phase">
          <option value="">All</option>
          <option v-for="phase in PHASES" :key="phase" :value="phase">{{ phase }}</option>
        </select>
      </label>
      <label v-if="tab === 'events'">Event <input v-model.trim="filters.eventCode" placeholder="model.download.*" /></label>
      <label v-if="tab === 'events'">Error code <input v-model.trim="filters.errorCode" /></label>
      <label v-if="tab === 'events'">Assignment <input v-model.trim="filters.assignmentId" /></label>
      <label v-if="tab === 'events'">App version <input v-model.trim="filters.appVersion" /></label>
      <label v-if="tab === 'errors'">
        Window
        <select v-model="windowFilter">
          <option v-for="item in WINDOWS" :key="item.value" :value="item.value">{{ item.label }}</option>
        </select>
      </label>
      <button type="submit">Apply</button>
      <button type="button" class="ghost" @click="clearFilters">Clear</button>
    </form>

    <template v-if="tab === 'events'">
      <div class="table-wrap">
        <table data-table="worker-logs">
          <thead>
            <tr>
              <th scope="col">Time</th>
              <th scope="col">Level</th>
              <th scope="col">Phase</th>
              <th scope="col">Event</th>
              <th scope="col">Message</th>
              <th scope="col">Device</th>
              <th scope="col">Task</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="item in events"
              :key="item.id"
              :data-level="item.level"
              class="clickable"
              @click="selected = item"
            >
              <td>{{ when(item.occurredAt) }}</td>
              <td><span class="pill" :data-level="item.level">{{ item.level }}</span></td>
              <td>{{ item.phase }}</td>
              <td class="mono">{{ item.eventCode ?? '—' }}</td>
              <td>
                {{ item.message }}
                <small v-if="item.errorCode" class="mono"> · {{ item.errorCode }}</small>
                <small v-if="item.durationMs !== null && item.durationMs !== undefined"> · {{ duration(item.durationMs) }}</small>
              </td>
              <td class="mono">
                <button type="button" class="link-button" @click.stop="filterDevice(item.deviceId)">{{ item.deviceId }}</button>
              </td>
              <td class="mono">{{ item.taskType ?? '' }}</td>
            </tr>
            <tr v-if="!events.length && !error">
              <td colspan="7">No events match these filters.</td>
            </tr>
          </tbody>
        </table>
      </div>
      <button v-if="page?.hasMore" type="button" class="ghost" @click="loadMore">Load older events</button>
    </template>

    <template v-else>
      <div v-if="summary" class="summary-grid">
        <section class="panel" aria-labelledby="totals-title">
          <h2 id="totals-title">Totals</h2>
          <ul class="plain">
            <li v-for="level in LEVELS" :key="level">
              <span class="pill" :data-level="level">{{ level }}</span> {{ summary.totals?.[level] ?? 0 }}
            </li>
          </ul>
        </section>
        <section class="panel" aria-labelledby="funnel-title" data-section="model-funnel">
          <h2 id="funnel-title">Model install to ready</h2>
          <ol class="funnel">
            <li v-for="step in funnelSteps" :key="step.step">
              <span>{{ FUNNEL_LABELS[step.step] ?? step.step }}</span>
              <span class="bar" :style="{ width: `${(step.devices / funnelTop) * 100}%` }"></span>
              <strong>{{ step.devices }}</strong>
            </li>
          </ol>
          <p class="muted">Devices per step in the selected window.</p>
          <ul v-if="funnelFailures.length" class="plain">
            <li v-for="[code, devices] in funnelFailures" :key="code">
              <span class="mono">{{ code }}</span> · {{ devices }} device(s)
            </li>
          </ul>
        </section>
      </div>
      <div class="table-wrap">
        <table data-table="worker-log-groups">
          <thead>
            <tr>
              <th scope="col">Phase</th>
              <th scope="col">Error</th>
              <th scope="col">Count</th>
              <th scope="col">Devices</th>
              <th scope="col">App versions</th>
              <th scope="col">Last seen</th>
              <th scope="col">Latest message</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="group in summary?.groups ?? []" :key="`${group.phase}:${group.code}`" class="clickable" @click="showGroup(group)">
              <td>{{ group.phase }}</td>
              <td class="mono">{{ group.code }}</td>
              <td>{{ group.occurrences }}</td>
              <td>{{ group.devices }}</td>
              <td>{{ group.appVersions.join(', ') || '—' }}</td>
              <td>{{ when(group.lastSeen) }}</td>
              <td>{{ group.sampleMessage }}</td>
            </tr>
            <tr v-if="summary && !summary.groups?.length">
              <td colspan="7">No errors in this window.</td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>

    <aside v-if="selected" class="panel drawer" aria-label="Event detail" data-section="event-detail">
      <div class="page-header">
        <h2>{{ selected.eventCode ?? selected.phase }}</h2>
        <button type="button" class="ghost" @click="selected = null">Close</button>
      </div>
      <dl class="detail">
        <dt>Time</dt><dd>{{ when(selected.occurredAt) }} (received {{ when(selected.receivedAt) }})</dd>
        <dt>Device</dt><dd class="mono">{{ selected.deviceId }}</dd>
        <dt>App version</dt><dd>{{ selected.appVersion ?? '—' }}</dd>
        <dt>Outcome</dt><dd>{{ selected.outcome }}</dd>
        <dt>Message</dt><dd>{{ selected.message }}</dd>
        <template v-if="selected.errorType || selected.errorCode">
          <dt>Error</dt><dd class="mono">{{ selected.errorType }} {{ selected.errorCode }}</dd>
        </template>
        <template v-if="selected.assignmentId">
          <dt>Assignment</dt><dd class="mono">{{ selected.assignmentId }} · {{ selected.taskType }}</dd>
        </template>
        <template v-if="selected.durationMs !== null && selected.durationMs !== undefined">
          <dt>Duration</dt><dd>{{ duration(selected.durationMs) }}</dd>
        </template>
      </dl>
      <h3 v-if="Object.keys(selected.attributes ?? {}).length">Attributes</h3>
      <pre v-if="Object.keys(selected.attributes ?? {}).length" class="mono">{{ JSON.stringify(selected.attributes, null, 2) }}</pre>
      <h3 v-if="selected.stackTrace">Stack trace</h3>
      <pre v-if="selected.stackTrace" class="mono stack">{{ selected.stackTrace }}</pre>
    </aside>
  </section>
</template>

<style scoped>
.tabs {
  display: flex;
  gap: 0.5rem;
  margin-bottom: 1rem;
}
.tabs [aria-selected='true'] {
  font-weight: 600;
  text-decoration: underline;
}
.clickable {
  cursor: pointer;
}
.pill[data-level='error'],
.pill[data-level='fatal'] {
  background: #fde2e1;
  color: #8a1c14;
}
.pill[data-level='warn'] {
  background: #fff3cd;
  color: #7a5a00;
}
.link-button {
  background: none;
  border: 0;
  padding: 0;
  color: inherit;
  text-decoration: underline;
  cursor: pointer;
  font: inherit;
}
.summary-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(18rem, 1fr));
  gap: 1rem;
  margin-bottom: 1rem;
}
.plain {
  list-style: none;
  padding: 0;
}
.funnel {
  list-style: none;
  padding: 0;
  display: grid;
  gap: 0.4rem;
}
.funnel li {
  display: grid;
  grid-template-columns: 10rem 1fr 3rem;
  align-items: center;
  gap: 0.5rem;
}
.funnel .bar {
  display: block;
  height: 0.6rem;
  background: currentColor;
  opacity: 0.35;
  border-radius: 0.3rem;
}
.drawer {
  margin-top: 1rem;
}
.detail {
  display: grid;
  grid-template-columns: 8rem 1fr;
  gap: 0.3rem 1rem;
}
.stack {
  max-height: 24rem;
  overflow: auto;
  white-space: pre-wrap;
}
</style>
