export interface ApplicationPreferences {
  workflow_gate_threshold?: number;
  auto_generate_documents?: boolean;
  cover_letter_tone?: string;
  resume_length?: string;
  preferred_model?: string | null;
  preferred_provider?: string | null;
}

export interface ProviderKeyStatus {
  has_key?: boolean;
  key_preview?: string | null;
}

export interface ApiKeyStatusResponse {
  has_user_key?: boolean;
  has_api_key?: boolean;
  has_credentials?: boolean;
  preferred_provider?: string | null;
  key_preview?: string | null;
  providers?: Record<string, ProviderKeyStatus>;
  models?: Record<string, string[]>;
}

export interface ApiKeyValidateResponse {
  valid?: boolean;
  models_available?: number | string;
  message?: string;
  detail?: string;
  provider?: string;
}

export interface LlmUsageEntry {
  calls?: number;
  input_tokens?: number;
  output_tokens?: number;
  total_tokens?: number;
  cached_tokens?: number;
}

export interface LlmUsageResponse {
  by_model?: Record<string, LlmUsageEntry>;
  total_calls?: number;
  total_input_tokens?: number;
  total_output_tokens?: number;
  total_tokens?: number;
  total_cached_tokens?: number;
}

export interface UserProfilePayload {
  user_info?: {
    auth_method?: string;
    has_password?: boolean;
    has_google_linked?: boolean;
  };
}

export interface ApplicationStatsOverview {
  total?: number;
  applied?: number;
  interviews?: number;
  response_rate?: number;
}

export type AlertType = 'success' | 'danger' | 'warning' | 'info';

export interface NotifyOptions {
  loading?: boolean;
}
