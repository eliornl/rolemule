/**
 * DOM / log sanitization helpers.
 * Decode &amp; FIRST (bleach double-encodes entities from Python html.escape).
 */

export function sanitizeLogValue(value: unknown): string {
  if (value == null) return '';
  return String(value).replace(/[\r\n\x00-\x1f\x7f]/g, ' ');
}

export function decodeEntities(str: string | null | undefined): string {
  if (str == null) return '';
  let s = String(str);
  for (let i = 0; i < 5 && s.includes('&amp;'); i++) {
    s = s.replace(/&amp;/g, '&');
  }
  return s
    .replace(/&#x27;/gi, "'")
    .replace(/&#39;/g, "'")
    .replace(/&#039;/g, "'")
    .replace(/&apos;/g, "'")
    .replace(/&quot;/gi, '"')
    .replace(/&lt;/gi, '<')
    .replace(/&gt;/gi, '>')
    .replace(/&#38;/g, '&')
    .replace(/&#x26;/gi, '&')
    .replace(/&copy;/gi, '\u00a9');
}

/** Encode decoded text for safe insertion into HTML (no DOM round-trip). */
function encodeHtmlText(decoded: string): string {
  return decoded
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#039;');
}

/**
 * Decode entities then escape for safe insertion into HTML.
 */
export function escapeHtml(str: string | null | undefined): string {
  if (str == null) return '';
  return encodeHtmlText(decodeEntities(str));
}

export function stripHtmlForAlert(text: string | null | undefined): string {
  if (text == null) return '';
  // Plain text only — no HTML parse / tag-regex (CodeQL: incomplete sanitization + DOM reparse).
  // Call sites use textContent or escapeHtml before inserting into the DOM.
  return decodeEntities(String(text));
}

/** Allow only same-origin relative paths for post-auth redirects. */
export function validateRelativeRedirectPath(
  path: string | null | undefined,
): string | null {
  if (typeof path !== 'string' || path.length === 0) {
    return null;
  }
  // Reject protocol-relative AND backslash variants (/\evil.com resolves
  // cross-origin under WHATWG URL parsing) plus control/whitespace tricks.
  if (!/^\/(?![\/\\])/.test(path) || path.includes('\\') || /[\s\x00-\x1f\x7f]/.test(path)) {
    return null;
  }
  return path;
}

/** Scroll behavior honoring prefers-reduced-motion (CSS alone can't
 * override explicit JS behavior:'smooth'). */
export function preferredScrollBehavior(): ScrollBehavior {
  try {
    return window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth';
  } catch {
    return 'smooth';
  }
}

/** Attach helpers on window for legacy classic scripts still on the page. */
export function installDomSecurityGlobals(): void {
  window.sanitizeLogValue = sanitizeLogValue;
  window.escapeHtml = escapeHtml;
  window.decodeEntities = decodeEntities;
  window.stripHtmlForAlert = stripHtmlForAlert;
  window.validateRelativeRedirectPath = validateRelativeRedirectPath;
}
