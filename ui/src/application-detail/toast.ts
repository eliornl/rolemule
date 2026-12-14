import { BusEvents, getEventBus } from '../shared/bus';
import {
  TOAST_DISMISS_MS_ERROR,
  TOAST_DISMISS_MS_SUCCESS,
  getToastOutTimer,
  getToastRemoveTimer,
  setToastOutTimer,
  setToastRemoveTimer,
} from './state';

export type ApplicationToastType = 'success' | 'error';

export function showApplicationToast(
  message: string,
  type: ApplicationToastType = 'success',
): void {
  const notifType = type === 'success' ? 'success' : 'error';
  const dismissMs = type === 'success' ? TOAST_DISMISS_MS_SUCCESS : TOAST_DISMISS_MS_ERROR;

  const bus = getEventBus();
  if (bus) {
    const evtMap: Record<string, string> = {
      success: BusEvents.NOTIFY_SUCCESS,
      error: BusEvents.NOTIFY_ERROR,
    };
    bus.emit(evtMap[notifType] ?? BusEvents.NOTIFY_INFO, { message });
  }

  if (window.app && typeof window.app.showNotification === 'function') {
    window.app.showNotification(message, notifType);
    return;
  }

  const toast = document.createElement('div');
  toast.setAttribute('role', type === 'error' ? 'alert' : 'status');
  toast.setAttribute('aria-live', type === 'error' ? 'assertive' : 'polite');
  toast.className = `app-toast ${type === 'success' ? 'app-toast--success' : 'app-toast--error'}`;
  toast.textContent = message;
  document.body.appendChild(toast);

  if (getToastOutTimer() !== null) clearTimeout(getToastOutTimer()!);
  if (getToastRemoveTimer() !== null) clearTimeout(getToastRemoveTimer()!);

  setToastOutTimer(
    window.setTimeout(() => {
      toast.style.animation = 'slideOut .3s ease';
      setToastRemoveTimer(
        window.setTimeout(() => {
          toast.remove();
          setToastRemoveTimer(null);
        }, 300),
      );
      setToastOutTimer(null);
    }, dismissMs),
  );
}

export function installToastAnimations(): void {
  // Keyframes now live in css/app.css (@keyframes slideIn/slideOut).
  // A JS-injected <style> is blocked by the nonce CSP, so this is a no-op
  // kept for call-site compatibility.
}
