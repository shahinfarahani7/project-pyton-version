<script setup>
import { computed, ref } from 'vue';

import { portalApi } from '../api/client';
import { useSession } from '../auth/session';
import { useAsyncResource } from '../composables/useAsyncResource';
import { t } from '../i18n';

const session = useSession();
const subject = ref('');
const message = ref('');
const error = ref('');
const submitting = ref(false);
const sent = ref(false);

const { data: profile } = useAsyncResource(() => portalApi.currentPrincipal(), {
  enabled: () => session.authenticated,
});

const replyEmail = computed(() => String(profile.value?.email || '').trim());

const errorKeys = {
  SUPPORT_EMAIL_UNAVAILABLE: 'support.unavailable',
  SUPPORT_RATE_LIMITED: 'support.rateLimited',
  SUPPORT_DELIVERY_FAILED: 'support.deliveryFailed',
  SUPPORT_SUBJECT_REQUIRED: 'support.subjectRequired',
  SUPPORT_MESSAGE_REQUIRED: 'support.messageRequired',
};

function showError(err) {
  const code = err instanceof Error ? err.message : '';
  const key = errorKeys[code];
  error.value = key ? t(key) : code || t('support.deliveryFailed');
}

async function submit() {
  error.value = '';
  const cleanSubject = subject.value.trim();
  const cleanMessage = message.value.trim();
  if (!cleanSubject) {
    error.value = t('support.subjectRequired');
    return;
  }
  if (!cleanMessage) {
    error.value = t('support.messageRequired');
    return;
  }
  submitting.value = true;
  try {
    await portalApi.sendSupportMessage({ subject: cleanSubject, message: cleanMessage });
    subject.value = '';
    message.value = '';
    sent.value = true;
  } catch (err) {
    showError(err);
  } finally {
    submitting.value = false;
  }
}

function writeAnother() {
  sent.value = false;
  error.value = '';
}
</script>

<template>
  <section class="em-page">
    <article class="md-card">
      <h2 class="em-section-title">{{ t('support.title') }}</h2>
      <p class="login-note">
        {{ t('support.intro', { email: replyEmail || t('support.yourEmail') }) }}
      </p>
      <p v-if="sent" class="md-alert md-alert--success" role="status" data-testid="support-sent">
        {{ t('support.sent') }}
      </p>
      <form v-else class="login-form" data-testid="support-form" @submit.prevent="submit">
        <label class="md-field">
          {{ t('support.subject') }}
          <input
            v-model="subject"
            class="md-input"
            name="subject"
            maxlength="120"
            data-testid="support-subject"
          />
        </label>
        <label class="md-field">
          {{ t('support.message') }}
          <textarea
            v-model="message"
            class="md-textarea"
            name="message"
            rows="8"
            maxlength="4000"
            data-testid="support-message"
          />
        </label>
        <p v-if="error" class="md-alert md-alert--error" role="alert" data-testid="support-error">{{ error }}</p>
        <button type="submit" class="md-btn md-btn-filled" data-testid="support-send" :disabled="submitting">
          {{ t('support.send') }}
        </button>
      </form>
      <button
        v-if="sent"
        type="button"
        class="md-btn md-btn-text"
        data-testid="support-again"
        @click="writeAnother"
      >
        {{ t('support.sendAnother') }}
      </button>
    </article>
  </section>
</template>
