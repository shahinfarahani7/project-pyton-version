<script setup>
import { computed } from 'vue';

import { t } from '../i18n';

const props = defineProps({
  remainingSeconds: { type: Number, required: true },
});

const expired = computed(() => props.remainingSeconds <= 0);

const clock = computed(() => {
  const total = Math.max(0, props.remainingSeconds);
  const minutes = Math.floor(total / 60);
  const seconds = total % 60;
  return `${minutes}:${String(seconds).padStart(2, '0')}`;
});
</script>

<template>
  <p
    class="otp-timer"
    :class="{ 'otp-timer--expired': expired }"
    data-testid="otp-expiry-timer"
    role="timer"
    :aria-live="expired ? 'polite' : 'off'"
  >
    <span>{{ expired ? t('login.codeExpired') : t('login.codeExpiresIn') }}</span>
    <span v-if="!expired" class="otp-timer__clock" data-testid="otp-expiry-clock">{{ clock }}</span>
  </p>
</template>
