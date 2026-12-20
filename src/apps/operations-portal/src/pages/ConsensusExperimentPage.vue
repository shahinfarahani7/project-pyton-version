<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';

import { opsApi } from '../api/client';
import { useSession } from '../auth/session';

const session = useSession();

const LEVELS = ['debug', 'info', 'warn', 'error', 'fatal'];
const VERDICT_LABELS = {
  correct_agreement: 'Correct agreement',
  false_agreement: 'False agreement',
  false_disagreement: 'False disagreement',
  disagreement_with_wrong_answer: 'Disagreement, wrong answers',
  expected_disagreement: 'Expected disagreement',
  unexpected_agreement: 'Agreement on open question',
  no_result: 'No result',
};
const BAD_VERDICTS = new Set(['false_agreement', 'false_disagreement', 'no_result']);
const REASON_TEXT = {
  STOPPED_BY_ADMIN: 'Stopped by an admin',
  INSUFFICIENT_FUNDS: 'The experiment workspace ran out of FIBON',
  NO_ELIGIBLE_WORKERS: 'No eligible workers connected',
  TASK_CREATE_FAILED: 'Task creation failed repeatedly',
  CONSENSUS_DISABLED: 'Consensus was switched off',
  RUNNER_ERROR: 'The runner failed repeatedly',
};

const tab = ref('results');
const status = ref(null);
const report = ref(null);
const events = ref([]);
const eventsPage = ref(null);
const levelFilter = ref('');
const eventCodeFilter = ref('');
const maxOpenTasks = ref(6);
const error = ref('');
const notice = ref('');
const loading = ref(false);
const acting = ref(false);
const selected = ref(null);
let timer = null;

const run = computed(() => status.value?.run ?? null);
const progress = computed(() => status.value?.progress ?? null);
const running = computed(() => Boolean(status.value?.running));
const canStart = computed(() => session.hasPermission('operations.approve'));
const canStop = computed(() => session.hasPermission('operations.mutate.low'));
const finished = computed(() => (progress.value ? progress.value.decided + progress.value.failed + progress.value.cancelled : 0));
const percent = computed(() => (progress.value?.total ? Math.round((finished.value / progress.value.total) * 100) : 0));
const verdictRows = computed(() => Object.entries(progress.value?.verdicts ?? {}));
const categoryRows = computed(() => Object.entries(report.value?.categories ?? {}));
const caseRows = computed(() => report.value?.cases ?? []);
const reasonText = computed(() => (run.value?.reasonCode ? REASON_TEXT[run.value.reasonCode] ?? run.value.reasonCode : ''));
const eligibleWorkers = computed(() => status.value?.eligibleWorkers ?? null);
const noWorkers = computed(() => eligibleWorkers.value !== null && eligibleWorkers.value < 3);
const metrics = computed(() => report.value?.metrics ?? null);

function when(iso) {
  if (!iso) return '—';
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString();
}

async function loadStatus() {
  status.value = await opsApi.consensusExperimentStatus();
}

async function loadReport() {
  if (!run.value) {
    report.value = null;
    return;
  }
  try {
    report.value = await opsApi.consensusExperimentReport(run.value.runId);
  } catch (err) {
    if (err?.problem?.status === 404) report.value = null;
    else throw err;
  }
}

async function loadEvents({ append = false } = {}) {
  if (!run.value) {
    events.value = [];
    return;
  }
  const body = await opsApi.consensusLogs({
    runId: run.value.runId,
    minLevel: levelFilter.value || undefined,
    eventCode: eventCodeFilter.value || undefined,
    beforeId: append ? eventsPage.value?.nextBeforeId : undefined,
    limit: 100,
  });
  events.value = append ? [...events.value, ...(body.items ?? [])] : body.items ?? [];
  eventsPage.value = body.page ?? null;
}

async function refresh() {
  loading.value = true;
  try {
    await loadStatus();
    if (tab.value === 'logs') await loadEvents();
    else await loadReport();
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

async function start() {
  acting.value = true;
  notice.value = '';
  try {
    const body = await opsApi.startConsensusExperiment({ maxOpenTasks: Number(maxOpenTasks.value) || 6 });
    status.value = body;
    notice.value = 'Experiment started. 100 tasks are created a few at a time.';
    error.value = '';
    await loadReport();
  } catch (err) {
    const code = err?.problem?.code;
    error.value = code === 'NO_ELIGIBLE_WORKERS'
      ? 'No eligible workers connected'
      : (err?.message ?? 'Request failed');
  } finally {
    acting.value = false;
  }
}

async function stop() {
  acting.value = true;
  notice.value = '';
  try {
    status.value = await opsApi.stopConsensusExperiment();
    notice.value = 'Stop requested. No new tasks are created and tasks no phone received are cancelled; running tasks finish.';
    error.value = '';
  } catch (err) {
    error.value = err?.message ?? 'Request failed';
  } finally {
    acting.value = false;
  }
}

function schedule() {
  clearInterval(timer);
  timer = setInterval(refresh, running.value ? 5_000 : 15_000);
}

watch(tab, refresh);
watch(running, schedule);

onMounted(async () => {
  await refresh();
  schedule();
});
onBeforeUnmount(() => clearInterval(timer));
</script>

<template>
  <section v-if="!session.hasPermission('operations.read')" class="panel">
    <p>Read permission required.</p>
  </section>
  <section v-else class="panel">
    <div class="page-header">
      <h1>Consensus test</h1>
      <p class="muted">
        100 questions with known answers, run through three-phone consensus. Judged lexically, not semantically.
      </p>
      <button type="button" class="ghost" :disabled="loading" @click="refresh">Refresh</button>
    </div>

    <p v-if="error" class="alert" role="alert">{{ error }}</p>
    <p v-if="noWorkers" class="alert" role="status" data-field="no-workers">No eligible workers connected</p>
    <p v-if="notice" role="status">{{ notice }}</p>

    <div class="controls">
      <label v-if="canStart">
        Open tasks at once
        <input v-model.number="maxOpenTasks" type="number" min="1" max="50" :disabled="running" />
      </label>
      <button v-if="canStart" type="button" class="primary" data-action="start" :disabled="running || acting" @click="start">
        Start experiment
      </button>
      <button
        v-if="canStop"
        type="button"
        class="danger"
        data-action="stop"
        :disabled="!running || acting || run?.stopRequested"
        @click="stop"
      >
        Stop
      </button>
      <p v-if="!canStart" class="muted">Approver permission is required to start the experiment.</p>
    </div>

    <section v-if="run" class="panel" data-section="run-status">
      <h2>
        Run <span class="mono">{{ run.runId }}</span>
        <span class="pill" :data-status="run.status">{{ run.status }}</span>
      </h2>
      <p v-if="reasonText" class="muted" data-field="reason">{{ reasonText }}</p>
      <p class="muted">
        Started {{ when(run.createdAt) }} by {{ run.startedBy }} · finished {{ when(run.finishedAt) }}
      </p>
      <div class="meter" role="progressbar" :aria-valuenow="percent" aria-valuemin="0" aria-valuemax="100">
        <span :style="{ width: `${percent}%` }"></span>
      </div>
      <ul v-if="progress" class="counts" data-field="progress">
        <li>Total <strong>{{ progress.total }}</strong></li>
        <li>Waiting <strong>{{ progress.pending }}</strong></li>
        <li>Open <strong>{{ progress.open }}</strong></li>
        <li>Decided <strong>{{ progress.decided }}</strong></li>
        <li>Failed <strong>{{ progress.failed }}</strong></li>
        <li>Cancelled <strong>{{ progress.cancelled }}</strong></li>
      </ul>
      <ul v-if="verdictRows.length" class="counts" data-field="verdicts">
        <li v-for="[verdict, count] in verdictRows" :key="verdict" :data-bad="BAD_VERDICTS.has(verdict)">
          {{ VERDICT_LABELS[verdict] ?? verdict }} <strong>{{ count }}</strong>
        </li>
      </ul>
    </section>
    <p v-else-if="!error" class="muted">No experiment has been run yet.</p>

    <div class="tabs" role="tablist">
      <button type="button" role="tab" :aria-selected="tab === 'results'" @click="tab = 'results'">Results</button>
      <button type="button" role="tab" :aria-selected="tab === 'logs'" @click="tab = 'logs'">Logs</button>
    </div>

    <template v-if="tab === 'results'">
      <ul v-if="report?.notes" class="muted notes">
        <li v-for="note in report.notes" :key="note">{{ note }}</li>
      </ul>
      <section v-if="metrics" class="panel" data-section="metrics">
        <h2>Metrics</h2>
        <p class="muted">Lexical judgement against known answers. This is not semantic accuracy.</p>
        <ul class="counts">
          <li v-for="[name, value] in Object.entries(metrics)" :key="name">
            {{ name }}
            <strong>{{ value?.status === 'unavailable' ? `unavailable (${value.reason})` : (value?.rate ?? value) }}</strong>
          </li>
        </ul>
      </section>
      <section v-if="report?.knownAnswer" class="panel" data-section="known-answer">
        <h2>Known-answer cases</h2>
        <p>Decided {{ report.knownAnswer.decided }} / {{ report.knownAnswer.cases }}</p>
      </section>
      <section v-if="report?.openEndedControls" class="panel" data-section="open-ended">
        <h2>Open-ended controls</h2>
        <p>Decided {{ report.openEndedControls.decided }} / {{ report.openEndedControls.cases }}</p>
      </section>
      <div class="table-wrap">
        <table data-table="experiment-categories">
          <thead>
            <tr>
              <th scope="col">Category</th>
              <th scope="col">Cases</th>
              <th scope="col">Decided</th>
              <th scope="col">Correct</th>
              <th scope="col">False agreement</th>
              <th scope="col">False disagreement</th>
              <th scope="col">Failed</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="[name, row] in categoryRows" :key="name">
              <td>{{ name }}</td>
              <td>{{ row.cases ?? 0 }}</td>
              <td>{{ row.status_decided ?? 0 }}</td>
              <td>{{ (row.correct_agreement ?? 0) + (row.expected_disagreement ?? 0) }}</td>
              <td>{{ row.false_agreement ?? 0 }}</td>
              <td>{{ row.false_disagreement ?? 0 }}</td>
              <td>{{ row.status_failed ?? 0 }}</td>
            </tr>
            <tr v-if="!categoryRows.length">
              <td colspan="7">No results yet.</td>
            </tr>
          </tbody>
        </table>
      </div>

      <h2>Cases</h2>
      <div class="table-wrap">
        <table data-table="experiment-cases">
          <thead>
            <tr>
              <th scope="col">Case</th>
              <th scope="col">Category</th>
              <th scope="col">Expected</th>
              <th scope="col">Status</th>
              <th scope="col">Verdict</th>
              <th scope="col">Outcome</th>
              <th scope="col">Task</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in caseRows" :key="item.caseId" :data-verdict="item.verdict ?? ''">
              <td class="mono">{{ item.caseId }}</td>
              <td>{{ item.category }}</td>
              <td>{{ item.expectedConsensus }}</td>
              <td>{{ item.status }}</td>
              <td>{{ item.verdict ? VERDICT_LABELS[item.verdict] ?? item.verdict : item.failureCode ?? '' }}</td>
              <td class="mono">{{ item.outcome ?? '' }}</td>
              <td class="mono">{{ item.taskId ?? '' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>

    <template v-else>
      <form class="filters" @submit.prevent="refresh">
        <label>
          Minimum level
          <select v-model="levelFilter">
            <option value="">All</option>
            <option v-for="level in LEVELS" :key="level" :value="level">{{ level }}</option>
          </select>
        </label>
        <label>Event <input v-model.trim="eventCodeFilter" placeholder="decision.*" /></label>
        <button type="submit">Apply</button>
      </form>
      <div class="table-wrap">
        <table data-table="consensus-logs">
          <thead>
            <tr>
              <th scope="col">Time</th>
              <th scope="col">Level</th>
              <th scope="col">Component</th>
              <th scope="col">Event</th>
              <th scope="col">Message</th>
              <th scope="col">Task</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in events" :key="item.id" :data-level="item.level" class="clickable" @click="selected = item">
              <td>{{ when(item.occurredAt) }}</td>
              <td><span class="pill" :data-level="item.level">{{ item.level }}</span></td>
              <td>{{ item.component }}</td>
              <td class="mono">{{ item.eventCode }}</td>
              <td>
                {{ item.message }}
                <small v-if="item.errorCode" class="mono"> · {{ item.errorCode }}</small>
              </td>
              <td class="mono">{{ item.taskId ?? '' }}</td>
            </tr>
            <tr v-if="!events.length && !error">
              <td colspan="6">No events for this run.</td>
            </tr>
          </tbody>
        </table>
      </div>
      <button v-if="eventsPage?.hasMore" type="button" class="ghost" @click="loadMore">Load older events</button>

      <section v-if="selected" class="panel drawer" data-section="event-detail">
        <button type="button" class="ghost" @click="selected = null">Close</button>
        <dl class="detail">
          <dt>Event</dt>
          <dd class="mono">{{ selected.eventCode }}</dd>
          <dt>Session</dt>
          <dd class="mono">{{ selected.sessionId ?? '—' }}</dd>
          <dt>Assignment</dt>
          <dd class="mono">{{ selected.assignmentId ?? '—' }}</dd>
          <dt>Device</dt>
          <dd class="mono">{{ selected.deviceId ?? '—' }}</dd>
          <dt>Attributes</dt>
          <dd><pre class="stack">{{ JSON.stringify(selected.attributes, null, 2) }}</pre></dd>
        </dl>
      </section>
    </template>
  </section>
</template>

<style scoped>
.controls {
  display: flex;
  flex-wrap: wrap;
  align-items: end;
  gap: 1rem;
  margin-bottom: 1rem;
}
.meter {
  height: 0.7rem;
  border-radius: 0.4rem;
  background: rgba(127, 127, 127, 0.25);
  overflow: hidden;
  margin: 0.6rem 0;
}
.meter span {
  display: block;
  height: 100%;
  background: currentColor;
  opacity: 0.6;
}
.counts {
  list-style: none;
  padding: 0;
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem 1.5rem;
}
.counts li[data-bad='true'] {
  font-weight: 600;
}
.notes {
  font-size: 0.9rem;
}
.tabs {
  display: flex;
  gap: 0.5rem;
  margin: 1rem 0;
}
.tabs button[aria-selected='true'] {
  font-weight: 600;
  text-decoration: underline;
}
.clickable {
  cursor: pointer;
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
