import { test, expect, Page } from '@playwright/test';
import { buildMockGetProfileResponse, getE2EAuthToken } from '../utils/api-mocks';

/**
 * ONBOARDING TOUR TESTS  (/dashboard → auto-triggered)
 *
 * The onboarding system (onboarding.js) shows a multi-step modal for
 * first-time users. Key implementation facts:
 *   - Key: localStorage 'onboarding_completed'
 *   - Version: '2.0'
 *   - Overlay ID: #onboarding-overlay
 *   - Steps: welcome, extension, (api-key — conditional), analyze, tools, done
 *   - Buttons: [data-action="onboarding-skip|prev|next"]
 *   - Progress dots: .progress-dot
 *   - window.Onboarding exposed globally
 */

const ONBOARDING_KEY = 'onboarding_completed';

/** Inject auth + cookie consent WITHOUT onboarding_completed so the tour auto-shows */
async function setupNewUser(page: Page) {
  const token = getE2EAuthToken();
  await page.addInitScript((t: string) => {
    localStorage.setItem('access_token', t);
    localStorage.setItem('authToken', t);
    // Explicitly NOT setting onboarding_completed
  }, token);
}

/** Inject auth + cookie consent WITH onboarding_completed so the tour is suppressed */
async function setupReturningUser(page: Page) {
  const token = getE2EAuthToken();
  // Playwright >=1.62 addInitScript accepts a single arg — pass an object.
  await page.addInitScript((args: { token: string; key: string }) => {
    localStorage.setItem('access_token', args.token);
    localStorage.setItem('authToken', args.token);
    localStorage.setItem(args.key, JSON.stringify({ version: '2.0', completedAt: new Date().toISOString() }));
  }, { token, key: ONBOARDING_KEY });
}

/** Mock profile and API-key endpoints */
async function mockDashboardApis(page: Page) {
  await page.route('**/api/v1/profile**', async (route) => {
    if (route.request().method() !== 'GET') {
      await route.continue();
      return;
    }
    const u = new URL(route.request().url());
    const path = u.pathname.replace(/\/$/, '') || '/';
    if (path !== '/api/v1/profile') {
      await route.continue();
      return;
    }
    await route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify(buildMockGetProfileResponse()),
    });
  });
  await page.route('**/api/v1/applications/stats/overview', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ total: 0, applied: 0, interviews: 0, offers: 0, response_rate: 0 }),
  }));
  await page.route('**/api/v1/applications**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ applications: [], total: 0 }),
  }));
  await page.route('**/api/v1/profile/api-key/status', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ has_user_key: false }),
  }));
}

async function waitForOverlay(page: Page, timeout = 5000) {
  await page.locator('#onboarding-overlay').waitFor({ state: 'visible', timeout });
}

// ---------------------------------------------------------------------------
// A. AUTO-SHOW BEHAVIOUR
// ---------------------------------------------------------------------------
test.describe('A. Auto-Show Behaviour', () => {
  test('overlay appears for new user on dashboard load', async ({ page }) => {
    await setupNewUser(page);
    await mockDashboardApis(page);
    await page.goto('/dashboard');
    await waitForOverlay(page);
    await expect(page.locator('#onboarding-overlay')).toBeVisible();
  });

  test('overlay does NOT appear for returning user', async ({ page }) => {
    await mockDashboardApis(page);
    await page.goto('/auth/login');
    await page.waitForLoadState('domcontentloaded');
    const token = getE2EAuthToken();
    await page.evaluate(({ token, key }: { token: string; key: string }) => {
      localStorage.setItem('access_token', token);
      localStorage.setItem('authToken', token);
      localStorage.setItem(key, JSON.stringify({ version: '2.0', completedAt: new Date().toISOString() }));
    }, { token, key: ONBOARDING_KEY });
    await page.goto('/dashboard');
    await page.waitForLoadState('domcontentloaded');
    await expect.poll(async () =>
      page.evaluate((key: string) => !!localStorage.getItem(key), ONBOARDING_KEY),
    { timeout: 10000 }).toBe(true);
    await expect(page.locator('#onboarding-overlay')).toHaveCount(0);
  });

  test('overlay does NOT appear on non-dashboard pages', async ({ page }) => {
    await setupNewUser(page);
    await page.goto('/');
    await page.waitForLoadState('networkidle').catch(() => {});
    const overlay = page.locator('#onboarding-overlay');
    const visible = await overlay.isVisible().catch(() => false);
    expect(visible).toBe(false);
  });

  test('overlay is visible with class "visible" after animation', async ({ page }) => {
    await setupNewUser(page);
    await mockDashboardApis(page);
    await page.goto('/dashboard');
    await waitForOverlay(page);
    const hasVisible = await page.locator('#onboarding-overlay').evaluate((el: Element) =>
      el.classList.contains('visible')
    );
    expect(hasVisible).toBe(true);
  });
});

// ---------------------------------------------------------------------------
// B. OVERLAY STRUCTURE
// ---------------------------------------------------------------------------
test.describe('B. Overlay Structure', () => {
  test.beforeEach(async ({ page }) => {
    await setupNewUser(page);
    await mockDashboardApis(page);
    await page.goto('/dashboard');
    await waitForOverlay(page);
  });

  test('modal element #onboarding-modal is present inside overlay', async ({ page }) => {
    await expect(page.locator('#onboarding-modal')).toBeVisible();
  });

  test('image element #onboarding-image is present', async ({ page }) => {
    await expect(page.locator('#onboarding-image')).toBeVisible();
  });

  test('title element #onboarding-title is present', async ({ page }) => {
    await expect(page.locator('#onboarding-title')).toBeVisible();
  });

  test('body element #onboarding-body is present', async ({ page }) => {
    await expect(page.locator('#onboarding-body')).toBeVisible();
  });

  test('progress element #onboarding-progress is present', async ({ page }) => {
    await expect(page.locator('#onboarding-progress')).toBeVisible();
  });

  test('Next button is present', async ({ page }) => {
    await expect(page.locator('[data-action="onboarding-next"]')).toBeVisible();
  });

  test('Skip Tour button is present', async ({ page }) => {
    await expect(page.locator('[data-action="onboarding-skip"]')).toBeVisible();
  });

  test('Back button is present', async ({ page }) => {
    await expect(page.locator('#onboarding-prev')).toBeAttached();
  });
});

// ---------------------------------------------------------------------------
// C. FIRST STEP CONTENT (welcome)
// ---------------------------------------------------------------------------
test.describe('C. First Step — Welcome', () => {
  test.beforeEach(async ({ page }) => {
    await setupNewUser(page);
    await mockDashboardApis(page);
    await page.goto('/dashboard');
    await waitForOverlay(page);
  });

  test('welcome title contains "Welcome"', async ({ page }) => {
    const title = await page.locator('#onboarding-title').textContent();
    expect(title).toMatch(/welcome/i);
  });

  test('welcome image emoji is set', async ({ page }) => {
    const img = await page.locator('#onboarding-image').textContent();
    expect(img?.trim().length).toBeGreaterThan(0);
  });

  test('welcome body has descriptive text', async ({ page }) => {
    const body = await page.locator('#onboarding-body').textContent();
    expect(body!.trim().length).toBeGreaterThan(20);
  });

  test('Back button is hidden on first step', async ({ page }) => {
    const prevBtn = page.locator('#onboarding-prev');
    const visibility = await prevBtn.evaluate((el: HTMLElement) => el.style.visibility);
    expect(visibility).toBe('hidden');
  });

  test('Next button text contains "Next"', async ({ page }) => {
    const nextText = await page.locator('[data-action="onboarding-next"]').textContent();
    expect(nextText).toMatch(/next/i);
  });

  test('progress dots are rendered', async ({ page }) => {
    const dots = page.locator('#onboarding-progress .progress-dot');
    const count = await dots.count();
    expect(count).toBeGreaterThanOrEqual(4);
  });

  test('first progress dot is active', async ({ page }) => {
    const activeDot = page.locator('#onboarding-progress .progress-dot.active');
    await expect(activeDot.first()).toBeVisible();
  });
});

// ---------------------------------------------------------------------------
// D. NAVIGATION — NEXT BUTTON
// ---------------------------------------------------------------------------
test.describe('D. Navigation — Next', () => {
  test.beforeEach(async ({ page }) => {
    await setupNewUser(page);
    await mockDashboardApis(page);
    await page.goto('/dashboard');
    await waitForOverlay(page);
  });

  test('clicking Next advances to step 2', async ({ page }) => {
    const titleBefore = await page.locator('#onboarding-title').textContent();
    await page.locator('[data-action="onboarding-next"]').click();
    await expect.poll(() => page.locator('#onboarding-title').textContent(), { timeout: 5000 }).not.toBe(titleBefore);
  });

  test('Back button becomes visible after advancing', async ({ page }) => {
    await page.locator('[data-action="onboarding-next"]').click();
    await expect.poll(async () =>
      page.locator('#onboarding-prev').evaluate((el: HTMLElement) => el.style.visibility),
    { timeout: 5000 }).toBe('visible');
  });

  test('progress dot advances on step 2', async ({ page }) => {
    await page.locator('[data-action="onboarding-next"]').click();
    await expect.poll(async () => page.locator('#onboarding-progress .progress-dot.completed').count(),
    { timeout: 5000 }).toBeGreaterThanOrEqual(1);
  });

  test('clicking Next twice shows step 3 content', async ({ page }) => {
    const title0 = await page.locator('#onboarding-title').textContent();
    await page.locator('[data-action="onboarding-next"]').click();
    await expect.poll(() => page.locator('#onboarding-title').textContent(), { timeout: 5000 }).not.toBe(title0);
    const title1 = await page.locator('#onboarding-title').textContent();
    await page.locator('[data-action="onboarding-next"]').click();
    await expect.poll(() => page.locator('#onboarding-title').textContent(), { timeout: 5000 }).not.toBe(title1);
  });
});

// ---------------------------------------------------------------------------
// E. NAVIGATION — BACK BUTTON
// ---------------------------------------------------------------------------
test.describe('E. Navigation — Back', () => {
  test.beforeEach(async ({ page }) => {
    await setupNewUser(page);
    await mockDashboardApis(page);
    await page.goto('/dashboard');
    await waitForOverlay(page);
  });

  test('clicking Next then Back returns to step 1', async ({ page }) => {
    const titleBefore = await page.locator('#onboarding-title').textContent();
    await page.locator('[data-action="onboarding-next"]').click();
    await expect.poll(() => page.locator('#onboarding-title').textContent(), { timeout: 5000 }).not.toBe(titleBefore);
    await page.locator('[data-action="onboarding-prev"]').click();
    await expect.poll(() => page.locator('#onboarding-title').textContent(), { timeout: 5000 }).toBe(titleBefore);
  });

  test('Back button is hidden again on step 1 after going back', async ({ page }) => {
    await page.locator('[data-action="onboarding-next"]').click();
    await page.locator('[data-action="onboarding-prev"]').click();
    await expect.poll(async () =>
      page.locator('#onboarding-prev').evaluate((el: HTMLElement) => el.style.visibility),
    { timeout: 5000 }).toBe('hidden');
  });
});

// ---------------------------------------------------------------------------
// F. SKIP BEHAVIOUR
// ---------------------------------------------------------------------------
test.describe('F. Skip Behaviour', () => {
  test('clicking Skip hides the overlay', async ({ page }) => {
    await setupNewUser(page);
    await mockDashboardApis(page);
    await page.goto('/dashboard');
    await waitForOverlay(page);
    await page.locator('[data-action="onboarding-skip"]').click();
    const overlay = page.locator('#onboarding-overlay');
    await expect(overlay).toBeHidden({ timeout: 3000 });
  });

  test('skipping saves onboarding_completed to localStorage', async ({ page }) => {
    await setupNewUser(page);
    await mockDashboardApis(page);
    await page.goto('/dashboard');
    await waitForOverlay(page);
    await page.locator('[data-action="onboarding-skip"]').click();
    await expect.poll(async () =>
      page.evaluate((key: string) => localStorage.getItem(key), ONBOARDING_KEY),
    { timeout: 10000 }).not.toBeNull();
  });

  test('stored skip value has version field', async ({ page }) => {
    await setupNewUser(page);
    await mockDashboardApis(page);
    await page.goto('/dashboard');
    await waitForOverlay(page);
    await page.locator('[data-action="onboarding-skip"]').click();
    await expect.poll(async () =>
      page.evaluate((key: string) => {
        const raw = localStorage.getItem(key);
        return raw ? (JSON.parse(raw) as { version?: string }).version ?? null : null;
      }, ONBOARDING_KEY),
    { timeout: 10000 }).toBeTruthy();
    const stored = await page.evaluate((key: string) => {
      const raw = localStorage.getItem(key);
      return raw ? JSON.parse(raw) : null;
    }, ONBOARDING_KEY);
    expect(stored).toHaveProperty('version');
  });

  test('after skip, page remains on dashboard', async ({ page }) => {
    await setupNewUser(page);
    await mockDashboardApis(page);
    await page.goto('/dashboard');
    await waitForOverlay(page);
    await page.locator('[data-action="onboarding-skip"]').click();
    await expect(page).toHaveURL(/dashboard/);
  });
});

// ---------------------------------------------------------------------------
// G. COMPLETE FLOW (navigate to last step and finish)
// ---------------------------------------------------------------------------
test.describe('G. Complete Flow', () => {
  test('last step Next button shows "Get Started"', async ({ page }) => {
    await setupNewUser(page);
    await mockDashboardApis(page);
    await page.route('**/api/v1/profile/api-key/status', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ has_user_key: true }),
    }));
    await page.goto('/dashboard');
    await waitForOverlay(page);

    // Click through all steps until we reach the last
    for (let i = 0; i < 10; i++) {
      const nextText = await page.locator('[data-action="onboarding-next"]').textContent();
      if (nextText?.includes('Get Started')) break;
      await page.locator('[data-action="onboarding-next"]').click();
    }

    const finalText = await page.locator('[data-action="onboarding-next"]').textContent();
    expect(finalText).toMatch(/get started/i);
  });

  test('completing tour hides overlay', async ({ page }) => {
    await setupNewUser(page);
    await mockDashboardApis(page);
    await page.goto('/dashboard');
    await waitForOverlay(page);

    // Navigate to last step
    for (let i = 0; i < 10; i++) {
      const nextText = await page.locator('[data-action="onboarding-next"]').textContent();
      if (nextText?.includes('Get Started')) break;
      await page.locator('[data-action="onboarding-next"]').click();
    }

    await page.locator('[data-action="onboarding-next"]').click();
    const overlay = page.locator('#onboarding-overlay');
    await expect(overlay).toBeHidden({ timeout: 3000 });
  });

  test('completing tour saves onboarding_completed with version 2.0', async ({ page }) => {
    await setupNewUser(page);
    await mockDashboardApis(page);
    await page.goto('/dashboard');
    await waitForOverlay(page);

    for (let i = 0; i < 10; i++) {
      const nextText = await page.locator('[data-action="onboarding-next"]').textContent();
      if (nextText?.includes('Get Started')) break;
      await page.locator('[data-action="onboarding-next"]').click();
    }
    await page.locator('[data-action="onboarding-next"]').click();
    await expect.poll(async () =>
      page.evaluate((key: string) => {
        const raw = localStorage.getItem(key);
        return raw ? (JSON.parse(raw) as { version?: string }).version ?? null : null;
      }, ONBOARDING_KEY),
    { timeout: 10000 }).toBe('2.0');

    const stored = await page.evaluate((key: string) => {
      const raw = localStorage.getItem(key);
      return raw ? JSON.parse(raw) : null;
    }, ONBOARDING_KEY);
    expect(stored?.version).toBe('2.0');
  });
});

// ---------------------------------------------------------------------------
// H. WINDOW.ONBOARDING API
// ---------------------------------------------------------------------------
test.describe('H. window.Onboarding API', () => {
  test.beforeEach(async ({ page }) => {
    await setupReturningUser(page);
    await mockDashboardApis(page);
    await page.goto('/dashboard');
    await page.waitForLoadState('domcontentloaded');
    await page.waitForFunction(() => typeof (window as any).Onboarding !== 'undefined', undefined, { timeout: 10000 });
  });

  test('window.Onboarding is exposed globally', async ({ page }) => {
    const exists = await page.evaluate(() => typeof (window as any).Onboarding !== 'undefined');
    expect(exists).toBe(true);
  });

  test('window.Onboarding.start() shows the overlay', async ({ page }) => {
    await page.evaluate(async () => {
      document.querySelectorAll('#onboarding-overlay').forEach((el) => el.remove());
      await (window as any).Onboarding.checkServerApiKey();
      (window as any).Onboarding.start();
    });
    await expect(page.locator('#onboarding-overlay').first()).toBeVisible({ timeout: 3000 });
  });

  test('window.Onboarding.skip() hides overlay after start', async ({ page }) => {
    await page.evaluate(async () => {
      document.querySelectorAll('#onboarding-overlay').forEach((el) => el.remove());
      await (window as any).Onboarding.checkServerApiKey();
      (window as any).Onboarding.start();
    });
    await expect(page.locator('#onboarding-overlay').first()).toBeVisible({ timeout: 3000 });
    await page.evaluate(() => (window as any).Onboarding.skip());
    await expect(page.locator('#onboarding-overlay')).toHaveCount(0, { timeout: 10000 });
  });

  test('window.Onboarding.next() advances step', async ({ page }) => {
    await page.evaluate(async () => {
      document.querySelectorAll('#onboarding-overlay').forEach((el) => el.remove());
      await (window as any).Onboarding.checkServerApiKey();
      (window as any).Onboarding.start();
    });
    await expect.poll(async () => page.evaluate(() => (window as any).Onboarding.currentStep), { timeout: 10000 }).toBeGreaterThanOrEqual(0);
    const stepBefore = await page.evaluate(() => (window as any).Onboarding.currentStep);
    await page.evaluate(() => (window as any).Onboarding.next());
    await expect.poll(async () => page.evaluate(() => (window as any).Onboarding.currentStep), { timeout: 10000 }).toBeGreaterThan(stepBefore);
    const stepAfter = await page.evaluate(() => (window as any).Onboarding.currentStep);
    const overlayVisible = await page.locator('#onboarding-overlay').first().isVisible().catch(() => false);
    expect(stepAfter > stepBefore || !overlayVisible).toBe(true);
  });

  test('window.Onboarding.prev() goes back', async ({ page }) => {
    await page.evaluate(async () => {
      document.querySelectorAll('#onboarding-overlay').forEach((el) => el.remove());
      await (window as any).Onboarding.checkServerApiKey();
      (window as any).Onboarding.start();
    });
    await expect.poll(async () => page.evaluate(() => (window as any).Onboarding.currentStep), { timeout: 10000 }).toBeGreaterThanOrEqual(0);
    const stepStart = await page.evaluate(() => (window as any).Onboarding.currentStep);
    await page.evaluate(() => (window as any).Onboarding.next());
    await expect.poll(async () => page.evaluate(() => (window as any).Onboarding.currentStep), { timeout: 10000 }).toBeGreaterThan(stepStart);
    const activeMid = await page.locator('.progress-dot.active').count();
    await page.evaluate(() => (window as any).Onboarding.prev());
    await expect.poll(async () => page.evaluate(() => (window as any).Onboarding.currentStep), { timeout: 10000 }).toBeLessThanOrEqual(stepStart);
    const activeBack = await page.locator('.progress-dot.active').count();
    expect(activeBack).toBeLessThanOrEqual(activeMid);
  });

  test('window.Onboarding.reset() clears localStorage key', async ({ page }) => {
    await page.route('**/api/v1/profile/api-key/status', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ has_user_key: false }),
    }));
    await page.evaluate(async () => {
      document.querySelectorAll('#onboarding-overlay').forEach((el) => el.remove());
      localStorage.setItem('onboarding_completed', JSON.stringify({ version: '2.0', completedAt: new Date().toISOString() }));
      await (window as any).Onboarding.reset();
    });
    await expect(page.locator('#onboarding-overlay').first()).toBeVisible({ timeout: 10000 });
    const stored = await page.evaluate((key: string) => localStorage.getItem(key), ONBOARDING_KEY);
    expect(stored).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// I. API KEY STEP CONDITIONAL
// ---------------------------------------------------------------------------
test.describe('I. API Key Step — Conditional', () => {
  test('api-key step appears when server has no key', async ({ page }) => {
    await setupNewUser(page);
    await mockDashboardApis(page);
    await page.route('**/api/v1/profile/api-key/status', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ has_user_key: false }),
    }));
    await page.goto('/dashboard');
    await waitForOverlay(page);

    // Click through until we see the api-key step or not
    const titles: string[] = [];
    for (let i = 0; i < 6; i++) {
      const t = await page.locator('#onboarding-title').textContent();
      titles.push(t || '');
      const nextText = await page.locator('[data-action="onboarding-next"]').textContent();
      if (nextText?.includes('Get Started')) break;
      await page.locator('[data-action="onboarding-next"]').click();
    }
    expect(titles.some(t => /api key|ai provider/i.test(t))).toBe(true);
  });

  test('api-key step is skipped when server has key', async ({ page }) => {
    await setupNewUser(page);
    await mockDashboardApis(page);
    await page.route('**/api/v1/profile/api-key/status', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ has_user_key: true }),
    }));
    await page.goto('/dashboard');
    await waitForOverlay(page);

    const titles: string[] = [];
    for (let i = 0; i < 6; i++) {
      const t = await page.locator('#onboarding-title').textContent();
      titles.push(t || '');
      const nextText = await page.locator('[data-action="onboarding-next"]').textContent();
      if (nextText?.includes('Get Started')) break;
      await page.locator('[data-action="onboarding-next"]').click();
    }
    expect(titles.some(t => /api key|ai provider/i.test(t))).toBe(false);
  });
});

// ---------------------------------------------------------------------------
// J. ACCESSIBILITY
// ---------------------------------------------------------------------------
test.describe('J. Accessibility', () => {
  test.beforeEach(async ({ page }) => {
    await setupNewUser(page);
    await mockDashboardApis(page);
    await page.goto('/dashboard');
    await waitForOverlay(page);
  });

  test('Next button is keyboard focusable', async ({ page }) => {
    const nextBtn = page.locator('[data-action="onboarding-next"]');
    await nextBtn.focus();
    const focused = await page.evaluate(() => document.activeElement?.getAttribute('data-action'));
    expect(focused).toBe('onboarding-next');
  });

  test('Skip button is keyboard focusable', async ({ page }) => {
    const skipBtn = page.locator('[data-action="onboarding-skip"]');
    await skipBtn.focus();
    const focused = await page.evaluate(() => document.activeElement?.getAttribute('data-action'));
    expect(focused).toBe('onboarding-skip');
  });

  test('modal is inside the overlay', async ({ page }) => {
    const modalParent = await page.locator('#onboarding-modal').evaluate(
      (el: Element) => el.closest('#onboarding-overlay') !== null
    );
    expect(modalParent).toBe(true);
  });
});
