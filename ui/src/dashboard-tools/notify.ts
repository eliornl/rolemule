import { notify as sharedNotify } from '../shared/notify';
import type { AlertType } from './types';

/** Tools alerts replace (not stack) — delegate to the shared helper. */
export function notify(message: string, type: AlertType = 'info'): void {
  sharedNotify(message, type, { replace: true });
}

export function showAlert(message: string, type: AlertType): void {
  notify(message, type);
}
