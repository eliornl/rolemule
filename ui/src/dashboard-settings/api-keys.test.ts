// @vitest-environment happy-dom
import { describe, it, expect, beforeEach } from 'vitest';
import { updateApiKeyStatusUI } from './api-keys';

describe('Custom AI dashboard settings', () => {
  beforeEach(() => {
    document.body.innerHTML = `
      <div id="byokNotice">
        <span id="byokSubtitle"></span>
        <a id="byokGetKeyLink"></a>
      </div>
      <div id="userKeyNotice">
        <span id="apiKeyStatusText"></span>
      </div>
      <div id="ollamaNotice"></div>
      <select id="preferredProviderSelect">
        <option value="gemini">Gemini</option>
        <option value="custom">Custom AI</option>
      </select>
    `;
  });

  it('hides the previous provider registration link for Custom AI', () => {
    updateApiKeyStatusUI({
      preferred_provider: 'gemini',
      has_credentials: false,
    });

    const link = document.getElementById('byokGetKeyLink');

    expect(link?.hasAttribute('href')).toBe(true);

    updateApiKeyStatusUI({
      preferred_provider: 'custom',
      has_credentials: false,
    });

    expect(link?.hasAttribute('href')).toBe(false);
    expect(link?.classList.contains('is-hidden')).toBe(true);
  });

  it('restores the registration link when switching back', () => {
    updateApiKeyStatusUI({
      preferred_provider: 'custom',
      has_credentials: false,
    });

    updateApiKeyStatusUI({
      preferred_provider: 'gemini',
      has_credentials: false,
    });

    const link = document.getElementById('byokGetKeyLink');

    expect(link?.hasAttribute('href')).toBe(true);
    expect(link?.classList.contains('is-hidden')).toBe(false);
  });

  it('displays administrator-provided key instructions', () => {
    updateApiKeyStatusUI({
      preferred_provider: 'custom',
      has_credentials: false,
    });

    expect(
      document.getElementById('byokSubtitle')?.textContent,
    ).toContain('custom AI gateway administrator');
  });
});
describe('Custom AI dashboard readiness', () => {
  beforeEach(() => {
    document.body.innerHTML = `
      <div id="byokNotice"></div>
      <div id="userKeyNotice">
        <span id="apiKeyStatusText"></span>
      </div>
      <div id="ollamaNotice"></div>
    `;
  });

  it('does not report an unconfigured gateway as active', () => {
    updateApiKeyStatusUI({
      preferred_provider: 'custom',
      has_credentials: false,
      providers: {
        custom: {
          has_key: true,
          key_preview: 'test...1234',
        },
      },
    });

    const status = document.getElementById('apiKeyStatusText');

    expect(status?.textContent).toContain('provider is not ready');
    expect(status?.textContent).not.toContain('Active');
  });

  it('reports a configured Custom AI provider as active', () => {
    updateApiKeyStatusUI({
      preferred_provider: 'custom',
      has_credentials: true,
      providers: {
        custom: {
          has_key: true,
          key_preview: 'test...1234',
        },
      },
    });

    const status = document.getElementById('apiKeyStatusText');

    expect(status?.textContent).toBe('Active (custom): test...1234');
  });
});