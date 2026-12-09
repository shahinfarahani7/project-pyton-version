<script setup>
import { computed } from 'vue';
import { RouterLink, useRoute } from 'vue-router';

import { legalLinks } from '../content/site.js';
import '../home.css';
import '../pages.css';

const route = useRoute();

const active = computed(() => {
  const slug = String(route.params.slug ?? 'privacy');
  return legalLinks.find((item) => item.slug === slug) ?? legalLinks[0];
});

const docs = {
  privacy: {
    blurb: 'What we process and how long we keep it.',
    points: [
      'We process task inputs, billing records, and audit events under your workspace data policies.',
      'Worker phones get only the input needed for the task they are assigned.',
      'Your identity is never shown to workers.',
      'Temporary worker inputs are deleted within 15 minutes, unless a contract requires longer.',
    ],
    body: 'FibonAI processes customer task payloads, billing records, and audit events according to workspace data policies. Worker devices receive only the minimum input required for assigned tasks; customer identity is not disclosed to workers. Temporary worker payloads are deleted within fifteen minutes unless a longer retention window is contractually required.',
  },
  terms: {
    blurb: 'The rules for using the platform.',
    points: [
      'Use is subject to acceptable use policies and credit terms.',
      'Access is limited to your workspace.',
      'You are responsible for lawful processing of the data you submit.',
      'Service levels, support, and liability caps are set in enterprise agreements.',
    ],
    body: 'Use of FibonAI services is subject to acceptable use policies, credit terms, and workspace-scoped access controls. Customers are responsible for lawful processing of data submitted to the platform. Service levels, support tiers, and liability caps are defined in enterprise agreements.',
  },
  workers: {
    blurb: 'For people who run the Worker app.',
    points: [
      'Taking part is optional and controlled by the availability switch.',
      'Rewards are paid in FibonAI tokens, are variable, and are not guaranteed.',
      'FibonAI tokens have no guaranteed value or liquidity.',
      'The app is not an investment product, crypto mining, or a passive income program.',
    ],
    body: 'Worker participation is optional and controlled by an explicit availability toggle. Rewards are paid in FibonAI tokens, are variable, and are not guaranteed. FibonAI tokens have no guaranteed value or liquidity. FibonAI does not offer investment products, cryptocurrency mining, or passive income programs through the worker app.',
  },
  dpa: {
    blurb: 'For enterprise customers who need a signed DPA.',
    points: [
      'Covers sub-processors and cross-border transfers.',
      'Covers breach notification.',
      'Covers deletion obligations.',
      'Ask us for the current template and sub-processor list.',
    ],
    body: 'Enterprise customers may execute FibonAI’s Data Processing Addendum covering sub-processors, cross-border transfers, breach notification, and deletion obligations. Contact security@fibonai.app for the current DPA template and subprocessor registry.',
  },
};

const doc = computed(() => docs[active.value.slug] ?? docs.privacy);
</script>

<template>
  <div class="em-home em-page">
    <section class="em-section lg-section">
      <div class="container">
        <p class="em-eyebrow">Legal</p>
        <div class="lg-layout">
          <nav class="lg-nav" aria-label="Legal documents">
            <RouterLink
              v-for="item in legalLinks"
              :key="item.slug"
              class="lg-nav__link"
              :class="{ 'is-active': item.slug === active.slug }"
              :aria-current="item.slug === active.slug ? 'page' : undefined"
              :to="{ name: 'legal', params: { slug: item.slug } }"
            >
              <strong>{{ item.label }}</strong>
              <small>{{ docs[item.slug].blurb }}</small>
            </RouterLink>
          </nav>

          <article class="em-card lg-doc">
            <header class="lg-doc__head">
              <h1>{{ active.label }}</h1>
              <span class="lg-doc__status">Summary · preview</span>
            </header>

            <h2 class="lg-doc__sub">Key points</h2>
            <ol class="lg-doc__points">
              <li v-for="point in doc.points" :key="point">{{ point }}</li>
            </ol>

            <h2 class="lg-doc__sub">Summary</h2>
            <p class="lg-doc__body">{{ doc.body }}</p>

            <footer class="lg-doc__foot">
              <p>This is a preview summary. Formal, counsel-approved documents are available on request.</p>
              <a class="em-link" href="mailto:legal@fibonai.app">legal@fibonai.app <span aria-hidden="true">→</span></a>
            </footer>
          </article>
        </div>
      </div>
    </section>
  </div>
</template>
