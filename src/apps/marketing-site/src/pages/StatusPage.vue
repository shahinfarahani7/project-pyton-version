<script setup>
import { RouterLink } from 'vue-router';

import EmFinalCta from '../components/EmFinalCta.vue';
import EmPageHero from '../components/EmPageHero.vue';
import { portalLoginUrl } from '../config/env.js';
import { statusComponents } from '../content/site.js';
import '../home.css';
import '../pages.css';
</script>

<template>
  <div class="em-home em-page">
    <EmPageHero
      eyebrow="System status"
      :lines="['How The Platform', 'Fits Together.']"
      lead="FibonAI is a few services working in a chain. This page shows what each one does and how a task moves through them."
    >
      <template #below>
        <div class="st-notice" role="note">
          <span class="st-notice__dot" aria-hidden="true"></span>
          <div>
            <strong>Live status is not published on this page yet.</strong>
            <p>
              Every task shows its own live status in the customer portal. If something looks wrong,
              <RouterLink :to="{ name: 'contact' }">contact us</RouterLink>.
            </p>
          </div>
        </div>
      </template>
    </EmPageHero>

    <section class="em-section">
      <div class="container">
        <p class="em-eyebrow">Components</p>
        <h2 class="em-title">One Task, Five Stops.</h2>
        <ol class="st-chain">
          <li v-for="(item, index) in statusComponents" :key="item.name" class="st-chain__item">
            <span class="st-chain__no">{{ String(index + 1).padStart(2, '0') }}</span>
            <div class="st-chain__card">
              <span class="st-chain__glyph" aria-hidden="true">{{ item.glyph }}</span>
              <h3>{{ item.name }}</h3>
              <p>{{ item.role }}</p>
            </div>
          </li>
        </ol>
      </div>
    </section>

    <section class="em-section">
      <div class="container st-help">
        <div>
          <p class="em-eyebrow">During an incident</p>
          <h2 class="em-title">Your Tasks Stay Safe.</h2>
        </div>
        <ul class="st-help__list">
          <li><strong>Nothing is hidden.</strong> Every attempt and routing decision is recorded on the task.</li>
          <li><strong>No silent cloud.</strong> Cloud runs only when your execution policy allows it, and the reason is recorded.</li>
          <li><strong>Webhooks retry.</strong> Failed deliveries are retried, then kept in a dead-letter queue you can replay.</li>
        </ul>
      </div>
    </section>

    <EmFinalCta
      title="Check A Task Right Now"
      lead="Open the customer portal to see the live status of every task in your workspace."
      cta-label="Open the portal"
      :href="portalLoginUrl"
    />
  </div>
</template>
