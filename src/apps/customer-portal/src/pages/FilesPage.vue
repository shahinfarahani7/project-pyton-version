<script setup>
import { computed, ref } from 'vue';

import { portalApi } from '../api/client';
import { useSession } from '../auth/session';
import { useAsyncResource } from '../composables/useAsyncResource';
import EmptyState from '../components/ui/EmptyState.vue';
import StatusChip from '../components/ui/StatusChip.vue';
import { t } from '../i18n';
import { formatBytes, formatDateTime } from '../utils/format';

const session = useSession();
const pendingDeleteId = ref('');
const deletingId = ref('');
const deleteError = ref('');

const { data, error, loading, refresh } = useAsyncResource(
  () => portalApi.files(session.workspaceId),
  { enabled: () => Boolean(session.workspaceId) },
);

const files = computed(() => data.value?.items ?? []);
const storageText = computed(() => {
  const storage = data.value?.storage;
  if (!storage || storage.limitBytes == null) {
    return '';
  }
  return t('files.storageUsage', {
    used: formatBytes(storage.usedBytes),
    limit: formatBytes(storage.limitBytes),
  });
});

function roleLabel(role) {
  return role === 'result' ? t('files.roleResult') : t('files.roleInput');
}

function statusLabel(status) {
  return status === 'ready' ? t('files.statusReady') : status;
}

function askDelete(fileId) {
  deleteError.value = '';
  pendingDeleteId.value = fileId;
}

function cancelDelete() {
  pendingDeleteId.value = '';
}

async function confirmDelete(fileId) {
  if (!session.workspaceId || deletingId.value) {
    return;
  }
  deletingId.value = fileId;
  deleteError.value = '';
  try {
    await portalApi.deleteFile(session.workspaceId, fileId);
    pendingDeleteId.value = '';
    await refresh({ silent: true });
  } catch (err) {
    deleteError.value = err?.message || t('files.deleteError');
  } finally {
    deletingId.value = '';
  }
}
</script>

<template>
  <section class="em-page">
    <p class="fn-notice">
      <span class="material-symbols-outlined" aria-hidden="true">description</span>
      <span>{{ t('files.uploadHint') }}</span>
    </p>
    <div class="fn-toolbar">
      <button type="button" class="md-btn md-btn-filled" disabled>
        <span class="material-symbols-outlined" aria-hidden="true">upload_file</span>
        {{ t('files.upload') }}
      </button>
    </div>

    <p v-if="deleteError || error" class="md-alert md-alert--error" role="alert">
      {{ deleteError || error }}
    </p>

    <article class="md-card">
      <h2 class="em-section-title">{{ t('files.libraryTitle') }}</h2>
      <p v-if="storageText" class="fn-storage">{{ storageText }}</p>
      <div v-if="loading" class="md-skeleton" style="height: 8rem" />
      <EmptyState
        v-else-if="files.length === 0 && !error"
        :title="t('files.emptyTitle')"
        :description="t('files.emptyDescription')"
        icon="folder_off"
      />
      <div v-else-if="files.length" class="md-table-wrap">
        <table class="md-table">
          <thead>
            <tr>
              <th scope="col">{{ t('files.colName') }}</th>
              <th scope="col">{{ t('files.colKind') }}</th>
              <th scope="col">{{ t('billing.status') }}</th>
              <th scope="col">{{ t('files.colSize') }}</th>
              <th scope="col">{{ t('files.colCreated') }}</th>
              <th scope="col">{{ t('files.colActions') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="file in files" :key="file.id">
              <td>
                <span class="material-symbols-outlined" aria-hidden="true">description</span>
                {{ file.name }}
              </td>
              <td>{{ roleLabel(file.role) }}</td>
              <td><StatusChip :status="file.status" :label="statusLabel(file.status)" /></td>
              <td>{{ formatBytes(file.sizeBytes) }}</td>
              <td>{{ formatDateTime(file.createdAt) }}</td>
              <td>
                <div class="fn-file-actions">
                  <template v-if="pendingDeleteId === file.id">
                    <span class="fn-file-actions__confirm">{{ t('files.deleteConfirm', { name: file.name }) }}</span>
                    <button type="button" class="md-btn md-btn-outlined" :disabled="deletingId === file.id" @click="cancelDelete">
                      {{ t('files.cancel') }}
                    </button>
                    <button
                      type="button"
                      class="md-btn em-btn-danger"
                      :data-testid="`file-delete-confirm-${file.id}`"
                      :disabled="deletingId === file.id"
                      @click="confirmDelete(file.id)"
                    >
                      {{ t('files.delete') }}
                    </button>
                  </template>
                  <button
                    v-else
                    type="button"
                    class="md-btn md-btn-outlined em-btn-danger-text"
                    :data-testid="`file-delete-${file.id}`"
                    :aria-label="t('files.deleteNamed', { name: file.name })"
                    @click="askDelete(file.id)"
                  >
                    <span class="material-symbols-outlined" aria-hidden="true">delete</span>
                    {{ t('files.delete') }}
                  </button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </article>
  </section>
</template>
