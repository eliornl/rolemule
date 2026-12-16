// @vitest-environment happy-dom
import { describe, it, expect, beforeAll, beforeEach } from 'vitest';

type ValidateCareerPreferences = (
  typeof import('./validation')
)['validateCareerPreferences'];
type UpdateCompletionSummary = (
  typeof import('./completion-summary')
)['updateCompletionSummary'];
type InitializeEventListeners = (
  typeof import('./listeners')
)['initializeEventListeners'];

let validateCareerPreferences: ValidateCareerPreferences;
let updateCompletionSummary: UpdateCompletionSummary;

function resetCareerPreferences(): void {
  document
    .querySelectorAll<HTMLInputElement>('#step-5 input')
    .forEach((el) => {
      el.checked = false;
      el.value = '';
    });
}

function selectAllRequiredCareerPreferences(): void {
  for (const id of [
    'job-type-fulltime',
    'company-size-small',
    'work-arrangement-remote',
    'travel-none',
    'work-auth-none',
  ]) {
    const el = document.getElementById(id) as HTMLInputElement | null;
    if (el) el.checked = true;
  }
}

function dispatchChange(id: string): void {
  document
    .getElementById(id)
    ?.dispatchEvent(new Event('change', { bubbles: true }));
}

function careerPreferencesRowText(): string {
  const items = document.querySelectorAll('#completion-items .completion-item');
  const row = Array.from(items).find((item) =>
    item.textContent?.includes('Career Preferences'),
  );
  return row?.textContent ?? '';
}

// Modules under profile-setup cache DOM elements (dom.ts) at import time, so
// the fixture must exist before importing them, and persist across tests
// (reset checkbox state instead of rebuilding the DOM between tests).
beforeAll(async () => {
  document.body.innerHTML = `
    <div id="error-alert" class="d-none"><span id="error-message"></span></div>
    <div id="success-alert" class="d-none"><span id="success-message"></span></div>
    <div class="step-form" id="step-5">
      <form id="career-preferences-form">
        <input id="min-salary" />
        <input id="max-salary" />
        <input type="checkbox" id="job-type-fulltime" value="full-time" />
        <input type="checkbox" id="company-size-small" value="small" />
        <input type="checkbox" id="work-arrangement-remote" value="remote" />
        <input type="radio" name="travel-preference" id="travel-none" value="NONE" />
        <input type="radio" name="work-authorization" id="work-auth-none" value="no_work_authorization" />
      </form>
      <div id="completion-items" class="completion-summary"></div>
    </div>`;
  window.scrollTo = () => undefined;

  ({ validateCareerPreferences } = await import('./validation'));
  ({ updateCompletionSummary } = await import('./completion-summary'));
  const { initializeEventListeners } =
    (await import('./listeners')) as { initializeEventListeners: InitializeEventListeners };
  initializeEventListeners();
});

beforeEach(() => {
  resetCareerPreferences();
  document.getElementById('error-alert')?.classList.add('d-none');
  const message = document.getElementById('error-message');
  if (message) message.textContent = '';
});

describe('career preferences validation', () => {
  it('silent validation reports invalid without showing the error alert', () => {
    expect(validateCareerPreferences({ silent: true })).toBe(false);

    const alert = document.getElementById('error-alert');
    expect(alert?.classList.contains('d-none')).toBe(true);
    expect(document.getElementById('error-message')?.textContent).toBe('');
  });

  it('non-silent validation still shows the error alert (submit path)', () => {
    expect(validateCareerPreferences()).toBe(false);

    const alert = document.getElementById('error-alert');
    expect(alert?.classList.contains('d-none')).toBe(false);
    expect(document.getElementById('error-message')?.textContent).toContain(
      'Please correct the following issues',
    );
  });

  it('passes once every required option is selected', () => {
    selectAllRequiredCareerPreferences();
    expect(validateCareerPreferences()).toBe(true);
    expect(validateCareerPreferences({ silent: true })).toBe(true);
  });

  it('rejects salaries above the backend cap, silently and visibly', () => {
    selectAllRequiredCareerPreferences();
    const min = document.getElementById('min-salary') as HTMLInputElement;
    const max = document.getElementById('max-salary') as HTMLInputElement;
    min.value = '155000';
    max.value = '22222222';

    // Passive/summary check: invalid, but no banner.
    expect(validateCareerPreferences({ silent: true })).toBe(false);
    expect(
      document.getElementById('error-alert')?.classList.contains('d-none'),
    ).toBe(true);

    // Submit check: clear salary message instead of a post-save 422.
    expect(validateCareerPreferences()).toBe(false);
    expect(document.getElementById('error-message')?.textContent).toContain(
      'Maximum salary seems unreasonably high',
    );

    max.value = '222222';
    expect(validateCareerPreferences({ silent: true })).toBe(true);
  });
});

describe('completion summary', () => {
  it('shows Career Preferences as Incomplete on arrival, without an error', () => {
    expect(updateCompletionSummary()).toBe(false);
    expect(careerPreferencesRowText()).toContain('Incomplete');

    const alert = document.getElementById('error-alert');
    expect(alert?.classList.contains('d-none')).toBe(true);
  });

  it('live-updates to Complete when the last required option is selected', () => {
    updateCompletionSummary();
    expect(careerPreferencesRowText()).toContain('Incomplete');

    selectAllRequiredCareerPreferences();
    dispatchChange('work-auth-none');

    expect(careerPreferencesRowText()).toContain('Complete');
    expect(careerPreferencesRowText()).not.toContain('Incomplete');
  });

  it('clears a resolved career-preferences error as selections complete', () => {
    // A failed Complete attempt surfaces the error on step 5.
    expect(validateCareerPreferences()).toBe(false);
    expect(
      document.getElementById('error-alert')?.classList.contains('d-none'),
    ).toBe(false);

    selectAllRequiredCareerPreferences();
    dispatchChange('job-type-fulltime');

    expect(careerPreferencesRowText()).toContain('Complete');
    expect(careerPreferencesRowText()).not.toContain('Incomplete');
    expect(
      document.getElementById('error-alert')?.classList.contains('d-none'),
    ).toBe(true);
  });
});
