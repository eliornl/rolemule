import { API_BASE } from './state';
import { getAuthToken } from '../shared/auth';

export class ProfileApiError extends Error {
  details?: unknown;

  constructor(message: string, details?: unknown) {
    super(message);
    this.name = 'ProfileApiError';
    this.details = details;
  }
}

type LegacyAppApi = {
  apiCall?: (
    endpoint: string,
    method?: string,
    data?: unknown,
  ) => Promise<unknown>;
};



export async function makeAuthenticatedApiCall(
  endpoint: string,
  method = 'GET',
  body: unknown = null,
): Promise<Record<string, unknown>> {
  const app = (window.app ?? {}) as LegacyAppApi;
  if (app.apiCall) {
    const result = await app.apiCall(endpoint, method, body);
    return (result ?? {}) as Record<string, unknown>;
  }

  const token = getAuthToken();
  if (!token) {
    window.location.href =
      (window.APP_CONFIG && window.APP_CONFIG.loginUrl) || '/auth/login';
    throw new Error('Authentication required');
  }

  const fetchOptions: RequestInit = {
    method,
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${token}`,
    },
  };
  if (body && method !== 'GET') {
    fetchOptions.body = JSON.stringify(body);
  }

  const response = await fetch(`${API_BASE}${endpoint}`, fetchOptions);
  if (!response.ok) {
    const err = (await response.json().catch(() => ({}))) as Record<
      string,
      unknown
    >;
    if (response.status === 401) {
      window.location.href =
        (window.APP_CONFIG && window.APP_CONFIG.loginUrl) || '/auth/login';
    }
    // FastAPI 422s carry detail as [{msg, ...}] — surface those messages
    // instead of a bare "API error: 422".
    const detailMessage = Array.isArray(err.detail)
      ? err.detail
          .map((d) =>
            d && typeof d === 'object' && 'msg' in d
              ? String((d as { msg: unknown }).msg)
              : '',
          )
          .filter(Boolean)
          .join('; ')
      : typeof err.detail === 'string'
        ? err.detail
        : '';
    const message =
      (typeof err.message === 'string' && err.message) ||
      detailMessage ||
      `API error: ${response.status}`;
    throw new ProfileApiError(message, err.details);
  }
  return (await response.json()) as Record<string, unknown>;
}
