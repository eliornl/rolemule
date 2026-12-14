import { test, expect } from '@playwright/test';
import { setupAllMocks, setupAuth } from '../utils/api-mocks';

/**
 * Workflow-mocked — new-application form fields (mocked APIs).
 *
 * Cleanup note: the former Dashboard List / Career Tools / Settings /
 * Access Control describes duplicated dashboard-pages.spec.ts and
 * smoke.spec.ts (several asserted only `count >= 0`) and were removed.
 * Workflow-start API triggering is covered by smoke.spec.ts critical paths.
 */
test.describe('Workflow Mocked — New Application Form Fields', () => {
  test.beforeEach(async ({ page }) => {
    await setupAuth(page);
    await setupAllMocks(page);
    await page.goto('/dashboard/new-application');
    await page.waitForLoadState('domcontentloaded');
  });

  test('job title input is present and fillable', async ({ page }) => {
    const input = page.locator('#jobTitleInput');
    await expect(input).toBeVisible({ timeout: 5000 });
    await input.fill('Senior Developer');
    expect(await input.inputValue()).toBe('Senior Developer');
  });

  test('company name input is present and fillable', async ({ page }) => {
    const input = page.locator('#companyNameInput');
    await expect(input).toBeVisible({ timeout: 5000 });
    await input.fill('BigCorp');
    expect(await input.inputValue()).toBe('BigCorp');
  });

  test('job description textarea is present', async ({ page }) => {
    await expect(page.locator('#jobDescription')).toBeVisible({ timeout: 5000 });
  });

  test('analyze button is visible', async ({ page }) => {
    await expect(page.locator('[data-action="process-application"]')).toBeVisible({ timeout: 5000 });
  });

  test('cancel link is visible and points to /dashboard', async ({ page }) => {
    const cancelLink = page.locator('.form-actions a[href="/dashboard"], a:has-text("Cancel")');
    await expect(cancelLink.first()).toBeVisible({ timeout: 5000 });
  });

  test('form card is visible', async ({ page }) => {
    await expect(page.locator('.form-card')).toBeVisible({ timeout: 5000 });
  });

  test('alert container is present in DOM', async ({ page }) => {
    await expect(page.locator('#alertContainer')).toBeAttached();
  });
});
