import { escapeHtml } from '../shared/dom-security';
import { el, getVal, showOutput } from './dom';
import {
  getJob3Visible,
  setJob3Visible,
} from './state-access';
import { postTool } from './tool-request';
import { showAlert } from './notify';
import type { DecisionFactor, JobComparisonJobInput } from './types';

export function toggleJob3(): void {
  const next = !getJob3Visible();
  setJob3Visible(next);
  const body = el('job3Body');
  const icon = el('job3ToggleIcon');
  const text = el('job3ToggleText');
  if (body) body.style.display = next ? 'block' : 'none';
  if (icon) icon.className = next ? 'fas fa-minus me-1' : 'fas fa-plus me-1';
  if (text) text.textContent = next ? 'Remove' : 'Add';
}

function displayComparisonResult(data: Record<string, unknown>): void {
  const sumEl = el('comparisonSummary');
  if (sumEl) {
    const conf = String(data.recommendation_confidence ?? '').toLowerCase();
    const confClass = conf === 'high' ? 'high' : conf === 'low' ? 'low' : 'medium';
    sumEl.innerHTML = `
                <div class="comp-recommendation-card">
                    <div class="comp-recommendation-label">Recommendation</div>
                    <div class="comp-recommendation-value">
                        ${escapeHtml(String(data.recommended_job ?? ''))}
                        <span class="comp-confidence-badge comp-confidence-badge--${escapeHtml(confClass)}">${escapeHtml(confClass)} confidence</span>
                    </div>
                    <div class="comp-recommendation-text">${escapeHtml(String(data.executive_summary ?? ''))}</div>
                    ${data.recommendation_reasoning ? `<div class="comp-recommendation-text"><strong>Reasoning:</strong> ${escapeHtml(String(data.recommendation_reasoning))}</div>` : ''}
                </div>`;
  }

  const jobsEl = el('jobCards');
  if (jobsEl) {
    const jobs = data.jobs_analysis as Record<string, unknown>[] | undefined ?? [];
    jobsEl.innerHTML = jobs
      .map((job) => {
        const isRec = job.job_identifier === data.recommended_job;
        const title = String(job.title ?? '');
        const company = String(job.company ?? '');
        const pros = job.pros as string[] | undefined ?? [];
        const cons = job.cons as string[] | undefined ?? [];
        const idealFor = String(job.ideal_for ?? '');
        const score = escapeHtml(String(job.overall_score ?? ''));
        const concerns = job.concerns as string[] | undefined ?? [];
        const jobScores = Object.entries((job.scores as Record<string, unknown> | undefined) ?? {});
        return `
                <div class="comp-job-card${isRec ? ' comp-job-card--recommended' : ''}">
                    <div class="comp-job-body">
                        <div class="comp-head-row">
                            <div class="comp-job-title-text">${escapeHtml(title)} <span class="comp-company-sub">(${escapeHtml(company)})</span></div>
                            <span class="comp-job-score-badge comp-score-badge-shrink">${score}/100</span>
                        </div>
                        <div class="comp-pros-header"><i class="fas fa-plus"></i> Pros</div>
                        <ul class="comp-job-list">${pros.map((p) => `<li>${escapeHtml(String(p))}</li>`).join('')}</ul>
                        <div class="comp-cons-header"><i class="fas fa-minus"></i> Cons</div>
                        <ul class="comp-job-list">${cons.map((c) => `<li>${escapeHtml(String(c))}</li>`).join('')}</ul>
                        ${idealFor ? `<div class="comp-ideal-for">Ideal for: ${escapeHtml(idealFor)}</div>` : ''}
                        ${jobScores.length ? `<div class="comp-scores-row">${jobScores.map(([k, v]) => `<span class="comp-score-chip">${escapeHtml(k)}: ${escapeHtml(String(v))}</span>`).join('')}</div>` : ''}
                        ${concerns.length ? `<div class="comp-cons-header"><i class="fas fa-exclamation-triangle"></i> Concerns</div><ul class="comp-job-list">${concerns.map((c) => `<li>${escapeHtml(String(c))}</li>`).join('')}</ul>` : ''}
                    </div>
                </div>`;
      })
      .join('');
  }

  const dfEl = el('decisionFactors');
  if (dfEl) {
    const factors = data.decision_factors as DecisionFactor[] | undefined ?? [];
    dfEl.innerHTML =
      factors.length > 0
        ? factors
            .map((f) => {
              const imp = (f.importance ?? '').toLowerCase();
              const impClass = imp === 'high' ? 'high' : imp === 'low' ? 'low' : 'medium';
              return `<div class="decision-factor-row">
                        <div class="decision-factor-left">
                            <span class="decision-factor-name">${escapeHtml(String(f.factor ?? ''))}</span>
                            <span class="decision-factor-winner">${escapeHtml(String(f.winner ?? ''))}</span>
                            <span class="decision-factor-importance decision-factor-importance--${escapeHtml(impClass)}">${escapeHtml(imp)}</span>
                        </div>
                        <div class="decision-factor-explanation">${escapeHtml(String(f.explanation ?? ''))}</div>
                    </div>`;
            })
            .join('')
        : '<span class="text-muted-sm">No decision factors available.</span>';
  }

  const qEl = el('questionsToAsk');
  if (qEl) {
    qEl.innerHTML = (data.questions_to_ask as string[] | undefined ?? [])
      .map(
        (q) =>
          `<div class="rejection-item"><div class="rejection-item-icon"><i class="fas fa-question-circle"></i></div><span>${escapeHtml(String(q))}</span></div>`,
      )
      .join('');
  }

  const matrixEl = el('comparisonMatrix');
  if (matrixEl) {
    const matrix = (data.comparison_matrix ?? {}) as Record<string, unknown>;
    const entries = Object.entries(matrix);
    matrixEl.innerHTML = entries.length > 0
      ? entries.map(([criterion, values]) => {
          const vals = Array.isArray(values) ? values.map((v) => String(v)).join(' · ') : String(values ?? '');
          return `<div class="decision-factor-row"><div class="decision-factor-left"><span class="decision-factor-name">${escapeHtml(criterion)}</span></div><div class="decision-factor-explanation">${escapeHtml(vals)}</div></div>`;
        }).join('')
      : '<span class="text-muted-sm">No comparison matrix available.</span>';
  }

  const advEl = el('comparisonAdvice');
  if (advEl) advEl.textContent = String(data.final_advice ?? '');

  showOutput('comparisonOutput');
}

export async function handleComparisonSubmit(event: Event): Promise<void> {
  event.preventDefault();
  const jobs: JobComparisonJobInput[] = [
    {
      title: getVal('job1Title'),
      company: getVal('job1Company'),
      description: getVal('job1Description') || null,
    },
    {
      title: getVal('job2Title'),
      company: getVal('job2Company'),
      description: getVal('job2Description') || null,
    },
  ];
  if (getJob3Visible() && (getVal('job3Title') || getVal('job3Company'))) {
    if (!getVal('job3Title') || !getVal('job3Company')) {
      showAlert('Job 3 is incomplete — add both its title and company, or remove it.', 'warning');
      el(getVal('job3Title') ? 'job3Company' : 'job3Title')?.focus();
      return;
    }
    jobs.push({
      title: getVal('job3Title'),
      company: getVal('job3Company'),
      description: getVal('job3Description') || null,
    });
  }
  await postTool(
    '/tools/job-comparison',
    {
      jobs,
      user_context: { priorities: getVal('userPriorities') || null },
    },
    {
      loadingMessage: 'Comparing jobs...',
      successMessage: 'Job comparison complete!',
      failureMessage: 'Failed to compare jobs',
      retryMessage: 'Failed to compare jobs. Please try again.',
      onSuccess: displayComparisonResult,
    },
  );
}
