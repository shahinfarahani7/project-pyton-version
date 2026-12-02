<script setup>
import { computed } from 'vue';

import { verificationCodeBlocks } from './otpBlocks';

const props = defineProps({
  modelValue: { type: String, default: '' },
  testId: { type: String, required: true },
  length: { type: Number, default: 6 },
});

const emit = defineEmits(['update:modelValue']);

const groups = computed(() => verificationCodeBlocks(props.modelValue, props.length));
const activeIndex = computed(() => Math.min(String(props.modelValue ?? '').length, props.length - 1));

function onInput(event) {
  const next = String(event.target.value).replace(/\D/g, '').slice(0, props.length);
  event.target.value = next;
  emit('update:modelValue', next);
}
</script>

<template>
  <div class="otp-blocks">
    <input
      :value="modelValue"
      class="otp-blocks__input"
      type="text"
      name="one-time-code"
      inputmode="numeric"
      autocomplete="one-time-code"
      :maxlength="length"
      :pattern="`\\d{${length}}`"
      required
      :data-testid="testId"
      @input="onInput"
    />
    <div class="otp-blocks__groups" aria-hidden="true">
      <div v-for="(group, groupIndex) in groups" :key="groupIndex" class="otp-blocks__group" data-testid="login-otp-group">
        <span
          v-for="cell in group"
          :key="cell.index"
          class="otp-blocks__cell"
          :class="{
            'is-filled': cell.digit !== '',
            'is-active': cell.index === activeIndex && modelValue.length < length,
          }"
          data-testid="login-otp-cell"
        >{{ cell.digit }}</span>
      </div>
    </div>
  </div>
</template>
