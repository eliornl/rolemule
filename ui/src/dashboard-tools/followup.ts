import { escapeHtml } from '../shared/dom-security';
import { getApiBase, getAuthToken } from '../shared/auth';
import { redirectIfUnauthorized } from '../shared/api';
import { copyEmailParts } from './clipboard';
import { el, getVal, showOutput } from './dom';
import { postTool, splitCommaList } from './tool-request';
import { notify } from './notify';

/**
 * Populate the stage dropdown from GET /tools/followup-stages so the list
 * can't drift from the backend enum. Hardcoded HTML options remain as the
 * no-fetch fallback (replaced only on a successful response).
 */
export async function loadFollowupStages(): Promise<void> {
  const select = el('followupStage') as HTMLSelectElement | null;
  if (!select) return;
  try {
    const response = await fetch(`${getApiBase()}/tools/followup-stages`, {
      headers: { Authorization: `Bearer ${getAuthToken()}` },
    });
    redirectIfUnauthorized(response);
    if (!response.ok) return;
    const data = (await response.json()) as {
      stages?: Array<{ id: string; name: string; description?: string }>;
    };
    if (!data.stages?.length) return;
    const current = select.value;
    select.innerHTML = '<option value="">Select stage...</option>';
    for (const stage of data.stages) {
      const opt = document.createElement('option');
      opt.value = stage.id;
      opt.textContent = stage.name;
      if (stage.description) opt.title = stage.description;
      select.appendChild(opt);
    }
    if (current) select.value = current;
  } catch {
    /* keep hardcoded fallback options */
  }
}

function displayFollowupResult(data: Record<string, unknown>): void {
  const subjEl = el('followupSubject');
  if (subjEl) {
    subjEl.innerHTML =
      `<div class="followup-subject">${escapeHtml(String(data.subject_line ?? ''))}</div>`;
  }

  const bodyEl = el('followupEmailBody');
  if (bodyEl) {
    const keyElements = (data.key_elements as string[] | undefined) ?? [];
    bodyEl.innerHTML =
      `<div class="followup-body">${escapeHtml(String(data.email_body ?? ''))}</div>` +
      (keyElements.length
        ? `<div class="text-muted-sm mt-2">Key elements: ${escapeHtml(keyElements.join(' · '))}</div>`
        : '') +
      (data.tone || data.stage
        ? `<div class="text-muted-sm mt-1">${data.tone ? `Tone: ${escapeHtml(String(data.tone))}` : ''}${data.stage ? ` · Stage: ${escapeHtml(String(data.stage))}` : ''}</div>`
        : '');
  }

  const altSubjEl = el('followupAltSubject');
  if (altSubjEl) {
    altSubjEl.innerHTML = data.alternative_subject
      ? `<div class="text-muted-sm mt-2"><strong>Alternative subject:</strong> ${escapeHtml(String(data.alternative_subject))}</div>`
      : '';
  }

  const timingEl = el('followupTimingAdvice');
  if (timingEl) timingEl.textContent = String(data.timing_advice ?? '');

  const stepsEl = el('followupNextSteps');
  if (stepsEl) stepsEl.textContent = String(data.next_steps ?? '');

  showOutput('followupOutput');
}

export async function handleFollowupSubmit(event: Event): Promise<void> {
  event.preventDefault();
  const rawPoints = getVal('followupKeyPoints');
  const daysVal = getVal('followupDays');
  if (daysVal) {
    const daysNum = Number(daysVal);
    if (!Number.isInteger(daysNum) || daysNum < 0 || daysNum > 365) {
      notify('Days since contact must be a whole number between 0 and 365.', 'warning');
      el('followupDays')?.focus();
      return;
    }
  }
  await postTool(
    '/tools/followup',
    {
      stage: getVal('followupStage'),
      company_name: getVal('followupCompany'),
      job_title: getVal('followupJobTitle'),
      contact_name: getVal('followupContactName') || null,
      days_since_contact: daysVal ? parseInt(daysVal, 10) : null,
      key_points: splitCommaList(rawPoints),
    },
    {
      loadingMessage: 'Generating follow-up email...',
      successMessage: 'Follow-up email generated!',
      failureMessage: 'Failed to generate follow-up',
      retryMessage: 'Failed to generate follow-up email. Please try again.',
      onSuccess: displayFollowupResult,
    },
  );
}

export function copyFollowupEmail(): void {
  copyEmailParts('followupSubject', 'followupEmailBody');
}
