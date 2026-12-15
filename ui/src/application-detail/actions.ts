import { getApiBase, getAuthToken } from '../shared/auth';
import { pollBackoffDelay, redirectIfUnauthorized, retryAfterSuffix } from '../shared/api';
import {
  apiErrorMessage,
  formatWorkflowFailureDetailForPage,
  workflowFailureMessage,
} from './errors';
import { loadApplicationData } from './load';
import { renderCoverLetter } from './render-cover-letter';
import { renderRichInterviewPrep } from './render-interview';
import { renderResumeTips, renderResumeTipsEmptyState } from './render-resume';
import {
  getApplicationData,
  getCurrentSessionId,
  getProcessingRefreshTimer,
  isContinuingWorkflow,
  isGeneratingInterviewPrep,
  isRegeneratingCoverLetter,
  isRegeneratingResume,
  patchApplicationData,
  setContinuingWorkflow,
  setGeneratingInterviewPrep,
  setProcessingRefreshTimer,
  setRegeneratingCoverLetter,
  setRegeneratingResume,
  setWorkflowStatus,
} from './state';
import { showApplicationToast } from './toast';
import type {
  CompanyResearch,
  CoverLetter,
  GenerateDocKind,
  InterviewPrep,
  JobAnalysis,
  ResumeRecommendations,
} from './types';

const API_BASE = getApiBase();
const showToast = showApplicationToast;

function jobAnalysisFromState(): JobAnalysis {
  return (getApplicationData()?.job_analysis as JobAnalysis | undefined) ?? {};
}

export async function generateSingle(
  which: GenerateDocKind,
  btn: HTMLButtonElement,
): Promise<void> {
  const sessionId = getCurrentSessionId();
  if (!sessionId) return;

  btn.disabled = true;
  btn.classList.add('loading');
  const endpoint =
    which === 'cover'
      ? `${API_BASE}/workflow/regenerate-cover-letter/${encodeURIComponent(sessionId)}`
      : `${API_BASE}/workflow/regenerate-resume/${encodeURIComponent(sessionId)}`;
  const job = jobAnalysisFromState();

  try {
    const res = await fetch(endpoint, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${getAuthToken()}`,
        'Content-Type': 'application/json',
      },
    });

    redirectIfUnauthorized(res);
    if (res.status === 429) {
      const errData = await res.json().catch(() => ({}));
      showToast(apiErrorMessage(errData, 'Rate limit reached. Try again in a few minutes.') + retryAfterSuffix(res), 'error');
      if (which === 'resume') {
        patchApplicationData({ resume_recommendations: undefined });
        renderResumeTipsEmptyState();
      } else {
        patchApplicationData({ cover_letter: undefined });
        renderCoverLetter({}, job);
      }
      return;
    }

    if (!res.ok) {
      const errData = await res.json().catch(() => ({}));
      throw new Error(apiErrorMessage(errData, 'Generation failed'));
    }

    if (which === 'cover') {
      const data = (await res.json().catch(() => null)) as { cover_letter?: CoverLetter } | null;
      if (data?.cover_letter?.degraded) {
        showToast('Template letter saved — the AI draft was unavailable. Please review it carefully.', 'error');
      } else {
        showToast('Cover letter generated!');
      }
    } else {
      showToast('Resume tips generated!');
    }
    await loadApplicationData();
  } catch (error) {
    const err = error instanceof Error ? error : new Error('Generation failed');
    const toastMsg =
      formatWorkflowFailureDetailForPage(err.message) || err.message || 'Generation failed';
    showToast(toastMsg, 'error');
    if (which === 'resume') {
      patchApplicationData({ resume_recommendations: undefined });
      renderResumeTipsEmptyState();
    } else {
      patchApplicationData({ cover_letter: undefined });
      renderCoverLetter({}, job);
    }
  } finally {
    btn.disabled = false;
    btn.classList.remove('loading');
  }
}

export async function continueWorkflow(): Promise<void> {
  const sessionId = getCurrentSessionId();
  if (!sessionId || isContinuingWorkflow()) return;

  setContinuingWorkflow(true);

  const btn = document.getElementById('continueWorkflowBtn') as HTMLButtonElement | null;
  if (btn) {
    btn.disabled = true;
    btn.classList.add('loading');
  }

  showToast('Running full analysis — this may take a minute…');

  try {
    const res = await fetch(`${API_BASE}/workflow/continue/${encodeURIComponent(sessionId)}`, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${getAuthToken()}`,
        'Content-Type': 'application/json',
      },
    });

    redirectIfUnauthorized(res);
    if (res.status === 429) {
      showToast('Rate limit reached. Please try again later.' + retryAfterSuffix(res), 'error');
      setContinuingWorkflow(false);
      if (btn) {
        btn.disabled = false;
        btn.classList.remove('loading');
      }
      return;
    }

    if (!res.ok) {
      const errData = await res.json().catch(() => ({}));
      throw new Error(apiErrorMessage(errData, 'Failed to continue workflow'));
    }

    let attempts = 0;
    const maxAttempts = 40;

    let pollErrors = 0;
    const poll = async (): Promise<void> => {
      if (document.hidden) {
        setProcessingRefreshTimer(window.setTimeout(() => { void poll(); }, pollBackoffDelay(pollErrors)));
        return;
      }
      if (attempts >= maxAttempts) {
        showToast(
          'Analysis is taking longer than expected. Refresh the page to check progress.',
          'error',
        );
        setContinuingWorkflow(false);
        return;
      }
      attempts++;

      try {
        const sr = await fetch(`${API_BASE}/workflow/status/${encodeURIComponent(sessionId)}`, {
          headers: { Authorization: `Bearer ${getAuthToken()}` },
        });
        redirectIfUnauthorized(sr);
        if (!sr.ok) pollErrors += 1;
        if (sr.ok) {
          pollErrors = 0;
          const sd = (await sr.json()) as { status?: string; error_messages?: string[] };
          if (sd.status === 'completed' || sd.status === 'analysis_complete') {
            showToast('Analysis complete!');
            setContinuingWorkflow(false);
            setWorkflowStatus(sd.status ?? null);
            await loadApplicationData();
            return;
          }
          if (sd.status === 'failed') {
            showToast(
              workflowFailureMessage(sd.error_messages, 'Analysis failed. Please try again.'),
              'error',
            );
            setContinuingWorkflow(false);
            // Reload so the failed banner (with Resume) appears without a manual refresh.
            await loadApplicationData();
            if (btn) {
              btn.disabled = false;
              btn.classList.remove('loading');
            }
            return;
          }
        }
      } catch (pollErr) {
        console.debug('Workflow poll error', pollErr);
        pollErrors += 1;
      }

      if (getProcessingRefreshTimer() !== null) {
        clearTimeout(getProcessingRefreshTimer()!);
      }
      setProcessingRefreshTimer(window.setTimeout(() => {
        void poll();
      }, pollBackoffDelay(pollErrors)));
    };

    if (getProcessingRefreshTimer() !== null) {
      clearTimeout(getProcessingRefreshTimer()!);
    }
    setProcessingRefreshTimer(
      window.setTimeout(() => {
        void poll();
      }, 3000),
    );
  } catch (error) {
    const err = error instanceof Error ? error : new Error('Failed to continue workflow');
    showToast(err.message || 'Failed to continue workflow', 'error');
    setContinuingWorkflow(false);
    if (btn) {
      btn.disabled = false;
      btn.classList.remove('loading');
    }
  }
}

export async function regenerateCoverLetter(btn: HTMLButtonElement): Promise<void> {
  const sessionId = getCurrentSessionId();
  if (!sessionId || isRegeneratingCoverLetter()) return;

  setRegeneratingCoverLetter(true);
  btn.classList.add('loading');
  btn.disabled = true;

  try {
    const res = await fetch(`${API_BASE}/workflow/regenerate-cover-letter/${encodeURIComponent(sessionId)}`, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${getAuthToken()}`,
        'Content-Type': 'application/json',
      },
    });

    redirectIfUnauthorized(res);
    if (res.status === 429) {
      const errData = await res.json().catch(() => ({}));
      showToast(apiErrorMessage(errData, 'Rate limit reached. Try again in a few minutes.') + retryAfterSuffix(res), 'error');
      return;
    }

    if (!res.ok) {
      const errData = await res.json().catch(() => ({}));
      throw new Error(apiErrorMessage(errData, 'Failed to regenerate cover letter'));
    }

    const data = (await res.json()) as { cover_letter?: CoverLetter };
    const letter =
      data.cover_letter?.content ||
      data.cover_letter?.cover_letter_text ||
      '';

    if (letter) {
      // Re-render through the canonical renderer: entity-decodes the text
      // and refreshes the word-count/generated-date footer (a raw
      // textContent set showed literal entities and stale metadata).
      patchApplicationData({ cover_letter: data.cover_letter });
      if (data.cover_letter) renderCoverLetter(data.cover_letter);
      if (data.cover_letter?.degraded) {
        showToast('Template letter saved — the AI draft was unavailable. Please review it carefully.', 'error');
      } else {
        showToast('Cover letter regenerated!');
      }
    } else {
      showToast('Regeneration returned empty result', 'error');
    }
  } catch (error) {
    console.error('Error regenerating:', error);
    const err = error instanceof Error ? error : new Error('Failed to regenerate cover letter');
    showToast(err.message || 'Failed to regenerate cover letter', 'error');
  } finally {
    btn.classList.remove('loading');
    btn.disabled = false;
    setRegeneratingCoverLetter(false);
  }
}

export async function regenerateResume(btn: HTMLButtonElement): Promise<void> {
  const sessionId = getCurrentSessionId();
  if (!sessionId || isRegeneratingResume()) return;

  setRegeneratingResume(true);
  btn.classList.add('loading');
  btn.disabled = true;

  try {
    const res = await fetch(`${API_BASE}/workflow/regenerate-resume/${encodeURIComponent(sessionId)}`, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${getAuthToken()}`,
        'Content-Type': 'application/json',
      },
    });

    redirectIfUnauthorized(res);
    if (res.status === 429) {
      const errData = await res.json().catch(() => ({}));
      showToast(apiErrorMessage(errData, 'Rate limit reached. Try again in a few minutes.') + retryAfterSuffix(res), 'error');
      // 429 contract (pinned by e2e): clear to the empty state so the user
      // regenerates fresh after the window instead of trusting stale tips.
      patchApplicationData({ resume_recommendations: undefined });
      renderResumeTipsEmptyState();
      return;
    }

    if (!res.ok) {
      const errData = await res.json().catch(() => ({}));
      throw new Error(apiErrorMessage(errData, 'Failed to regenerate resume advice'));
    }

    const data = (await res.json()) as { result?: ResumeRecommendations };
    patchApplicationData({ resume_recommendations: data.result });
    if (data.result) {
      renderResumeTips(data.result);
    } else {
      renderResumeTipsEmptyState();
    }
    showToast('Resume advice regenerated!');
  } catch (error) {
    console.error('Error regenerating resume:', error);
    const err = error instanceof Error ? error : new Error('Failed to regenerate resume advice');
    const toastMsg =
      formatWorkflowFailureDetailForPage(err.message) ||
      err.message ||
      'Failed to regenerate resume advice';
    showToast(toastMsg, 'error');
    // Keep displayed tips on failure — only the regeneration failed.
  } finally {
    btn.classList.remove('loading');
    btn.disabled = false;
    setRegeneratingResume(false);
  }
}

export async function generateInterviewPrep(btn?: HTMLButtonElement): Promise<void> {
  const sessionId = getCurrentSessionId();
  if (!sessionId || isGeneratingInterviewPrep()) return;

  setGeneratingInterviewPrep(true);
  if (btn) {
    btn.classList.add('loading');
    btn.disabled = true;
  }

  try {
    const res = await fetch(`${API_BASE}/workflow/generate-interview-prep/${encodeURIComponent(sessionId)}`, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${getAuthToken()}`,
        'Content-Type': 'application/json',
      },
    });

    redirectIfUnauthorized(res);
    if (res.status === 429) {
      const errData = await res.json().catch(() => ({}));
      showToast(apiErrorMessage(errData, 'Rate limit reached. Try again in a few minutes.') + retryAfterSuffix(res), 'error');
      return;
    }

    if (!res.ok) {
      const errData = await res.json().catch(() => ({}));
      throw new Error(apiErrorMessage(errData, 'Failed to generate interview preparation'));
    }

    const data = (await res.json()) as { result?: InterviewPrep };
    const appData = getApplicationData();
    if (appData && data.result) {
      const existing = (appData.company_research as CompanyResearch | undefined) ?? {};
      patchApplicationData({
        company_research: {
          ...existing,
          interview_preparation: data.result,
        },
      });
    }
    if (data.result) {
      renderRichInterviewPrep(data.result);
    }
    showToast('Interview preparation generated!');
  } catch (error) {
    console.error('Error generating interview prep:', error);
    const err =
      error instanceof Error ? error : new Error('Failed to generate interview preparation');
    showToast(err.message || 'Failed to generate interview preparation', 'error');
  } finally {
    if (btn) {
      btn.classList.remove('loading');
      btn.disabled = false;
    }
    setGeneratingInterviewPrep(false);
  }
}

export async function saveApplicationNotes(notes: string): Promise<void> {
  const applicationId = getApplicationData()?.application_id;
  if (!applicationId) {
    showToast('No application linked to this analysis yet.', 'error');
    return;
  }
  try {
    const res = await fetch(
      `${API_BASE}/applications/${encodeURIComponent(applicationId)}/notes`,
      {
        method: 'PATCH',
        headers: {
          Authorization: `Bearer ${getAuthToken()}`,
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({ notes }),
      },
    );
    redirectIfUnauthorized(res);
    if (!res.ok) {
      const errData = await res.json().catch(() => ({}));
      throw new Error(apiErrorMessage(errData, 'Failed to save notes'));
    }
    patchApplicationData({ notes });
    showToast('Notes saved.');
  } catch (error) {
    const err = error instanceof Error ? error : new Error('Failed to save notes');
    showToast(err.message || 'Failed to save notes', 'error');
  }
}
