export const FIBON_ATOMIC_PER_TOKEN = 10_000;
export const MICRO_USD_PER_CENT = 10_000;

export function formatFibon(atomic) {
  if (!Number.isInteger(atomic)) return '—';
  const whole = Math.floor(atomic / FIBON_ATOMIC_PER_TOKEN);
  const fraction = atomic % FIBON_ATOMIC_PER_TOKEN;
  if (fraction === 0) return `${whole} FIBON`;
  const digits = String(fraction).padStart(4, '0').replace(/0+$/, '');
  return `${whole}.${digits} FIBON`;
}

/** 30000 micro-USD -> "$0.03". Display only; amounts stay integers. */
export function formatUsdMicro(micro) {
  if (!Number.isInteger(micro)) return '—';
  const dollars = Math.floor(micro / 1_000_000);
  const fraction = String(micro % 1_000_000).padStart(6, '0').replace(/0+$/, '').padEnd(2, '0');
  return `$${dollars}.${fraction}`;
}

/** "0.0125" -> 12500 micro-USD; null unless it is a plain decimal with at most 6 places. */
export function usdToMicro(text) {
  const match = /^(\d{1,9})(?:\.(\d{1,6}))?$/.exec(String(text ?? '').trim());
  if (!match) return null;
  return Number(match[1]) * 1_000_000 + Number((match[2] ?? '').padEnd(6, '0'));
}

/** Whole FIBON from a form field; null for fractions, signs or text. */
export function wholeFibon(text) {
  const value = String(text ?? '').trim();
  return /^[1-9]\d{0,9}$/.test(value) ? Number(value) : null;
}
