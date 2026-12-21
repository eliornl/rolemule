// @vitest-environment happy-dom
import {
  describe,
  it,
  expect,
  beforeAll,
  beforeEach,
  afterEach,
  vi,
} from 'vitest';

let setupInlineApiKey:
  typeof import('./resume-upload')['setupInlineApiKey'];

let getHasApiKey:
  typeof import('./state-access')['getHasApiKey'];

let setHasApiKey:
  typeof import('./state-access')['setHasApiKey'];

beforeAll(async () => {
  document.body.innerHTML = '';

  ({ setupInlineApiKey } = await import('./resume-upload'));
  ({ getHasApiKey, setHasApiKey } = await import('./state-access'));
});

beforeEach(() => {
  document.body.innerHTML = `
    <div id="api-key-prompt">
      <span id="setup-api-key-title"></span>
      <span id="setup-provider-key-hint"></span>
      <a id="setup-provider-key-link"></a>

      <select id="setup-provider-select">
        <option value="gemini">Gemini</option>
        <option value="anthropic">Anthropic</option>
        <option value="huggingface">Hugging Face</option>
        <option value="custom">Custom AI</option>
      </select>

      <div id="api-key-input-row">
        <input id="setup-api-key-input" />
        <button id="setup-save-key-btn">
          <span id="setup-save-key-text"></span>
        </button>
      </div>

      <span id="setup-save-key-spinner"></span>
      <div id="setup-key-success" style="display:none"></div>
      <div id="setup-key-error" style="display:none"></div>
    </div>
  `;

  setHasApiKey(false);
  setupInlineApiKey();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function selectProvider(provider: string): void {
  const select = document.getElementById(
    'setup-provider-select',
  ) as HTMLSelectElement;

  select.value = provider;
  select.dispatchEvent(new Event('change', { bubbles: true }));
}

function enterKey(key: string): void {
  const input = document.getElementById(
    'setup-api-key-input',
  ) as HTMLInputElement;

  input.value = key;
  input.dispatchEvent(new Event('input', { bubbles: true }));
}

describe('Custom AI profile setup', () => {
  it('hides the public registration link', () => {
    selectProvider('custom');

    const link = document.getElementById(
      'setup-provider-key-link',
    );

    expect(link?.style.display).toBe('none');
    expect(link?.hasAttribute('href')).toBe(false);
  });

  it('restores the registration link for Gemini', () => {
    selectProvider('custom');
    selectProvider('gemini');

    const link = document.getElementById(
      'setup-provider-key-link',
    );

    expect(link?.style.display).toBe('');
    expect(link?.hasAttribute('href')).toBe(true);
  });

  it('shows custom gateway credential instructions', () => {
    selectProvider('custom');

    expect(
      document.getElementById('setup-provider-key-hint')
        ?.textContent,
    ).toContain('custom AI gateway administrator');
  });

  it.each([
    'AIzaSy-test-custom-key',
    'sk-ant-test-custom-key',
    'hf_test_custom_key',
  ])('preserves Custom AI selection for key %s', (key) => {
    selectProvider('custom');
    enterKey(key);

    const select = document.getElementById(
      'setup-provider-select',
    ) as HTMLSelectElement;

    expect(select.value).toBe('custom');
  });

  it('preserves existing automatic provider detection', () => {
    selectProvider('gemini');
    enterKey('sk-ant-test-key');

    const select = document.getElementById(
      'setup-provider-select',
    ) as HTMLSelectElement;

    expect(select.value).toBe('anthropic');
  });

  it('does not mark an unconfigured custom gateway as ready', async () => {
    selectProvider('custom');
    enterKey('test-custom-api-key');

    const fetchMock = vi.fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ success: true }), {
          status: 200,
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({
          preferred_provider: 'custom',
          has_credentials: false,
          has_user_key: false,
        }), {
          status: 200,
        }),
      );

    vi.stubGlobal('fetch', fetchMock);

    document.getElementById('setup-save-key-btn')?.click();

    await vi.waitFor(() => {
      expect(
        document.getElementById('setup-key-error')?.textContent,
      ).toContain('Custom AI is not ready');
    });

    expect(getHasApiKey()).toBe(false);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
    it('marks a configured custom gateway as ready after saving', async () => {
    selectProvider('custom');
    enterKey('test-custom-api-key');

    const fetchMock = vi.fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ success: true }), {
          status: 200,
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({
          preferred_provider: 'custom',
          has_credentials: true,
          has_user_key: true,
        }), {
          status: 200,
        }),
      );

    vi.stubGlobal('fetch', fetchMock);

    document.getElementById('setup-save-key-btn')?.click();

    await vi.waitFor(() => {
      expect(getHasApiKey()).toBe(true);
      expect(
        document.getElementById('setup-key-success')?.style.display,
      ).toBe('flex');
    });

    expect(fetchMock).toHaveBeenCalledTimes(2);

    const input = document.getElementById(
      'setup-api-key-input',
    ) as HTMLInputElement;

    expect(input.value).toBe('');
  });
});