import { apiKeyStatusReady, fetchApiKeyStatus } from '../shared/api';
import {
  getHasAiConfigured,
  getUiState,
  setApiKeyStatusLoaded,
  setHasAiConfigured,
} from './state-access';
import { el, setHidden } from './dom';

export async function checkApiKeyStatus(): Promise<void> {
  const data = await fetchApiKeyStatus();
  if (!data) return;
  setHasAiConfigured(apiKeyStatusReady(data));
  setApiKeyStatusLoaded(true);
  updateAiSetupUi();
}

export function updateAiSetupUi(): void {
  const warning = el('cvo-ai-setup-warning');
  if (warning) {
    setHidden(warning, getHasAiConfigured());
  }

  const startBtn = el('cvo-start-btn') as HTMLButtonElement | null;
  if (startBtn && getUiState() === 'not_started') {
    startBtn.disabled = !getHasAiConfigured();
  }
}
