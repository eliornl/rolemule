import { getApiBase, getAuthToken } from '../shared/auth';
import { redirectIfUnauthorized } from '../shared/api';
import { el } from './dom';
import { showAlert } from './notify';
import { setUserHasPassword } from './state-access';
import type { UserProfilePayload } from './types';

export async function loadGoogleAccountStatus(): Promise<void> {
  try {
    const response = await fetch(`${getApiBase()}/profile/`, {
      headers: { Authorization: `Bearer ${getAuthToken()}` },
    });
    redirectIfUnauthorized(response);
    if (!response.ok) return;
    const data = (await response.json()) as UserProfilePayload;
    const userInfo = data.user_info || {};
    const hasPassword =
      userInfo.auth_method === 'local' || Boolean(userInfo.has_password);
    setUserHasPassword(hasPassword);
    const passwordSection = el('passwordSection');
    if (passwordSection) {
      passwordSection.style.display = hasPassword ? 'block' : 'none';
    }
    const linked = Boolean(userInfo.has_google_linked);
    const statusEl = el('googleLinkStatus');
    if (statusEl) {
      statusEl.textContent = linked
        ? 'A Google account is linked — you can sign in with Google or your password.'
        : 'No Google account linked.';
    }
    const linkBtn = el('linkGoogleBtn');
    const unlinkBtn = el('unlinkGoogleBtn');
    if (linkBtn) linkBtn.classList.toggle('is-hidden', linked);
    if (unlinkBtn) {
      unlinkBtn.classList.toggle('is-hidden', !linked);
      // Unlink requires a password to fall back on (backend enforces too).
      (unlinkBtn as HTMLButtonElement).disabled = !hasPassword;
      unlinkBtn.title = hasPassword
        ? ''
        : 'Set a password first so you can still sign in after unlinking.';
    }
  } catch (error) {
    console.error('Error loading account status:', error);
  }
}

export async function linkGoogleAccount(): Promise<void> {
  try {
    const response = await fetch(`${getApiBase()}/auth/google/link`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${getAuthToken()}` },
    });
    redirectIfUnauthorized(response);
    const data = (await response.json().catch(() => ({}))) as {
      oauth_url?: string;
      message?: string;
      detail?: string;
    };
    if (!response.ok || !data.oauth_url) {
      showAlert(
        data.message || data.detail || 'Google linking is not available right now.',
        'warning',
      );
      return;
    }
    // Defense in depth: only ever navigate to Google's OAuth endpoint.
    let oauthOrigin = '';
    try {
      oauthOrigin = new URL(data.oauth_url).origin;
    } catch {
      oauthOrigin = '';
    }
    if (oauthOrigin !== 'https://accounts.google.com') {
      showAlert('Unexpected sign-in URL received. Please try again.', 'danger');
      return;
    }
    window.location.href = data.oauth_url;
  } catch {
    showAlert('Could not start Google linking. Please try again.', 'danger');
  }
}

export async function unlinkGoogleAccount(): Promise<void> {
  const showConfirm = window.showConfirm;
  if (!showConfirm) return;
  const confirmed = await showConfirm({
    title: 'Unlink Google Account',
    message:
      'You will no longer be able to sign in with Google. Your account and password stay unchanged.',
    confirmText: 'Unlink Google',
    type: 'warning',
  });
  if (!confirmed) return;
  try {
    const response = await fetch(`${getApiBase()}/auth/google/unlink`, {
      method: 'DELETE',
      headers: { Authorization: `Bearer ${getAuthToken()}` },
    });
    redirectIfUnauthorized(response);
    if (!response.ok) {
      const data = (await response.json().catch(() => ({}))) as {
        message?: string;
        detail?: string;
      };
      showAlert(data.message || data.detail || 'Could not unlink Google account.', 'danger');
      return;
    }
    showAlert('Google account unlinked.', 'success');
    void loadGoogleAccountStatus();
  } catch {
    showAlert('Could not unlink Google account. Please try again.', 'danger');
  }
}
