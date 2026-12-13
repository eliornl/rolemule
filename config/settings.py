"""
Configuration settings for the RoleMule.
Manages environment variables, database connections, and application settings.
"""

from typing import List, Optional, Union, Dict, Any, Literal
from pydantic_settings import BaseSettings
from pydantic import AliasChoices, field_validator, Field, SecretStr
from sqlalchemy.pool import NullPool

from utils import gemini_api_key_format
from utils.runtime_secrets import (
    generate_encryption_key,
    generate_jwt_secret,
    get_data_dir,
    get_or_create_secret,
)


def _data_path(*parts: str) -> str:
    """Path under the runtime data directory, as a string."""
    return str(get_data_dir().joinpath(*parts))


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    # Application Configuration
    app_name: str = "RoleMule"
    app_version: str = "1.0.0"
    app_description: str = "One mule for every role."
    rolemule_mode: Literal["local", "server"] = "local"
    debug: bool = False
    testing: bool = False
    host: str = "127.0.0.1"
    port: int = 8000

    # Authentication & Security
    jwt_secret: str = Field(
        default_factory=lambda: get_or_create_secret("JWT_SECRET", generate_jwt_secret),
        description="JWT signing secret (auto-generated when unset)",
    )
    jwt_algorithm: str = "HS256"
    jwt_expiration_hours: int = 24
    bcrypt_rounds: int = 12

    
    # Google OAuth Configuration
    google_client_id: Optional[str] = Field(
        default=None,
        description="Google OAuth Client ID (from Google Cloud Console)"
    )
    google_client_secret: Optional[str] = Field(
        default=None,
        description="Google OAuth Client Secret (from Google Cloud Console)"
    )
    google_oauth_enabled: bool = Field(
        default=False,
        description="Enable Google OAuth (auto-enabled when client ID/secret are set)"
    )

    # Database — SQLite only. PostgreSQL is not supported in this build.
    database_url: str = Field(
        default_factory=lambda: f"sqlite+aiosqlite:///{_data_path('rolemule.db')}",
        description="SQLite database URL",
    )

    # Encryption key for API key storage (separate from JWT secret).
    # Auto-generated and persisted on first start.
    encryption_key: Optional[str] = Field(
        default_factory=lambda: get_or_create_secret(
            "ENCRYPTION_KEY", generate_encryption_key
        ),
        description="Fernet encryption key for stored API keys (auto-generated when unset)",
    )


    # LLM provider selection (gemini | openai | anthropic | ollama)
    # Default remains Gemini for existing deployments. Other providers use server env keys.
    llm_provider: str = Field(
        default="gemini",
        description="Active LLM provider: gemini, openai, anthropic, ollama, deepseek, glm, meta, kimi, or huggingface",
    )

    # Gemini Configuration
    # API key is optional - users can provide their own via BYOK (Bring Your Own Key)
    gemini_api_key: Optional[str] = Field(
        default=None,
        description="Google Gemini API key (optional - users can provide their own in Settings)"
    )
    gemini_model: str = "gemini-3.8-flash"
    
    # Vertex AI Configuration (optional Gemini backend — higher rate limits)
    # Requires: gcloud auth application-default login (or GOOGLE_APPLICATION_CREDENTIALS)
    use_vertex_ai: bool = Field(
        default=False,
        description="Use Vertex AI instead of Google AI Studio (requires ADC authentication)"
    )
    vertex_ai_project: Optional[str] = Field(
        default=None,
        description="Google Cloud Project ID for Vertex AI"
    )
    vertex_ai_location: str = Field(
        default="global",
        description="Vertex AI region (gemini-3/4 models need global; e.g. us-central1)"
    )

    # OpenAI (server key; optional — used when llm_provider=openai)
    openai_api_key: Optional[str] = Field(
        default=None,
        description="OpenAI API key for server-side OpenAI provider",
    )
    openai_model: str = Field(
        default="gpt-6-luna",
        description="Default OpenAI chat model",
    )

    # Anthropic (server key; optional — used when llm_provider=anthropic)
    anthropic_api_key: Optional[str] = Field(
        default=None,
        description="Anthropic API key for server-side Anthropic provider",
    )
    anthropic_model: str = Field(
        default="claude-sonnet-5-5",
        description="Default Anthropic Messages model",
    )

    # DeepSeek (server key; optional — used when llm_provider=deepseek)
    deepseek_api_key: Optional[str] = Field(
        default=None,
        description="DeepSeek API key for server-side DeepSeek provider",
    )
    deepseek_model: str = Field(
        default="deepseek-flash",
        description="Default DeepSeek chat model",
    )

    # GLM / Z.ai (server key; optional — used when llm_provider=glm)
    glm_api_key: Optional[str] = Field(
        default=None,
        description="Z.ai (GLM) API key for server-side GLM provider",
    )
    glm_model: str = Field(
        default="glm-5.3-flash",
        description="Default GLM chat model",
    )

    # Meta Model API (server key; optional — used when llm_provider=meta)
    meta_api_key: Optional[str] = Field(
        default=None,
        description="Meta Model API key for server-side Meta provider",
    )
    meta_model: str = Field(
        default="muse-spark-1.3",
        description="Default Meta (Muse Spark) model",
    )

    # Kimi / Moonshot (server key; optional — used when llm_provider=kimi)
    kimi_api_key: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("KIMI_API_KEY", "MOONSHOT_API_KEY"),
        description="Moonshot (Kimi) API key for server-side Kimi provider",
    )
    kimi_model: str = Field(
        default="kimi-k3.1-pro",
        description="Default Kimi chat model",
    )

    # Hugging Face Inference Providers (server key; optional — llm_provider=huggingface)
    huggingface_api_key: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("HUGGINGFACE_API_KEY", "HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"),
        description="Hugging Face token (hf_…) for server-side Hugging Face provider",
    )
    huggingface_model: str = Field(
        default="deepseek-ai/DeepSeek-V4.1-Flash",
        description="Default Hugging Face Inference Providers model",
    )

    # Ollama (local / self-hosted — used when llm_provider=ollama)
    ollama_base_url: str = Field(
        default="http://127.0.0.1:11434",
        description="Ollama base URL (no trailing path)",
    )
    ollama_model: str = Field(
        default="gemma4",
        description="Default Ollama model tag",
    )

    # Self-hosted decision model (Jev-compatible /v1/systemone, e.g. Kev).
    # Advisory only and off by default: callers fall back to the LLM path
    # on any failure or low confidence. Users never configure this.
    decision_model_mode: str = Field(
        default="off",
        description="Decision model mode: off | shadow (log only) | active",
    )
    decision_model_base_url: Optional[str] = Field(
        default=None,
        description="Decision endpoint base URL, e.g. http://127.0.0.1:8009 (no path)",
    )
    decision_model_name: str = Field(
        default="kev-latest",
        description="Model name sent to the decision endpoint",
    )
    decision_model_api_key: Optional[str] = Field(
        default=None,
        description="Optional bearer key if the decision endpoint requires one",
    )
    decision_model_timeout_seconds: float = Field(
        default=5.0, gt=0, le=30, description="Decision call timeout in seconds"
    )
    decision_model_min_confidence: float = Field(
        default=0.75,
        ge=0,
        le=1,
        description="Min choice confidence before an active-mode answer is used",
    )

    # Company research — Google Search grounding (off by default)
    company_research_grounding_enabled: bool = Field(
        default=False,
        description="Enable Google Search grounding for company research LLM calls",
    )
    company_research_grounding_min_confidence: str = Field(
        default="MEDIUM",
        description="Ground when employer confidence is at or below this (HIGH|MEDIUM|LOW)",
    )

    # Hiring outreach — provider web-search grounding (on by default for this feature)
    hiring_outreach_grounding_enabled: bool = Field(
        default=True,
        description="Enable provider web-search grounding for hiring outreach LLM calls",
    )

    base_url: str = "http://localhost:8000"
    security_contact_email: Optional[str] = Field(
        default=None,
        description="Email shown in /.well-known/security.txt for responsible disclosure reports. Defaults to security@<base_url domain> if not set.",
    )

    # Email/SMTP Configuration (Gmail SMTP for GCP deployments)
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_username: Optional[str] = Field(
        default=None,
        description="SMTP username (Gmail address for Gmail SMTP)"
    )
    smtp_password: Optional[SecretStr] = Field(
        default=None,
        description="SMTP password (Gmail App Password - generate at https://myaccount.google.com/apppasswords)"
    )
    smtp_from_email: Optional[str] = Field(
        default=None,
        description="From email address (defaults to smtp_username if not set)"
    )
    smtp_from_name: str = "RoleMule"

    # Analytics Configuration (PostHog)
    posthog_api_key: Optional[str] = Field(
        default=None,
        description="PostHog API key for product analytics (get from PostHog dashboard)"
    )
    posthog_host: str = Field(
        default="https://us.i.posthog.com",
        description="PostHog API host (us.i.posthog.com for US, eu.i.posthog.com for EU)"
    )
    posthog_enabled: bool = Field(
        default=False,
        description="Enable PostHog analytics (requires API key)"
    )

    # Self-hosted / local deployment flags
    disable_email_verification: bool = Field(
        default=True,
        description="Skip email verification on register/login. Default True for personal installs."
    )

    # Logging Configuration
    log_level: str = "INFO"
    log_format: str = "text"  # "json" for production, "text" for development
    log_dir: str = Field(default_factory=lambda: _data_path("logs"))
    log_file_enabled: bool = False
    log_max_bytes: int = 10 * 1024 * 1024  # 10 MB
    log_backup_count: int = 5
    log_redact_sensitive: bool = True
    slow_request_threshold_ms: float = 5000.0  # 5 seconds

    # User resume files (on-disk; relative paths stored in user_resume_assets)
    user_resume_storage_dir: str = Field(
        default_factory=lambda: _data_path("user_resumes"),
        description="Directory for persisted resume uploads (created automatically).",
    )


    # Session Configuration
    session_timeout: int = 3600

    # Cache
    cache_version: str = "v1"

    # CORS Configuration
    cors_origins: Union[str, List[str]] = "http://localhost:3000,http://localhost:8000"
    cors_credentials: bool = True

    # Host Configuration
    allowed_hosts: Union[str, List[str]] = Field(
        default_factory=lambda: ["localhost", "127.0.0.1"]
    )

    # Development Settings
    reload: bool = True
    workers: int = 1

    model_config = {"env_file": ".env", "case_sensitive": False, "extra": "ignore"}

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, v):
        """Accept SQLite URLs only."""
        if not v:
            raise ValueError("Database URL is required")
        if v.startswith("sqlite://"):
            return v.replace("sqlite://", "sqlite+aiosqlite://", 1)
        if v.startswith("sqlite+aiosqlite://"):
            return v
        raise ValueError(
            "This build is SQLite-only. Remove DATABASE_URL or set it to "
            "'sqlite+aiosqlite:///./data/rolemule.db'. "
            "Existing PostgreSQL installs are not supported by this build; "
            "export your data and start fresh."
        )

    @field_validator("jwt_secret", mode="before")
    @classmethod
    def resolve_jwt_secret(cls, v):
        """Treat empty or placeholder secrets as unset and generate a real one."""
        if v is None:
            return get_or_create_secret("JWT_SECRET", generate_jwt_secret)
        text = str(v).strip()
        if not text or text.upper().startswith("REPLACE_WITH_"):
            return get_or_create_secret("JWT_SECRET", generate_jwt_secret)
        return v

    @field_validator("jwt_secret")
    @classmethod
    def validate_jwt_secret(cls, v):
        """Validate JWT secret strength."""
        if not v:
            raise ValueError("JWT secret is required")
        if len(v) < 32:
            raise ValueError("JWT secret must be at least 32 characters long")

        # Check for common weak secrets
        weak_patterns = [
            "1234567890" * 4,  # Repeated numbers
            "abcdefghij" * 4,  # Repeated letters
            "password" * 4,  # Repeated password
            "secret" * 6,  # Repeated secret
            "key" * 8,  # Repeated key
        ]

        if v.lower() in [pattern.lower() for pattern in weak_patterns]:
            raise ValueError(
                "JWT secret is too predictable. Use a cryptographically secure random string"
            )

        # Check for basic entropy (at least 3 different character types)
        has_lower = any(c.islower() for c in v)
        has_upper = any(c.isupper() for c in v)
        has_digit = any(c.isdigit() for c in v)
        has_special = any(not c.isalnum() for c in v)

        char_types = sum([has_lower, has_upper, has_digit, has_special])
        if char_types < 3:
            raise ValueError(
                "JWT secret should contain at least 3 different character types (lowercase, uppercase, digits, special chars)"
            )

        return v

    @field_validator("encryption_key", mode="before")
    @classmethod
    def resolve_encryption_key(cls, v):
        """Treat empty or placeholder keys as unset and generate a real one."""
        if isinstance(v, str) and (
            not v.strip() or v.strip().upper().startswith("REPLACE_WITH_")
        ):
            return get_or_create_secret("ENCRYPTION_KEY", generate_encryption_key)
        return v

    @field_validator("encryption_key")
    @classmethod
    def validate_encryption_key(cls, v):
        """Validate ENCRYPTION_KEY is a properly formatted Fernet key."""
        if v is None:
            return v
        try:
            from cryptography.fernet import Fernet
            Fernet(v.encode() if isinstance(v, str) else v)
        except Exception:
            raise ValueError(
                "ENCRYPTION_KEY is not a valid Fernet key. "
                "Generate one with: python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\""
            )
        return v

    @field_validator("gemini_api_key")
    @classmethod
    def validate_gemini_api_key(cls, v):
        """Validate optional server-side Gemini API key shape (Google rotates formats)."""
        if v is None:
            return v
        if not gemini_api_key_format.validate_gemini_api_key(v):
            raise ValueError(
                "GEMINI_API_KEY appears invalid: use a Google Gemini / AI Studio API key "
                "(single line; see https://aistudio.google.com/app/apikey)."
            )
        return v

    @field_validator("llm_provider")
    @classmethod
    def validate_llm_provider(cls, v: str) -> str:
        """Restrict llm_provider to the supported allowlist."""
        from utils.llm.constants import VALID_LLM_PROVIDERS

        if v is None or not str(v).strip():
            return "gemini"
        normalized = str(v).strip().lower()
        if normalized not in VALID_LLM_PROVIDERS:
            raise ValueError(
                f"LLM_PROVIDER must be one of: {', '.join(sorted(VALID_LLM_PROVIDERS))}"
            )
        return normalized

    @field_validator("decision_model_mode")
    @classmethod
    def validate_decision_model_mode(cls, v: str) -> str:
        """Restrict decision_model_mode to off | shadow | active (default off)."""
        if v is None or not str(v).strip():
            return "off"
        normalized = str(v).strip().lower()
        if normalized not in ("off", "shadow", "active"):
            raise ValueError("DECISION_MODEL_MODE must be one of: active, off, shadow")
        return normalized

    @field_validator("cors_origins")
    @classmethod
    def validate_cors_origins(cls, v):
        """Convert comma-separated origins to list."""
        if isinstance(v, list):
            return v
        if not v or not v.strip():
            return []

        # Split by comma and clean up each origin
        origins = [origin.strip() for origin in v.split(",") if origin.strip()]

        # Validate each origin format — wildcards are never allowed
        for origin in origins:
            if not origin.startswith(("http://", "https://")):
                raise ValueError(
                    f"Invalid CORS origin format: {origin}. Must start with http:// or https://"
                )

        return origins

    @field_validator("allowed_hosts")
    @classmethod
    def validate_allowed_hosts(cls, v):
        """Convert comma-separated hosts to list."""
        if isinstance(v, list):
            return v
        if not v or not v.strip():
            return ["localhost", "127.0.0.1"]

        # Split by comma and clean up each host
        hosts = [host.strip() for host in v.split(",") if host.strip()]
        return hosts

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, v, info):
        """Require HTTPS for public server-mode URLs; loopback may stay HTTP."""
        if v and v.startswith("http://") and "localhost" not in v and "127.0.0.1" not in v:
            if info.data.get("rolemule_mode", "local") == "server":
                raise ValueError(
                    f"BASE_URL must use HTTPS in server mode. Got: {v}"
                )
        return v.rstrip("/") if v else v

    @property
    def is_production(self) -> bool:
        """True only for the opt-in server deployment mode.

        Local mode is HTTP on loopback even with DEBUG=false, so it must not
        receive HSTS or ``upgrade-insecure-requests`` headers.
        """
        return self.rolemule_mode == "server"

    @property
    def is_google_oauth_configured(self) -> bool:
        """Check if Google OAuth is properly configured."""
        return bool(self.google_client_id and self.google_client_secret)


class DatabaseSettings:
    """Database-specific configuration and connection management."""

    def __init__(self, settings: Settings):
        self.settings = settings

    @property
    def is_sqlite(self) -> bool:
        """True when DATABASE_URL points at SQLite."""
        return self.settings.database_url.startswith("sqlite")

    @property
    def async_database_url(self) -> str:
        """Get the async SQLite database URL for SQLAlchemy."""
        url = self.settings.database_url
        if url.startswith("sqlite://") and "+aiosqlite" not in url:
            url = url.replace("sqlite://", "sqlite+aiosqlite://", 1)
        return url

    @property
    def connection_pool_params(self) -> Dict[str, Any]:
        """Engine kwargs for SQLite."""
        return {
            "poolclass": NullPool,
            "connect_args": {"check_same_thread": False},
        }


class SecuritySettings:
    """Security-related configuration."""

    def __init__(self, settings: Settings):
        self.settings = settings

    @property
    def jwt_config(self) -> Dict[str, Any]:
        """Get JWT configuration."""
        return {
            "secret_key": self.settings.jwt_secret,
            "algorithm": self.settings.jwt_algorithm,
            "expire_hours": self.settings.jwt_expiration_hours,
        }


from functools import lru_cache


@lru_cache()
def get_settings() -> Settings:
    """
    Get cached application settings.
    
    Uses lru_cache to ensure settings are only loaded once from environment,
    improving performance and consistency across the application.
    """
    return Settings()


@lru_cache()
def get_database_settings() -> DatabaseSettings:
    """Get cached database settings."""
    return DatabaseSettings(get_settings())


@lru_cache()
def get_security_settings() -> SecuritySettings:
    """Get cached security settings."""
    return SecuritySettings(get_settings())


def clear_settings_cache() -> None:
    """
    Clear cached settings. Useful for testing or after environment changes.
    """
    get_settings.cache_clear()
    get_database_settings.cache_clear()
    get_security_settings.cache_clear()


# NOTE: there is deliberately no module-level `settings` singleton here.
# Callers use get_settings() (cached) or bind their own instance at startup
# (main.py does). An eager singleton would write secrets.json on any import
# of config.settings and go stale after clear_settings_cache().
