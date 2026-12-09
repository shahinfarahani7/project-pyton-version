<script setup>
import { RouterLink } from 'vue-router';

defineProps({
  title: { type: String, required: true },
  lead: { type: String, required: true },
  ctaLabel: { type: String, default: 'Get in touch' },
  ctaTo: { type: String, default: 'contact' },
  href: { type: String, default: '' },
  download: { type: String, default: undefined },
});
</script>

<template>
  <section v-reveal class="em-section em-final">
    <div class="container em-final__inner">
      <h2 class="em-title em-title--center">{{ title }}</h2>
      <p class="em-lead em-lead--center">{{ lead }}</p>
      <a v-if="href" class="em-pill em-pill--solid" :href="href" :download="download">
        {{ ctaLabel }} <span class="em-pill__chev">{{ download ? '↓' : '›' }}</span>
      </a>
      <RouterLink v-else class="em-pill em-pill--solid" :to="{ name: ctaTo }">
        {{ ctaLabel }} <span class="em-pill__chev">›</span>
      </RouterLink>
      <div class="em-final__beam" aria-hidden="true"></div>
    </div>
  </section>
</template>
