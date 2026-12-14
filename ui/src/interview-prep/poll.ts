import { getApiBase } from '../shared/auth';
import { pollBackoffDelay, redirectIfUnauthorized } from '../shared/api';
import { getAuthHeaders } from './api';
import { loadInterviewPrep } from './load';
import {
  getPollAbortController,
  getSessionId,
  setPollAbortController,
} from './state-access';
import { disconnectWs } from './websocket';
import { showError, showState } from './ui';

export function stopPolling(): void {
  const controller = getPollAbortController();
  if (controller) {
    controller.abort();
    setPollAbortController(null);
  }
}

export function startPollingFallback(): void {
  stopPolling();
  const sessionId = getSessionId();
  if (!sessionId) return;

  const controller = new AbortController();
  setPollAbortController(controller);
  const signal = controller.signal;

  const maxAttempts = 60;
  let attempts = 0;
  let timeoutId = 0;

  const cancel = (): void => {
    clearTimeout(timeoutId);
  };
  signal.addEventListener('abort', cancel);

  let errors = 0;
  const poll = async (): Promise<void> => {
    if (signal.aborted) return;
    if (document.hidden) {
      timeoutId = window.setTimeout(() => { void poll(); }, pollBackoffDelay(errors));
      return;
    }
    attempts += 1;
    try {
      const response = await fetch(
        `${getApiBase()}/interview-prep/${encodeURIComponent(sessionId)}/status`,
        { headers: getAuthHeaders(), signal },
      );
      if (signal.aborted) return;
      redirectIfUnauthorized(response);
      if (!response.ok) errors += 1;
      if (response.ok) {
        errors = 0;
        const data = (await response.json()) as { has_interview_prep?: boolean };
        if (data.has_interview_prep) {
          stopPolling();
          disconnectWs();
          await loadInterviewPrep();
          return;
        }
      }
    } catch {
      if (signal.aborted) return;
      errors += 1;
    }
    if (attempts < maxAttempts) {
      timeoutId = window.setTimeout(() => {
        void poll();
      }, pollBackoffDelay(errors));
    } else {
      showError('Generation timed out. Please try again.');
      showState('generate');
    }
  };

  void poll();
}
