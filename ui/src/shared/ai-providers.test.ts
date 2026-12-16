import { describe, expect, it } from 'vitest';
import { inferProviderFromKey, isKnownProvider, PROVIDER_KEY_LINKS } from './ai-providers';

describe('PROVIDER_KEY_LINKS', () => {
  it('covers exactly the 8 cloud providers (Ollama needs no key)', () => {
    expect(Object.keys(PROVIDER_KEY_LINKS).sort()).toEqual([
      'anthropic',
      'deepseek',
      'gemini',
      'glm',
      'huggingface',
      'kimi',
      'meta',
      'openai',
    ]);
    expect(PROVIDER_KEY_LINKS.ollama).toBeUndefined();
  });

  it('gives every cloud provider an https key link and subtitle', () => {
    for (const meta of Object.values(PROVIDER_KEY_LINKS)) {
      expect(meta.href.startsWith('https://')).toBe(true);
      expect(meta.subtitle.length).toBeGreaterThan(0);
      expect(meta.label).toBe('Get API Key');
    }
  });
});

describe('isKnownProvider', () => {
  it('accepts cloud providers and ollama', () => {
    expect(isKnownProvider('gemini')).toBe(true);
    expect(isKnownProvider('ollama')).toBe(true);
  });

  it('rejects empty and unknown values', () => {
    expect(isKnownProvider('')).toBe(false);
    expect(isKnownProvider(null)).toBe(false);
    expect(isKnownProvider(undefined)).toBe(false);
    expect(isKnownProvider('not-a-provider')).toBe(false);
  });
});

describe('inferProviderFromKey', () => {
  it('infers providers from unmistakable prefixes', () => {
    expect(inferProviderFromKey('AIzaSyD example')).toBe('gemini');
    expect(inferProviderFromKey('sk-ant-api03-example')).toBe('anthropic');
    expect(inferProviderFromKey('hf_exampletoken')).toBe('huggingface');
  });

  it('returns null for the ambiguous shared sk- prefix (no silent Gemini default)', () => {
    expect(inferProviderFromKey('sk-proj-example')).toBeNull();
    expect(inferProviderFromKey('sk-example')).toBeNull();
  });

  it('returns null for empty or unknown keys', () => {
    expect(inferProviderFromKey('')).toBeNull();
    expect(inferProviderFromKey('whatever')).toBeNull();
  });
});
