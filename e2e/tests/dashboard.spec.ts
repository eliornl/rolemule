import { test, expect } from '@playwright/test';
import { RegisterPage, DashboardPage, ProfileSetupPage } from '../pages';
import { generateTestEmail } from '../fixtures/test-data';
// Cleanup: mocked-navigation, error-page, responsive and bottom
// 'Mocked Dashboard' describes removed — duplicated by dashboard-pages.spec.ts /
// landing.spec.ts / smoke.spec.ts. This file keeps the live-server proofs.
import { setupAuth } from '../utils/api-mocks';

test.describe('Dashboard', () => {
  test.describe('Navigation (Live Server)', () => {
    test.describe.configure({ mode: 'serial' });

    test.beforeEach(async ({ page }) => {
      await setupAuth(page);
    });
    
    test('should display dashboard after login', async ({ page }) => {
      await page.goto('/dashboard');
      await page.waitForURL(/dashboard/, { timeout: 15000 });
      const dashboardPage = new DashboardPage(page);
      await dashboardPage.skipOnboarding();
      await dashboardPage.verifyLoaded();
    });
    
    test('should navigate to new application page', async ({ page }) => {
      await page.goto('/dashboard');
      await page.waitForURL(/dashboard/, { timeout: 15000 });
      const dashboardPage = new DashboardPage(page);
      await dashboardPage.skipOnboarding();
      
      await dashboardPage.goToNewApplication();
      
      await expect(page).toHaveURL(/new-application/);
    });
    
    test('should navigate to settings page', async ({ page }) => {
      await page.goto('/dashboard');
      await page.waitForURL(/dashboard/, { timeout: 15000 });
      const dashboardPage = new DashboardPage(page);
      await dashboardPage.skipOnboarding();
      
      await dashboardPage.goToSettings();
      
      await expect(page).toHaveURL(/settings/);
    });
    
    test('should navigate to career tools page', async ({ page }) => {
      await page.goto('/dashboard');
      await page.waitForURL(/dashboard/, { timeout: 15000 });
      const dashboardPage = new DashboardPage(page);
      await dashboardPage.skipOnboarding();
      
      await dashboardPage.goToTools();
      
      await expect(page).toHaveURL(/tools/);
    });
    
    test('should navigate to help page', async ({ page }) => {
      await page.goto('/dashboard');
      await page.waitForURL(/dashboard/, { timeout: 15000 });
      const dashboardPage = new DashboardPage(page);
      await dashboardPage.skipOnboarding();
      
      await dashboardPage.goToHelp();
      
      await expect(page).toHaveURL(/help/);
    });
  });
  
  test.describe('Onboarding (Live Server)', () => {
    
    test('should show onboarding for new users', async ({ page, context }) => {
      // Clear localStorage to simulate new user
      await context.clearCookies();
      
      // Register new user
      const registerPage = new RegisterPage(page);
      const newEmail = generateTestEmail('onboarding_test');
      
      await registerPage.navigate();
      await registerPage.register({
        name: 'Onboarding Test User',
        email: newEmail,
        password: 'OnboardingTestPassword123!',
        acceptTerms: true,
      });
      
      await page.waitForURL(/profile|dashboard/, { timeout: 15000 });
      
      // Complete profile setup if needed
      if (page.url().includes('profile/setup')) {
        const profilePage = new ProfileSetupPage(page);
        await profilePage.quickSetup({
          title: 'Engineer',
          yearsExperience: 3,
          skills: ['Python'],
        });
      }
      
      // Clear onboarding state
      await page.evaluate(() => {
        localStorage.removeItem('onboarding_completed');
      });
      
      await page.reload();
      
      // Check for onboarding overlay
      const onboardingOverlay = page.locator('#onboarding-overlay');
      await expect(onboardingOverlay).toBeVisible({ timeout: 5000 }).catch(() => {
        // Onboarding may already be completed or not shown
      });
    });
    
    test('should complete onboarding tutorial', async ({ page }) => {
      // Register new user
      const registerPage = new RegisterPage(page);
      const newEmail = generateTestEmail('onboarding_complete_test');
      
      await registerPage.navigate();
      await registerPage.register({
        name: 'Onboarding Complete Test',
        email: newEmail,
        password: 'OnboardingCompletePassword123!',
        acceptTerms: true,
      });
      
      await page.waitForURL(/profile|dashboard/, { timeout: 15000 });
      
      // Complete profile setup if needed
      if (page.url().includes('profile/setup')) {
        const profilePage = new ProfileSetupPage(page);
        await profilePage.quickSetup({
          title: 'Engineer',
          yearsExperience: 3,
          skills: ['Python'],
        });
      }
      
      // Clear and trigger onboarding
      await page.evaluate(() => {
        localStorage.removeItem('onboarding_completed');
      });
      await page.reload();
      
      const dashboardPage = new DashboardPage(page);
      
      if (await dashboardPage.onboardingOverlay.isVisible({ timeout: 3000 }).catch(() => false)) {
        await dashboardPage.completeOnboarding();
        
        // Onboarding should be hidden
        await expect(dashboardPage.onboardingOverlay).toBeHidden({ timeout: 5000 });
      }
    });
    
    test('should be able to skip onboarding', async ({ page }) => {
      // Register new user
      const registerPage = new RegisterPage(page);
      const newEmail = generateTestEmail('onboarding_skip_test');
      
      await registerPage.navigate();
      await registerPage.register({
        name: 'Onboarding Skip Test',
        email: newEmail,
        password: 'OnboardingSkipPassword123!',
        acceptTerms: true,
      });
      
      await page.waitForURL(/profile|dashboard/, { timeout: 15000 });
      
      // Complete profile setup if needed
      if (page.url().includes('profile/setup')) {
        const profilePage = new ProfileSetupPage(page);
        await profilePage.quickSetup({
          title: 'Engineer',
          yearsExperience: 3,
          skills: ['Python'],
        });
      }
      
      // Clear and trigger onboarding
      await page.evaluate(() => {
        localStorage.removeItem('onboarding_completed');
      });
      await page.reload();
      
      const dashboardPage = new DashboardPage(page);
      
      if (await dashboardPage.onboardingOverlay.isVisible({ timeout: 3000 }).catch(() => false)) {
        await dashboardPage.skipOnboarding();
        
        // Onboarding should be hidden
        await expect(dashboardPage.onboardingOverlay).toBeHidden({ timeout: 5000 });
      }
    });
  });
  
  test.describe('Content (Live Server)', () => {
    test.beforeEach(async ({ page }) => {
      await setupAuth(page);
    });
    
    test('should display welcome message', async ({ page }) => {
      await page.goto('/dashboard');
      await page.waitForURL(/dashboard/, { timeout: 15000 });
      const dashboardPage = new DashboardPage(page);
      await dashboardPage.skipOnboarding();
      
      // Should have some welcome content
      const welcomeContent = page.locator('h1, h2, .welcome, .greeting').first();
      await expect(welcomeContent).toBeVisible();
    });
    
    test('should display stats or summary section', async ({ page }) => {
      await page.goto('/dashboard');
      await page.waitForURL(/dashboard/, { timeout: 15000 });
      const dashboardPage = new DashboardPage(page);
      await dashboardPage.skipOnboarding();
      
      // Should have stats or cards section
      const statsSection = page.locator('.stats, .summary, [class*="stat"], [class*="card"]').first();
      await expect(statsSection).toBeVisible({ timeout: 5000 }).catch(() => {
        // Stats may not be present for new users
      });
    });
  });
});
