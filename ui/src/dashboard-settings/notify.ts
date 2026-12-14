import { notify as sharedNotify } from '../shared/notify';
import type { AlertType, NotifyOptions } from './types';

/** Settings alerts replace (not stack) — delegate to the shared helper. */
export function notify(message: string, type: AlertType = 'info', opts?: NotifyOptions): void {
  sharedNotify(message, type, {
    replace: true,
    loading: Boolean(opts?.loading),
  });
}

export function showAlert(message: string, type: AlertType = 'info', opts?: NotifyOptions): void {
  notify(message, type, opts);
}
