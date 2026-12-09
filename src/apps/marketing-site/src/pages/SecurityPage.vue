<script setup>
import { RouterLink } from 'vue-router';

import EmFinalCta from '../components/EmFinalCta.vue';
import EmPageHero from '../components/EmPageHero.vue';
import { securityFeatures } from '../content/site.js';
import '../home.css';
import '../pages.css';

const sees = ['The input needed for this one task', 'The task type and the model to run', 'A deadline to return the answer'];
const neverSees = ['Your name, company, or workspace', 'Your other tasks or files', 'The other phones\u2019 answers'];

const architecture = [
  'PostgreSQL system of record',
  'Transactional outbox',
  'Signed webhooks',
  'Retries & dead-letter queue',
  'Row-level security',
  'Signed, checked models',
  '3-phone consensus',
  'Recorded routing decisions',
  'Credit reconciliation',
];
</script>

<template>
  <div class="em-home em-page">
    <EmPageHero
      align="center"
      eyebrow="Security"
      :lines="['Secure By Default.', 'Visible By Design.']"
      lead="Tenant isolation, checked models, private inputs, and routing decisions that are recorded, never silent."
    >
      <RouterLink class="em-pill em-pill--solid" :to="{ name: 'contact' }">Contact security <span class="em-pill__chev">›</span></RouterLink>
      <RouterLink class="em-pill em-pill--ghost" :to="{ name: 'legal', params: { slug: 'dpa' } }">Data processing <span class="em-pill__chev">›</span></RouterLink>
      <template #below>
        <div class="sec-shield" aria-hidden="true">
          <span class="sec-shield__ring sec-shield__ring--3"><em>workspace</em></span>
          <span class="sec-shield__ring sec-shield__ring--2"><em>consensus</em></span>
          <span class="sec-shield__ring sec-shield__ring--1"><em>model check</em></span>
          <span class="sec-shield__core">⛨</span>
        </div>
      </template>
    </EmPageHero>

    <section v-reveal class="em-section">
      <div class="container">
        <p class="em-eyebrow">Privacy</p>
        <h2 class="em-title">What A Phone<br />Actually Sees.</h2>
        <div class="sec-compare">
          <div class="sec-compare__col sec-compare__col--sees">
            <h3>A worker phone sees</h3>
            <ul><li v-for="item in sees" :key="item">{{ item }}</li></ul>
          </div>
          <div class="sec-compare__col sec-compare__col--never">
            <h3>A worker phone never sees</h3>
            <ul><li v-for="item in neverSees" :key="item">{{ item }}</li></ul>
          </div>
        </div>
        <p class="sec-compare__note">Temporary inputs are deleted from the phone within 15 minutes.</p>
      </div>
    </section>

    <section v-reveal class="em-section">
      <div class="container">
        <p class="em-eyebrow">Controls</p>
        <h2 class="em-title">Six Layers,<br />All On By Default.</h2>
        <div class="sec-bento">
          <article v-for="(item, index) in securityFeatures" :key="item.title" class="em-card sec-bento__cell" :class="`sec-bento__cell--${index}`" v-reveal="index * 60">
            <span class="sec-bento__glyph" aria-hidden="true">{{ item.glyph }}</span>
            <h3>{{ item.title }}</h3>
            <p>{{ item.body }}</p>
          </article>
        </div>
      </div>
    </section>

    <section v-reveal class="em-section em-section--tight">
      <div class="container">
        <p class="em-eyebrow">Under the hood</p>
        <ul class="sec-arch" aria-label="Architecture highlights">
          <li v-for="item in architecture" :key="item">{{ item }}</li>
        </ul>
      </div>
    </section>

    <EmFinalCta
      title="Security Questionnaire?"
      lead="Contact our team for architecture details and data processing materials."
      cta-label="Contact security"
    />
  </div>
</template>
