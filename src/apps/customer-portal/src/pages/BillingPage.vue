<script setup>
import { computed, ref } from 'vue';

import { portalApi } from '../api/client';
import { useSession } from '../auth/session';
import { useAsyncResource } from '../composables/useAsyncResource';
import EmptyState from '../components/ui/EmptyState.vue';
import StrokeIcon from '../components/ui/StrokeIcon.vue';
import { t } from '../i18n';
import { FIBON_ATOMIC_PER_TOKEN, formatFibon, formatNumber } from '../utils/format';

const MICRO_USD_PER_CENT = 10_000;

const session = useSession();
const buyAmountUsd = ref('');
const buying = ref(false);
const buyError = ref('');
const paymentReturn = new URLSearchParams(globalThis.location?.search ?? '').get('status');

function wholeAtomic(value) {
  return Number.isInteger(value) ? value : 0;
}

function newIdempotencyKey() {
  if (globalThis.crypto?.randomUUID) {
    return globalThis.crypto.randomUUID();
  }
  return `idem-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

/** "12.5" -> 12_500_000 micro-USD. Only whole cents; anything else is null. */
function usdToMicro(text) {
  const match = /^(\d{1,6})(?:\.(\d{1,2}))?$/.exec(String(text ?? '').trim());
  if (!match) return null;
  const cents = Number(match[1]) * 100 + Number((match[2] ?? '').padEnd(2, '0'));
  return cents * MICRO_USD_PER_CENT;
}

function formatUsdMicro(micro) {
  if (!Number.isInteger(micro)) return '—';
  const dollars = Math.floor(micro / 1_000_000);
  const fraction = String(micro % 1_000_000).padStart(6, '0').replace(/0+$/, '').padEnd(2, '0');
  return `$${dollars}.${fraction}`;
}

const canReadBilling = () =>
  Boolean(session.workspaceId && session.hasPermission('customer.billing:read'));

async function loadWallets() {
  try {
    return await portalApi.wallets(session.workspaceId);
  } catch {
    const balance = await portalApi.balance(session.workspaceId);
    return {
      items: [
        {
          id: 'wal_free_monthly',
          kind: 'free_monthly',
          availableFibonAtomic: wholeAtomic(balance?.freeAvailableFibonAtomic),
          reservedFibonAtomic: 0,
          expires: true,
          builtin: true,
        },
        {
          id: 'wal_paid',
          kind: 'paid',
          availableFibonAtomic: wholeAtomic(balance?.paidAvailableFibonAtomic ?? balance?.availableFibonAtomic),
          reservedFibonAtomic: wholeAtomic(balance?.reservedFibonAtomic),
          expires: false,
          builtin: true,
        },
      ],
    };
  }
}

const { data: wallets, loading: walletsLoading } = useAsyncResource(loadWallets, {
  enabled: canReadBilling,
});

const { data: purchaseConfig } = useAsyncResource(
  async () => {
    try {
      return await portalApi.fibonPurchaseConfig(session.workspaceId);
    } catch {
      return { enabled: false };
    }
  },
  { enabled: canReadBilling },
);

const { data: usage, loading: usageLoading } = useAsyncResource(
  () => portalApi.usage(session.workspaceId),
  { enabled: canReadBilling },
);

const { data: invoices, loading: invoicesLoading } = useAsyncResource(
  () => portalApi.invoices(session.workspaceId),
  { enabled: canReadBilling },
);

const loading = computed(
  () => walletsLoading.value || usageLoading.value || invoicesLoading.value,
);

const walletItems = computed(() => wallets.value?.items ?? []);

function walletAvailable(wallet) {
  return wholeAtomic(wallet?.availableFibonAtomic);
}

function walletReserved(wallet) {
  return wholeAtomic(wallet?.reservedFibonAtomic);
}

function formatCredit(amount) {
  return formatFibon(amount);
}

function invoiceCharge(invoice) {
  return wholeAtomic(invoice?.amountFibonAtomic);
}

const availableAmount = computed(() =>
  walletItems.value.reduce((sum, wallet) => sum + walletAvailable(wallet), 0),
);
const reservedAmount = computed(() =>
  walletItems.value.reduce((sum, wallet) => sum + walletReserved(wallet), 0),
);
const usedAmount = computed(() => wholeAtomic(usage.value?.computeFibonAtomic));
const invoiceItems = computed(() => invoices.value?.items ?? []);
const openInvoices = computed(() =>
  invoiceItems.value.filter((invoice) => String(invoice.status || '').toLowerCase() === 'open'),
);
const amountDue = computed(() =>
  openInvoices.value.reduce((sum, invoice) => sum + invoiceCharge(invoice), 0),
);

function walletLabel(wallet) {
  return wallet.kind === 'free_monthly' ? t('wallet.freeMonthly') : t('wallet.paid');
}

function walletNote(wallet) {
  return wallet.expires ? t('wallet.expiresMonthly') : t('wallet.neverExpires');
}

const buyEnabled = computed(() => purchaseConfig.value?.enabled === true);
const pricePerFibon = computed(() => purchaseConfig.value?.priceMicroUsdPerFibon);
const buyMicroUsd = computed(() => usdToMicro(buyAmountUsd.value));
const buyFibonAtomic = computed(() => {
  const price = pricePerFibon.value;
  const micro = buyMicroUsd.value;
  if (!Number.isInteger(price) || price <= 0 || micro === null) return null;
  return Math.floor((micro * FIBON_ATOMIC_PER_TOKEN) / price);
});
const buyInRange = computed(() => {
  const micro = buyMicroUsd.value;
  const config = purchaseConfig.value ?? {};
  return micro !== null && micro >= config.minMicroUsd && micro <= config.maxMicroUsd;
});

function invoiceStatus(status) {
  const value = String(status || '').toLowerCase();
  if (value === 'paid') return { label: t('billing.statusPaid'), tone: '' };
  if (value === 'open') return { label: t('billing.statusOpen'), tone: 'warn' };
  if (value === 'draft') return { label: t('billing.statusDraft'), tone: 'neutral' };
  if (value === 'void') return { label: t('billing.statusVoid'), tone: 'bad' };
  if (value === 'failed') return { label: String(status), tone: 'bad' };
  return { label: status ? String(status) : '—', tone: 'neutral' };
}

function invoicePeriod(invoice) {
  return invoice.period || invoice.billingPeriod || '—';
}

function invoiceDue(invoice) {
  return invoice.dueDate || invoice.dueAt || '—';
}

async function buyFibon() {
  if (!buyEnabled.value || !buyInRange.value || !canReadBilling()) {
    buyError.value = t('buy.invalid', {
      min: formatUsdMicro(purchaseConfig.value?.minMicroUsd),
      max: formatUsdMicro(purchaseConfig.value?.maxMicroUsd),
    });
    return;
  }
  buying.value = true;
  buyError.value = '';
  try {
    const purchase = await portalApi.buyFibon(session.workspaceId, buyMicroUsd.value, newIdempotencyKey());
    if (purchase?.checkoutUrl) {
      globalThis.location.assign(purchase.checkoutUrl);
      return;
    }
    buyError.value = t('buy.error');
  } catch (err) {
    buyError.value = err?.message || t('buy.error');
  } finally {
    buying.value = false;
  }
}
</script>

<template>
  <section class="em-page em-page--billing">
    <div v-if="loading" class="fn-billing-grid">
      <div v-for="n in 2" :key="n" class="md-skeleton" style="height: 8rem" />
    </div>

    <template v-else>
      <div class="fn-billing-grid">
        <article class="md-card fn-balance-card">
          <div class="fn-card-head">
            <h2 class="em-section-title">{{ t('billing.available') }}</h2>
          </div>
          <p class="fn-money">{{ formatCredit(availableAmount) }}</p>
          <p class="fn-card-note">{{ t('billing.availableHint') }}</p>
          <dl class="fn-kv">
            <div>
              <dt>{{ t('dashboard.reserved') }}</dt>
              <dd>{{ formatCredit(reservedAmount) }}</dd>
            </div>
            <div>
              <dt>{{ t('billing.computePeriod') }}</dt>
              <dd>{{ formatCredit(usedAmount) }}</dd>
            </div>
          </dl>
        </article>

        <article class="md-card">
          <div class="fn-card-head">
            <h2 class="em-section-title">{{ t('billing.creditAtWork') }}</h2>
          </div>
          <p class="fn-card-sub">{{ t('billing.creditAtWorkBody') }}</p>
          <dl class="fn-kv">
            <div>
              <dt>{{ t('billing.currency') }}</dt>
              <dd>FIBON</dd>
            </div>
            <div>
              <dt>{{ t('dashboard.usagePeriod') }}</dt>
              <dd>{{ usage?.period ?? '—' }}</dd>
            </div>
            <div>
              <dt>{{ t('billing.openInvoices') }}</dt>
              <dd>{{ formatNumber(openInvoices.length) }}</dd>
            </div>
            <div>
              <dt>{{ t('billing.amount') }}</dt>
              <dd>{{ formatCredit(amountDue) }}</dd>
            </div>
          </dl>
        </article>
      </div>

      <p v-if="paymentReturn === 'success'" class="md-alert" role="status">{{ t('buy.success') }}</p>
      <p v-else-if="paymentReturn === 'cancelled'" class="md-alert" role="status">{{ t('buy.cancelled') }}</p>

      <form v-if="buyEnabled" class="em-wallet-form md-card fn-buy-form" @submit.prevent="buyFibon">
        <h2 class="em-section-title">{{ t('buy.title') }}</h2>
        <p class="fn-card-note">{{ t('buy.price', { price: formatUsdMicro(pricePerFibon) }) }}</p>
        <label>
          <span>{{ t('buy.amount') }}</span>
          <input
            v-model="buyAmountUsd"
            class="md-input"
            type="text"
            inputmode="decimal"
            autocomplete="off"
            :placeholder="formatUsdMicro(purchaseConfig?.minMicroUsd)"
            required
          />
        </label>
        <p class="fn-card-note">
          {{ t('buy.limits', { min: formatUsdMicro(purchaseConfig?.minMicroUsd), max: formatUsdMicro(purchaseConfig?.maxMicroUsd) }) }}
        </p>
        <p v-if="buyFibonAtomic !== null" class="fn-buy-preview">
          {{ t('buy.youGet', { amount: formatCredit(buyFibonAtomic) }) }}
        </p>
        <div class="fn-wallet-form__actions">
          <button type="submit" class="md-btn md-btn-filled" :disabled="buying || !buyInRange">
            {{ t('buy.submit') }}
          </button>
        </div>
        <p v-if="buyError" class="md-alert md-alert--error" role="alert">{{ buyError }}</p>
      </form>

      <div class="fn-wallet-head">
        <h2 class="em-section-title">{{ t('wallet.yourWallets') }}</h2>
      </div>
      <div class="fn-wallet-grid">
        <article v-for="wallet in walletItems" :key="wallet.id" class="md-card fn-wallet-tile">
          <div class="fn-card-head">
            <span class="fn-step-icon" aria-hidden="true"><StrokeIcon name="wallet" /></span>
            <span class="fn-badge fn-badge--neutral">{{ walletNote(wallet) }}</span>
          </div>
          <h2>{{ walletLabel(wallet) }}</h2>
          <p class="fn-wallet-amount">{{ formatCredit(walletAvailable(wallet)) }}</p>
          <p class="fn-card-note">{{ t('billing.available') }}</p>
          <dl class="fn-kv">
            <div>
              <dt>{{ t('dashboard.reserved') }}</dt>
              <dd>{{ formatCredit(walletReserved(wallet)) }}</dd>
            </div>
            <div v-if="wallet.periodMonth">
              <dt>{{ t('dashboard.usagePeriod') }}</dt>
              <dd>{{ wallet.periodMonth }}</dd>
            </div>
          </dl>
        </article>
      </div>

      <article class="md-card fn-recent">
        <div class="fn-recent__head">
          <h2 class="em-section-title">{{ t('billing.invoicesTitle') }}</h2>
        </div>
        <EmptyState
          v-if="!invoiceItems.length"
          :title="t('billing.invoicesEmpty')"
          icon="receipt_long"
        />
        <template v-else>
          <div class="fn-table-wrap">
            <table class="fn-table">
              <thead>
                <tr>
                  <th scope="col">{{ t('billing.invoiceId') }}</th>
                  <th scope="col">{{ t('billing.colPeriod') }}</th>
                  <th scope="col">{{ t('billing.colAmount') }}</th>
                  <th scope="col">{{ t('billing.status') }}</th>
                  <th scope="col">{{ t('billing.colDue') }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="invoice in invoiceItems" :key="invoice.id">
                  <td><strong>{{ invoice.id }}</strong></td>
                  <td>{{ invoicePeriod(invoice) }}</td>
                  <td>{{ formatCredit(invoiceCharge(invoice)) }}</td>
                  <td>
                    <span
                      class="fn-badge"
                      :class="invoiceStatus(invoice.status).tone ? `fn-badge--${invoiceStatus(invoice.status).tone}` : ''"
                    >
                      {{ invoiceStatus(invoice.status).label }}
                    </span>
                  </td>
                  <td>{{ invoiceDue(invoice) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <div class="fn-table-foot">
            <span>{{ t('dashboard.recordCount', { count: invoiceItems.length }) }}</span>
          </div>
        </template>
      </article>
    </template>
  </section>
</template>
