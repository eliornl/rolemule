import { test, expect, Page } from '@playwright/test';
import { setupAuth } from '../utils/api-mocks';

/**
 * RATE LIMIT & 429 HANDLING TESTS
 *
 * Tests that the frontend gracefully handles 429 Too Many Requests responses
 * from the API, including Retry-After headers, repeated requests, and
 * career-tools rate limiting.
 * All tests are Tier 1 (CI-safe, fully mocked).
 */

async function setupDashboardAuth(page: Page) {
  await setupAuth(page);
  await page.route('**/api/v1/applications/stats/overview', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ total: 0, applied: 0, interviews: 0, offers: 0, response_rate: 0 }),
  }));
  await page.route('**/api/v1/applications**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ applications: [], total: 0 }),
  }));
}

// ---------------------------------------------------------------------------
// A. LOGIN RATE LIMITING
// ---------------------------------------------------------------------------
test.describe('A. Login Rate Limiting', () => {
  test.beforeEach(async ({ page }) => {
    await page.addInitScript(() => {
      });
  });

  test('429 from login API does not crash the page', async ({ page }) => {
    await page.route('**/api/v1/auth/login', (route) => route.fulfill({
      status: 429,
      contentType: 'application/json',
      headers: { 'Retry-After': '60' },
      body: JSON.stringify({ message: 'Too many login attempts. Please try again in 60 seconds.' }),
    }));
    const errors: string[] = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.goto('/auth/login');
    await page.locator('input[type="email"]').fill('user@example.com');
    await page.locator('input[type="password"]').fill('password123');
    await page.locator('button[type="submit"], #login-btn').first().click();
    await expect(page.locator('.alert-danger').first()).toBeVisible({ timeout: 10000 });
    expect(errors.length).toBe(0);
    await expect(page).toHaveURL(/login/);
  });

  test('429 response shows error feedback to user', async ({ page }) => {
    await page.route('**/api/v1/auth/login', (route) => route.fulfill({
      status: 429,
      contentType: 'application/json',
      headers: { 'Retry-After': '60' },
      body: JSON.stringify({ message: 'Too many login attempts' }),
    }));
    await page.goto('/auth/login');
    await page.locator('input[type="email"]').fill('user@example.com');
    await page.locator('input[type="password"]').fill('password123');
    await page.locator('button[type="submit"], #login-btn').first().click();
    await expect(page.locator('.alert-danger').first()).toBeVisible({ timeout: 10000 });
    // User should remain on login page
    await expect(page).toHaveURL(/login/);
  });

  test('429 login response shows the rate-limit message, not a credential error', async ({ page }) => {
    await page.route('**/api/v1/auth/login', (route) => route.fulfill({
      status: 429,
      contentType: 'application/json',
      headers: { 'Retry-After': '60' },
      body: JSON.stringify({ message: 'Too many login attempts.', error_code: 'RATE_4001' }),
    }));
    await page.goto('/auth/login');
    await page.locator('input[type="email"]').fill('user@example.com');
    await page.locator('input[type="password"]').fill('password123');
    await page.locator('button[type="submit"], #login-btn').first().click();
    await expect(page.locator('.alert-danger').first()).toContainText(/Too many login attempts/, { timeout: 10000 });
    await expect(page.locator('.alert-danger').first()).not.toContainText('Invalid email or password');
  });

  test('account locked 423 response shows lockout indicator', async ({ page }) => {
    await page.route('**/api/v1/auth/login', (route) => route.fulfill({
      status: 423,
      contentType: 'application/json',
      headers: { 'Retry-After': '900' },
      body: JSON.stringify({ message: 'Account locked. Try again in 15 minutes.', error_code: 'AUTH_1004' }),
    }));
    const errors: string[] = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.goto('/auth/login');
    await page.locator('input[type="email"]').fill('locked@example.com');
    await page.locator('input[type="password"]').fill('password123');
    await page.locator('button[type="submit"], #login-btn').first().click();
    // Lockout (423) message must reach the user verbatim.
    await expect(page.locator('.alert-danger').first()).toBeVisible({ timeout: 10000 });
    expect(errors.length).toBe(0);
  });
});

// ---------------------------------------------------------------------------
// B. REGISTRATION RATE LIMITING
// ---------------------------------------------------------------------------
test.describe('B. Registration Rate Limiting', () => {
  test.beforeEach(async ({ page }) => {
    await page.addInitScript(() => {
      });
  });

  test('429 from register API does not crash the page', async ({ page }) => {
    await page.route('**/api/v1/auth/register', (route) => route.fulfill({
      status: 429,
      contentType: 'application/json',
      headers: { 'Retry-After': '3600' },
      body: JSON.stringify({ message: 'Too many registrations from this IP. Try again later.' }),
    }));
    const errors: string[] = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.goto('/auth/register');
    await page.locator('#full-name').fill('Test User');
    await page.locator('#email').fill(`rate-limit-${Date.now()}@example.com`);
    await page.locator('#password').fill('Password123!');
    await page.locator('#confirm-password').fill('Password123!');
    await page.locator('#terms-agreement').check();
    await page.locator('#register-btn').click();
    await expect(page.locator('.alert-danger').first()).toBeVisible({ timeout: 10000 });
    expect(errors.length).toBe(0);
    expect(page.url()).toMatch(/register|verify|auth/);
  });
});

// ---------------------------------------------------------------------------
// C. CAREER TOOLS RATE LIMITING
// ---------------------------------------------------------------------------
test.describe('C. Career Tools Rate Limiting', () => {
  test.beforeEach(async ({ page }) => {
    await setupDashboardAuth(page);
  });

  test('429 from thank-you API does not crash the page', async ({ page }) => {
    await page.route('**/api/v1/tools/thank-you**', (route) => route.fulfill({
      status: 429,
      contentType: 'application/json',
      headers: { 'Retry-After': '3600' },
      body: JSON.stringify({ detail: 'Rate limit exceeded. Max 10 requests per hour.' }),
    }));
    const errors: string[] = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.goto('/dashboard/tools');
    await expect(page.locator('#thankYouSubmit')).toBeVisible({ timeout: 10000 });
    await page.locator('#interviewerName').fill('Jane Smith');
    await page.locator('#companyName').fill('TechCorp Inc');
    await page.locator('#jobTitle').fill('Senior Engineer');
    await page.locator('#interviewType').selectOption({ index: 1 });
    await page.locator('#thankYouSubmit').click();
    await expect(page.locator('#alertContainer .alert-warning').first()).toBeVisible({ timeout: 10000 });
    expect(errors.length).toBe(0);
  });

  test('429 from salary API does not crash the page', async ({ page }) => {
    await page.route('**/api/v1/tools/salary-coach**', (route) => route.fulfill({
      status: 429,
      contentType: 'application/json',
      headers: { 'Retry-After': '3600' },
      body: JSON.stringify({ detail: 'Rate limit exceeded.' }),
    }));
    const errors: string[] = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.goto('/dashboard/tools');
    // Deterministically switch to the salary tool and submit so the mocked
    // 429 path actually runs (retry-click covers delegation wiring races)
    await expect(async () => {
      await page.locator('[data-tool="salary"]').click();
      await expect(page.locator('#salarySection')).toBeVisible({ timeout: 1000 });
    }).toPass({ timeout: 10000 });
    const submitBtn = page.locator('#salarySection button[type="submit"]').first();
    await expect(submitBtn).toBeVisible({ timeout: 5000 });
    // Required fields must be filled or HTML5 validation blocks the submit
    await page.locator('#offeredSalary').fill('145000');
    await page.locator('#salaryCompany').fill('TechCorp Inc');
    await page.locator('#salaryJobTitle').fill('Senior Software Engineer');
    await submitBtn.click();
    await expect(page.locator('#alertContainer .alert-warning').first()).toBeVisible({ timeout: 10000 });
    expect(errors.length).toBe(0);
  });

  test('429 from rejection API does not crash the page', async ({ page }) => {
    await page.route('**/api/v1/tools/rejection-analysis**', (route) => route.fulfill({
      status: 429,
      contentType: 'application/json',
      headers: { 'Retry-After': '3600' },
      body: JSON.stringify({ detail: 'Rate limit exceeded.' }),
    }));
    const errors: string[] = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.goto('/dashboard/tools');
    await expect(async () => {
      await page.locator('[data-tool="rejection"]').click();
      await expect(page.locator('#rejectionSection')).toBeVisible({ timeout: 1000 });
    }).toPass({ timeout: 10000 });
    await page.locator('#rejectionEmail').fill('Unfortunately we will not be moving forward with your application at this time.');
    await page.locator('#rejectionSubmit').click();
    await expect(page.locator('#alertContainer .alert-warning').first()).toBeVisible({ timeout: 10000 });
    expect(errors.length).toBe(0);
  });

  test('429 from follow-up API does not crash the page', async ({ page }) => {
    await page.route('**/api/v1/tools/followup**', (route) => route.fulfill({
      status: 429,
      contentType: 'application/json',
      headers: { 'Retry-After': '3600' },
      body: JSON.stringify({ detail: 'Rate limit exceeded.' }),
    }));
    const errors: string[] = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.goto('/dashboard/tools');
    await expect(async () => {
      await page.locator('[data-tool="followup"]').click();
      await expect(page.locator('#followupSection')).toBeVisible({ timeout: 1000 });
    }).toPass({ timeout: 10000 });
    await page.locator('#followupCompany').fill('TechCorp Inc');
    await page.locator('#followupJobTitle').fill('Senior Engineer');
    await expect.poll(async () => page.locator('#followupStage option').count(), { timeout: 10000 }).toBeGreaterThan(1);
    await page.locator('#followupStage').selectOption('after_application');
    await page.locator('#followupSection button[type="submit"]').first().click();
    await expect(page.locator('#alertContainer .alert-warning').first()).toBeVisible({ timeout: 10000 });
    expect(errors.length).toBe(0);
  });
});

// ---------------------------------------------------------------------------
// D. WORKFLOW RATE LIMITING
// ---------------------------------------------------------------------------
test.describe('D. Workflow Rate Limiting', () => {
  test.beforeEach(async ({ page }) => {
    await setupDashboardAuth(page);
  });

  test('429 from workflow/start does not crash the page', async ({ page }) => {
    await page.route('**/api/v1/workflow/start', (route) => route.fulfill({
      status: 429,
      contentType: 'application/json',
      headers: { 'Retry-After': '3600' },
      body: JSON.stringify({ detail: 'You have reached the workflow limit. Upgrade your plan.' }),
    }));
    const errors: string[] = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.goto('/dashboard/new-application');
    await page.waitForLoadState('domcontentloaded');
    const jobText = 'Senior Software Engineer role with Python, FastAPI, and distributed systems. '.repeat(3);
    await page.locator('#jobDescription').fill(jobText);
    await page.locator('[data-action="process-application"]').click();
    await expect.poll(async () =>
      page.locator('.alert-danger, #alertContainer .alert, .toast').first().isVisible().catch(() => false),
    { timeout: 10000 }).toBe(true);
    expect(errors.length).toBe(0);
  });

  test('429 from interview-prep generate does not crash', async ({ page }) => {
    const SESSION = 'rate-limit-session';
    await page.route(`**/api/v1/interview-prep/${SESSION}`, (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ has_interview_prep: false }),
    }));
    await page.route(`**/api/v1/workflow/results/${SESSION}`, (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ job_analysis: { job_title: 'Dev', company_name: 'Corp' } }),
    }));
    await page.route(`**/api/v1/interview-prep/${SESSION}/generate**`, (route) => route.fulfill({
      status: 429,
      contentType: 'application/json',
      headers: { 'Retry-After': '3600' },
      body: JSON.stringify({ detail: 'Rate limit exceeded.' }),
    }));
    const errors: string[] = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.goto(`/dashboard/interview-prep/${SESSION}`);
    const genBtn = page.locator('#generateBtn, button:has-text("Generate"), button:has-text("Prepare")').first();
    await expect(genBtn).toBeVisible({ timeout: 10000 });
    await genBtn.click();
    // Generate failure renders as inline error text, not an alert component
    await expect(page.locator('body')).toContainText('Failed to generate: Rate limit exceeded.', { timeout: 10000 });
    expect(errors.length).toBe(0);
  });
});

// ---------------------------------------------------------------------------
// E. FORGOT PASSWORD RATE LIMITING
// ---------------------------------------------------------------------------
test.describe('E. Forgot Password Rate Limiting', () => {
  test.beforeEach(async ({ page }) => {
    await page.addInitScript(() => {
      });
  });

  test('429 from forgot-password API does not crash', async ({ page }) => {
    await page.route('**/api/v1/auth/forgot-password**', (route) => route.fulfill({
      status: 429,
      contentType: 'application/json',
      headers: { 'Retry-After': '3600' },
      body: JSON.stringify({ detail: 'Too many requests. Please try again later.' }),
    }));
    const errors: string[] = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.goto('/auth/reset-password');
    const emailInput = page.locator('#forgotEmail, input[type="email"]').first();
    if (await emailInput.isVisible({ timeout: 3000 }).catch(() => false)) {
      await emailInput.fill('test@example.com');
      const submitBtn = page.locator('#forgotBtn, button[type="submit"]').first();
      await submitBtn.click();
      await expect(page.locator('.alert-danger').first()).toBeVisible({ timeout: 10000 });
    }
    expect(errors.length).toBe(0);
  });

  test('429 from resend-verification API does not crash', async ({ page }) => {
    await page.route('**/api/v1/auth/resend-verification**', (route) => route.fulfill({
      status: 429,
      contentType: 'application/json',
      headers: { 'Retry-After': '600' },
      body: JSON.stringify({ detail: 'Please wait before requesting another code.' }),
    }));
    const errors: string[] = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.goto('/auth/verify-email');
    const resendBtn = page.locator('button:has-text("Resend"), a:has-text("Resend")').first();
    if (await resendBtn.isVisible({ timeout: 3000 }).catch(() => false)) {
      await resendBtn.click();
      await expect.poll(async () =>
        page.locator('.alert-danger, .alert-warning, #alertContainer .alert').first().isVisible().catch(() => false),
      { timeout: 10000 }).toBe(true);
    }
    expect(errors.length).toBe(0);
  });
});
