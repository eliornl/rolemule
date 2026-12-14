"""Tests for config/settings.py validators and helpers."""

import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError

from config.settings import (
    DatabaseSettings,
    Settings,
    clear_settings_cache,
    get_database_settings,
    get_security_settings,
    get_settings,
)


@pytest.fixture(autouse=True)
def _clear_cache():
    clear_settings_cache()
    yield
    clear_settings_cache()


def _settings(**overrides) -> Settings:
    data = {
        "database_url": "sqlite:///./data/rolemule.db",
        "jwt_secret": "a" * 32 + "Ab1!",
    }
    data.update(overrides)
    return Settings(**data)


def test_sqlite_url_normalised_to_aiosqlite() -> None:
    s = _settings()
    assert s.database_url.startswith("sqlite+aiosqlite://")
    assert DatabaseSettings(s).is_sqlite is True


def test_postgres_url_rejected() -> None:
    with pytest.raises(ValidationError, match="SQLite-only"):
        _settings(database_url="postgresql://user:pass@localhost/db")


def test_invalid_database_scheme_rejected() -> None:
    with pytest.raises(ValidationError, match="SQLite-only"):
        _settings(database_url="mysql://localhost/db")


def test_database_url_empty_rejected() -> None:
    with pytest.raises(ValidationError):
        _settings(database_url="")


def test_jwt_secret_short_rejected() -> None:
    with pytest.raises(ValidationError, match="at least 32"):
        _settings(jwt_secret="short")


def test_jwt_secret_weak_pattern_rejected() -> None:
    with pytest.raises(ValidationError, match="predictable"):
        _settings(jwt_secret="password" * 4)


def test_jwt_placeholder_is_replaced(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ROLEMULE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("JWT_SECRET", raising=False)
    s = _settings(jwt_secret="REPLACE_WITH_STRONG_SECRET_AT_LEAST_32_CHARS")
    assert len(s.jwt_secret) >= 32
    assert (tmp_path / "secrets.json").exists()


def test_encryption_key_none_allowed() -> None:
    assert _settings(encryption_key=None).encryption_key is None


def test_encryption_key_valid() -> None:
    key = Fernet.generate_key().decode()
    assert _settings(encryption_key=key).encryption_key == key


def test_encryption_key_invalid_rejected() -> None:
    with pytest.raises(ValidationError, match="valid Fernet key"):
        _settings(encryption_key="not-a-fernet-key")


def test_encryption_placeholder_is_generated(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ROLEMULE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("ENCRYPTION_KEY", raising=False)
    s = _settings(encryption_key="REPLACE_WITH_FERNET_KEY")
    Fernet(s.encryption_key.encode())  # raises if invalid


def test_cors_origins_list_input() -> None:
    s = _settings(cors_origins=["http://localhost:3000"])
    assert s.cors_origins == ["http://localhost:3000"]


def test_cors_origins_csv_input() -> None:
    s = _settings(cors_origins="http://localhost:3000, http://localhost:8000")
    assert s.cors_origins == ["http://localhost:3000", "http://localhost:8000"]


def test_cors_origins_empty_string() -> None:
    assert _settings(cors_origins="   ").cors_origins == []


def test_cors_origins_rejects_invalid_scheme() -> None:
    with pytest.raises(ValidationError):
        _settings(cors_origins="ftp://evil.com")


def test_cors_origins_list_rejects_wildcard() -> None:
    with pytest.raises(ValidationError):
        _settings(cors_origins=["*"])


def test_cors_origins_list_rejects_invalid_scheme_and_strips() -> None:
    with pytest.raises(ValidationError):
        _settings(cors_origins=["ftp://evil.com"])
    s = _settings(cors_origins=[" http://localhost:3000 ", ""])
    assert s.cors_origins == ["http://localhost:3000"]


def test_allowed_hosts_rejects_wildcard_both_paths() -> None:
    with pytest.raises(ValidationError):
        _settings(allowed_hosts=["*"])
    with pytest.raises(ValidationError):
        _settings(allowed_hosts="*")


def test_allowed_hosts_empty_list_defaults_localhost() -> None:
    assert _settings(allowed_hosts=[]).allowed_hosts == ["localhost", "127.0.0.1"]


def test_jwt_algorithm_rejects_none_and_asymmetric() -> None:
    with pytest.raises(ValidationError):
        _settings(jwt_algorithm="none")
    with pytest.raises(ValidationError):
        _settings(jwt_algorithm="RS256")
    assert _settings(jwt_algorithm="HS512").jwt_algorithm == "HS512"


def test_base_url_localhost_substring_trick_rejected_in_server_mode() -> None:
    with pytest.raises(ValidationError, match="HTTPS"):
        _settings(rolemule_mode="server", base_url="http://localhost.evil.com")


def test_allowed_hosts_list_input() -> None:
    assert _settings(allowed_hosts=["example.com"]).allowed_hosts == ["example.com"]


def test_allowed_hosts_empty_defaults_localhost() -> None:
    assert "localhost" in _settings(allowed_hosts="").allowed_hosts


def test_base_url_http_allowed_in_local_mode() -> None:
    s = _settings(base_url="http://rolemule.example.com/")
    assert s.base_url == "http://rolemule.example.com"
    assert s.is_production is False


def test_base_url_http_rejected_in_server_mode() -> None:
    with pytest.raises(ValidationError, match="HTTPS"):
        _settings(rolemule_mode="server", base_url="http://rolemule.example.com")


def test_base_url_http_localhost_allowed_in_server_mode() -> None:
    s = _settings(rolemule_mode="server", base_url="http://localhost:8000")
    assert s.is_production is True


def test_is_production_only_for_server_mode() -> None:
    assert _settings(debug=False, testing=False).is_production is False
    assert _settings(rolemule_mode="server").is_production is True


def test_is_google_oauth_configured() -> None:
    s = _settings(google_client_id="id", google_client_secret="secret")
    assert s.is_google_oauth_configured is True
    assert _settings().is_google_oauth_configured is False


def test_database_settings_urls_and_pool() -> None:
    db = DatabaseSettings(_settings())
    assert db.async_database_url.startswith("sqlite+aiosqlite://")
    assert db.connection_pool_params["poolclass"].__name__ == "NullPool"
    assert db.connection_pool_params["connect_args"] == {"check_same_thread": False}


def test_database_settings_rewrites_plain_sqlite_scheme() -> None:
    class _SettingsStub:
        database_url = "sqlite:///./data/rolemule.db"

    db = DatabaseSettings(_SettingsStub())
    assert db.async_database_url == "sqlite+aiosqlite:///./data/rolemule.db"


def test_gemini_api_key_none_allowed() -> None:
    assert _settings(gemini_api_key=None).gemini_api_key is None


def test_gemini_api_key_valid_passes() -> None:
    from tests.gemini_test_keys import DUMMY_GEMINI_API_KEY

    assert _settings(gemini_api_key=DUMMY_GEMINI_API_KEY).gemini_api_key == DUMMY_GEMINI_API_KEY


def test_gemini_api_key_invalid_rejected() -> None:
    with pytest.raises(ValidationError, match="appears invalid"):
        _settings(gemini_api_key="short")


def test_jwt_secret_empty_generates(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ROLEMULE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("JWT_SECRET", raising=False)
    s = _settings(jwt_secret="")
    assert len(s.jwt_secret) >= 32
    assert (tmp_path / "secrets.json").exists()


def test_jwt_secret_low_entropy_rejected() -> None:
    with pytest.raises(ValidationError, match="3 different character types"):
        _settings(jwt_secret="a" * 32)


def test_llm_provider_empty_defaults_to_gemini() -> None:
    assert _settings(llm_provider="").llm_provider == "gemini"


def test_llm_provider_invalid_rejected() -> None:
    with pytest.raises(ValidationError, match="LLM_PROVIDER"):
        _settings(llm_provider="bogus-provider")


def test_llm_provider_normalised() -> None:
    assert _settings(llm_provider=" OpenAI ").llm_provider == "openai"





def test_get_settings_cached() -> None:
    assert get_settings() is get_settings()


def test_get_security_settings() -> None:
    assert "secret_key" in get_security_settings().jwt_config


def test_get_database_settings_is_sqlite() -> None:
    assert get_database_settings().async_database_url.startswith("sqlite")


def test_jwt_secret_none_generates(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ROLEMULE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("JWT_SECRET", raising=False)
    s = _settings(jwt_secret=None)
    assert len(s.jwt_secret) >= 32


def test_jwt_secret_required_guard_direct() -> None:
    # The post-validator guard (resolve already replaces empty/None, so this
    # is reachable only via a direct call) still rejects empty values.
    with pytest.raises(ValueError, match="JWT secret is required"):
        Settings.validate_jwt_secret("")


def test_decision_model_mode_empty_defaults_off() -> None:
    assert _settings(decision_model_mode="").decision_model_mode == "off"
    assert _settings(decision_model_mode=" shadow ").decision_model_mode == "shadow"


def test_decision_model_mode_invalid_rejected() -> None:
    with pytest.raises(ValidationError, match="DECISION_MODEL_MODE"):
        _settings(decision_model_mode="bogus-mode")
