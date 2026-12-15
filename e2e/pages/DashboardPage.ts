import { Page, Locator, expect } from '@playwright/test';
import { BasePage } from './BasePage';

/**
 * Dashboard page object
 */
export class DashboardPage extends BasePage {
  readonly url = '/dashboard';
  
  // Navigation
  readonly navbar: Locator;
  readonly helpLink: Locator;
  readonly settingsLink: Locator;
  readonly logoutButton: Locator;
  readonly newApplicationButton: Locator;
  readonly toolsLink: Locator;
  
  // Dashboard content
  readonly welcomeMessage: Locator;
  readonly statsCards: Locator;
  readonly recentApplications: Locator;
  readonly applicationCard: Locator;
  
  // Onboarding
  readonly onboardingOverlay: Locator;
  readonly onboardingSkipButton: Locator;
  readonly onboardingNextButton: Locator;
  
  constructor(page: Page) {
    super(page);
    
    // Navigation
    this.navbar = page.locator('nav.navbar').first();
    this.helpLink = page.locator('a[href*="help"], a:has-text("Help")');
    this.settingsLink = page.locator('a[href*="settings"], a:has-text("Settings")');
    this.logoutButton = page.locator('[data-action="logout"]');
    this.newApplicationButton = page.locator('a[href*="new-application"], button:has-text("New Application"), a:has-text("New Application"), a:has-text("Analyze Job")');
    this.toolsLink = page.locator('a[href*="tools"], a:has-text("Tools"), a:has-text("Career Tools")');
    
    // Content
    this.welcomeMessage = page.locator('.welcome-message, h1, .greeting');
    this.statsCards = page.locator('.stats-card, .stat-card, [class*="stat"]');
    this.recentApplications = page.locator('.recent-applications, .applications-list, [class*="application"]');
    this.applicationCard = page.locator('.application-card, .workflow-card, [class*="card"]');
    
    // Onboarding
    this.onboardingOverlay = page.locator('#onboarding-overlay');
    this.onboardingSkipButton = page.locator('.onboarding-btn-skip, button:has-text("Skip")');
    this.onboardingNextButton = page.locator('.onboarding-btn-next, button:has-text("Next")');
  }
  
  /**
   * Navigate to dashboard
   */
  async navigate() {
    await this.goto(this.url);
    await this.waitForPageLoad();
  }
  
  /**
   * Skip onboarding tutorial if present
   */
  async skipOnboarding() {
    try {
      if (await this.onboardingOverlay.isVisible({ timeout: 3000 })) {
        await this.onboardingSkipButton.click();
        await this.onboardingOverlay.waitFor({ state: 'hidden', timeout: 3000 });
      }
    } catch {
      // Onboarding not present
    }
  }
  
  /**
   * Complete onboarding tutorial
   */
  async completeOnboarding() {
    try {
      if (await this.onboardingOverlay.isVisible({ timeout: 3000 })) {
        // Click through all steps
        for (let i = 0; i < 6; i++) {
          await this.onboardingNextButton.click();
        }
        await this.onboardingOverlay.waitFor({ state: 'hidden', timeout: 3000 });
      }
    } catch {
      // Onboarding not present or already completed
    }
  }
  
  /**
   * Go to new application page
   */
  async goToNewApplication() {
    await this.newApplicationButton.click();
    await this.waitForURL(/new-application/);
  }
  
  /**
   * Resolve a visible match for a nav locator, opening the mobile
   * hamburger menu first when the link lives inside the collapsed
   * navbar (mobile viewports hide it until the toggler is clicked).
   */
  async visibleNavLink(locator: Locator): Promise<Locator> {
    const visible = locator.filter({ visible: true }).first();
    if (await visible.isVisible().catch(() => false)) return visible;
    const toggler = this.page.locator('.navbar-toggler');
    if (await toggler.isVisible().catch(() => false)) {
      await toggler.click();
    }
    return locator.filter({ visible: true }).first();
  }

  /**
   * Go to settings page
   */
  async goToSettings() {
    await (await this.visibleNavLink(this.settingsLink)).click();
    await this.waitForURL(/settings/);
  }
  
  /**
   * Go to help page
   */
  async goToHelp() {
    await (await this.visibleNavLink(this.helpLink)).click();
    await this.waitForURL(/help/);
  }
  
  /**
   * Go to career tools page
   */
  async goToTools() {
    await (await this.visibleNavLink(this.toolsLink)).click();
    await this.waitForURL(/tools/);
  }
  
  /**
   * Go to dashboard (application list — history page was consolidated here)
   */
  async goToHistory() {
    await this.goto('/dashboard');
    await this.waitForURL(/dashboard/);
  }
  
  /**
   * Logout — wait for navigation and cleared auth storage (avoids flake under parallel load).
   */
  async logout() {
    await this.page.waitForLoadState('domcontentloaded');
    try {
      await this.onboardingOverlay.waitFor({ state: 'hidden', timeout: 5000 });
    } catch {
      // Onboarding not shown
    }
    const btn = this.logoutButton.first();
    await expect(btn).toBeVisible({ timeout: 10000 });
    // The click handler awaits POST /auth/logout before redirecting; under
    // parallel-load DB contention that can exceed a single wait. One retry
    // click (logout is idempotent) covers a missed-delegation or slow call.
    await btn.click();
    try {
      await this.page.waitForURL(/auth\/login/, { timeout: 20000 });
    } catch {
      await btn.click().catch(() => {});
      await this.page.waitForURL(/auth\/login/, { timeout: 20000 });
    }
    await this.page.waitForFunction(
      () => !localStorage.getItem('access_token') && !localStorage.getItem('authToken'),
      { timeout: 10000 },
    );
  }
  
  /**
   * Verify dashboard is fully loaded
   */
  async verifyLoaded() {
    await expect(this.navbar).toBeVisible();
    await expect(this.newApplicationButton).toBeVisible();
  }
}
