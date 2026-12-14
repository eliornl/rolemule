import { describe, it, expect } from 'vitest';
import { formatWorkflowFailureDetail } from './workflow-errors';

const QUOTA =
  'The AI quota or rate limit for the configured API key was reached. Try again later, or review your key under Settings → AI Setup.';

describe('formatWorkflowFailureDetail', () => {
  it('returns empty for nullish/blank', () => {
    expect(formatWorkflowFailureDetail(null)).toBe('');
    expect(formatWorkflowFailureDetail(undefined)).toBe('');
    expect(formatWorkflowFailureDetail('  ')).toBe('');
  });

  it('strips legacy [agent] prefixes', () => {
    expect(formatWorkflowFailureDetail('[job_analyzer] boom')).toBe('boom');
  });

  it('maps Gemini RESOURCE_EXHAUSTED to the settings hint', () => {
    expect(formatWorkflowFailureDetail('RESOURCE_EXHAUSTED quota exceeded')).toBe(QUOTA);
  });

  it('maps 429 quota strings', () => {
    expect(formatWorkflowFailureDetail('429 You exceeded your current quota')).toBe(QUOTA);
  });

  it('passes other messages through trimmed', () => {
    expect(formatWorkflowFailureDetail('  Analysis failed badly  ')).toBe('Analysis failed badly');
  });
});
