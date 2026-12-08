<script setup>
import { computed, ref } from 'vue';
import { RouterLink } from 'vue-router';

import EmFinalCta from '../components/EmFinalCta.vue';
import EmPageHero from '../components/EmPageHero.vue';
import { portalApiKeysUrl } from '../config/env.js';
import '../home.css';
import '../pages.css';

const guides = [
  { glyph: '01', title: 'Quick start', body: 'From API key to first result in four steps.', href: '#quick-start' },
  { glyph: '{}', title: 'Endpoints', body: 'The routes you call to create and follow tasks.', href: '#endpoints' },
  { glyph: '64', title: 'Task types', body: 'Every task type, grouped by family.', to: 'models' },
  { glyph: '↻', title: 'Webhooks', body: 'Signed result delivery with retries.', to: 'developers' },
];

const quickStart = [
  {
    title: 'Create an API key',
    body: 'Open the API keys page in the customer portal. It shows the exact header to send and a ready-to-copy curl command.',
    code: 'portal → API keys → Create key',
  },
  {
    title: 'Upload your input',
    body: 'Upload a document, image, or text file in the portal or through the files API. You get a file ID back.',
    code: 'upload intent → upload → complete → "fileId"',
  },
  {
    title: 'Create a task',
    body: 'Send the task type and the file ID. Add an Idempotency-Key so a retried request never creates a second task.',
    code: 'POST /tasks  { "taskType": "document-ocr" }',
  },
  {
    title: 'Get the result',
    body: 'Follow live task events, register a webhook, or poll the task. Download the agreed result when it is ready.',
    code: 'GET /tasks/{taskId}/result-file',
  },
];

const groups = [
  {
    id: 'tasks',
    label: 'Tasks',
    rows: [
      { method: 'POST', path: '/tasks', note: 'Create a task' },
      { method: 'GET', path: '/tasks', note: 'List tasks' },
      { method: 'GET', path: '/tasks/{taskId}', note: 'Task status and details' },
      { method: 'POST', path: '/tasks/{taskId}:cancel', note: 'Cancel a task' },
      { method: 'GET', path: '/tasks/{taskId}/result-file', note: 'Download the result' },
      { method: 'GET', path: '/tasks/events', note: 'Live task events (stream)' },
    ],
  },
  {
    id: 'files',
    label: 'Files',
    rows: [
      { method: 'GET', path: '/files', note: 'List uploaded files' },
      { method: 'DELETE', path: '/files/{fileId}', note: 'Delete a file' },
    ],
  },
  {
    id: 'credits',
    label: 'Credits',
    rows: [
      { method: 'GET', path: '/credit-balance', note: 'Current credit balance' },
      { method: 'GET', path: '/usage', note: 'Credit usage' },
      { method: 'GET', path: '/invoices', note: 'Invoices' },
    ],
  },
  {
    id: 'keys',
    label: 'Keys & webhooks',
    rows: [
      { method: 'GET', path: '/v1/api-keys', note: 'List API keys', absolute: true },
      { method: 'POST', path: '/v1/api-keys/{keyId}:rotate', note: 'Rotate a key', absolute: true },
      { method: 'POST', path: '/v1/api-keys/{keyId}:revoke', note: 'Revoke a key', absolute: true },
      { method: 'GET', path: '/v1/webhook-endpoints', note: 'Webhook endpoints', absolute: true },
    ],
  },
];

const activeGroup = ref('tasks');
const rows = computed(() => groups.find((group) => group.id === activeGroup.value).rows);

const concepts = [
  { title: 'Workspace scope', body: 'Every task, file, and key belongs to one workspace. A key cannot read another workspace.' },
  { title: 'Idempotent creates', body: 'Repeat a create with the same Idempotency-Key and you get the original task back.' },
  { title: 'Two statuses', body: 'A task has a lifecycle status (for example submitted) and an execution status (for example queued).' },
  { title: 'Credits first', body: 'Each task is assessed before it runs, so you see the credits it uses. The first month is free.' },
];
</script>

<template>
  <div class="em-home em-page">
    <EmPageHero
      eyebrow="Documentation"
      :lines="['Everything You Need', 'To Integrate.']"
      lead="The public API is described by an OpenAPI contract. Create tasks, follow them live or by webhook, and download results three phones agreed on."
      align="center"
    >
      <a class="em-pill em-pill--solid" :href="portalApiKeysUrl" target="_blank" rel="noopener noreferrer">
        Get your API key <span aria-hidden="true">↗</span>
      </a>
      <RouterLink class="em-pill em-pill--ghost" :to="{ name: 'contact' }">Talk to developers</RouterLink>
    </EmPageHero>

    <section class="em-section em-section--tight">
      <div class="container">
        <ul class="doc-guides">
          <li v-for="guide in guides" :key="guide.title">
            <component
              :is="guide.to ? RouterLink : 'a'"
              class="em-card doc-guide"
              v-bind="guide.to ? { to: { name: guide.to } } : { href: guide.href }"
            >
              <span class="doc-guide__glyph">{{ guide.glyph }}</span>
              <strong>{{ guide.title }}</strong>
              <small>{{ guide.body }}</small>
              <span class="doc-guide__go" aria-hidden="true">→</span>
            </component>
          </li>
        </ul>
      </div>
    </section>

    <section id="quick-start" class="em-section">
      <div class="container doc-quick">
        <div>
          <p class="em-eyebrow">Quick start</p>
          <h2 class="em-title">Four Steps To<br />A First Result.</h2>
        </div>
        <ol class="doc-timeline">
          <li v-for="(step, index) in quickStart" :key="step.title" class="doc-timeline__step">
            <span class="doc-timeline__no">{{ index + 1 }}</span>
            <h3>{{ step.title }}</h3>
            <p>{{ step.body }}</p>
            <code>{{ step.code }}</code>
          </li>
        </ol>
      </div>
    </section>

    <section id="endpoints" class="em-section">
      <div class="container">
        <p class="em-eyebrow">Endpoints</p>
        <h2 class="em-title">The Routes You Will Use.</h2>
        <p class="em-lead">
          Workspace routes start with <code class="doc-inline">/v1/workspaces/{workspaceId}</code>. Paths below are
          shown after that prefix unless they start with <code class="doc-inline">/v1</code>.
        </p>

        <div class="doc-ref">
          <div class="doc-ref__tabs" role="tablist" aria-label="Endpoint groups">
            <button
              v-for="group in groups"
              :key="group.id"
              type="button"
              role="tab"
              class="doc-ref__tab"
              :class="{ 'is-active': group.id === activeGroup }"
              :aria-selected="group.id === activeGroup"
              @click="activeGroup = group.id"
            >
              {{ group.label }}
            </button>
          </div>
          <ul class="doc-ref__rows" role="tabpanel">
            <li v-for="row in rows" :key="row.method + row.path" class="doc-ref__row">
              <span class="doc-method" :class="`doc-method--${row.method.toLowerCase()}`">{{ row.method }}</span>
              <code>{{ row.path }}</code>
              <span>{{ row.note }}</span>
            </li>
          </ul>
        </div>
      </div>
    </section>

    <section class="em-section">
      <div class="container">
        <p class="em-eyebrow">Concepts</p>
        <h2 class="em-title">Four Things To Know.</h2>
        <div class="doc-concepts">
          <article v-for="concept in concepts" :key="concept.title" class="doc-concept">
            <h3>{{ concept.title }}</h3>
            <p>{{ concept.body }}</p>
          </article>
        </div>
      </div>
    </section>

    <EmFinalCta
      title="Ready For Production Keys?"
      lead="Create keys and webhook endpoints in the customer portal, or ask us for an integration review."
      cta-label="Get your API key"
      :href="portalApiKeysUrl"
    />
  </div>
</template>
