<script setup>
import { nextTick, ref, watch } from 'vue';
import { useRouter } from 'vue-router';

import { authApi } from '../api/client';
import BrandLockup from '../components/BrandLockup.vue';
import OtpCodeInput from '../components/OtpCodeInput.vue';
import OtpExpiryTimer from '../components/OtpExpiryTimer.vue';
import { useSession } from '../auth/session';
import { useCodeExpiry } from '../composables/useCodeExpiry';
import { t } from '../i18n';
import { trackEvent } from '../telemetry';

const session = useSession();
const router = useRouter();

const email = ref('');
const password = ref('');
const code = ref('');
const otpInput = ref(null);
const challengeId = ref('');
const devCode = ref('');
const method = ref('password');
const mode = ref('signin');
const step = ref('email');
const error = ref('');
const submitting = ref(false);
const showPassword = ref(false);
const confirmPassword = ref('');
const signupToken = ref('');
const resetToken = ref('');
const {
  remainingSeconds: codeSecondsLeft,
  expired: codeExpired,
  arm: armCodeExpiry,
  clear: clearCodeExpiry,
} = useCodeExpiry();

watch(code, (value, previous) => {
  if (value !== previous && error.value) error.value = '';
});

function otpControl() {
  const target = otpInput.value;
  if (Array.isArray(target)) return target.find(Boolean) ?? null;
  return target;
}

async function focusRejectedCode() {
  await nextTick();
  otpControl()?.focusForCorrection();
}

function redirectTarget() {
  const redirect = router.currentRoute.value.query.redirect;
  return typeof redirect === 'string' ? redirect : { name: 'dashboard' };
}

async function requestCode() {
  error.value = '';
  const value = email.value.trim();
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value)) {
    error.value = t('login.invalidEmail');
    return;
  }
  submitting.value = true;
  try {
    const issued = await authApi.requestEmailOtp(value);
    challengeId.value = issued.challengeId;
    devCode.value = typeof issued.devCode === 'string' ? issued.devCode : '';
    code.value = '';
    armCodeExpiry(issued);
    step.value = 'otp';
    trackEvent('portal.login.otp.requested');
  } catch (err) {
    error.value = err instanceof Error ? err.message : t('login.requestFailed');
  } finally {
    submitting.value = false;
  }
}

async function verifyCode() {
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
    trackEvent('portal.login.otp.verify');
    await session.loginWithEmailOtp({
      email: email.value.trim(),
      challengeId: challengeId.value,
      code: value,
    });
    await router.replace(redirectTarget());
  } catch (err) {
    rejected = true;
    error.value = err instanceof Error ? err.message : t('login.verifyFailed');
  } finally {
    submitting.value = false;
  }
  if (rejected) await focusRejectedCode();
}

function changeEmail() {
  step.value = 'email';
  code.value = '';
  devCode.value = '';
  challengeId.value = '';
  signupToken.value = '';
  resetToken.value = '';
  clearCodeExpiry();
  error.value = '';
}

function selectMethod(next) {
  method.value = next;
  error.value = '';
}

function showSignUp() {
  mode.value = 'signup';
  step.value = 'email';
  error.value = '';
  password.value = '';
  confirmPassword.value = '';
  showPassword.value = false;
}

function showSignIn() {
  mode.value = 'signin';
  step.value = 'email';
  challengeId.value = '';
  devCode.value = '';
  signupToken.value = '';
  resetToken.value = '';
  clearCodeExpiry();
  error.value = '';
  password.value = '';
  confirmPassword.value = '';
  showPassword.value = false;
}

function showReset() {
  mode.value = 'reset';
  step.value = 'email';
  error.value = '';
  password.value = '';
  confirmPassword.value = '';
  showPassword.value = false;
  code.value = '';
  challengeId.value = '';
  devCode.value = '';
  signupToken.value = '';
  resetToken.value = '';
  clearCodeExpiry();
}

async function signUp() {
  error.value = '';
  const address = email.value.trim();
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(address)) {
    error.value = t('login.invalidEmail');
    return;
  }
  submitting.value = true;
  try {
    trackEvent('portal.signup.request');
    const issued = await session.requestSignUp({ email: address });
    challengeId.value = issued.challengeId;
    devCode.value = typeof issued.devCode === 'string' ? issued.devCode : '';
    code.value = '';
    signupToken.value = '';
    armCodeExpiry(issued);
    step.value = 'signup-code';
  } catch (err) {
    error.value = err instanceof Error ? err.message : t('login.signupFailed');
  } finally {
    submitting.value = false;
  }
}

async function confirmSignUp() {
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
    trackEvent('portal.signup.confirm');
    const grant = await session.confirmSignUp({
      email: email.value.trim(),
      challengeId: challengeId.value,
      code: value,
    });
    signupToken.value = grant.signupToken;
    devCode.value = '';
    password.value = '';
    confirmPassword.value = '';
    step.value = 'signup-password';
  } catch (err) {
    rejected = true;
    error.value = err instanceof Error ? err.message : t('login.signupFailed');
  } finally {
    submitting.value = false;
  }
  if (rejected) await focusRejectedCode();
}

async function completeSignUp() {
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
    trackEvent('portal.signup.password');
    await session.completeSignUp({
      email: email.value.trim(),
      signupToken: signupToken.value,
      password: password.value,
    });
    await router.replace(redirectTarget());
  } catch (err) {
    error.value = err instanceof Error ? err.message : t('login.signupFailed');
  } finally {
    submitting.value = false;
  }
}

async function requestReset() {
  error.value = '';
  const address = email.value.trim();
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(address)) {
    error.value = t('login.invalidEmail');
    return;
  }
  submitting.value = true;
  try {
    trackEvent('portal.password_reset.request');
    const issued = await session.requestPasswordReset({ email: address });
    challengeId.value = issued.challengeId;
    devCode.value = typeof issued.devCode === 'string' ? issued.devCode : '';
    code.value = '';
    resetToken.value = '';
    armCodeExpiry(issued);
    step.value = 'reset-code';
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
    trackEvent('portal.password_reset.confirm');
    const grant = await session.confirmPasswordReset({
      email: email.value.trim(),
      challengeId: challengeId.value,
      code: value,
    });
    resetToken.value = grant.resetToken;
    devCode.value = '';
    password.value = '';
    confirmPassword.value = '';
    step.value = 'reset-password';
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
    trackEvent('portal.password_reset.password');
    await session.completePasswordReset({
      email: email.value.trim(),
      resetToken: resetToken.value,
      password: password.value,
    });
    await router.replace(redirectTarget());
  } catch (err) {
    error.value = err instanceof Error ? err.message : t('login.resetFailed');
  } finally {
    submitting.value = false;
  }
}

async function signInWithPassword() {
  error.value = '';
  const address = email.value.trim();
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(address)) {
    error.value = t('login.invalidEmail');
    return;
  }
  if (!password.value) {
    error.value = t('login.invalidPassword');
    return;
  }
  submitting.value = true;
  try {
    trackEvent('portal.login.password');
    await session.loginWithPassword({ email: address, password: password.value });
    await router.replace(redirectTarget());
  } catch (err) {
    error.value = err instanceof Error ? err.message : t('login.verifyFailed');
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <div class="login-scene">
    <div class="login-layout">
      <section class="login-hero">
        <div class="login-brand">
          <BrandLockup class="fn-logo--login" />
        </div>
        <div class="login-hero__copy">
          <h1>{{ t('login.heroTitle') }}</h1>
          <p>{{ t('login.heroBody') }}</p>
        </div>
        <ul class="login-points">
          <li>
            <span class="material-symbols-outlined" aria-hidden="true">shield_lock</span>
            {{ t('login.pointSession') }}
          </li>
          <li>
            <span class="material-symbols-outlined" aria-hidden="true">domain</span>
            {{ t('login.pointWorkspace') }}
          </li>
          <li>
            <span class="material-symbols-outlined" aria-hidden="true">fact_check</span>
            {{ t('login.pointAudit') }}
          </li>
        </ul>
      </section>
      <section class="md-card login-panel">
        <header class="login-panel__header">
          <h2 class="page-title">{{ mode === 'signup' ? t('login.signupTitle') : mode === 'reset' ? t('login.resetTitle') : t('login.title') }}</h2>
          <p class="login-note">{{ mode === 'signup' ? t('login.signupNote') : mode === 'reset' ? t('login.resetNote') : t('login.note') }}</p>
        </header>
        <div v-if="mode === 'signin'" class="login-methods" role="group" :aria-label="t('login.methodLabel')">
          <button
            type="button"
            class="login-method"
            :class="{ 'login-method--active': method === 'password' }"
            :aria-pressed="method === 'password'"
            data-testid="login-method-password"
            @click="selectMethod('password')"
          >
            {{ t('login.methodPassword') }}
          </button>
          <button
            type="button"
            class="login-method"
            :class="{ 'login-method--active': method === 'otp' }"
            :aria-pressed="method === 'otp'"
            data-testid="login-method-otp"
            @click="selectMethod('otp')"
          >
            {{ t('login.methodOtp') }}
          </button>
        </div>
        <form
          v-if="mode === 'signup' && step === 'signup-code'"
          class="login-form"
          data-testid="login-signup-code-form"
          @submit.prevent="confirmSignUp"
        >
          <p class="login-note">{{ t('login.signupCodeSent', { email }) }}</p>
          <OtpExpiryTimer :remaining-seconds="codeSecondsLeft" />
          <p v-if="devCode" class="login-dev-code" data-testid="login-dev-code">
            {{ t('login.devCode', { code: devCode }) }}
          </p>
          <label class="md-field">
            {{ t('login.otp') }}
            <OtpCodeInput ref="otpInput" v-model="code" test-id="login-signup-otp" />
          </label>
          <p v-if="error" class="md-alert md-alert--error" role="alert">{{ error }}</p>
          <button type="submit" class="md-btn md-btn-filled" data-testid="login-signup-verify" :disabled="submitting || codeExpired">
            {{ t('login.confirmEmail') }}
          </button>
          <div class="login-form__links">
            <button type="button" class="md-btn md-btn-text" data-testid="login-signup-resend" :disabled="submitting" @click="signUp">
              {{ t('login.resend') }}
            </button>
            <button type="button" class="md-btn md-btn-text" data-testid="login-signup-back" @click="changeEmail">
              {{ t('login.changeEmail') }}
            </button>
          </div>
        </form>
        <form
          v-else-if="mode === 'signup' && step === 'signup-password'"
          class="login-form"
          data-testid="login-signup-password-form"
          @submit.prevent="completeSignUp"
        >
          <p class="login-note">{{ t('login.setPasswordNote', { email }) }}</p>
          <input type="email" name="email" autocomplete="username" :value="email" readonly hidden />
          <label class="md-field">
            {{ t('login.password') }}
            <span class="login-field-control">
              <input
                v-model="password"
                class="md-input"
                :type="showPassword ? 'text' : 'password'"
                name="new-password"
                autocomplete="new-password"
                minlength="8"
                required
                data-testid="login-password"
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
            <ul class="login-password-rules" data-testid="login-password-rules">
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
              minlength="8"
              required
              data-testid="login-confirm-password"
            />
            <ul class="login-password-rules" data-testid="login-confirm-rules">
              <li :class="{ 'is-met': confirmPassword.length > 0 && confirmPassword === password }">
                {{ t('login.ruleMatch') }}
              </li>
            </ul>
          </label>
          <p v-if="error" class="md-alert md-alert--error" role="alert">{{ error }}</p>
          <button type="submit" class="md-btn md-btn-filled" data-testid="login-signup-complete" :disabled="submitting">
            {{ t('login.createAccount') }}
          </button>
        </form>
        <form
          v-else-if="mode === 'signup'"
          class="login-form"
          data-testid="login-signup-form"
          @submit.prevent="signUp"
        >
          <label class="md-field">
            {{ t('login.email') }}
            <input
              v-model="email"
              class="md-input"
              type="email"
              name="email"
              autocomplete="username"
              required
              data-testid="login-email"
            />
          </label>
          <p v-if="error" class="md-alert md-alert--error" role="alert">{{ error }}</p>
          <button type="submit" class="md-btn md-btn-filled" data-testid="login-signup-submit" :disabled="submitting">
            {{ t('login.requestCode') }}
          </button>
          <div class="login-form__links">
            <button type="button" class="md-btn md-btn-text" data-testid="login-show-signin" @click="showSignIn">
              {{ t('login.haveAccount') }}
            </button>
          </div>
        </form>
        <form
          v-else-if="mode === 'reset' && step === 'reset-code'"
          class="login-form"
          data-testid="login-reset-code-form"
          @submit.prevent="confirmReset"
        >
          <p class="login-note">{{ t('login.resetCodeSent', { email }) }}</p>
          <OtpExpiryTimer :remaining-seconds="codeSecondsLeft" />
          <p v-if="devCode" class="login-dev-code" data-testid="login-dev-code">
            {{ t('login.devCode', { code: devCode }) }}
          </p>
          <label class="md-field">
            {{ t('login.otp') }}
            <OtpCodeInput ref="otpInput" v-model="code" test-id="login-reset-otp" />
          </label>
          <p v-if="error" class="md-alert md-alert--error" role="alert">{{ error }}</p>
          <button type="submit" class="md-btn md-btn-filled" data-testid="login-reset-verify" :disabled="submitting || codeExpired">
            {{ t('login.confirmEmail') }}
          </button>
          <div class="login-form__links">
            <button type="button" class="md-btn md-btn-text" data-testid="login-reset-resend" :disabled="submitting" @click="requestReset">
              {{ t('login.resend') }}
            </button>
            <button type="button" class="md-btn md-btn-text" data-testid="login-reset-back" @click="changeEmail">
              {{ t('login.changeEmail') }}
            </button>
          </div>
        </form>
        <form
          v-else-if="mode === 'reset' && step === 'reset-password'"
          class="login-form"
          data-testid="login-reset-password-form"
          @submit.prevent="completeReset"
        >
          <p class="login-note">{{ t('login.resetPasswordNote', { email }) }}</p>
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
                data-testid="login-password"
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
            <ul class="login-password-rules" data-testid="login-password-rules">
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
              data-testid="login-confirm-password"
            />
            <ul class="login-password-rules" data-testid="login-confirm-rules">
              <li :class="{ 'is-met': confirmPassword.length > 0 && confirmPassword === password }">
                {{ t('login.ruleMatch') }}
              </li>
            </ul>
          </label>
          <p v-if="error" class="md-alert md-alert--error" role="alert">{{ error }}</p>
          <button type="submit" class="md-btn md-btn-filled" data-testid="login-reset-complete" :disabled="submitting">
            {{ t('login.savePassword') }}
          </button>
        </form>
        <form
          v-else-if="mode === 'reset'"
          class="login-form"
          data-testid="login-reset-form"
          @submit.prevent="requestReset"
        >
          <label class="md-field">
            {{ t('login.email') }}
            <input
              v-model="email"
              class="md-input"
              type="email"
              name="email"
              autocomplete="username"
              required
              data-testid="login-email"
            />
          </label>
          <p v-if="error" class="md-alert md-alert--error" role="alert">{{ error }}</p>
          <button type="submit" class="md-btn md-btn-filled" data-testid="login-reset-submit" :disabled="submitting">
            {{ t('login.requestCode') }}
          </button>
        </form>
        <form
          v-else-if="method === 'password'"
          class="login-form"
          data-testid="login-password-form"
          @submit.prevent="signInWithPassword"
        >
          <label class="md-field">
            {{ t('login.email') }}
            <input
              v-model="email"
              class="md-input"
              type="email"
              name="email"
              autocomplete="username"
              required
              data-testid="login-email"
            />
          </label>
          <label class="md-field">
            {{ t('login.password') }}
            <span class="login-field-control">
              <input
                v-model="password"
                class="md-input"
                :type="showPassword ? 'text' : 'password'"
                name="password"
                autocomplete="current-password"
                required
                data-testid="login-password"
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
          </label>
          <p v-if="error" class="md-alert md-alert--error" role="alert">{{ error }}</p>
          <button type="submit" class="md-btn md-btn-filled" data-testid="login-password-submit" :disabled="submitting">
            {{ t('login.verify') }}
          </button>
        </form>
        <form
          v-else-if="step === 'email'"
          class="login-form"
          data-testid="login-email-form"
          @submit.prevent="requestCode"
        >
          <label class="md-field">
            {{ t('login.email') }}
            <input
              v-model="email"
              class="md-input"
              type="email"
              name="email"
              autocomplete="username"
              required
              data-testid="login-email"
            />
          </label>
          <p v-if="error" class="md-alert md-alert--error" role="alert">{{ error }}</p>
          <button type="submit" class="md-btn md-btn-filled" data-testid="login-request-code" :disabled="submitting">
            {{ t('login.requestCode') }}
          </button>
        </form>
        <form
          v-else
          class="login-form"
          data-testid="login-otp-form"
          @submit.prevent="verifyCode"
        >
          <p class="login-note">{{ t('login.otpSent', { email }) }}</p>
          <OtpExpiryTimer :remaining-seconds="codeSecondsLeft" />
          <p v-if="devCode" class="login-dev-code" data-testid="login-dev-code">
            {{ t('login.devCode', { code: devCode }) }}
          </p>
          <label class="md-field">
            {{ t('login.otp') }}
            <OtpCodeInput ref="otpInput" v-model="code" test-id="login-otp" />
          </label>
          <p v-if="error" class="md-alert md-alert--error" role="alert">{{ error }}</p>
          <button type="submit" class="md-btn md-btn-filled" data-testid="login-verify" :disabled="submitting || codeExpired">
            {{ t('login.verify') }}
          </button>
          <div class="login-form__links">
            <button type="button" class="md-btn md-btn-text" data-testid="login-resend" :disabled="submitting" @click="requestCode">
              {{ t('login.resend') }}
            </button>
            <button type="button" class="md-btn md-btn-text" @click="changeEmail">
              {{ t('login.changeEmail') }}
            </button>
          </div>
        </form>
        <div v-if="mode === 'signin' && method === 'password'" class="login-form__links">
          <button type="button" class="md-btn md-btn-text" data-testid="login-show-reset" @click="showReset">
            {{ t('login.forgotPassword') }}
          </button>
          <button type="button" class="md-btn md-btn-text" data-testid="login-show-signup" @click="showSignUp">
            {{ t('login.createAccount') }}
          </button>
        </div>
        <div v-else-if="mode === 'signin' && step === 'email'" class="login-form__links">
          <button type="button" class="md-btn md-btn-text" data-testid="login-show-signup" @click="showSignUp">
            {{ t('login.createAccount') }}
          </button>
        </div>
        <div v-else-if="mode === 'reset' && step === 'email'" class="login-form__links">
          <button type="button" class="md-btn md-btn-text" data-testid="login-reset-cancel" @click="showSignIn">
            {{ t('login.haveAccount') }}
          </button>
        </div>
      </section>
    </div>
  </div>
</template>
