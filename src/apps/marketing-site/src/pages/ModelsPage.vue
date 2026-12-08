<script setup>
import { computed, ref } from 'vue';

import EmFinalCta from '../components/EmFinalCta.vue';
import { catalogGroups, taskCatalog } from '../content/site.js';
import '../home.css';
import '../pages.css';

const query = ref('');
const group = ref('all');

const groupLabel = Object.fromEntries(catalogGroups.map((item) => [item.id, item.label]));
const countFor = (id) => taskCatalog.filter((task) => task.group === id).length;

const results = computed(() => {
  const needle = query.value.trim().toLowerCase();
  return taskCatalog.filter(
    (task) =>
      (group.value === 'all' || task.group === group.value) &&
      (!needle || task.name.toLowerCase().includes(needle) || task.code.includes(needle)),
  );
});
</script>

<template>
  <div class="em-home em-page">
    <section class="em-section mdl-hero">
      <div class="container">
        <p class="em-eyebrow">Models & task types</p>
        <h1 class="mdl-hero__title"><span class="mdl-hero__count">{{ taskCatalog.length }}</span> task types.<br />One contract.</h1>
        <p class="em-page-hero__lead">Every task type has a defined input, a result shape, and a difficulty class. Each runs on signed models that the phone checks before use, and every answer is checked by at least three phones.</p>

        <div class="mdl-tools">
          <label class="mdl-search">
            <span aria-hidden="true">⌕</span>
            <input v-model="query" type="search" placeholder="Search, e.g. receipt or translate" aria-label="Search task types" />
          </label>
          <div class="mdl-filters" role="group" aria-label="Filter by family">
            <button type="button" class="mdl-filter" :class="{ 'is-active': group === 'all' }" :aria-pressed="group === 'all'" @click="group = 'all'">
              All <small>{{ taskCatalog.length }}</small>
            </button>
            <button
              v-for="item in catalogGroups"
              :key="item.id"
              type="button"
              class="mdl-filter"
              :class="{ 'is-active': group === item.id }"
              :aria-pressed="group === item.id"
              @click="group = item.id"
            >
              {{ item.label }} <small>{{ countFor(item.id) }}</small>
            </button>
          </div>
        </div>
      </div>
    </section>

    <section class="em-section mdl-results-section">
      <div class="container">
        <p class="mdl-status" aria-live="polite">{{ results.length }} of {{ taskCatalog.length }} task types</p>
        <ul v-if="results.length" class="mdl-grid">
          <li v-for="task in results" :key="task.code" class="mdl-card" :class="`mdl-card--${task.group}`">
            <small>{{ groupLabel[task.group] }}</small>
            <h2>{{ task.name }}</h2>
            <code>{{ task.code }}</code>
          </li>
        </ul>
        <p v-else class="mdl-empty">No task type matches “{{ query }}”. Try a shorter word, or <button type="button" class="mdl-empty__reset" @click="query = ''; group = 'all'">clear the filters</button>.</p>
      </div>
    </section>

    <EmFinalCta
      title="Need A Task Type We Do Not List?"
      lead="Tell us about your workload and we will tell you what fits."
    />
  </div>
</template>
