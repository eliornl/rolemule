import { test, expect, Page } from '@playwright/test';
import { setupAllMocks, setupAuth, setupOnDemandMocks } from '../utils/api-mocks';

/**
 * On-demand application-detail tabs + workflow gate/regenerate flows.
 *
 * Previously these tabs had click-only visibility tests (application-detail
 * .spec) while their generate/poll/render flows 404'd against the mock guard.
 * Mocks here mirror api/{cv_optimizer,mock_interview,hiring_outreach}.py
 * response models; central on-demand mocks live in utils/api-mocks.ts
 * (setupOnDemandMocks), spec-local overrides below win by LIFO order.
 */

const SESSION_ID = 'test-session-abc123';
const PAGE_URL = `/dashboard/application/${SESSION_ID}`;

const MOCK_RESULTS = {
  application_id: 'app-001',
  session_id: SESSION_ID,
  job_analysis: {
    job_title: 'Senior Software Engineer',
    company_name: 'TechCorp Inc.',
    location: 'Tel Aviv',
    employment_type: 'Full-time',
    work_type: 'Hybrid',
  },
  profile_matching: {
    overall_score: 85,
    overall_match_score: 85,
    fit_summary: 'Strong match for this role.',
    recommendation: 'APPLY',
  },
  company_research: {
    company_overview: 'TechCorp builds great products.',
  },
  cover_letter: {
    letter: 'Dear Hiring Manager,\n\nOriginal cover letter body.\n\nBest regards, Test User',
  },
  resume_recommendations: {
    comprehensive_advice: {
      strategic_assessment: { current_competitiveness: 'Good match. Tailor keywords.' },
      quick_wins: [{ action: 'Add impact numbers', impact: 'High' }],
    },
  },
  application_status: 'applied',
};

const json = (route: any, body: unknown, status = 200) =>
  route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });

async function mockApplication(page: Page, opts: { status?: string; results?: unknown } = {}) {
  const status = opts.status ?? 'completed';
  const results = opts.results ?? MOCK_RESULTS;
  await page.route(`**/api/v1/workflow/status/${SESSION_ID}`, (route) =>
    json(route, { status, session_id: SESSION_ID }));
  await page.route(`**/api/v1/workflow/results/${SESSION_ID}`, (route) =>
    json(route, results));
}

async function openApplication(page: Page) {
  await setupAuth(page);
  await setupAllMocks(page);
  // Explicit (mode-independent): setupAllMocks only registers on-demand
  // mocks in mocked mode; in live mode they must be added here.
  await setupOnDemandMocks(page);
  // Start/generate buttons stay disabled until AI is configured — report a
  // configured BYOK key in both modes (live seeded user has none).
  await page.route('**/api/v1/profile/api-key/status**', (route) =>
    json(route, {
      has_user_key: true,
      has_api_key: true,
      has_credentials: true,
      preferred_provider: 'gemini',
      key_preview: '••••1234',
      providers: { gemini: { has_key: true, key_preview: '••••1234' } },
    }));
}

async function clickTab(page: Page, tab: string, paneId: string) {
  // Retry-click: a click landing before tab delegation is wired is a no-op
  await expect(async () => {
    await page.locator(`[data-tab="${tab}"]`).click();
    await expect(page.locator(`#${paneId}`)).toBeVisible({ timeout: 1000 });
  }).toPass({ timeout: 10000 });
}

test.describe('CV Optimizer tab', () => {
  test('completed optimization renders results with score and CV text', async ({ page }) => {
    await openApplication(page);
    await mockApplication(page);
    await page.goto(PAGE_URL);
    await clickTab(page, 'optimize', 'pane-optimize');
    await expect(page.locator('#cvo-results')).toBeVisible({ timeout: 10000 });
    await expect(page.locator('#pane-optimize')).toContainText('Optimized CV body', { timeout: 10000 });
  });

  test('start from setup polls to completion and renders results', async ({ page }) => {
    await openApplication(page);
    await mockApplication(page);
    let started = false;
    await page.route('**/api/v1/cv-optimizer/**', async (route) => {
      const url = route.request().url();
      const method = route.request().method();
      if (url.includes('/status')) {
        return json(route, started
          ? { session_id: SESSION_ID, has_result: true, is_running: false, best_score: 8.7 }
          : { session_id: SESSION_ID, has_result: false, is_running: false });
      }
      if (method === 'POST') {
        started = true;
        return json(route, { session_id: SESSION_ID, status: 'started', message: 'started' }, 202);
      }
      return json(route, {
        session_id: SESSION_ID,
        has_result: true,
        result: {
          optimized_cv: 'Jane Doe — optimized after start.',
          cover_letter: 'Dear Hiring Manager, tailored.',
          best_score: 8.7,
          best_iteration: 1,
          stop_reason: 'threshold_met',
          gap_analysis: [],
          iteration_history: [{ iteration: 0, score: 8.7, strengths: ['Impact'], gaps: [] }],
        },
      });
    });
    await page.goto(PAGE_URL);
    await clickTab(page, 'optimize', 'pane-optimize');
    await expect(page.locator('#cvo-setup')).toBeVisible({ timeout: 10000 });
    // Retry-click: pane visible ≠ start handler wired (lazy bundle race).
    // The mocked POST is idempotent, so re-clicking is safe.
    await expect(async () => {
      await page.locator('#cvo-start-btn').click();
      await expect(page.locator('#cvo-progress')).toBeVisible({ timeout: 1000 });
    }).toPass({ timeout: 10000 });
    // Polling starts only on the server's cv_optimization_started WS broadcast
    // (forwarded as a rolemule:ws CustomEvent) — dispatch it as the server would.
    await page.evaluate((sessionId) => {
      window.dispatchEvent(new CustomEvent('rolemule:ws', {
        detail: { type: 'cv_optimization_started', session_id: sessionId },
      }));
    }, SESSION_ID);
    await expect(page.locator('#cvo-results')).toBeVisible({ timeout: 20000 });
    expect(started).toBe(true);
  });
});

test.describe('Mock Session tab', () => {
  test('active session renders the interviewer question', async ({ page }) => {
    await openApplication(page);
    await mockApplication(page);
    await page.goto(PAGE_URL);
    await clickTab(page, 'practice', 'pane-practice');
    await expect(page.locator('#mi-active')).toBeVisible({ timeout: 10000 });
    await expect(page.locator('#mi-interviewer-text')).toContainText('hard bug', { timeout: 10000 });
  });

  test('start from setup shows the first question', async ({ page }) => {
    await openApplication(page);
    await mockApplication(page);
    await page.route('**/api/v1/mock-interview/**', async (route) => {
      const url = route.request().url();
      const method = route.request().method();
      if (url.includes('/status')) {
        return json(route, { session_id: SESSION_ID, status: 'asking', is_thinking: false, seconds_remaining: 900, run_id: 'run-1' });
      }
      if (method === 'POST' && url.endsWith('/start')) {
        return json(route, { session_id: SESSION_ID, run_id: 'run-1', status: 'asking', speak: 'Tell me about a hard bug you fixed.', seconds_remaining: 900, plan: [{ id: 'p1', text: 'Debugging story' }], star_coach: true });
      }
      return json(route, { session_id: SESSION_ID, active: null, history: [], seconds_remaining: null, is_thinking: false });
    });
    await page.goto(PAGE_URL);
    await clickTab(page, 'practice', 'pane-practice');
    await expect(page.locator('#mi-setup')).toBeVisible({ timeout: 10000 });
    // Retry-click: start handler can miss/fail its first run under load
    // (falls back to setup); clicking again is idempotent with the mock.
    await expect(async () => {
      await page.locator('#mi-start-btn').click();
      await expect(page.locator('#mi-interviewer-text')).toContainText('hard bug', { timeout: 3000 });
    }).toPass({ timeout: 20000 });
  });
});

test.describe('Hiring Outreach tab', () => {
  test('existing outreach renders contacts and draft', async ({ page }) => {
    await openApplication(page);
    await mockApplication(page);
    await page.goto(PAGE_URL);
    await clickTab(page, 'outreach', 'pane-outreach');
    await expect(page.locator('#pane-outreach')).toContainText('Jane Cohen', { timeout: 10000 });
    await expect(page.locator('#pane-outreach')).toContainText('Senior Engineer', { timeout: 10000 });
  });

  test('generate from setup polls then renders results', async ({ page }) => {
    await openApplication(page);
    await mockApplication(page);
    let generated = false;
    await page.route('**/api/v1/hiring-outreach/**', async (route) => {
      const url = route.request().url();
      const method = route.request().method();
      if (url.includes('/status')) {
        return json(route, { session_id: SESSION_ID, has_hiring_outreach: generated, is_generating: false, generated_at: null });
      }
      if (method === 'POST') {
        generated = true;
        return json(route, { session_id: SESSION_ID, status: 'completed', message: 'done' });
      }
      return json(route, {
        session_id: SESSION_ID,
        has_hiring_outreach: true,
        hiring_outreach: {
          summary: 'One contact.',
          contacts: [{ name: 'Jane Cohen', likely_title: 'Hiring Manager', why_them: 'Leads hiring.', subject_line: 'Your role', email_body: 'Hi Jane...' }],
        },
        generated_at: new Date().toISOString(),
      });
    });
    await page.goto(PAGE_URL);
    await clickTab(page, 'outreach', 'pane-outreach');
    await expect(page.locator('#ho-setup')).toBeVisible({ timeout: 10000 });
    // Retry-click (same pattern as Mock Session start): the generate handler
    // can miss its first run under load; re-clicking is idempotent here.
    await expect(async () => {
      await page.locator('[data-action="generateHiringOutreach"]').click();
      await expect(page.locator('#pane-outreach')).toContainText('Jane Cohen', { timeout: 3000 });
    }).toPass({ timeout: 20000 });
    expect(generated).toBe(true);
  });
});

test.describe('Workflow gate (awaiting_confirmation)', () => {
  test('below-gate company pane offers continue and posts to /continue', async ({ page }) => {
    await openApplication(page);
    // Parallel gate semantics: company research already ran before the
    // pause, so company_research is POPULATED and the CTA must still show.
    const results = {
      ...MOCK_RESULTS,
      company_research: { company_name: 'TechCorp Inc.', mission_vision: 'Build great tools.', industry: 'Technology' },
    };
    await mockApplication(page, { status: 'awaiting_confirmation', results });
    let continued = false;
    await page.route(`**/api/v1/workflow/continue/${SESSION_ID}`, async (route) => {
      continued = true;
      return json(route, { status: 'processing' });
    });
    await page.goto(PAGE_URL);
    await clickTab(page, 'company', 'pane-company');
    await expect(page.locator('#continueWorkflowBtn')).toBeVisible({ timeout: 10000 });
    await page.locator('#continueWorkflowBtn').click();
    await expect.poll(() => continued, { timeout: 10000 }).toBe(true);
  });
});

test.describe('Regenerate flows', () => {
  test('cover regen patches the letter in place', async ({ page }) => {
    await openApplication(page);
    await mockApplication(page);
    await page.route(`**/api/v1/workflow/regenerate-cover-letter/${SESSION_ID}`, (route) =>
      json(route, { cover_letter: { cover_letter_text: 'Regenerated cover letter body.' } }));
    await page.goto(PAGE_URL);
    await clickTab(page, 'cover', 'pane-cover');
    await expect(page.locator('#coverLetterText')).toContainText('Original cover letter', { timeout: 10000 });
    await page.locator('[data-action="regen-cover"]').click();
    await expect(page.locator('#coverLetterText')).toContainText('Regenerated cover letter body.', { timeout: 10000 });
  });

  test('resume regen 429 clears resume tips to the empty state', async ({ page }) => {
    await openApplication(page);
    await mockApplication(page);
    await page.route(`**/api/v1/workflow/regenerate-resume/${SESSION_ID}`, (route) =>
      json(route, { detail: 'Rate limit exceeded.' }, 429));
    await page.goto(PAGE_URL);
    await clickTab(page, 'resume', 'pane-resume');
    await expect(page.locator('#pane-resume')).toContainText('Good match. Tailor keywords.', { timeout: 10000 });
    await page.locator('[data-action="regen-resume"]').click();
    await expect(page.locator('#pane-resume')).not.toContainText('Good match. Tailor keywords.', { timeout: 10000 });
  });
});

test.describe('Lazy tab bundles', () => {
  const LAZY_BUNDLE_RE = /\/(cv-optimizer|mock-interview|hiring-outreach)\.[a-z0-9]+\.js(\?.*)?$/;

  test('no lazy bundle is requested before its tab is opened', async ({ page }) => {
    const requested: string[] = [];
    page.on('request', (req) => {
      if (LAZY_BUNDLE_RE.test(new URL(req.url()).pathname)) requested.push(req.url());
    });
    await openApplication(page);
    await mockApplication(page);
    await page.goto(PAGE_URL);
    await page.locator('#coverLetterText').waitFor({ state: 'attached', timeout: 10000 });
    await expect(page.locator('#coverLetterText')).toContainText('Original cover letter', { timeout: 10000 });
    await page.waitForTimeout(500);
    expect(requested).toEqual([]);
    await clickTab(page, 'optimize', 'pane-optimize');
    await expect
      .poll(() => requested.some((u) => u.includes('/cv-optimizer.')), { timeout: 10000 })
      .toBe(true);
  });

  test('failed bundle load shows a toast instead of a silent blank pane', async ({ page }) => {
    await openApplication(page);
    await mockApplication(page);
    await page.route('**/cv-optimizer.*.js', (route) => route.abort());
    await page.goto(PAGE_URL);
    await page.locator(`[data-tab="optimize"]`).click();
    await expect(page.getByText(/Could not load this tab/)).toBeVisible({ timeout: 10000 });
  });
});

test.describe('Failed workflow resume', () => {
  test('recent failure offers Resume and posts to /resume-failed', async ({ page }) => {
    await openApplication(page);
    const recent = new Date(Date.now() - 60 * 60 * 1000).toISOString();
    await mockApplication(page, {
      status: 'failed',
      results: { ...MOCK_RESULTS, status: 'failed', error_messages: ['boom'], completed_at: recent },
    });
    let resumed = false;
    await page.route(`**/api/v1/workflow/resume-failed/${SESSION_ID}`, async (route) => {
      resumed = true;
      return json(route, { session_id: SESSION_ID, status: 'in_progress' });
    });
    await page.goto(PAGE_URL);
    await expect(page.locator('#resumeFailedBtn')).toBeVisible({ timeout: 10000 });
    await expect(page.locator('#failedBanner')).toContainText(/resume until/i);
    await page.locator('#resumeFailedBtn').click();
    await expect.poll(() => resumed, { timeout: 10000 }).toBe(true);
  });

  test('expired failure (checkpoint swept) offers New Application instead of Resume', async ({ page }) => {
    await openApplication(page);
    const old = new Date(Date.now() - 8 * 24 * 60 * 60 * 1000).toISOString();
    await mockApplication(page, {
      status: 'failed',
      results: { ...MOCK_RESULTS, status: 'failed', error_messages: ['boom'], completed_at: old },
    });
    await page.goto(PAGE_URL);
    await expect(page.locator('#failedBanner')).toContainText(/too old to resume/i, { timeout: 10000 });
    await expect(page.locator('#resumeFailedBtn')).toHaveCount(0);
    await expect(page.locator('#failedBanner a[href="/dashboard/new-application"]')).toBeVisible();
  });

  test('banner shows the LAST error message (most recent failure reason)', async ({ page }) => {
    await openApplication(page);
    await mockApplication(page, {
      status: 'failed',
      results: {
        ...MOCK_RESULTS,
        status: 'failed',
        error_messages: ['original failure', 'No resumable checkpoint found'],
      },
    });
    await page.goto(PAGE_URL);
    await expect(page.locator('#failedBanner')).toContainText(/No resumable checkpoint/, { timeout: 10000 });
  });
});

test.describe('Application notes + report download', () => {
  test('notes render from results and save via PATCH /notes', async ({ page }) => {
    await openApplication(page);
    await mockApplication(page, {
      results: { ...MOCK_RESULTS, application_id: 'app-001', notes: 'Call Recruiter Tuesday' },
    });
    let savedBody: unknown = null;
    await page.route('**/api/v1/applications/app-001/notes', async (route) => {
      savedBody = route.request().postDataJSON();
      return json(route, { message: 'ok' });
    });
    await page.goto(PAGE_URL);
    await clickTab(page, 'jobdetails', 'pane-jobdetails');
    await expect(page.locator('#notesText')).toHaveValue('Call Recruiter Tuesday');
    await page.locator('#notesText').fill('Updated note');
    await page.locator('#saveNotesBtn').click();
    await expect.poll(() => savedBody, { timeout: 10000 }).toEqual({ notes: 'Updated note' });
  });

  test('download report button fetches the application report', async ({ page }) => {
    await openApplication(page);
    await mockApplication(page, {
      results: { ...MOCK_RESULTS, application_id: 'app-001' },
    });
    let downloaded = false;
    await page.route('**/api/v1/applications/app-001/download', async (route) => {
      downloaded = true;
      await route.fulfill({
        status: 200,
        contentType: 'text/plain',
        headers: { 'Content-Disposition': 'attachment; filename="report.txt"' },
        body: 'report body',
      });
    });
    await page.goto(PAGE_URL);
    await expect(page.locator('#downloadReportBtn')).toBeVisible({ timeout: 10000 });
    await page.locator('#downloadReportBtn').click();
    await expect.poll(() => downloaded, { timeout: 10000 }).toBe(true);
  });
});
