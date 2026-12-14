import { Page, Locator, expect } from '@playwright/test';

/**
 * Base page class with common functionality for all pages.
 */
export class BasePage {
  readonly page: Page;
  
  // Common elements
  readonly notification: Locator;
  readonly loadingOverlay: Locator;
  
  constructor(page: Page) {
    this.page = page;
    this.notification = page.locator('.notification, .alert, .toast');
    this.loadingOverlay = page.locator('.loading-overlay, .spinner, [class*="loading"]');
  }
  
  /**
   * Navigate to a URL
   */
  async goto(path: string) {
    await this.page.goto(path);
  }
  
  
  /**
   * Wait for URL to match
   */
  async waitForURL(urlPattern: string | RegExp) {
    await this.page.waitForURL(urlPattern, { timeout: 15000 });
  }
  
  /**
   * Take screenshot with descriptive name
   */
  async screenshot(name: string) {
    await this.page.screenshot({ path: `./test-results/screenshots/${name}.png`, fullPage: true });
  }
  
  /**
   * Check if element is visible
   */
  async isVisible(locator: Locator): Promise<boolean> {
    try {
      return await locator.isVisible({ timeout: 3000 });
    } catch {
      return false;
    }
  }
  
  /**
   * Scroll element into view
   */
  async scrollIntoView(locator: Locator) {
    await locator.scrollIntoViewIfNeeded();
  }

  async waitForPageLoad() {
    await this.page.waitForLoadState('networkidle');
  }

  async waitForLoading() {
    try {
      await this.loadingOverlay.waitFor({ state: 'hidden', timeout: 30000 });
    } catch {
      // No loading overlay
    }
  }

  async fillField(locator: Locator, value: string) {
    await locator.clear();
    await locator.fill(value);
  }
}
