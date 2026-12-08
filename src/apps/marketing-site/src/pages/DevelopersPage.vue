<script setup>
import { computed, ref } from 'vue';
import { RouterLink } from 'vue-router';

import EmFinalCta from '../components/EmFinalCta.vue';
import EmPageHero from '../components/EmPageHero.vue';
import { portalApiKeysUrl } from '../config/env.js';
import { developerPoints } from '../content/site.js';
import '../home.css';
import '../pages.css';

const samples = {
  request: [
    'POST /v1/workspaces/{workspaceId}/tasks',
    'Idempotency-Key: 7c1e…',
    '',
    '{',
    '  "taskType": "document-ocr",',
    '  "input": {',
    '    "fileId": "file_8f2c…",',
    '    "contentType": "application/pdf"',
    '  },',
    '  "configuration": { … }',
    '}',
  ],
  response: [
    '201 Created',
    '',
    '{',
    '  "id": "task_41d9…",',
    '  "taskType": "document-ocr",',
    '  "lifecycleStatus": "submitted",',
    '  "executionStatus": "queued",',
    '  "createdAt": "2026-12-07T11:20:04Z"',
    '}',
  ],
  webhook: [
    'POST https://your-app.example/hooks',
    '# signed: event ID, timestamp, HMAC-SHA256',
    '',
    '{',
    '  "subject": "task_41d9…",',
    '  "data": {',
    '    "taskId": "task_41d9…",',
    '    "action": "accepted"',
    '  }',
    '}',
  ],
};
const tabs = [
  { id: 'request', label: 'Request' },
  { id: 'response', label: 'Response' },
  { id: 'webhook', label: 'Webhook' },
];
const tab = ref('request');
const lines = computed(() => samples[tab.value]);

const steps = [
  { no: '01', title: 'Get an API key', body: 'Sign in to the customer portal and create a key under API keys.' },
  { no: '02', title: 'Create a task', body: 'Send a file and a task type. You get a task ID back right away.' },
  { no: '03', title: 'Receive the result', body: 'A signed webhook arrives when the phones agree on the answer.' },
];
</script>

<template>
  <div class="em-home em-page">
    <EmPageHero
      eyebrow="Developers"
      :lines="['One API.', 'Verified Results.']"
      lead="Create tasks over REST, follow them with webhooks or live events, and receive structured results that three phones agreed on."
    >
      <a class="em-pill em-pill--solid" :href="portalApiKeysUrl" target="_blank" rel="noopener noreferrer">Get your API key <span class="em-pill__chev">↗</span></a>
      <RouterLink class="em-pill em-pill--ghost" :to="{ name: 'contact' }">Talk to developers <span class="em-pill__chev">›</span></RouterLink>
      <template #aside>
        <div class="em-window dev-window">
          <div class="em-window__bar">
            <span></span><span></span><span></span>
            <div class="dev-window__tabs" role="tablist" aria-label="API example">
              <button
                v-for="item in tabs"
                :key="item.id"
                type="button"
                role="tab"
                :class="{ 'is-active': tab === item.id }"
                :aria-selected="tab === item.id"
                @click="tab = item.id"
              >
                {{ item.label }}
              </button>
            </div>
          </div>
          <pre class="em-code em-code--flat" role="tabpanel"><code><span v-for="(line, index) in lines" :key="`${tab}-${index}`" class="em-code__line"><span class="em-code__no">{{ String(index + 1).padStart(2, '0') }}</span>{{ line }}</span></code></pre>
        </div>
      </template>
    </EmPageHero>

    <section v-reveal class="em-section">
      <div class="container">
        <ol class="dev-steps">
          <li v-for="step in steps" :key="step.no" class="dev-step">
            <code>{{ step.no }}</code>
            <h2>{{ step.title }}</h2>
            <p>{{ step.body }}</p>
          </li>
        </ol>
      </div>
    </section>

    <section v-reveal class="em-section">
      <div class="container dev-features">
        <div>
          <p class="em-eyebrow">What you get</p>
          <h2 class="em-title">Built For<br />Async Work.</h2>
          <a class="em-link" :href="portalApiKeysUrl" target="_blank" rel="noopener noreferrer">Open API keys in the portal <span aria-hidden="true">↗</span></a>
        </div>
        <ul class="dev-features__list">
          <li v-for="point in developerPoints" :key="point">{{ point }}</li>
        </ul>
      </div>
    </section>

    <EmFinalCta
      title="Request Production Access"
      lead="We will set up workspace credentials, webhook endpoints, and the integration guide for your environment."
      cta-label="Talk to developers"
    />
  </div>
</template>
