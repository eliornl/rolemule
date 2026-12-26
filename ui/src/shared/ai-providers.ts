export interface ProviderKeyLink {
  label: string;
  href: string;
  subtitle: string;
}

/**
 * Canonical per-provider "get a key" destinations for the cloud providers.
 * Ollama is deliberately absent: it needs no key (choose it as the provider
 * instead). Shared by Settings → AI Setup and the profile-setup inline
 * prompt so the two surfaces cannot drift apart.
 */
export const PROVIDER_KEY_LINKS: Record<string, ProviderKeyLink> = {
  gemini: {
    label: 'Get API Key',
    href: 'https://aistudio.google.com/app/apikey',
    subtitle: 'Add your Google AI Studio / Gemini API key',
  },
  openai: {
    label: 'Get API Key',
    href: 'https://platform.openai.com/api-keys',
    subtitle: 'Add your OpenAI API key (starts with sk-)',
  },
  anthropic: {
    label: 'Get API Key',
    href: 'https://console.anthropic.com/settings/keys',
    subtitle: 'Add your Anthropic API key (starts with sk-ant-)',
  },
  deepseek: {
    label: 'Get API Key',
    href: 'https://platform.deepseek.com/api_keys',
    subtitle: 'Add your DeepSeek API key (starts with sk-)',
  },
  glm: {
    label: 'Get API Key',
    href: 'https://z.ai/manage-apikey/apikey-list',
    subtitle: 'Add your Z.ai API key',
  },
  meta: {
    label: 'Get API Key',
    href: 'https://dev.meta.ai/docs/overview',
    subtitle: 'Add your Meta Model API key',
  },
  kimi: {
    label: 'Get API Key',
    href: 'https://platform.kimi.ai/console/api-keys',
    subtitle: 'Add your Moonshot API key (starts with sk-)',
  },
  huggingface: {
    label: 'Get API Key',
    href: 'https://huggingface.co/settings/tokens/new?ownUserPermissions=inference.serverless.write&tokenType=fineGrained',
    subtitle: 'Add your Hugging Face token (starts with hf_)',
  },
};

/** True when `value` is a provider the BYOK surfaces can offer (incl. Ollama). */
export function isKnownProvider(value: string | null | undefined): boolean {
  return (
    typeof value === 'string' &&
    (
      value === 'ollama' ||
      value === 'custom' ||
      Object.prototype.hasOwnProperty.call(PROVIDER_KEY_LINKS, value)
    )
  );
}

/**
 * Infer the provider from an unmistakable key prefix. Returns null when the
 * prefix is ambiguous (`sk-…` is shared by OpenAI/DeepSeek/Moonshot) or unknown —
 * the explicit provider picker decides in those cases, never a silent
 * Gemini default.
 */
export function inferProviderFromKey(key: string): string | null {
  if (key.startsWith('AIzaSy')) return 'gemini';
  if (key.startsWith('sk-ant-')) return 'anthropic';
  if (key.startsWith('hf_')) return 'huggingface';
  return null;
}
