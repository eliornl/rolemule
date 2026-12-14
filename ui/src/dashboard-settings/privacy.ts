import {
  clearLocalStorage,
  getApiBase,
  getAuthToken,
} from '../shared/auth';
import { redirectIfUnauthorized, retryAfterSuffix } from '../shared/api';
import { getUserHasPassword } from './state-access';
import { showAlert } from './notify';
import type { ApplicationStatsOverview } from './types';

function exportFilenameFromHeaders(
  contentDisposition: string | null,
  fallback: string,
): string {
  if (!contentDisposition) return fallback;
  const quoted = /filename="([^"]+)"/i.exec(contentDisposition);
  if (quoted?.[1]) return quoted[1];
  const plain = /filename=([^;\s]+)/i.exec(contentDisposition);
  if (plain?.[1]) return plain[1].replace(/"/g, '');
  return fallback;
}

function triggerBlobDownload(blob: Blob, filename: string): void {
  const url = window.URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  anchor.rel = 'noopener';
  document.body.appendChild(anchor);
  anchor.click();
  window.setTimeout(() => {
    window.URL.revokeObjectURL(url);
    anchor.remove();
  }, 1000);
}

export async function exportData(): Promise<void> {
  const suggestedName = `rolemule-data-${new Date().toISOString().split('T')[0]}.json`;
  showAlert('Preparing your export…', 'info', { loading: true });

  try {
    const response = await fetch(`${getApiBase()}/profile/export`, {
      headers: { Authorization: `Bearer ${getAuthToken()}` },
    });
    redirectIfUnauthorized(response);

    if (!response.ok) {
      const errData = (await response.json().catch(() => ({}))) as {
        message?: string;
        detail?: string;
      };
      const message =
        errData.message ||
        errData.detail ||
        (response.status === 429
          ? 'Too many export requests. Please try again later.' + retryAfterSuffix(response)
          : 'Failed to export data');
      throw new Error(message);
    }

    // Stream the export (backend is a StreamingResponse) with progress,
    // instead of buffering opaquely via blob().
    let blob: Blob;
    if (response.body) {
      const total = Number(response.headers.get('Content-Length') || 0);
      const reader = response.body.getReader();
      const chunks: Uint8Array[] = [];
      let received = 0;
      for (;;) {
        // Stall guard: a stream that goes silent for 30s is abandoned with
        // a clear error instead of hanging the loading alert forever.
        let stallTimer: number | undefined;
        const stall = new Promise<never>((_, reject) => {
          stallTimer = window.setTimeout(
            () => reject(new Error('Export stalled — no data received for 30 seconds. Please try again.')),
            30000,
          );
        });
        let chunk: ReadableStreamReadResult<Uint8Array>;
        try {
          chunk = await Promise.race([reader.read(), stall]);
        } catch (readErr) {
          await reader.cancel().catch(() => undefined);
          throw readErr;
        } finally {
          window.clearTimeout(stallTimer);
        }
        const { done, value } = chunk;
        if (done) break;
        if (!value) continue;
        chunks.push(value);
        received += value.byteLength;
        if (total > 0) {
          const pct = Math.min(100, Math.round((received / total) * 100));
          showAlert(`Preparing your export… ${pct}%`, 'info', { loading: true });
        }
      }
      blob = new Blob(chunks as BlobPart[], { type: 'application/json' });
    } else {
      blob = await response.blob();
    }
    if (!blob.size) {
      throw new Error('Export file was empty. Please try again.');
    }

    const filename = exportFilenameFromHeaders(
      response.headers.get('Content-Disposition'),
      suggestedName,
    );

    if (typeof window.showSaveFilePicker === 'function') {
      try {
        const handle = await window.showSaveFilePicker({
          suggestedName: filename,
          types: [{ description: 'JSON', accept: { 'application/json': ['.json'] } }],
        });
        const writable = await handle.createWritable();
        await writable.write(blob);
        await writable.close();
        showAlert('Data export downloaded successfully!', 'success');
        return;
      } catch (pickerError) {
        if ((pickerError as DOMException).name === 'AbortError') {
          showAlert('Export cancelled.', 'info');
          return;
        }
        console.debug('showSaveFilePicker unavailable, falling back to download link', pickerError);
      }
    }

    triggerBlobDownload(blob, filename);
    showAlert('Data export downloaded successfully!', 'success');
  } catch (error) {
    const err = error as Error;
    console.error('Error exporting data:', err);
    if (err instanceof TypeError) {
      showAlert('Export failed — could not reach the server. Please try again.', 'danger');
      return;
    }
    showAlert(err.message || 'Error exporting data. Please try again.', 'danger');
  }
}

export function restartOnboarding(): void {
  localStorage.removeItem('onboarding_completed');
  // Force-show on next dashboard load even when the user already has
  // applications (the auto-init gate otherwise marks it complete silently).
  try { sessionStorage.setItem('rolemule_force_onboarding', '1'); } catch { /* private mode */ }
  window.location.href = '/dashboard';
}

export async function clearAllData(): Promise<void> {
  try {
    const res = await fetch(`${getApiBase()}/applications/stats/overview`, {
      headers: { Authorization: `Bearer ${getAuthToken()}` },
    });
    redirectIfUnauthorized(res);
    if (res.ok) {
      const stats = (await res.json()) as ApplicationStatsOverview;
      if ((stats.total || 0) === 0) {
        showAlert('You have no applications to clear.', 'info');
        return;
      }
    }
  } catch {
    /* proceed to modal if check fails */
  }

  const showConfirm = window.showConfirm;
  if (!showConfirm) return;
  const confirmed = await showConfirm({
    title: 'Clear All Applications',
    message:
      'This will permanently delete all your job applications and AI-generated results (cover letters, analyses, interview prep). Your account and profile stay intact.',
    confirmText: 'Yes, Clear Applications',
    type: 'danger',
  });
  if (!confirmed) return;
  await performDataClear();
}

async function performDataClear(): Promise<void> {
  try {
    const response = await fetch(`${getApiBase()}/profile/clear-data`, {
      method: 'DELETE',
      headers: {
        Authorization: `Bearer ${getAuthToken()}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ confirm: true }),
    });
    redirectIfUnauthorized(response);
    if (response.ok) {
      showAlert('All application data has been cleared.', 'success');
      window.setTimeout(() => {
        window.location.href = '/dashboard';
      }, 2000);
    } else if (response.status === 429) {
      const errData = (await response.json().catch(() => ({}))) as {
        message?: string;
        detail?: string;
      };
      throw new Error(
        (errData.message || errData.detail || 'Too many clear requests. Please try again later.') +
          retryAfterSuffix(response),
      );
    } else {
      const errData = (await response.json().catch(() => ({}))) as {
        message?: string;
        detail?: string;
      };
      throw new Error(errData.message || errData.detail || 'Failed to clear data');
    }
  } catch (error) {
    const err = error as Error;
    console.error('Error clearing data:', err);
    showAlert(err.message || 'Error clearing data. Please try again.', 'danger');
  }
}

export async function deleteAccount(): Promise<void> {
  const showConfirm = window.showConfirm;
  if (!showConfirm) return;
  const confirmed = await showConfirm({
    title: 'Delete Account',
    message:
      'This will permanently delete your account and all associated data. This action cannot be undone.',
    confirmText: 'Delete Account',
    type: 'danger',
  });
  if (!confirmed) return;

  let password = '';
  if (getUserHasPassword()) {
    const result = await showConfirm({
      title: 'Enter Your Password',
      message: 'Enter your current password to confirm account deletion.',
      confirmText: 'Delete Account',
      type: 'danger',
      inputPlaceholder: 'Your password',
      inputType: 'password',
    });
    if (result === null) return;
    password = String(result);
  }
  await performAccountDeletion(password);
}

async function performAccountDeletion(password: string): Promise<void> {
  try {
    const response = await fetch(`${getApiBase()}/profile/delete-account`, {
      method: 'DELETE',
      headers: {
        Authorization: `Bearer ${getAuthToken()}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ password }),
    });
    redirectIfUnauthorized(response);
    if (response.ok) {
      clearLocalStorage();
      window.location.href = '/auth/login?account_deleted=1';
    } else {
      const data = (await response.json().catch(() => ({}))) as {
        message?: string;
        detail?: string;
      };
      throw new Error(data.message || data.detail || 'Failed to delete account');
    }
  } catch (error) {
    console.error('Error deleting account:', error);
    showAlert('Error deleting account. Please try again.', 'danger');
  }
}
