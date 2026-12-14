import { describe, it, expect } from 'vitest';
import {
  resultBannerClass,
  resultBannerIcon,
  stopReasonLabel,
} from './labels';

describe('cv-optimizer stop-reason labels', () => {
  it('labels parse_error instead of leaking the raw enum', () => {
    expect(stopReasonLabel('parse_error')).toContain('Could not parse');
    expect(resultBannerClass('parse_error')).toBe('apply-poor');
    expect(resultBannerIcon('parse_error')).toBe('fa-exclamation-circle');
  });

  it('keeps existing labels', () => {
    expect(stopReasonLabel('score_threshold')).toBe('Score threshold reached');
    expect(stopReasonLabel('api_rate_limit')).toContain('rate limit');
    expect(resultBannerClass('score_threshold')).toBe('apply-good');
  });

  it('falls back to empty for unknown/missing', () => {
    expect(stopReasonLabel(undefined)).toBe('');
    expect(stopReasonLabel(null)).toBe('');
    expect(resultBannerClass('something_new')).toBe('apply-muted');
  });
});
