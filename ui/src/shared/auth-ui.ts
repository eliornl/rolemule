




const EMAIL_REGEX = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export function isValidEmail(email: string): boolean {
  return EMAIL_REGEX.test(email);
}

// Mirrors the backend special-char set (api/auth.py) + 128-char max.
const PASSWORD_SPECIAL = /[!@#$%^&*()_+\-=\[\]{}|;:,.<>?]/;

export function validateStrongPassword(password: string): boolean {
  if (!password || password.length < 8 || password.length > 128) return false;
  return (
    /\p{Lu}/u.test(password) &&
    /\p{Ll}/u.test(password) &&
    /\p{Nd}/u.test(password) &&
    PASSWORD_SPECIAL.test(password)
  );
}

