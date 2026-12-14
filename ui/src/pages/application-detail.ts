/**
 * Application detail page entry — DOM init, copy helpers, global exports.
 */
import { requireLogin } from '../shared/auth';
import { notify } from '../shared/notify';
import {
  continueWorkflow,
  generateInterviewPrep,
  generateSingle,
  regenerateCoverLetter,
  regenerateResume,
} from '../application-detail/actions';
import {
  loadApplicationData,
  showError,
  showProcessing,
} from '../application-detail/load';
import { wireCoverLetterGenerate } from '../application-detail/render-cover-letter';
import { wireResumeGenerate } from '../application-detail/render-resume';
import { wireContinueWorkflow } from '../application-detail/render-overview';
import {
  getCurrentSessionId,
  getProcessingRefreshTimer,
  getToastOutTimer,
  getToastRemoveTimer,
  setCurrentSessionId,
  setProcessingRefreshTimer,
} from '../application-detail/state';
import { switchSubTab, switchTab } from '../application-detail/tabs';
import {
  installToastAnimations,
  showApplicationToast,
} from '../application-detail/toast';

const showToast = showApplicationToast;

type LazyTabInitName =
  | 'initCvOptimizerTab'
  | 'initMockInterviewTab'
  | 'initHiringOutreachTab';

const LAZY_BUNDLE_KEYS: Record<LazyTabInitName, string> = {
  initCvOptimizerTab: 'cv-optimizer',
  initMockInterviewTab: 'mock-interview',
  initHiringOutreachTab: 'hiring-outreach',
};

const lazyBundlePromises = new Map<LazyTabInitName, Promise<void>>();

/**
 * Load a lazily-deferred tab bundle (see data-bundle-src placeholders in
 * dashboard/application.html) the first time its tab is opened.
 */
const initInFlight = new Set<LazyTabInitName>();

async function ensureBundle(initName: LazyTabInitName): Promise<boolean> {
  if (typeof window[initName] === 'function') return true;
  const inFlight = lazyBundlePromises.get(initName);
  if (inFlight) {
    // Concurrent clicks just wait; the initiating caller reports failures.
    return inFlight.then(() => typeof window[initName] === 'function').catch(() => false);
  }
  const bundleKey = LAZY_BUNDLE_KEYS[initName];
  // Match by exact data-bundle-src suffix key first, fall back to substring.
  const placeholders = Array.from(
    document.querySelectorAll<HTMLScriptElement>('script[data-bundle-src]'),
  );
  const placeholder =
    placeholders.find((el) => el.dataset.bundleSrc?.includes(`/${bundleKey}.`)) ??
    placeholders.find((el) => el.dataset.bundleSrc?.includes(bundleKey));
  const src = placeholder?.dataset.bundleSrc;
  if (!src) return false;
  const promise = new Promise<void>((resolve, reject) => {
    const script = document.createElement('script');
    const timer = window.setTimeout(
      () => reject(new Error(`Timed out loading ${bundleKey} bundle`)),
      15000,
    );
    script.src = src;
    script.onload = () => {
      window.clearTimeout(timer);
      // onload fires even if the IIFE threw before assigning its global.
      if (typeof window[initName] === 'function') resolve();
      else reject(new Error(`${bundleKey} bundle did not initialise`));
    };
    script.onerror = () => {
      window.clearTimeout(timer);
      reject(new Error(`Failed to load ${bundleKey} bundle`));
    };
    document.head.appendChild(script);
  });
  lazyBundlePromises.set(initName, promise);
  try {
    await promise;
    return true;
  } catch {
    // showApplicationToast creates DOM directly — shared notify() has no
    // sink (no #alertContainer / window.app) on this page.
    showToast('Could not load this tab. Please refresh the page.', 'error');
    return false;
  } finally {
    if (lazyBundlePromises.get(initName) === promise) {
      lazyBundlePromises.delete(initName);
    }
  }
}

function setPaneLoading(tabId: string, loading: boolean): void {
  const pane = document.getElementById(`pane-${tabId}`);
  if (!pane) return;
  pane.toggleAttribute('aria-busy', loading);
  let spinner = pane.querySelector<HTMLElement>('.lazy-tab-loading');
  if (loading && !spinner) {
    spinner = document.createElement('div');
    spinner.className = 'lazy-tab-loading';
    spinner.setAttribute('role', 'status');
    spinner.innerHTML =
      '<span class="spinner-border spinner-border-sm me-2" aria-hidden="true"></span>Loading…';
    pane.prepend(spinner);
  } else if (!loading && spinner) {
    spinner.remove();
  }
}

document.addEventListener('DOMContentLoaded', async () => {
  if (!requireLogin()) return;
  if (
    typeof window.syncProfileCompletionFromApi !== 'function' ||
    !(await window.syncProfileCompletionFromApi())
  ) {
    return;
  }

  const pathParts = window.location.pathname.split('/');
  setCurrentSessionId(pathParts[pathParts.length - 1] ?? null);

  if (getCurrentSessionId()) {
    void loadApplicationData();
  } else {
    showError('No application ID provided');
  }

  window.addEventListener('rolemule:ws', (e) => {
    const msg = (e as CustomEvent).detail as Record<string, unknown> | undefined;
    const type = String(msg?.type ?? '');
    const sessionId = String(msg?.session_id ?? '');

    if (!getCurrentSessionId() || sessionId !== getCurrentSessionId()) return;

    if (
      type === 'workflow_complete' ||
      type === 'workflow_error' ||
      type === 'gate_decision' ||
      type === 'workflow_resumed' ||
      type === 'document_generation_started' ||
      type === 'interview_prep_started' ||
      type === 'mock_interview_started'
    ) {
      const timer = getProcessingRefreshTimer();
      if (timer !== null) {
        clearTimeout(timer);
        setProcessingRefreshTimer(null);
      }
      void loadApplicationData();
    } else if (type === 'agent_update') {
      const data = msg?.data as Record<string, unknown> | undefined;
      const agentName = String(data?.agent ?? '');
      const agentStatus = String(data?.status ?? '');
      if (agentName && agentStatus === 'running') {
        showProcessing(agentName);
      }
    }
  });

  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) void loadApplicationData();
  });

  window.addEventListener('beforeunload', () => {
    const procTimer = getProcessingRefreshTimer();
    if (procTimer !== null) clearTimeout(procTimer);
    const toastOut = getToastOutTimer();
    if (toastOut !== null) clearTimeout(toastOut);
    const toastRemove = getToastRemoveTimer();
    if (toastRemove !== null) clearTimeout(toastRemove);
  });

  const lazyTabs: Record<string, { init: LazyTabInitName; fn: () => void }> = {
    optimize: {
      init: 'initCvOptimizerTab',
      fn: () => window.initCvOptimizerTab?.(getCurrentSessionId()),
    },
    practice: {
      init: 'initMockInterviewTab',
      fn: () => window.initMockInterviewTab?.(getCurrentSessionId()),
    },
    outreach: {
      init: 'initHiringOutreachTab',
      fn: () => window.initHiringOutreachTab?.(getCurrentSessionId()),
    },
  };
  document.querySelectorAll('.page-tab').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const tabId = (btn as HTMLElement).dataset.tab;
      switchTab(tabId);
      if (!tabId) return;
      const lazy = lazyTabs[tabId];
      if (!lazy) return;
      // Only concurrent clicks dedupe; sequential re-clicks refresh data
      // (init*Tab re-loads its pane), so release the guard afterwards.
      if (initInFlight.has(lazy.init)) return;
      initInFlight.add(lazy.init);
      setPaneLoading(tabId, true);
      try {
        const ready = await ensureBundle(lazy.init);
        if (ready) lazy.fn();
      } finally {
        initInFlight.delete(lazy.init);
        setPaneLoading(tabId, false);
      }
    });
  });

  // Roving-tabindex keyboard support (ArrowLeft/ArrowRight/Home/End).
  document.querySelector('.page-tabs')?.addEventListener('keydown', (e) => {
    const ev = e as KeyboardEvent;
    if (!['ArrowRight', 'ArrowLeft', 'Home', 'End'].includes(ev.key)) return;
    const tabs = Array.from(document.querySelectorAll<HTMLElement>('.page-tab'));
    const idx = tabs.indexOf(document.activeElement as HTMLElement);
    if (idx < 0) return;
    ev.preventDefault();
    let next = idx;
    if (ev.key === 'ArrowRight') next = (idx + 1) % tabs.length;
    if (ev.key === 'ArrowLeft') next = (idx - 1 + tabs.length) % tabs.length;
    if (ev.key === 'Home') next = 0;
    if (ev.key === 'End') next = tabs.length - 1;
    tabs[next]?.focus();
    tabs[next]?.click();
  });

  document.querySelectorAll('.sub-tab').forEach((btn) => {
    btn.addEventListener('click', () => {
      const subTabsEl = btn.closest('.sub-tabs') as HTMLElement | null;
      const parentId = subTabsEl?.dataset.parent;
      switchSubTab(parentId, (btn as HTMLElement).dataset.subtab);
    });
  });

  const handleDynamicAction = (e: MouseEvent) => {
    const btn = (e.target as HTMLElement).closest('[data-action]') as HTMLElement | null;
    if (!btn) return;
    const action = btn.dataset.action;
    if (action === 'regen-cover') regenerateCoverLetter(btn as HTMLButtonElement);
    if (action === 'regen-resume') regenerateResume(btn as HTMLButtonElement);
    if (action === 'gen-interview') generateInterviewPrep(btn as HTMLButtonElement);
    if (action === 'copy-text') copyText(btn, btn.dataset.copyText || '');
    if (action === 'copy-cover') {
      const textEl = document.querySelector('.cover-letter-body');
      const text = textEl ? textEl.textContent || '' : '';
      navigator.clipboard
        .writeText(text)
        .then(() => {
          btn.innerHTML = '<i class="fas fa-check"></i> Copied!';
          setTimeout(() => {
            btn.innerHTML = '<i class="fas fa-copy"></i> Copy';
          }, 2000);
        })
        .catch(() => showToast('Could not copy to clipboard', 'error'));
    }
  };

  document.getElementById('pane-cover')?.addEventListener('click', handleDynamicAction);
  document.getElementById('pane-resume')?.addEventListener('click', handleDynamicAction);
  document.getElementById('pane-interview')?.addEventListener('click', handleDynamicAction);
});

function copyText(btn: HTMLElement, text: string): void {
  const onSuccess = () => {
    btn.innerHTML = '<i class="fas fa-check"></i> Copied!';
    setTimeout(() => {
      btn.innerHTML = '<i class="fas fa-copy"></i> Copy';
    }, 2000);
  };
  const app = window.app;
  if (app && typeof app.copyToClipboard === 'function') {
    app.copyToClipboard(text).then(onSuccess).catch(() => {});
    return;
  }
  navigator.clipboard.writeText(text).then(onSuccess);
}

function copyCoverLetter(): void {
  const text = document.getElementById('coverLetterText')?.innerText || '';
  const app = window.app;
  if (app && typeof app.copyToClipboard === 'function') {
    app.copyToClipboard(text);
    return;
  }
  navigator.clipboard
    .writeText(text)
    .then(() => showToast('Copied to clipboard!'))
    .catch(() => showToast('Failed to copy', 'error'));
}

function copyTabContent(paneId: string | null): void {
  if (!paneId) return;
  const pane = document.getElementById(paneId);
  if (!pane) return;
  const subPanes = pane.querySelectorAll('.sub-pane');
  let text = '';
  if (subPanes.length > 0) {
    subPanes.forEach((sp) => {
      const content = (sp as HTMLElement).innerText || sp.textContent || '';
      if (content.trim()) text += content.trim() + '\n\n';
    });
  } else {
    text = pane.innerText || pane.textContent || '';
  }
  const app = window.app;
  if (app && typeof app.copyToClipboard === 'function') {
    app.copyToClipboard(text.trim());
    return;
  }
  navigator.clipboard
    .writeText(text.trim())
    .then(() => showToast('Copied to clipboard!'))
    .catch(() => showToast('Failed to copy', 'error'));
}

wireCoverLetterGenerate(generateSingle);
wireResumeGenerate(generateSingle);
wireContinueWorkflow(continueWorkflow);

installToastAnimations();

window.showApplicationToast = showApplicationToast;
window.copyCoverLetter = copyCoverLetter;
window.copyTabContent = copyTabContent;
window.copyText = copyText;
window.regenerateCoverLetter = regenerateCoverLetter;
window.regenerateResume = regenerateResume;
window.generateInterviewPrep = generateInterviewPrep;
