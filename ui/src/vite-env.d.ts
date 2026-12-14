/// <reference types="vite/client" />

export {};

declare global {
  interface Window {
    APP_CONFIG?: {
      apiBase?: string;
      loginUrl?: string;
    };
    escapeHtml?: (str: string | null | undefined) => string;
    decodeEntities?: (str: string | null | undefined) => string;
    sanitizeLogValue?: (value: unknown) => string;
    stripHtmlForAlert?: (text: string | null | undefined) => string;
    validateRelativeRedirectPath?: (path: string | null | undefined) => string | null;
    showConfirm?: (opts: {
      title: string;
      message: string;
      confirmText?: string;
      cancelText?: string;
      type?: 'danger' | 'warning' | 'primary';
      inputPlaceholder?: string;
      inputType?: string;
      requiredInput?: string;
    }) => Promise<string | boolean | null>;
    togglePassword?: (inputId: string) => void;
    eventBus?: {
      on: (event: string, callback: (event: { type: string; data: unknown; timestamp: number }) => void) => () => void;
      once: (event: string, callback: (event: { type: string; data: unknown; timestamp: number }) => void) => void;
      off: (event: string, callback: (event: { type: string; data: unknown; timestamp: number }) => void) => void;
      emit: (event: string, data?: unknown) => void;
    };
    BusEvents?: Record<string, string>;
    app?: import('./app/job-application-assistant').JobApplicationAssistant;
    Onboarding?: import('./onboarding/types').OnboardingController;
    syncProfileCompletionFromApi?: () => Promise<boolean>;
    clearNavBadge?: () => void;
    logout?: () => void;
    initCvOptimizerTab?: (sessionId: string | null) => void;
    initMockInterviewTab?: (sessionId: string | null) => void;
    initHiringOutreachTab?: (sessionId: string | null) => void;
    showApplicationToast?: (message: string, type?: 'success' | 'error') => void;
    showSaveFilePicker?: (options: {
      suggestedName?: string;
      types?: Array<{ description: string; accept: Record<string, string[]> }>;
    }) => Promise<FileSystemFileHandle>;
    showSection?: (sectionName: string, evt?: MouseEvent) => void;
  }
}
