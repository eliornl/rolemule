import { test, expect } from '@playwright/test';
import { setupAuth } from '../utils/api-mocks';

/**
 * Regression guard (five-scan sweep): dashboard filter bar and the
 * profile-setup step indicators must not overflow horizontally on
 * mobile widths. Decorative .bg-glow elements extend past the viewport
 * but are body-clipped, so this asserts on scrollWidth, not bounding boxes.
 */
test.describe('Responsive overflow', () => {
  for (const width of [390, 320]) {
    test(`dashboard has no horizontal overflow at ${width}px`, async ({ page }) => {
      await setupAuth(page);
      await page.setViewportSize({ width, height: 844 });
      await page.goto('/dashboard');
      await page.waitForLoadState('domcontentloaded');
      const overflow = await page.evaluate(() => {
        const el = document.scrollingElement;
        return el ? el.scrollWidth - el.clientWidth : 0;
      });
      expect(overflow).toBeLessThanOrEqual(1);
    });

    test(`profile setup has no horizontal overflow at ${width}px`, async ({ page }) => {
      await setupAuth(page);
      await page.setViewportSize({ width, height: 844 });
      await page.goto('/profile/setup?edit=true');
      await page.waitForLoadState('domcontentloaded');
      const overflow = await page.evaluate(() => {
        const el = document.scrollingElement;
        return el ? el.scrollWidth - el.clientWidth : 0;
      });
      expect(overflow).toBeLessThanOrEqual(1);
    });
  }
});
