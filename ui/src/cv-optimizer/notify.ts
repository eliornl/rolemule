export type NotifyType = 'success' | 'error' | 'warning' | 'info';

export function notify(message: string, type?: NotifyType): void {
  const toastType = type === 'success' ? 'success' : 'error';
  if (typeof window.showApplicationToast === 'function') {
    window.showApplicationToast(message, toastType);
    return;
  }
  const dismissMs = toastType === 'success' ? 4000 : 8000;
  const toast = document.createElement('div');
  toast.setAttribute('role', toastType === 'error' ? 'alert' : 'status');
  toast.setAttribute('aria-live', toastType === 'error' ? 'assertive' : 'polite');
  toast.className = `app-toast ${toastType === 'success' ? 'app-toast--success' : 'app-toast--error'}`;
  toast.textContent = message;
  document.body.appendChild(toast);
  window.setTimeout(() => {
    toast.remove();
  }, dismissMs);
}
