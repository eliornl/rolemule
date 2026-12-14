/**
 * Settings page entry — tabs, preferences auto-save, API keys, account actions.
 */
import { requireLogin } from '../shared/auth';
import { attachEventListeners, initSettingsPage } from '../dashboard-settings/listeners';

async function bootstrapSettingsPage(): Promise<void> {
  if (!requireLogin()) return;
  if (typeof window.syncProfileCompletionFromApi !== 'function') {
    console.error('profile-completion-sync.js must load before dashboard-settings.js');
    return;
  }
  if (!(await window.syncProfileCompletionFromApi())) return;

  attachEventListeners();
  await initSettingsPage();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', () => {
    void bootstrapSettingsPage();
  });
} else {
  void bootstrapSettingsPage();
}

