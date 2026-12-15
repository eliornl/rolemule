import { getApiBase, getAuthToken, getLoginUrl } from '../shared/auth';
import { pollBackoffDelay, redirectIfUnauthorized } from '../shared/api';
import { escapeHtml } from '../shared/dom-security';
import { formatWorkflowFailureDetail } from '../shared/workflow-errors';
import { showApplicationToast } from './toast';
import { renderHeader } from './render-header';
import { renderCoverLetter } from './render-cover-letter';
import { renderInterviewPrep } from './render-interview';
import { renderMainContent } from './render-overview';
import { renderResumeTips } from './render-resume';
import {
  getApplicationData,
  getCurrentSessionId,
  getProcessingRefreshTimer,
  setApplicationData,
  setProcessingRefreshTimer,
  setWorkflowStatus,
} from './state';
import type {
  CompanyResearch,
  CoverLetter,
  JobAnalysis,
  ProfileMatching,
  ResumeRecommendations,
  WorkflowResults,
} from './types';

function buildJobView(data: WorkflowResults): JobAnalysis {
  const job: JobAnalysis = { ...((data.job_analysis as JobAnalysis | undefined) ?? {}) };
  job.application_company_name = data.application_company_name;
  job.detected_company = data.detected_company;
  return job;
}

const API_BASE = getApiBase();

const PROCESSING_STATUSES = new Set(['in_progress', 'initialized', 'pending']);

interface WorkflowStatusResponse {
  status?: string;
  current_agent?: string | null;
  [key: string]: unknown;
}

// profile_matching and company_research run in parallel (one super-step),
// so they share a single displayed step; company_research agent updates
// map onto it.
const AGENT_STEPS = [
  { id: 'job_analyzer', label: 'Analyzing job requirements', icon: 'fa-search' },
  { id: 'profile_matching', label: 'Matching your profile & researching the company', icon: 'fa-building' },
  { id: 'cover_letter_writer', label: 'Writing cover letter', icon: 'fa-envelope' },
  { id: 'resume_advisor', label: 'Generating resume tips', icon: 'fa-file-alt' },
] as const;

const AGENT_STEP_ALIASES: Record<string, string> = {
  company_research: 'profile_matching',
};

export function showError(message: string): void {
  const ls = document.getElementById('loadingState');
  const es = document.getElementById('errorState');
  const em = document.getElementById('errorMessage');
  const retryBtn = document.getElementById('retryLoadBtn') as HTMLButtonElement | null;
  if (retryBtn && retryBtn.dataset.wired !== '1') {
    retryBtn.dataset.wired = '1';
    retryBtn.addEventListener('click', () => {
      loadRetryCount = 0;
      if (getProcessingRefreshTimer() !== null) {
        clearTimeout(getProcessingRefreshTimer()!);
        setProcessingRefreshTimer(null);
      }
      if (es) es.style.display = 'none';
      if (ls) ls.style.display = 'block';
      void loadApplicationData();
    });
  }
  if (ls) ls.style.display = 'none';
  if (es) es.style.display = 'block';
  if (em) em.textContent = message;
}

function elapsedSubtitle(): string {
  if (processingStartedAt) {
    const start = new Date(processingStartedAt).getTime();
    if (!Number.isNaN(start)) {
      const secs = Math.max(0, Math.floor((Date.now() - start) / 1000));
      const label = secs >= 60 ? `${Math.floor(secs / 60)}m ${secs % 60}s` : `${secs}s`;
      return `Running for ${label} — you don't need to wait here`;
    }
  }
  return "This usually takes about 30 seconds — you don't need to wait here";
}

export function showProcessing(currentAgent: string | null = null): void {
  const ls = document.getElementById('loadingState');
  if (!ls) return;

  const effectiveAgent = currentAgent ?? lastProcessingAgent;
  const stepOrder = AGENT_STEPS.map((s) => s.id);
  const aliasedAgent = effectiveAgent ? (AGENT_STEP_ALIASES[effectiveAgent] ?? effectiveAgent) : null;
  const currentIdx = aliasedAgent ? stepOrder.indexOf(aliasedAgent as (typeof stepOrder)[number]) : 0;
  const safeIdx = currentIdx >= 0 ? currentIdx : 0;

  const stepsHtml = AGENT_STEPS.map((step, idx) => {
    let stateClass: string;
    let iconHtml: string;
    if (idx < safeIdx) {
      stateClass = 'done';
      iconHtml = '<i class="fas fa-check"></i>';
    } else if (idx === safeIdx) {
      stateClass = 'active';
      iconHtml = '<div class="agent-step-spinner"></div>';
    } else {
      stateClass = '';
      iconHtml = `<i class="fas ${step.icon}"></i>`;
    }
    return `<div class="agent-step ${stateClass}">
                <div class="agent-step-icon">${iconHtml}</div>
                <span class="agent-step-label">${step.label}</span>
            </div>`;
  }).join('');

  ls.innerHTML = `
            <div class="agent-progress-card">
                <div class="agent-progress-header">
                    <i class="fas fa-robot agent-progress-icon"></i>
                    <h3 class="agent-progress-title">AI Agents Working</h3>
                    <p class="agent-progress-subtitle">${elapsedSubtitle()}</p>
                </div>
                <div class="agent-steps">${stepsHtml}</div>
                <div class="agent-progress-footer">
                    <a href="/dashboard" class="btn btn-secondary btn-sm">
                        <i class="fas fa-arrow-left me-2"></i>Back to Dashboard
                    </a>
                    <span class="agent-progress-footer-note">This page updates automatically</span>
                </div>
            </div>
        `;

  scheduleProcessingRefresh();
}

function scheduleProcessingRefresh(): void {
  if (getProcessingRefreshTimer() !== null) {
    clearTimeout(getProcessingRefreshTimer()!);
  }
  setProcessingRefreshTimer(
    window.setTimeout(() => {
      setProcessingRefreshTimer(null);
      void loadApplicationData();
    }, 3000),
  );
}

let resumeInFlight = false;

async function resumeFailedWorkflow(): Promise<void> {
  const sessionId = getCurrentSessionId();
  if (!sessionId || resumeInFlight) return;
  resumeInFlight = true;
  const btn = document.getElementById('resumeFailedBtn') as HTMLButtonElement | null;
  if (btn) btn.disabled = true;
  try {
    const res = await fetch(
      `${API_BASE}/workflow/resume-failed/${encodeURIComponent(sessionId)}`,
      { method: 'POST', headers: { Authorization: `Bearer ${getAuthToken()}` } },
    );
    if (res.status === 401) {
      window.location.href = getLoginUrl();
      return;
    }
    if (res.status === 409) {
      showApplicationToast('This analysis is already resuming. Please wait a moment.', 'error');
      pollProcessing = true;
      showProcessing(null);
      return;
    }
    if (res.status === 429) {
      const errData = (await res.json().catch(() => ({}))) as { message?: string; detail?: string };
      showApplicationToast(
        errData.message || errData.detail || 'Too many resume attempts. Please try again later.',
        'error',
      );
      return;
    }
    if (!res.ok) throw new Error('Could not resume this analysis.');
    pollProcessing = true;
    showApplicationToast('Resuming analysis — completed steps are kept; the failed step will re-run…');
    showProcessing(null);
  } catch {
    showApplicationToast('Could not resume this analysis. Please try again.', 'error');
  } finally {
    resumeInFlight = false;
    if (btn) btn.disabled = false;
  }
}

function renderFailedBanner(data: WorkflowResults): void {
  const banner = document.getElementById('failedBanner');
  if (!banner) return;
  if (data.status !== 'failed') {
    banner.classList.add('is-hidden');
    banner.innerHTML = '';
    return;
  }
  // Last message is the most recent reason (resume-expiry failures append).
  const messages = data.error_messages ?? [];
  const detail = formatWorkflowFailureDetail(messages[messages.length - 1] ?? messages[0]);
  // Failed checkpoints are swept after 7 days (main.py retention sweep);
  // completed_at carries updated_at for failed sessions.
  const failedAt = data.completed_at ? new Date(data.completed_at) : null;
  const resumableUntil = failedAt && !Number.isNaN(failedAt.getTime())
    ? new Date(failedAt.getTime() + 7 * 24 * 60 * 60 * 1000)
    : null;
  const expired = resumableUntil !== null && Date.now() > resumableUntil.getTime();
  banner.innerHTML = `
    <div class="alert alert-danger d-flex flex-wrap align-items-center gap-3" role="alert">
      <i class="fas fa-exclamation-triangle" aria-hidden="true"></i>
      <div class="flex-grow-1">
        <strong>Analysis failed.</strong>
        ${detail ? `<span>${escapeHtml(detail)}</span> ` : ''}
        ${
          expired
            ? `<span>This failure is too old to resume (checkpoints are kept for 7 days). Start a new application instead.</span>`
            : resumableUntil
              ? `<span>Completed steps are kept — you can resume until ${escapeHtml(resumableUntil.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' }))}. The failed step (and its parallel sibling) will re-run.</span>`
              : `<span>Completed steps are kept — you can resume; the failed step (and its parallel sibling) will re-run.</span>`
        }
      </div>
      ${
        expired
          ? `<a class="btn btn-danger btn-sm" href="/dashboard/new-application">New Application</a>`
          : `<button type="button" class="btn btn-danger btn-sm" id="resumeFailedBtn">Resume Analysis</button>`
      }
    </div>`;
  banner.classList.remove('is-hidden');
  document.getElementById('resumeFailedBtn')?.addEventListener('click', () => {
    void resumeFailedWorkflow();
  });
}

async function downloadApplicationReport(applicationId: string): Promise<void> {
  try {
    const res = await fetch(
      `${API_BASE}/applications/${encodeURIComponent(applicationId)}/download`,
      { headers: { Authorization: `Bearer ${getAuthToken()}` } },
    );
    redirectIfUnauthorized(res);
    if (!res.ok) throw new Error('Could not download the report.');
    const blob = await res.blob();
    const disposition = res.headers.get('Content-Disposition') ?? '';
    const quoted = /filename="([^"]+)"/i.exec(disposition);
    const filename = quoted?.[1] ?? `application-${applicationId}.txt`;
    const url = window.URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.setTimeout(() => window.URL.revokeObjectURL(url), 1000);
  } catch {
    showApplicationToast('Could not download the report. Please try again.', 'error');
  }
}

function wireDownloadReport(applicationId: string | null | undefined): void {
  const btn = document.getElementById('downloadReportBtn') as HTMLButtonElement | null;
  if (!btn || !applicationId) return;
  btn.classList.remove('is-hidden');
  if (btn.dataset.wired === '1') return;
  btn.dataset.wired = '1';
  btn.addEventListener('click', () => {
    void downloadApplicationReport(applicationId);
  });
}

export function renderApplication(): void {
  const ls = document.getElementById('loadingState');
  const mc = document.getElementById('mainContent');
  if (ls) ls.style.display = 'none';
  if (mc) mc.style.display = 'block';

  const data = getApplicationData();
  if (!data) return;
  renderFailedBanner(data);

  const job = buildJobView(data);
  const match = (data.profile_matching as ProfileMatching | undefined) ?? {};
  const company = (data.company_research as CompanyResearch | undefined) ?? {};
  const resume = (data.resume_recommendations as ResumeRecommendations | undefined) ?? {};
  const cover = (data.cover_letter as CoverLetter | undefined) ?? {};

  const jobUrl = typeof data.job_url === 'string' ? data.job_url : '';
  const jobUrlMeta = document.getElementById('jobUrlMeta');
  const jobUrlLink = document.getElementById('jobUrlLink') as HTMLAnchorElement | null;
  if (jobUrlMeta && jobUrlLink && /^https?:\/\//.test(jobUrl)) {
    jobUrlLink.href = jobUrl;
    jobUrlMeta.classList.remove('is-hidden');
  }

  renderHeader(job, match);
  renderMainContent(job, company, match, data.notes ?? null);
  wireDownloadReport(data.application_id);
  renderCoverLetter(cover, job);
  renderResumeTips(resume);
  renderInterviewPrep(company, job);
}

let loadInFlight = false;
let loadPending = false;
let pollProcessing = false;
let lastProcessingAgent: string | null = null;
let processingStartedAt: string | null = null;
let everLoaded = false;
let loadRetryCount = 0;

export async function loadApplicationData(): Promise<void> {
  if (loadInFlight) {
    loadPending = true;
    return;
  }
  loadInFlight = true;
  try {
    await loadApplicationDataOnce();
  } finally {
    loadInFlight = false;
    if (loadPending) {
      loadPending = false;
      void loadApplicationData();
    }
  }
}

async function loadApplicationDataOnce(): Promise<void> {
  const sessionId = getCurrentSessionId();
  if (!sessionId) {
    showError('No application ID provided');
    return;
  }

  // Hidden tab: skip the fetch. Only keep re-arming while a workflow is
  // actually processing — otherwise a hidden terminal page would poll
  // forever without ever learning it finished. visibilitychange (wired in
  // pages/application-detail.ts) kicks an immediate reload on return.
  if (document.hidden) {
    if (pollProcessing) scheduleProcessingRefresh();
    return;
  }

  try {
    const statusRes = await fetch(`${API_BASE}/workflow/status/${encodeURIComponent(sessionId)}`, {
      headers: { Authorization: `Bearer ${getAuthToken()}` },
    });

    if (statusRes.status === 404) {
      showError('Application not found');
      return;
    }
    if (statusRes.status === 401) {
      window.location.href = getLoginUrl();
      return;
    }
    if (!statusRes.ok) {
      const errBody = (await statusRes.json().catch(() => ({}))) as { message?: string; detail?: string };
      throw new Error(
        `Failed to load status (${statusRes.status})${errBody.message || errBody.detail ? `: ${errBody.message || errBody.detail}` : ''}`,
      );
    }

    const statusData = (await statusRes.json()) as WorkflowStatusResponse;
    setWorkflowStatus(statusData.status ?? null);
    everLoaded = true;
    loadRetryCount = 0;
    const esEl = document.getElementById('errorState');
    if (esEl) esEl.style.display = 'none';

    pollProcessing = Boolean(statusData.status && PROCESSING_STATUSES.has(statusData.status));
    if (pollProcessing) {
      lastProcessingAgent = statusData.current_agent ?? lastProcessingAgent;
      if (typeof statusData.started_at === 'string') processingStartedAt = statusData.started_at;
      setApplicationData(statusData as WorkflowResults);
      showProcessing(statusData.current_agent ?? null);
      return;
    }
    // Terminal/non-processing: clear stale processing markers.
    lastProcessingAgent = null;
    processingStartedAt = null;

    const resultsRes = await fetch(`${API_BASE}/workflow/results/${encodeURIComponent(sessionId)}`, {
      headers: { Authorization: `Bearer ${getAuthToken()}` },
    });

    if (resultsRes.ok) {
      const results = (await resultsRes.json()) as WorkflowResults;
      // Results payload may omit status; preserve failed/processing state
      // fetched above so renderApplication can show the right banner.
      if (statusData.status && !results.status) results.status = statusData.status;
      const statusErrors = statusData.error_messages as string[] | undefined;
      if (!results.error_messages?.length && statusErrors?.length) {
        results.error_messages = statusErrors;
      }
      if (!results.completed_at && typeof statusData.completed_at === 'string') {
        results.completed_at = statusData.completed_at;
      }
      if (!results.started_at && typeof statusData.started_at === 'string') {
        results.started_at = statusData.started_at;
      }
      setApplicationData(results);
    } else {
      setApplicationData(statusData as WorkflowResults);
    }

    renderApplication();
  } catch (error) {
    const err = error instanceof Error ? error : new Error('Failed to load application');
    console.error('Error loading application:', err);
    // Transient failure (429/5xx/network): keep retrying with backoff —
    // during processing, and also on first load (a 500 before any
    // successful status fetch must not strand the user on a dead error
    // screen). Gives up to the terminal error after 10 attempts.
    if ((pollProcessing || !everLoaded) && loadRetryCount < 10) {
      loadRetryCount += 1;
      const delay = pollBackoffDelay(loadRetryCount);
      if (pollProcessing) {
        showProcessing(lastProcessingAgent);
      } else {
        // Surface the error (with Retry button) immediately while the
        // background retry continues — a persistent 500 must not leave
        // an endless spinner, and a transient one must not strand the
        // user on a dead screen either.
        showError(
          `${err.message} — retrying automatically in ${Math.round(delay / 1000)}s…`,
        );
      }
      if (getProcessingRefreshTimer() !== null) {
        clearTimeout(getProcessingRefreshTimer()!);
      }
      setProcessingRefreshTimer(
        window.setTimeout(() => {
          setProcessingRefreshTimer(null);
          void loadApplicationData();
        }, delay),
      );
      return;
    }
    showError(err.message);
  }
}
