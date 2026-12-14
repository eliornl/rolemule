import { getApiBase, getAuthToken } from '../shared/auth';
import { redirectIfUnauthorized, retryAfterSuffix } from '../shared/api';

const API = `${getApiBase()}/hiring-outreach`;

async function request(
  path: string,
  options: RequestInit = {},
): Promise<{ ok: boolean; status: number; data: Record<string, unknown> }> {
  const token = getAuthToken();
  const headers: Record<string, string> = {
    ...(options.headers as Record<string, string> | undefined),
  };
  if (token) headers['Authorization'] = `Bearer ${token}`;
  if (options.body && !headers['Content-Type']) {
    headers['Content-Type'] = 'application/json';
  }
  const resp = await fetch(`${API}${path}`, {
    ...options,
    credentials: 'same-origin',
    headers,
  });
  redirectIfUnauthorized(resp);
  const data = (await resp.json().catch(() => ({}))) as Record<string, unknown>;
  if (resp.status === 429) {
    const suffix = retryAfterSuffix(resp);
    if (suffix && typeof data['message'] === 'string') data['message'] += suffix;
    else if (suffix && typeof data['detail'] === 'string') data['detail'] += suffix;
    else if (suffix) data['message'] = `Rate limit exceeded.${suffix}`;
  }
  return { ok: resp.ok, status: resp.status, data };
}

function raiseFromBody(data: Record<string, unknown>, fallback: string): never {
  const err = new Error(
    String(data['message'] ?? data['detail'] ?? fallback),
  ) as Error & { error_code?: string };
  err.error_code = data['error_code'] ? String(data['error_code']) : undefined;
  throw err;
}

export async function fetchHiringOutreach(
  sessionId: string,
): Promise<Record<string, unknown>> {
  const { ok, data } = await request(`/${encodeURIComponent(sessionId)}`);
  if (!ok) raiseFromBody(data, 'Failed to load hiring outreach');
  return data;
}

export async function fetchHiringOutreachStatus(
  sessionId: string,
): Promise<Record<string, unknown>> {
  const { ok, data } = await request(`/${encodeURIComponent(sessionId)}/status`);
  if (!ok) raiseFromBody(data, 'Failed to load status');
  return data;
}

export async function generateHiringOutreach(
  sessionId: string,
  regenerate = false,
): Promise<Record<string, unknown>> {
  const qs = regenerate ? '?regenerate=true' : '';
  const { ok, status, data } = await request(
    `/${encodeURIComponent(sessionId)}/generate${qs}`,
    { method: 'POST' },
  );
  if (!ok) raiseFromBody(data, `Failed to start generation (${status})`);
  return data;
}

export async function deleteHiringOutreach(sessionId: string): Promise<void> {
  const { ok, data } = await request(`/${encodeURIComponent(sessionId)}`, {
    method: 'DELETE',
  });
  if (!ok) raiseFromBody(data, 'Failed to clear hiring outreach');
}
