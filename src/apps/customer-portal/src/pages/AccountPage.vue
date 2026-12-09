<script setup>
import { computed, nextTick, ref, watch } from 'vue';

import { portalApi } from '../api/client';
import { useSession } from '../auth/session';
import OtpCodeInput from '../components/OtpCodeInput.vue';
import OtpExpiryTimer from '../components/OtpExpiryTimer.vue';
import { useAsyncResource } from '../composables/useAsyncResource';
import { useCodeExpiry } from '../composables/useCodeExpiry';
import { t } from '../i18n';

const session = useSession();

const { data: profile, loading } = useAsyncResource(() => portalApi.currentPrincipal(), {
  enabled: () => session.authenticated,
});

const initials = computed(() => {
  const parts = String(profile.value?.displayName || '')
    .trim()
    .split(/\s+/)
    .filter(Boolean);
  if (!parts.length) {
    return 'FN';
  }
  return parts
    .slice(0, 2)
    .map((part) => part[0])
    .join('')
    .toUpperCase();
});

const accountEmail = computed(() => String(profile.value?.email || '').trim());

const step = ref('idle');
const code = ref('');
const otpInput = ref(null);
const challengeId = ref('');
const devCode = ref('');
const resetToken = ref('');
const password = ref('');
const confirmPassword = ref('');
const showPassword = ref(false);
const error = ref('');
const submitting = ref(false);
const {
  remainingSeconds: codeSecondsLeft,
  expired: codeExpired,
  arm: armCodeExpiry,
  clear: clearCodeExpiry,
} = useCodeExpiry();

watch(code, (value, previous) => {
  if (value !== previous && error.value) error.value = '';
});

async function focusRejectedCode() {
  await nextTick();
  otpInput.value?.focusForCorrection();
}

function resetFields() {
  code.value = '';
  challengeId.value = '';
  devCode.value = '';
  resetToken.value = '';
  password.value = '';
  confirmPassword.value = '';
  showPassword.value = false;
  clearCodeExpiry();
  error.value = '';
}

async function requestReset() {
  error.value = '';
  const email = accountEmail.value;
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
    error.value = t('login.invalidEmail');
    return;
  }
  submitting.value = true;
  try {
    const issued = await session.requestPasswordReset({ email });
    challengeId.value = issued.challengeId;
    devCode.value = typeof issued.devCode === 'string' ? issued.devCode : '';
    code.value = '';
    resetToken.value = '';
    armCodeExpiry(issued);
    step.value = 'code';
  } catch (err) {
    error.value = err instanceof Error ? err.message : t('login.resetFailed');
  } finally {
    submitting.value = false;
  }
}

async function confirmReset() {
  error.value = '';
  const value = code.value.trim();
  if (!/^\d{6}$/.test(value)) {
    error.value = t('login.invalidCode');
    await focusRejectedCode();
    return;
  }
  submitting.value = true;
  let rejected = false;
  try {
    const grant = await session.confirmPasswordReset({
      email: accountEmail.value,
      challengeId: challengeId.value,
      code: value,
    });
    resetToken.value = grant.resetToken;
    devCode.value = '';
    password.value = '';
    confirmPassword.value = '';
    step.value = 'password';
  } catch (err) {
    rejected = true;
    error.value = err instanceof Error ? err.message : t('login.resetFailed');
  } finally {
    submitting.value = false;
  }
  if (rejected) await focusRejectedCode();
}

async function completeReset() {
  error.value = '';
  if (password.value.length < 8) {
    error.value = t('login.shortPassword');
    return;
  }
  if (password.value !== confirmPassword.value) {
    error.value = t('login.passwordMismatch');
    return;
  }
  submitting.value = true;
  try {
    await session.completePasswordReset({
      email: accountEmail.value,
      resetToken: resetToken.value,
      password: password.value,
    });
    resetFields();
    step.value = 'done';
  } catch (err) {
    error.value = err instanceof Error ? err.message : t('login.resetFailed');
  } finally {
    submitting.value = false;
  }
}

function startAgain() {
  resetFields();
  step.value = 'idle';
}
</script>

<template>
  <section class="em-page fn-split">
    <article class="md-card">
      <h2 class="em-section-title">{{ t('account.session') }}</h2>
      <div v-if="loading" class="md-skeleton" style="height: 4rem" />
      <template v-else>
        <div class="fn-profile">
          <span class="fn-avatar fn-avatar--large" aria-hidden="true">{{ initials }}</span>
          <div>
            <h2>{{ profile?.displayName || '—' }}</h2>
            <p class="fn-sub">{{ profile?.email || '—' }}</p>
          </div>
        </div>
        <dl class="em-kv-list">
          <div>
            <dt>{{ t('account.name') }}</dt>
            <dd>{{ profile?.displayName || '—' }}</dd>
          </div>
          <div>
            <dt>{{ t('account.email') }}</dt>
            <dd>{{ profile?.email || '—' }}</dd>
          </div>
        </dl>
      </template>
    </article>

    <article class="md-card">
      <h2 class="em-section-title">{{ t('account.resetTitle') }}</h2>
      <form
        v-if="step === 'code'"
        class="login-form"
        data-testid="account-reset-code-form"
        @submit.prevent="confirmReset"
      >
        <p class="login-note">{{ t('login.resetCodeSent', { email: accountEmail }) }}</p>
        <OtpExpiryTimer :remaining-seconds="codeSecondsLeft" />
        <p v-if="devCode" class="login-dev-code" data-testid="account-reset-dev-code">
          {{ t('login.devCode', { code: devCode }) }}
        </p>
        <label class="md-field">
          {{ t('login.otp') }}
          <OtpCodeInput ref="otpInput" v-model="code" test-id="account-reset-otp" />
        </label>
        <p v-if="error" class="md-alert md-alert--error" role="alert">{{ error }}</p>
        <button type="submit" class="md-btn md-btn-filled" data-testid="account-reset-verify" :disabled="submitting || codeExpired">
          {{ t('login.confirmEmail') }}
        </button>
        <div class="login-form__links">
          <button type="button" class="md-btn md-btn-text" data-testid="account-reset-resend" :disabled="submitting" @click="requestReset">
            {{ t('login.resend') }}
          </button>
        </div>
      </form>
      <form
        v-else-if="step === 'password'"
        class="login-form"
        data-testid="account-reset-password-form"
        @submit.prevent="completeReset"
      >
        <p class="login-note">{{ t('login.resetPasswordNote', { email: accountEmail }) }}</p>
        <label class="md-field">
          {{ t('login.password') }}
          <span class="login-field-control">
            <input
              v-model="password"
              class="md-input"
              :type="showPassword ? 'text' : 'password'"
              name="new-password"
              autocomplete="new-password"
              required
              data-testid="account-reset-password"
            />
            <button
              type="button"
              class="login-field-toggle"
              :aria-label="showPassword ? t('login.hidePassword') : t('login.showPassword')"
              :aria-pressed="showPassword"
              @click="showPassword = !showPassword"
            >
              <span class="material-symbols-outlined" aria-hidden="true">{{ showPassword ? 'visibility_off' : 'visibility' }}</span>
            </button>
          </span>
          <ul class="login-password-rules">
            <li :class="{ 'is-met': password.length >= 8 }">{{ t('login.ruleLength') }}</li>
          </ul>
        </label>
        <label class="md-field">
          {{ t('login.confirmPassword') }}
          <input
            v-model="confirmPassword"
            class="md-input"
            :type="showPassword ? 'text' : 'password'"
            name="confirm-password"
            autocomplete="new-password"
            required
            data-testid="account-reset-confirm"
          />
          <ul class="login-password-rules">
            <li :class="{ 'is-met': confirmPassword.length > 0 && confirmPassword === password }">
              {{ t('login.ruleMatch') }}
            </li>
          </ul>
        </label>
        <p v-if="error" class="md-alert md-alert--error" role="alert">{{ error }}</p>
        <button type="submit" class="md-btn md-btn-filled" data-testid="account-reset-save" :disabled="submitting">
          {{ t('login.savePassword') }}
        </button>
      </form>
      <div v-else-if="step === 'done'" class="login-form" data-testid="account-reset-done">
        <p class="md-alert md-alert--success" role="status">{{ t('account.resetSaved') }}</p>
        <button type="button" class="md-btn md-btn-text" data-testid="account-reset-again" @click="startAgain">
          {{ t('account.resetAgain') }}
        </button>
      </div>
      <form v-else class="login-form" data-testid="account-reset-form" @submit.prevent="requestReset">
        <p class="login-note">{{ t('account.resetNote', { email: accountEmail || '—' }) }}</p>
        <p v-if="error" class="md-alert md-alert--error" role="alert">{{ error }}</p>
        <button
          type="submit"
          class="md-btn md-btn-filled"
          data-testid="account-reset-send"
          :disabled="submitting || loading || !accountEmail"
        >
          {{ t('account.sendCode') }}
        </button>
      </form>
    </article>
  </section>
</template>
