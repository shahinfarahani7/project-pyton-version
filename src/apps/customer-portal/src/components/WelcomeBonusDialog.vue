<script setup>
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';

import { dismissWelcomeBonus, rememberWelcomeBonusShown, welcomeBonusPending } from '../auth/welcomeBonus';
import { t } from '../i18n';
import StrokeIcon from './ui/StrokeIcon.vue';

const open = ref(welcomeBonusPending());
const continueButton = ref(null);

function close() {
  if (!open.value) return;
  open.value = false;
  dismissWelcomeBonus();
}

function onKeydown(event) {
  if (event.key === 'Escape') close();
}

watch(
  open,
  (value) => {
    document.body.classList.toggle('fn-bonus-open', value);
  },
  { immediate: true },
);

onMounted(async () => {
  window.addEventListener('keydown', onKeydown);
  if (!open.value) return;
  rememberWelcomeBonusShown();
  await nextTick();
  continueButton.value?.focus();
});

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown);
  document.body.classList.remove('fn-bonus-open');
});
</script>

<template>
  <div v-if="open" class="fn-bonus" data-testid="welcome-bonus">
    <div class="fn-bonus__backdrop" @click="close" />
    <section
      class="fn-bonus__card"
      role="dialog"
      aria-modal="true"
      aria-labelledby="welcome-bonus-title"
    >
      <button type="button" class="fn-bonus__close" :aria-label="t('bonus.close')" @click="close">
        <StrokeIcon name="close" />
      </button>
      <p class="fn-eyebrow">{{ t('bonus.eyebrow') }}</p>
      <p class="fn-bonus__amount">
        <span>{{ t('bonus.amount') }}</span>
        <small>{{ t('bonus.unit') }}</small>
      </p>
      <h2 id="welcome-bonus-title">{{ t('bonus.title') }}</h2>
      <p class="fn-bonus__body">{{ t('bonus.body') }}</p>
      <button
        ref="continueButton"
        type="button"
        class="md-btn md-btn-filled fn-bonus__cta"
        data-testid="welcome-bonus-continue"
        @click="close"
      >
        {{ t('bonus.continue') }}
      </button>
    </section>
  </div>
</template>
