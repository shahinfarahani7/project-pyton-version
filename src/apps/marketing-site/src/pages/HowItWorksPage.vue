<script setup>
import { computed, ref } from 'vue';
import { RouterLink } from 'vue-router';

import EmFinalCta from '../components/EmFinalCta.vue';
import EmPageHero from '../components/EmPageHero.vue';
import { portalApiKeysUrl } from '../config/env.js';
import { executionPolicies, flowSteps } from '../content/site.js';
import '../home.css';
import '../pages.css';

const stepVisuals = ['upload', 'gauge', 'phones', 'agree'];

const rounds = [
  { label: 'Round 1', votes: ['a', 'a', 'b'], result: '2 of 3 agree · accepted' },
  { label: 'If no match', votes: ['a', 'b', 'c', 'a', 'a'], result: '+2 phones · 3 of 5 agree' },
];

const policyId = ref('edge_preferred');
const policy = computed(() => executionPolicies.find((item) => item.id === policyId.value));
const policyRoute = {
  edge_only: { edge: true, cloud: false, note: 'cloud never used' },
  edge_preferred: { edge: true, cloud: 'fallback', note: 'cloud only as fallback · reason recorded' },
  cloud_permitted: { edge: true, cloud: true, note: 'edge and cloud · route recorded' },
};
</script>

<template>
  <div class="em-home em-page">
    <EmPageHero
      align="center"
      eyebrow="How it works"
      :lines="['Four Steps.', 'One Agreed Answer.']"
      lead="Send a task, see the credits it uses, and get back only the answer that at least three independent phones agree on."
    >
      <RouterLink class="em-pill em-pill--solid" :to="{ name: 'contact' }">Get access <span class="em-pill__chev">›</span></RouterLink>
      <a class="em-pill em-pill--ghost" :href="portalApiKeysUrl" target="_blank" rel="noopener noreferrer">Get your API key <span class="em-pill__chev">↗</span></a>
      <template #below>
        <div class="hw-pipe" aria-hidden="true">
          <span class="hw-pipe__node">Your task</span>
          <span class="hw-pipe__wire"><i></i></span>
          <span class="hw-pipe__node">Assess</span>
          <span class="hw-pipe__wire"><i></i></span>
          <span class="hw-pipe__phones"><b></b><b></b><b></b></span>
          <span class="hw-pipe__wire"><i></i></span>
          <span class="hw-pipe__node hw-pipe__node--ok">✓ Agreed</span>
        </div>
      </template>
    </EmPageHero>

    <section class="em-section">
      <div class="container">
        <ol class="hw-steps">
          <li v-for="(step, index) in flowSteps" :key="step.step" v-reveal class="hw-step" :class="{ 'hw-step--flip': index % 2 }">
            <div class="hw-step__copy">
              <span class="hw-step__no">{{ step.step }}</span>
              <h2>{{ step.title }}</h2>
              <p>{{ step.body }}</p>
            </div>
            <div class="hw-step__art" :class="`hw-art--${stepVisuals[index]}`" aria-hidden="true">
              <template v-if="stepVisuals[index] === 'upload'">
                <span class="hw-file">invoice.pdf</span><span class="hw-file hw-file--b">receipt.jpg</span><span class="hw-file hw-file--c">notes.txt</span>
              </template>
              <template v-else-if="stepVisuals[index] === 'gauge'">
                <span class="hw-gauge"><i></i></span><span class="hw-gauge__label">difficulty 1 · 1 credit</span>
              </template>
              <template v-else-if="stepVisuals[index] === 'phones'">
                <span class="hw-phone"></span><span class="hw-phone"></span><span class="hw-phone"></span>
              </template>
              <template v-else>
                <span class="hw-check">✓</span><span class="hw-gauge__label">result + audit trail</span>
              </template>
            </div>
          </li>
        </ol>
      </div>
    </section>

    <section v-reveal class="em-section">
      <div class="container hw-consensus">
        <div>
          <p class="em-eyebrow">Verification</p>
          <h2 class="em-title">Three Phones.<br />One Answer.</h2>
          <p class="em-lead">If at least two of three phones agree, the answer is accepted. If not, two more phones join each round, for up to ten rounds. Phones that cheat are warned, then removed.</p>
        </div>
        <div class="hw-rounds" aria-label="Consensus rounds example">
          <div v-for="round in rounds" :key="round.label" class="hw-round">
            <small>{{ round.label }}</small>
            <div class="hw-round__votes">
              <span v-for="(vote, index) in round.votes" :key="index" class="hw-vote" :class="`hw-vote--${vote}`">{{ vote === 'a' ? '✓' : '✕' }}</span>
            </div>
            <strong>{{ round.result }}</strong>
          </div>
        </div>
      </div>
    </section>

    <section v-reveal class="em-section">
      <div class="container">
        <p class="em-eyebrow">Execution policies</p>
        <h2 class="em-title">You Decide Where<br />Tasks Run.</h2>
        <div class="hw-policy">
          <div class="hw-policy__tabs" role="tablist" aria-label="Execution policy">
            <button
              v-for="item in executionPolicies"
              :key="item.id"
              type="button"
              role="tab"
              class="hw-policy__tab"
              :class="{ 'is-active': item.id === policyId }"
              :aria-selected="item.id === policyId"
              @click="policyId = item.id"
            >
              {{ item.title }}<em v-if="item.isDefault">default</em>
            </button>
          </div>
          <div class="hw-policy__panel" role="tabpanel">
            <div>
              <code class="em-policy__id">{{ policy.id }}</code>
              <p>{{ policy.body }}</p>
            </div>
            <div class="hw-route" aria-hidden="true">
              <span class="hw-route__node">Task</span>
              <span class="hw-route__line is-on"></span>
              <span class="hw-route__node hw-route__node--edge">Phones</span>
              <span class="hw-route__line" :class="{ 'is-on': policyRoute[policyId].cloud, 'is-dashed': policyRoute[policyId].cloud === 'fallback' }"></span>
              <span class="hw-route__node" :class="{ 'is-off': !policyRoute[policyId].cloud }">Cloud</span>
              <small>{{ policyRoute[policyId].note }}</small>
            </div>
          </div>
        </div>
      </div>
    </section>

    <section v-reveal class="em-section">
      <div class="container hw-credits">
        <p class="em-gradient-text em-gradient-text--blue" aria-hidden="true">First month free.</p>
        <span class="sr-only">First month free.</span>
        <ul class="hw-credits__list">
          <li><strong>See it first</strong>You always see the credits before you confirm.</li>
          <li><strong>Harder uses more</strong>Each task is placed in a difficulty class.</li>
          <li><strong>Then monthly credit</strong>After the first month, add credit to keep going.</li>
        </ul>
      </div>
    </section>

    <EmFinalCta
      title="See It In The Portal"
      lead="Create a task, watch its status live, and inspect the result and every step that produced it."
      cta-label="Contact us for access"
    />
  </div>
</template>
