import { getApiBase, getAuthToken } from '../shared/auth';
import { redirectIfUnauthorized } from '../shared/api';
import { escapeHtml } from '../shared/dom-security';
import { el, inputEl } from './dom';
import { showAlert } from './notify';

interface PatItem {
  id: string;
  name: string;
  token_prefix: string;
  created_at?: string;
  expires_at?: string | null;
  last_used_at?: string | null;
  revoked_at?: string | null;
  active: boolean;
}

function fmtDate(value?: string | null): string {
  if (!value) return '—';
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? '—' : d.toLocaleString('en-US');
}

export async function loadPersonalAccessTokens(): Promise<void> {
  const list = el('patList');
  if (!list) return;
  try {
    const response = await fetch(`${getApiBase()}/auth/tokens`, {
      headers: { Authorization: `Bearer ${getAuthToken()}` },
    });
    redirectIfUnauthorized(response);
    if (!response.ok) {
      list.innerHTML = '<p class="text-muted mb-0">Could not load personal access tokens.</p>';
      return;
    }
    const data = (await response.json()) as { tokens?: PatItem[] };
    const tokens = data.tokens ?? [];
    if (!tokens.length) {
      list.innerHTML = '<p class="text-muted mb-0">No personal access tokens yet.</p>';
      return;
    }
    list.innerHTML = tokens
      .map(
        (t) =>
          `<div class="d-flex align-items-center gap-3 py-2 border-bottom">` +
          `<div class="flex-1"><strong>${escapeHtml(t.name)}</strong> ` +
          `<span class="text-muted">${escapeHtml(t.token_prefix)}…</span>` +
          `<div class="text-muted-xs">Created ${fmtDate(t.created_at)} · Expires ${fmtDate(t.expires_at)} · Last used ${fmtDate(t.last_used_at)}</div></div>` +
          (t.active
            ? `<span class="badge bg-success">Active</span><button type="button" class="btn btn-sm btn-outline-danger" data-pat-revoke="${escapeHtml(t.id)}">Revoke</button>`
            : '<span class="badge bg-secondary">Revoked</span>') +
          `</div>`,
      )
      .join('');
    list.querySelectorAll<HTMLElement>('[data-pat-revoke]').forEach((btn) => {
      btn.addEventListener('click', () => {
        void revokePersonalAccessToken(btn.dataset.patRevoke ?? '');
      });
    });
  } catch {
    list.innerHTML = '<p class="text-muted mb-0">Could not load personal access tokens.</p>';
  }
}

export async function createPersonalAccessToken(): Promise<void> {
  const nameInput = inputEl('patName') as HTMLInputElement | null;
  const expirySelect = el('patExpiry') as HTMLSelectElement | null;
  const name = (nameInput?.value ?? '').trim();
  if (name.length > 100) {
    showAlert('Token name must be 100 characters or fewer.', 'warning');
    nameInput?.focus();
    return;
  }
  if (!name) {
    showAlert('Give your token a name first (for example, "My laptop CLI").', 'warning');
    nameInput?.focus();
    return;
  }
  const expiresRaw = expirySelect?.value ?? '';
  const body: Record<string, unknown> = { name };
  body['expires_days'] = expiresRaw ? Number(expiresRaw) : null;
  try {
    const response = await fetch(`${getApiBase()}/auth/tokens`, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${getAuthToken()}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(body),
    });
    redirectIfUnauthorized(response);
    const data = (await response.json().catch(() => ({}))) as {
      token?: string;
      message?: string;
      detail?: string;
    };
    if (!response.ok || !data.token) {
      showAlert(data.message || data.detail || 'Could not create token.', 'danger');
      return;
    }
    const revealed = el('patRevealed');
    const tokenEl = el('patTokenValue');
    if (revealed && tokenEl) {
      tokenEl.textContent = data.token;
      revealed.classList.remove('is-hidden');
    }
    if (nameInput) nameInput.value = '';
    void loadPersonalAccessTokens();
  } catch {
    showAlert('Could not create token. Please try again.', 'danger');
  }
}

export async function revokePersonalAccessToken(tokenId: string): Promise<void> {
  if (!tokenId) return;
  const showConfirm = window.showConfirm;
  if (!showConfirm) return; // fail closed: never revoke without confirmation
  if (showConfirm) {
    const confirmed = await showConfirm({
      title: 'Revoke Personal Access Token',
      message: 'Any CLI or automation using this token will stop working immediately.',
      confirmText: 'Revoke Token',
      type: 'danger',
    });
    if (!confirmed) return;
  }
  try {
    const response = await fetch(`${getApiBase()}/auth/tokens/${encodeURIComponent(tokenId)}`, {
      method: 'DELETE',
      headers: { Authorization: `Bearer ${getAuthToken()}` },
    });
    redirectIfUnauthorized(response);
    if (!response.ok) {
      showAlert('Could not revoke token.', 'danger');
      return;
    }
    showAlert('Token revoked.', 'success');
    void loadPersonalAccessTokens();
  } catch {
    showAlert('Could not revoke token. Please try again.', 'danger');
  }
}

export function copyRevealedPat(): void {
  const token = el('patTokenValue')?.textContent ?? '';
  if (!token) return;
  void navigator.clipboard
    .writeText(token)
    .then(() => showAlert('Token copied.', 'success'))
    .catch(() => showAlert('Copy failed — select the token and copy it manually.', 'warning'));
}
