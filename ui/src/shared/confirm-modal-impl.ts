import type { ConfirmOptions } from './confirm';
import { escapeHtml } from './dom-security';

const esc = (str: string): string => escapeHtml(str);

/** Bootstrap modal instance (loaded globally from base.html). */
interface BootstrapModal {
  hide(): void;
  show(): void;
}

declare const bootstrap: {
  Modal: new (el: Element) => BootstrapModal;
};

export function showConfirmModal(
  opts: ConfirmOptions,
): Promise<string | boolean | null> {
  return new Promise((resolve) => {
    const existing = document.getElementById('sharedConfirmModal');
    if (existing) existing.remove();

    const btnClass =
      opts.type === 'warning'
        ? 'btn-warning'
        : opts.type === 'primary'
          ? 'btn-primary'
          : 'btn-danger';
    const hasInput = Boolean(opts.inputPlaceholder);
    const requiredInput = opts.requiredInput ?? null;
    const inputHtml = hasInput
      ? `<input type="${esc(opts.inputType || 'text')}" class="confirm-modal-input" id="sharedConfirmInput"
           placeholder="${esc(opts.inputPlaceholder || '')}" autocomplete="off">`
      : '';

    const invoker = document.activeElement as HTMLElement | null;
    const restoreFocus = (): void => {
      if (invoker && invoker.isConnected && typeof invoker.focus === 'function') {
        invoker.focus({ preventScroll: true });
      }
    };

    const el = document.createElement('div');
    el.id = 'sharedConfirmModal';
    el.className = 'modal fade confirm-modal';
    el.setAttribute('tabindex', '-1');
    el.setAttribute('aria-modal', 'true');
    el.setAttribute('role', 'dialog');
    el.innerHTML = `
      <div class="modal-dialog modal-dialog-centered">
        <div class="modal-content">
          <div class="modal-header pb-0">
            <h5 class="modal-title">${esc(opts.title)}</h5>
          </div>
          <div class="modal-body pt-2">
            <p>${esc(opts.message)}</p>
            ${inputHtml}
          </div>
          <div class="modal-footer pt-0">
            <button type="button" class="btn btn-outline-secondary" id="sharedConfirmCancel">${esc(opts.cancelText || 'Cancel')}</button>
            <button type="button" class="btn ${btnClass}" id="sharedConfirmOk"
              ${requiredInput ? 'disabled' : ''}>${esc(opts.confirmText || 'Confirm')}</button>
          </div>
        </div>
      </div>`;
    document.body.appendChild(el);

    const bootstrapGlobal = (
      globalThis as { bootstrap?: typeof bootstrap }
    ).bootstrap;
    if (!bootstrapGlobal) {
      // Bootstrap failed to load: treat as cancel (fail closed) rather
      // than throwing inside the promise executor and hanging callers.
      el.remove();
      resolve(null);
      return;
    }
    const modal = new bootstrapGlobal.Modal(el);

    el.addEventListener('shown.bs.modal', () => {
      const inp = document.getElementById('sharedConfirmInput') as HTMLInputElement | null;
      if (inp) {
        inp.focus();
      } else {
        // No input variant: land on Cancel (safe default) with visible focus.
        document.getElementById('sharedConfirmCancel')?.focus();
      }
    });
    el.addEventListener('hidden.bs.modal', () => {
      restoreFocus();
      el.remove();
    });
    // Manual Tab trap: Bootstrap's focusEnforce alone lets Tab escape to
    // <body> on the second cycle (no-input variants).
    el.addEventListener('keydown', (e) => {
      const ev = e as KeyboardEvent;
      if (ev.key !== 'Tab') return;
      const focusables = Array.from(
        el.querySelectorAll<HTMLElement>('button, input'),
      ).filter((n) => !(n as HTMLButtonElement).disabled && n.offsetParent !== null);
      if (!focusables.length) return;
      const first = focusables[0]!;
      const last = focusables[focusables.length - 1]!;
      if (ev.shiftKey && document.activeElement === first) {
        ev.preventDefault();
        last.focus();
      } else if (!ev.shiftKey && document.activeElement === last) {
        ev.preventDefault();
        first.focus();
      }
    });

    if (requiredInput && hasInput) {
      const okBtn = document.getElementById('sharedConfirmOk') as HTMLButtonElement | null;
      el.addEventListener('input', (e) => {
        const target = e.target as HTMLInputElement;
        if (target.id === 'sharedConfirmInput' && okBtn) {
          okBtn.disabled = target.value !== requiredInput;
        }
      });
    }

    document.getElementById('sharedConfirmCancel')?.addEventListener('click', () => {
      modal.hide();
      resolve(null);
    });
    document.getElementById('sharedConfirmOk')?.addEventListener('click', () => {
      const inp = document.getElementById('sharedConfirmInput') as HTMLInputElement | null;
      modal.hide();
      resolve(hasInput ? (inp ? inp.value : '') : true);
    });

    modal.show();
  });
}

export function installConfirmModalGlobal(): void {
  window.showConfirm = showConfirmModal;
}
