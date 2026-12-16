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

  // Live-server journeys: self-register a throwaway account via the API
  // (works against both the config webServer DB and a reused dev server),
  // complete its profile, then drive the popup UI.
  const LIVE_PASSWORD = 'ExtensionPass123!';
  async function registerLiveUser(): Promise<{ email: string; password: string }> {
    const suffix = Math.random().toString(36).slice(2, 10);
    const email = `ext_live_${suffix}@example.com`;
    const base = 'http://localhost:8000/api/v1';
    const reg = await fetch(`${base}/auth/register`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        email,
        password: LIVE_PASSWORD,
        confirm_password: LIVE_PASSWORD,
        full_name: 'Extension Live Tester',
      }),
    });
    expect(reg.status).toBe(200);
    const { access_token } = (await reg.json()) as { access_token: string };
    const headers = { Authorization: `Bearer ${access_token}`, 'Content-Type': 'application/json' };
    const put = async (path: string, body: unknown) => {
      const r = await fetch(`${base}${path}`, { method: 'PUT', headers, body: JSON.stringify(body) });
      expect(r.status).toBe(200);
    };
    await put('/profile/basic-info', {
      city: 'Berlin', state: 'Berlin', country: 'Germany',
      professional_title: 'Software Engineer', years_experience: 3, is_student: false,
      summary: 'Software engineer with testing experience.',
    });
    await put('/profile/work-experience', { work_experience: [] });
    await put('/profile/education', { education: [] });
    await put('/profile/skills-qualifications', { skills: ['Testing'] });
    await put('/profile/career-preferences', {
      desired_salary_range: { min: 60000, max: 90000 },
      desired_company_sizes: ['Medium (51-200 employees)'],
      job_types: ['Full-time'], work_arrangements: ['Remote'],
      willing_to_relocate: false, requires_visa_sponsorship: false,
      work_authorization: 'has_work_authorization',
      has_security_clearance: false, max_travel_preference: '25',
    });
    const done = await fetch(`${base}/profile/complete`, { method: 'POST', headers });
    expect(done.status).toBe(200);
    // Dummy-format Gemini key so workflow start passes the BYOK pre-flight
    // (the background analysis itself then fails upstream, as expected).
    const key = await fetch(`${base}/profile/api-key`, {
      method: 'POST',
      headers,
      body: JSON.stringify({
        api_key: 'Gsk_test_dummy_key_shape_123456789012345678901234567890',
        provider: 'gemini',
      }),
    });
    expect(key.status).toBe(200);
    return { email, password: LIVE_PASSWORD };
  }

  test('popup login reaches the authenticated view', async () => {
    const { email: LIVE_EMAIL, password: LIVE_PASSWORD } = await registerLiveUser();
    const manifest = JSON.parse(fs.readFileSync(path.join(extensionPath, 'manifest.json'), 'utf-8'));
    const popupPath: string = manifest.action.default_popup;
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
      const popup = await context.newPage();
      await popup.goto(`chrome-extension://${extensionId}/${popupPath}`);
      await popup.locator('#loginEmail').fill(LIVE_EMAIL);
      await popup.locator('#loginPassword').fill(LIVE_PASSWORD);
      await popup.locator('#loginSubmitBtn').click();
      await expect(popup.locator('#userEmail')).toContainText(LIVE_EMAIL, { timeout: 15000 });
      await expect(popup.locator('#extractBtn')).toBeVisible();
    } finally {
      await context.close();
      rmSync(userDataDir, { recursive: true, force: true });
    }
  });

  test('Analyze This Job starts a workflow from a posting page', async () => {
    const { email: LIVE_EMAIL, password: LIVE_PASSWORD } = await registerLiveUser();
    const manifest = JSON.parse(fs.readFileSync(path.join(extensionPath, 'manifest.json'), 'utf-8'));
    const popupPath: string = manifest.action.default_popup;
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
      const popup = await context.newPage();
      await popup.goto(`chrome-extension://${extensionId}/${popupPath}`);
      await popup.locator('#loginEmail').fill(LIVE_EMAIL);
      await popup.locator('#loginPassword').fill(LIVE_PASSWORD);
      await popup.locator('#loginSubmitBtn').click();
      await expect(popup.locator('#userEmail')).toContainText(LIVE_EMAIL, { timeout: 15000 });

      // Fake posting page on the app origin (content script host match).
      const posting = await context.newPage();
      await posting.route('**/fake-job-posting', (route) =>
        route.fulfill({
          status: 200,
          contentType: 'text/html',
          body: `<html><head><title>Senior Backend Engineer at Nimbus Cloud</title></head>
            <body><h1>Senior Backend Engineer</h1><p>Nimbus Cloud is hiring a backend engineer
            with Python and FastAPI experience. Requirements: distributed systems, PostgreSQL,
            strong API design. Join our platform team in Berlin or remote.</p></body></html>`,
        }),
      );
      await posting.goto('http://localhost:8000/fake-job-posting');
      await posting.bringToFront();

      const startResponse = popup.waitForResponse(
        (r) => r.url().includes('/workflow/start') && r.request().method() === 'POST',
        { timeout: 20000 },
      );
      await popup.locator('#extractBtn').click();
      const resp = await startResponse;
      expect(resp.status()).toBe(200);
      const body = await resp.json();
      expect(body.session_id).toBeTruthy();
    } finally {
      await context.close();
      rmSync(userDataDir, { recursive: true, force: true });
    }
  });

  test('autofill serializer handles radio Yes/No groups without crashing', async () => {
    const manifest = JSON.parse(fs.readFileSync(path.join(extensionPath, 'manifest.json'), 'utf-8'));
    const popupPath: string = manifest.action.default_popup;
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
      const popup = await context.newPage();
      await popup.goto(`chrome-extension://${extensionId}/${popupPath}`);

      const posting = await context.newPage();
      await posting.route('**/fake-autofill-form', (route) =>
        route.fulfill({
          status: 200,
          contentType: 'text/html',
          body: `<html><head><title>Apply</title></head><body>
            <form>
              <label for="fn">First name</label><input id="fn" name="firstname" type="text">
              <label for="em">Email</label><input id="em" name="email" type="email">
              <div>
                <p>Are you eligible to work in the country you are applying?</p>
                <label><input type="radio" name="eligible" value="true"> YES</label>
                <label><input type="radio" name="eligible" value="false"> NO</label>
              </div>
              <label for="why">Why us?</label><textarea id="why" name="why"></textarea>
            </form></body></html>`,
        }),
      );
      await posting.goto('http://localhost:8000/fake-autofill-form');
      await posting.bringToFront();

      // Regression: the serializer's Yes/No radio fallback passed label
      // strings into normalizeBtnText, which assumed an Element and threw
      // "el.getAttribute is not a function" — zero fields on radio forms.
      const result = await popup.evaluate(async () => {
        const tabs = await chrome.tabs.query({});
        const tab = tabs.find((t) => (t.url || '').includes('/fake-autofill-form'));
        if (!tab) return { error: 'form tab not found' };
        await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ['lib/form-autofill.js'] });
        const [exec] = await chrome.scripting.executeScript({
          target: { tabId: tab.id },
          func: () => {
            const fn = window.__jaaSerializeAutofillFields;
            if (typeof fn !== 'function') return { error: 'serializer missing' };
            const out = fn();
            return {
              count: (out.fields || []).length,
              labels: (out.fields || []).map((f) => f.label_text || ''),
            };
          },
        });
        return exec.result;
      });

      expect(result.error).toBeFalsy();
      expect(result.count).toBeGreaterThan(0);
      expect(result.labels.join(' ')).toMatch(/First name/i);
    } finally {
      await context.close();
      rmSync(userDataDir, { recursive: true, force: true });
    }
  });
});
