const PENDING_KEY = 'edgemint.welcome-bonus';
const ACCOUNT_KEY = 'edgemint.welcome-bonus.account';
const SEEN_ACCOUNTS_KEY = 'edgemint.welcome-bonus.seen-accounts';

function sessionStore() {
  try {
    return window.sessionStorage;
  } catch {
    return null;
  }
}

function localStore() {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

function normalizeAccountKey(accountKey) {
  return String(accountKey || '').trim().toLowerCase();
}

function readSeenAccounts() {
  const raw = localStore()?.getItem(SEEN_ACCOUNTS_KEY);
  if (!raw) return [];
  try {
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed.filter((item) => typeof item === 'string') : [];
  } catch {
    return [];
  }
}

export function hasSeenWelcomeBonus(accountKey) {
  const key = normalizeAccountKey(accountKey);
  if (!key) return false;
  return readSeenAccounts().includes(key);
}

export function markWelcomeBonusPending(accountKey) {
  const key = normalizeAccountKey(accountKey);
  const store = sessionStore();
  if (!key || hasSeenWelcomeBonus(key)) {
    store?.removeItem(PENDING_KEY);
    store?.removeItem(ACCOUNT_KEY);
    return;
  }
  store?.setItem(PENDING_KEY, 'pending');
  store?.setItem(ACCOUNT_KEY, key);
}

export function welcomeBonusPending() {
  return sessionStore()?.getItem(PENDING_KEY) === 'pending';
}

export function rememberWelcomeBonusShown() {
  const key = sessionStore()?.getItem(ACCOUNT_KEY);
  if (!key) return;
  const seen = new Set(readSeenAccounts());
  seen.add(key);
  localStore()?.setItem(SEEN_ACCOUNTS_KEY, JSON.stringify([...seen]));
}

export function dismissWelcomeBonus() {
  rememberWelcomeBonusShown();
  sessionStore()?.setItem(PENDING_KEY, 'seen');
  sessionStore()?.removeItem(ACCOUNT_KEY);
}

export function clearWelcomeBonus() {
  sessionStore()?.removeItem(PENDING_KEY);
  sessionStore()?.removeItem(ACCOUNT_KEY);
}
