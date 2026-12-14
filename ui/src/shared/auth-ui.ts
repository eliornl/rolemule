
export type AuthAlertType = 'success' | 'danger' | 'warning' | 'info';




const EMAIL_REGEX = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export function isValidEmail(email: string): boolean {
  return EMAIL_REGEX.test(email);
}

// Mirrors the backend special-char set (api/auth.py) + 128-char max.
const PASSWORD_SPECIAL = /[!@#$%^&*()_+\-=\[\]{}|;:,.<>?]/;

export function validateStrongPassword(password: string): boolean {
  if (!password || password.length < 8 || password.length > 128) return false;
  return (
    /[A-Z]/.test(password) &&
    /[a-z]/.test(password) &&
    /[0-9]/.test(password) &&
    PASSWORD_SPECIAL.test(password)
  );
}

