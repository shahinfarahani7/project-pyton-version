<script setup>
import EmFinalCta from '../components/EmFinalCta.vue';
import EmPageHero from '../components/EmPageHero.vue';
import { workerApkUrl, workerReleaseUrl } from '../config/env.js';
import { workerPoints } from '../content/site.js';
import '../home.css';
import '../pages.css';

const steps = [
  { no: '1', title: 'Install the app', body: 'Download the APK and allow installs from this source when Android asks.' },
  { no: '2', title: 'Get the AI model', body: 'The app downloads and checks the model separately. Wi-Fi is recommended.' },
  { no: '3', title: 'Turn on availability', body: 'Tasks arrive only while availability is on. Turn it off any time.' },
];
</script>

<template>
  <div class="em-home em-page">
    <EmPageHero
      eyebrow="For Android phone owners"
      :lines="['Put Your Phone', 'To Work.']"
      lead="The FibonAI Worker app runs AI tasks on your phone while you opt in. When your answer matches the other phones, you earn FibonAI tokens."
    >
      <a class="em-pill em-pill--solid" :href="workerApkUrl" download="FibonAi.apk">Download the app <span class="em-pill__chev">↓</span></a>
      <a class="em-pill em-pill--ghost" :href="workerReleaseUrl" target="_blank" rel="noopener noreferrer">Verify checksum <span class="em-pill__chev">›</span></a>
      <template #below>
        <p class="em-page-hero__meta">Android 8.0 or later · rewards are variable and not guaranteed · not crypto mining</p>
      </template>
      <template #aside>
        <div class="wk-stage" aria-hidden="true">
          <div class="em-device wk-device">
            <span class="em-device__hole"></span>
            <div class="em-device__screen">
              <p class="em-device__app">FibonAI Worker</p>
              <img class="em-device__mascot" src="/mascot/run_loop.webp" alt="" width="528" height="320" decoding="async" />
              <span class="em-device__chip"><i></i>Running a task</span>
              <span class="em-device__bar"><i></i></span>
            </div>
          </div>
          <span class="wk-badge wk-badge--a">✓ Answer matched</span>
          <span class="wk-badge wk-badge--b">Battery 64% · cool</span>
        </div>
      </template>
    </EmPageHero>

    <section v-reveal class="em-section">
      <div class="container">
        <p class="em-eyebrow">Get started</p>
        <h2 class="em-title">Three Steps<br />To Your First Task.</h2>
        <ol class="wk-steps">
          <li v-for="step in steps" :key="step.no" class="wk-step">
            <span class="wk-step__no">{{ step.no }}</span>
            <h3>{{ step.title }}</h3>
            <p>{{ step.body }}</p>
          </li>
        </ol>
      </div>
    </section>

    <section v-reveal class="em-section">
      <div class="container wk-earn">
        <div>
          <p class="em-eyebrow">Rewards</p>
          <h2 class="em-title">Match The Others.<br />Earn Tokens.</h2>
          <p class="em-lead">Every task goes to at least three phones. If your answer matches the agreed one, you earn FibonAI tokens. Answers that do not match earn nothing, and phones that cheat are warned, then removed.</p>
        </div>
        <div class="wk-earn__viz" aria-hidden="true">
          <div class="wk-earn__row"><span class="wk-earn__you">You</span><span class="hw-vote hw-vote--a">✓</span><b>+ tokens</b></div>
          <div class="wk-earn__row"><span>Phone B</span><span class="hw-vote hw-vote--a">✓</span><b>+ tokens</b></div>
          <div class="wk-earn__row"><span>Phone C</span><span class="hw-vote hw-vote--b">✕</span><b class="is-muted">no reward</b></div>
        </div>
      </div>
    </section>

    <section v-reveal class="em-section">
      <div class="container">
        <article class="em-card wk-rules">
          <div>
            <p class="em-eyebrow">The rules</p>
            <h2 class="wk-rules__title">What The App<br />Promises You.</h2>
          </div>
          <ul class="wk-rules__list">
            <li v-for="point in workerPoints" :key="point">{{ point }}</li>
          </ul>
        </article>
      </div>
    </section>

    <EmFinalCta
      title="Ready To Join?"
      lead="Install the app, let it download the model, and turn on availability."
      cta-label="Download the app"
      :href="workerApkUrl"
      download="FibonAi.apk"
    />
  </div>
</template>
