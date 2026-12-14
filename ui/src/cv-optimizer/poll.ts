import { getApiBase, getAuthToken } from '../shared/auth';
import { pollBackoffDelay, redirectIfUnauthorized } from '../shared/api';
import {
  getPollAbortController,
  getPollTimeoutId,
  getSessionId,
  setPollAbortController,
  setPollTimeoutId,
  setUiState,
} from './state-access';
import { fetchAndRenderResult } from './render';
import { showSection } from './dom';
import { updateAiSetupUi } from './setup';
import { notify } from './notify';

export function stopPolling(): void {
  const controller = getPollAbortController();
  if (controller) {
    controller.abort();
    setPollAbortController(null);
  }
  const timeoutId = getPollTimeoutId();
  if (timeoutId !== null) {
    clearTimeout(timeoutId);
    setPollTimeoutId(null);
  }
}

export function startPolling(): void {
  stopPolling();
  const controller = new AbortController();
  setPollAbortController(controller);
  const signal = controller.signal;
  const maxAttempts = 60;
  let attempts = 0;
  let errors = 0;

  const poll = async (): Promise<void> => {
    const sessionId = getSessionId();
    if (signal.aborted || !sessionId) return;
    if (document.hidden) {
      setPollTimeoutId(window.setTimeout(() => { void poll(); }, pollBackoffDelay(errors)));
      return;
    }
    attempts++;
    try {
      const res = await fetch(
        `${getApiBase()}/cv-optimizer/${encodeURIComponent(sessionId)}/status`,
        {
          credentials: 'same-origin',
          headers: { Authorization: `Bearer ${getAuthToken()}` },
          signal,
        },
      );
      redirectIfUnauthorized(res);
      if (!res.ok) errors += 1;
      if (res.ok) {
        errors = 0;
        const data = (await res.json()) as Record<string, unknown>;
        if (data.has_result) {
          stopPolling();
          setUiState('complete');
          await fetchAndRenderResult();
          return;
        }
        if (!data.is_running) {
          stopPolling();
          setUiState('not_started');
          showSection('cvo-setup');
          updateAiSetupUi();
          return;
        }
      }
    } catch {
      if (signal.aborted) return;
      errors += 1;
    }
    if (attempts < maxAttempts) {
      setPollTimeoutId(window.setTimeout(() => {
        void poll();
      }, pollBackoffDelay(errors)));
    } else if (!signal.aborted) {
      notify('CV optimization is taking longer than expected. Reopen this tab to check progress.', 'error');
    }
  };
  void poll();
}
