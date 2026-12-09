<script setup>
import { computed, ref } from 'vue';
import { RouterLink } from 'vue-router';

import EmFinalCta from '../components/EmFinalCta.vue';
import EmPageHero from '../components/EmPageHero.vue';
import { catalogGroups, taskCatalog } from '../content/site.js';
import '../home.css';
import '../pages.css';

const examples = {
  documents: { file: 'receipt-118.jpg', task: 'ocr.receipt', output: ['{', '  "merchant": "Corner Market",', '  "date": "2026-11-14",', '  "total": "42.80",', '  "currency": "EUR"', '}'] },
  vision: { file: 'shelf-photo.jpg', task: 'catalog.image_tagging', output: ['{', '  "tags": ["beverage", "bottle",', '           "shelf", "retail"],', '  "count": 4', '}'] },
  safety: { file: 'profile-photo.png', task: 'safety.nsfw_detection', output: ['{', '  "nsfw": false,', '  "decision": "allow"', '}'] },
  language: { file: 'board-minutes.txt', task: 'text.summarize', output: ['{', '  "summary": "Budget approved;', '    hiring paused to Q2.",', '  "keyPoints": 4', '}'] },
  'ai-checks': { file: 'model-answer.json', task: 'llm.hallucination_check', output: ['{', '  "supported": false,', '  "unsupportedClaims": 2', '}'] },
  data: { file: 'labels.csv', task: 'dataset.label_verification', output: ['{', '  "checked": 1200,', '  "flagged": 37', '}'] },
};

const active = ref(catalogGroups[0].id);
const tasks = computed(() => taskCatalog.filter((task) => task.group === active.value));
const example = computed(() => examples[active.value]);

const audiences = [
  { glyph: '▤', title: 'Fintech & back office', body: 'Invoices, receipts, and forms turned into checked fields.' },
  { glyph: '☏', title: 'Contact centers', body: 'Summaries, classification, and moderation of support text.' },
  { glyph: '⌂', title: 'Marketplaces', body: 'Listings, product photos, and reviews moderated at scale.' },
  { glyph: '◎', title: 'AI product teams', body: 'Independent checks on what your own models produce.' },
  { glyph: '⛓', title: 'Regulated teams', body: 'Every attempt and decision kept in the audit trail.' },
];
</script>

<template>
  <div class="em-home em-page">
    <EmPageHero
      eyebrow="Use cases"
      :lines="['One Network.', 'Many Workloads.']"
      lead="Pick a family below to see what goes in and what comes back. Every answer is checked by at least three phones."
    />

    <section class="em-section uc-explorer-section">
      <div class="container">
        <div class="uc-tabs" role="tablist" aria-label="Task families">
          <button
            v-for="group in catalogGroups"
            :key="group.id"
            type="button"
            role="tab"
            class="uc-tab"
            :class="{ 'is-active': group.id === active }"
            :aria-selected="group.id === active"
            @click="active = group.id"
          >
            {{ group.label }}
            <small>{{ taskCatalog.filter((task) => task.group === group.id).length }}</small>
          </button>
        </div>

        <div class="uc-explorer" role="tabpanel">
          <ul class="uc-tasks">
            <li v-for="task in tasks" :key="task.code">
              <span>{{ task.name }}</span>
              <code>{{ task.code }}</code>
            </li>
          </ul>
          <div class="uc-example" aria-label="Example input and output">
            <p class="uc-example__label">Example</p>
            <div class="uc-example__in">
              <span class="uc-example__file">{{ example.file }}</span>
              <code>{{ example.task }}</code>
            </div>
            <div class="uc-example__arrow" aria-hidden="true">
              <span></span><b>3 phones agree</b><span></span>
            </div>
            <pre class="uc-example__out"><code>{{ example.output.join('\n') }}</code></pre>
          </div>
        </div>
        <p class="uc-more">
          <RouterLink class="em-link" :to="{ name: 'models' }">Browse all {{ taskCatalog.length }} task types <span aria-hidden="true">→</span></RouterLink>
        </p>
      </div>
    </section>

    <section v-reveal class="em-section">
      <div class="container">
        <p class="em-eyebrow">Who it is for</p>
        <h2 class="em-title">Built For Teams<br />With Real Volume.</h2>
        <div class="uc-audiences">
          <article v-for="(item, index) in audiences" :key="item.title" class="em-card uc-audience" v-reveal="index * 70">
            <span class="uc-audience__glyph" aria-hidden="true">{{ item.glyph }}</span>
            <h3>{{ item.title }}</h3>
            <p>{{ item.body }}</p>
          </article>
        </div>
      </div>
    </section>

    <EmFinalCta
      title="Not Sure Which Task Fits?"
      lead="We will map your workflow to the right task types and execution policy."
    />
  </div>
</template>
