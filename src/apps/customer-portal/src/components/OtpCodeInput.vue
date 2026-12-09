<script setup>
import { computed, nextTick, ref } from 'vue';

import { verificationCodeBlocks } from './otpBlocks';

const props = defineProps({
  modelValue: { type: String, default: '' },
  testId: { type: String, required: true },
  length: { type: Number, default: 6 },
});

const emit = defineEmits(['update:modelValue']);

const root = ref(null);
const inputRef = ref(null);
const focused = ref(false);
const caret = ref(0);
let pointerSelecting = false;
let suppressNextBeforeInput = false;

const groups = computed(() => verificationCodeBlocks(props.modelValue, props.length));
const activeIndex = computed(() => {
  const filled = digitsFrom(props.modelValue).length;
  if (filled >= props.length) {
    return focused.value ? Math.min(Math.max(caret.value, 0), props.length - 1) : -1;
  }
  return Math.min(filled, props.length - 1);
});

function digitsFrom(raw) {
  return String(raw ?? '').replace(/\D/g, '').slice(0, props.length);
}

function commit(next, caretPos) {
  emit('update:modelValue', next);
  return placeCaret(caretPos);
}

function placeCaret(position) {
  return nextTick(() => {
    const input = inputRef.value;
    if (!input) return;
    const pos = Math.max(0, Math.min(position, input.value.length));
    input.setSelectionRange(pos, pos);
    caret.value = pos;
  });
}

function armBeforeInputGuard() {
  suppressNextBeforeInput = true;
  nextTick(() => {
    suppressNextBeforeInput = false;
  });
}

function onInput(event) {
  const input = event.target;
  const next = digitsFrom(input.value);
  const pos = input.selectionStart ?? next.length;
  input.value = next;
  if (next !== digitsFrom(props.modelValue)) emit('update:modelValue', next);
  nextTick(() => {
    const field = inputRef.value;
    if (!field) return;
    const clamped = Math.max(0, Math.min(pos, next.length));
    field.setSelectionRange(clamped, clamped);
    caret.value = clamped;
  });
}

// maxlength drops keystrokes once six digits are in. After a rejected code the
// caret is often parked at the start, so Backspace and the next digit must
// still change the value.
function onKeydown(event) {
  if (event.altKey || event.ctrlKey || event.metaKey) return;
  if (applyEdit(event, event.key === 'Backspace' ? 'backspace' : event.key)) {
    armBeforeInputGuard();
  }
}

function onBeforeInput(event) {
  if (suppressNextBeforeInput) {
    suppressNextBeforeInput = false;
    event.preventDefault();
    return;
  }
  if (event.inputType === 'deleteContentBackward') {
    applyEdit(event, 'backspace');
    return;
  }
  if (event.inputType === 'insertText') applyEdit(event, event.data ?? '');
}

function applyEdit(event, key) {
  const input = event.target;
  if (!(input instanceof HTMLInputElement)) return false;
  const value = digitsFrom(props.modelValue);
  const start = input.selectionStart ?? 0;
  const end = input.selectionEnd ?? 0;
  if (key === 'backspace' && start === end && start === 0 && value.length > 0) {
    event.preventDefault();
    commit(value.slice(0, -1), value.length - 1);
    return true;
  }
  if (!/^\d$/.test(key) || start !== end || value.length < props.length) return false;
  event.preventDefault();
  const index = Math.min(start, value.length - 1);
  commit(`${value.slice(0, index)}${key}${value.slice(index + 1)}`, index + 1);
  return true;
}

function onPaste(event) {
  const input = event.target;
  if (!(input instanceof HTMLInputElement)) return;
  const pasted = digitsFrom(event.clipboardData?.getData('text') ?? '');
  if (!pasted) return;
  event.preventDefault();
  armBeforeInputGuard();
  const value = digitsFrom(props.modelValue);
  const start = input.selectionStart ?? value.length;
  const end = input.selectionEnd ?? start;
  if (pasted.length >= props.length) {
    const next = pasted.slice(0, props.length);
    commit(next, next.length);
    return;
  }
  const next = digitsFrom(`${value.slice(0, start)}${pasted}${value.slice(end)}`);
  commit(next, Math.min(start + pasted.length, next.length));
}

function onFocus(event) {
  focused.value = true;
  const input = event.target;
  const value = digitsFrom(props.modelValue);
  nextTick(() => {
    if (pointerSelecting || document.activeElement !== input) return;
    const start = input.selectionStart ?? 0;
    const end = input.selectionEnd ?? 0;
    if (value.length >= props.length && start === 0 && end === 0) {
      input.setSelectionRange(value.length, value.length);
      caret.value = value.length;
      return;
    }
    caret.value = start;
  });
}

function onBlur() {
  focused.value = false;
}

function onPointerUp(event) {
  if (event.pointerType === 'mouse' && event.button !== 0) return;
  const input = inputRef.value;
  const rootEl = root.value;
  if (!input || !rootEl) return;
  const cells = [...rootEl.querySelectorAll('.otp-blocks__cell')];
  if (!cells.length) return;
  let index = 0;
  let best = Infinity;
  cells.forEach((cell, cellIndex) => {
    const rect = cell.getBoundingClientRect();
    const center = rect.left + rect.width / 2;
    const dist = Math.abs(event.clientX - center);
    if (dist < best) {
      best = dist;
      index = cellIndex;
    }
  });
  const value = digitsFrom(props.modelValue);
  pointerSelecting = true;
  input.focus();
  nextTick(() => {
    if (index < value.length) {
      input.setSelectionRange(index, index + 1);
      caret.value = index;
    } else {
      const pos = value.length;
      input.setSelectionRange(pos, pos);
      caret.value = pos;
    }
    pointerSelecting = false;
  });
}

function focusForCorrection() {
  const input = inputRef.value;
  if (!input) return;
  const value = digitsFrom(props.modelValue);
  input.focus();
  focused.value = true;
  if (!value) {
    caret.value = 0;
    return;
  }
  input.setSelectionRange(0, value.length);
  caret.value = 0;
}

defineExpose({ focusForCorrection });
</script>

<template>
  <div ref="root" class="otp-blocks" @pointerup="onPointerUp">
    <input
      ref="inputRef"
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
      @keydown="onKeydown"
      @beforeinput="onBeforeInput"
      @paste="onPaste"
      @input="onInput"
      @focus="onFocus"
      @blur="onBlur"
    />
    <div class="otp-blocks__groups" aria-hidden="true">
      <div v-for="(group, groupIndex) in groups" :key="groupIndex" class="otp-blocks__group" data-testid="login-otp-group">
        <span
          v-for="cell in group"
          :key="cell.index"
          class="otp-blocks__cell"
          :class="{
            'is-filled': cell.digit !== '',
            'is-active': cell.index === activeIndex,
          }"
          data-testid="login-otp-cell"
        >{{ cell.digit }}</span>
      </div>
    </div>
  </div>
</template>
