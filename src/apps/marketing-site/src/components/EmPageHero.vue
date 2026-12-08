<script setup>
defineProps({
  eyebrow: { type: String, default: '' },
  lines: { type: Array, required: true },
  lead: { type: String, default: '' },
  align: { type: String, default: 'left' },
});
</script>

<template>
  <section class="em-section em-page-hero" :class="[`em-page-hero--${align}`, { 'em-page-hero--split': $slots.aside }]">
    <div class="container em-page-hero__grid">
      <div class="em-page-hero__copy">
        <p v-if="eyebrow" class="em-eyebrow">{{ eyebrow }}</p>
        <h1 class="em-page-hero__title">
          <template v-for="(line, index) in lines" :key="line">{{ line }}<br v-if="index < lines.length - 1" /></template>
        </h1>
        <p v-if="lead" class="em-page-hero__lead">{{ lead }}</p>
        <div v-if="$slots.default" class="em-page-hero__actions"><slot /></div>
        <slot name="below" />
      </div>
      <div v-if="$slots.aside" class="em-page-hero__aside"><slot name="aside" /></div>
    </div>
  </section>
</template>
