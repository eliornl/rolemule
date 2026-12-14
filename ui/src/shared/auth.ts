/**
 * Auth token helpers and logout — safe on dashboard pages without window.app.
 */

const TOKEN_KEYS = [
  'authToken',
  'access_token',
  'token_type',
  'user_data',
  'user',
  'profile_completed',
  'rolemule_tracked_sessions',
  'rolemule_notified_analyses',
  'rolemule_badge',
] as const;

export function getAuthToken(): string | null {
  if (window.app && typeof window.app.getAuthToken === 'function') {
    return window.app.getAuthToken();
  }
  return localStorage.getItem('access_token') || localStorage.getItem('authToken');
}

export function clearAuthStorage(): void {
  for (const k of TOKEN_KEYS) {
    localStorage.removeItem(k);
  }
  clearSessionStorage();
}

/**
 * Full localStorage clear for account deletion.
 */
export function clearLocalStorage(): void {
  localStorage.clear();
  clearSessionStorage();
}

export function getLoginUrl(): string {
  return (window.APP_CONFIG && window.APP_CONFIG.loginUrl) || '/auth/login';
}

function clearSessionStorage(): void {
  try { sessionStorage.clear(); } catch { /* storage unavailable */ }
}

export function logout(): void {
  if (window.app && typeof window.app.logout === 'function') {
    window.app.logout();
    return;
  }
  const token = getAuthToken();
  clearAuthStorage();
  if (token) {
    // Revoke server-side too (best-effort; navigation proceeds regardless)
    void fetch(`${getApiBase()}/auth/logout`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      keepalive: true,
    }).catch(() => undefined);
  }
  window.location.href = getLoginUrl();
}

export function getApiBase(): string {
  return (window.APP_CONFIG && window.APP_CONFIG.apiBase) || '/api/v1';
}

export function isAuthenticated(): boolean {
  if (window.app && typeof window.app.isAuthenticated === 'function') {
    return window.app.isAuthenticated();
  }
  return Boolean(getAuthToken());
}

/** Redirect to login when unauthenticated. */
export function requireLogin(): boolean {
  if (!isAuthenticated()) {
    window.location.href = getLoginUrl();
    return false;
  }
  return true;
}
