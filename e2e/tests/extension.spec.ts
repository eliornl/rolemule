import { test, expect, chromium } from '@playwright/test';
import * as path from 'path';
import * as fs from 'fs';
import { mkdtempSync, rmSync } from 'fs';
import { tmpdir } from 'os';

/**
 * Chrome Extension — real browser tests (extension project only).
 *
 * Cleanup note: the former 39 `fs.readFileSync` string-matching tests were
 * removed — they proved the extension files exist, not that anything works,
 * and ran identically under every browser project (6× in a full run).
 * What remains actually loads the extension in Chromium and opens its popup.
 */
test.describe('Chrome Extension', () => {
  const extensionPath = path.join(__dirname, '../../extension');

  test('loads in Chromium and registers a service worker', async () => {
    const userDataDir = mkdtempSync(path.join(tmpdir(), 'pw-ext-'));
    const context = await chromium.launchPersistentContext(userDataDir, {
      channel: 'chromium',
      headless: true,
      args: [
        `--disable-extensions-except=${extensionPath}`,
        `--load-extension=${extensionPath}`,
      ],
    });

    try {
      const serviceWorker = context.serviceWorkers()[0]
        ?? await context.waitForEvent('serviceworker', { timeout: 15000 });
      expect(serviceWorker.url()).toMatch(/^chrome-extension:\/\//);
      expect(serviceWorker.url()).toContain('service-worker');
    } finally {
      await context.close();
      rmSync(userDataDir, { recursive: true, force: true });
    }
  });

  test('popup opens to the unauthenticated login view', async () => {
    const manifest = JSON.parse(fs.readFileSync(path.join(extensionPath, 'manifest.json'), 'utf-8'));
    const popupPath: string = manifest.action.default_popup;
    expect(popupPath).toBeTruthy();

    const userDataDir = mkdtempSync(path.join(tmpdir(), 'pw-ext-'));
    const context = await chromium.launchPersistentContext(userDataDir, {
      channel: 'chromium',
      headless: true,
      args: [
        `--disable-extensions-except=${extensionPath}`,
        `--load-extension=${extensionPath}`,
      ],
    });

    try {
      const serviceWorker = context.serviceWorkers()[0]
        ?? await context.waitForEvent('serviceworker', { timeout: 15000 });
      const extensionId = new URL(serviceWorker.url()).hostname;
      const page = await context.newPage();
      await page.goto(`chrome-extension://${extensionId}/${popupPath}`);
      // Fresh profile → not authenticated → login form is the visible view
      await expect(page.locator('#loginEmail')).toBeVisible({ timeout: 10000 });
      await expect(page.locator('#loginPassword')).toBeVisible();
      await expect(page.locator('#loginSubmitBtn')).toBeVisible();
    } finally {
      await context.close();
      rmSync(userDataDir, { recursive: true, force: true });
    }
  });
});
