import { escapeHtml } from '../shared/dom-security';
import { el, setVisible } from './dom';

export type InterviewPrepUiState = 'loading' | 'generate' | 'generating' | 'content';

export function showState(state: InterviewPrepUiState): void {
  setVisible('loadingState', state === 'loading');
  setVisible('generateState', state === 'generate');
  setVisible('generatingState', state === 'generating');
  setVisible('mainContent', state === 'content');
}

export function showError(message: string, state: 'generate' | 'content' = 'generate'): void {
  showState(state);
  // Non-destructive: inject/refresh an alert slot instead of replacing the
  // card (which destroyed the Generate button and any readable content).
  const host =
    state === 'content'
      ? el('mainContent')
      : el('generateState')?.querySelector('.section-card');
  if (!host) return;
  let alertEl = host.querySelector<HTMLElement>('.prep-inline-error');
  if (!alertEl) {
    alertEl = document.createElement('div');
    alertEl.className = 'prep-inline-error alert alert-danger mt-3';
    alertEl.setAttribute('role', 'alert');
    host.prepend(alertEl);
  }
  alertEl.innerHTML =
    `<i class="fas fa-exclamation-triangle me-2" aria-hidden="true"></i>${escapeHtml(message)} ` +
    `<a href="/dashboard">Back to Dashboard</a>`;
}
