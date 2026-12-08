import { computed, onUnmounted, ref } from 'vue';

const DEFAULT_TTL_MS = 2 * 60 * 1000;

export function useCodeExpiry() {
  const expiresAt = ref(0);
  const now = ref(Date.now());
  const timer = window.setInterval(() => {
    now.value = Date.now();
  }, 250);

  onUnmounted(() => {
    window.clearInterval(timer);
  });

  function arm(issued) {
    const seconds = Number(issued?.expiresInSeconds);
    const ttlMs = Number.isFinite(seconds) && seconds > 0 ? Math.round(seconds * 1000) : DEFAULT_TTL_MS;
    now.value = Date.now();
    expiresAt.value = now.value + ttlMs;
  }

  function clear() {
    expiresAt.value = 0;
  }

  const remainingSeconds = computed(() => {
    if (!expiresAt.value) {
      return 0;
    }
    return Math.max(0, Math.ceil((expiresAt.value - now.value) / 1000));
  });

  const expired = computed(() => expiresAt.value > 0 && remainingSeconds.value === 0);

  return { expiresAt, remainingSeconds, expired, arm, clear };
}
