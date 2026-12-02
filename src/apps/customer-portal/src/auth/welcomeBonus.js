const STORAGE_KEY = 'edgemint.welcome-bonus';

function storage() {
  try {
    return window.sessionStorage;
  } catch {
    return null;
  }
}

export function markWelcomeBonusPending() {
  storage()?.setItem(STORAGE_KEY, 'pending');
}

export function welcomeBonusPending() {
  return storage()?.getItem(STORAGE_KEY) === 'pending';
}

export function dismissWelcomeBonus() {
  storage()?.setItem(STORAGE_KEY, 'seen');
}

export function clearWelcomeBonus() {
  storage()?.removeItem(STORAGE_KEY);
}
