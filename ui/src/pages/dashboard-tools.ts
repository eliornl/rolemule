/**
 * Career tools page entry — six on-demand AI tools with tab navigation.
 */
import { requireLogin } from '../shared/auth';
import { loadFollowupStages } from '../dashboard-tools/followup';
import { attachEventListeners } from '../dashboard-tools/listeners';

document.addEventListener('DOMContentLoaded', async () => {
  if (!requireLogin()) return;
  attachEventListeners();
  if (
    typeof window.syncProfileCompletionFromApi !== 'function' ||
    !(await window.syncProfileCompletionFromApi())
  ) {
    return;
  }

  void loadFollowupStages();
});

