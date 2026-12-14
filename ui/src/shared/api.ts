import { getApiBase, getAuthToken, getLoginUrl, clearAuthStorage } from './auth';

export class ApiError extends Error {
  status: number;
  errorCode: string | null;
  body: Record<string, unknown>;

  constructor(
    message: string,
    status: number,
    body: Record<string, unknown> = {},
  ) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.body = body;
    this.errorCode = typeof body['error_code'] === 'string' ? body['error_code'] : null;
  }
}

/** Parse a delta-seconds Retry-After header; null when absent/invalid. */
export function retryAfterSeconds(response: Response): number | null {
  const raw = response.headers.get('Retry-After');
  if (!raw || !/^\d+$/.test(raw.trim())) return null;
  return Number(raw.trim());
}

/** Human countdown suffix for rate-limit messages: " (retry in 45s)" / " (retry in 12 min)". */
export function retryAfterSuffix(response: Response): string {
  const secs = retryAfterSeconds(response);
  if (secs === null || secs <= 0) return '';
  return secs >= 60 ? ` (retry in ${Math.ceil(secs / 60)} min)` : ` (retry in ${secs}s)`;
}

/**
 * Delay before the next poll tick: exponential backoff on consecutive
 * errors (5s base, 30s cap), honoring a larger Retry-After header.
 * Pollers should also skip fetching while document.hidden (see callsites).
 */
export function pollBackoffDelay(consecutiveErrors: number, response?: Response | null): number {
  const exponential = Math.min(30000, 5000 * 2 ** Math.max(0, consecutiveErrors - 1));
  const retryAfter = response ? retryAfterSeconds(response) : null;
  return retryAfter ? Math.max(exponential, retryAfter * 1000) : exponential;
}

/** Clear dead tokens and redirect to login. Use after any raw fetch that sees 401. */
export function redirectToLogin(): never {
  clearAuthStorage();
  try { sessionStorage.setItem('rolemule_session_expired', '1'); } catch { /* storage unavailable */ }
  window.location.href = getLoginUrl();
  throw new ApiError('Unauthorized', 401);
}

/** Returns true (and redirects) when the response is 401; false otherwise. */
export function redirectIfUnauthorized(response: Response): boolean {
  if (response.status !== 401) return false;
  redirectToLogin();
}

export interface ApiKeyStatusLike {
  has_credentials?: boolean;
  has_user_key?: boolean;
  has_api_key?: boolean;
  preferred_provider?: string | null;
  [key: string]: unknown;
}

/**
 * Shared GET /profile/api-key/status fetch (was copy-pasted in 5 features).
 * Returns null on network/HTTP failure; redirects to login on 401 unless
 * `redirectOn401` is false (anonymous contexts like onboarding).
 */
export async function fetchApiKeyStatus(
  opts: { redirectOn401?: boolean } = {},
): Promise<ApiKeyStatusLike | null> {
  try {
    const token = getAuthToken();
    const res = await fetch(`${getApiBase()}/profile/api-key/status`, {
      credentials: 'same-origin',
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (opts.redirectOn401 !== false) redirectIfUnauthorized(res);
    if (!res.ok) return null;
    return (await res.json()) as ApiKeyStatusLike;
  } catch {
    return null;
  }
}

/** True when any AI provider is usable (server creds, BYOK key, or Ollama). */
export function apiKeyStatusReady(status: ApiKeyStatusLike | null): boolean {
  return Boolean(status?.has_credentials || status?.has_user_key);
}
// NOTE: the former apiCall/apiJson helpers were deleted — zero callers.
// Feature modules raw-fetch and call redirectIfUnauthorized() on 401,
// which keeps each feature's existing error-flow shape intact.
