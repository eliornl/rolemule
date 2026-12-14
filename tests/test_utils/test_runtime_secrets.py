"""Tests for utils/runtime_secrets.py — auto-generated self-host secrets."""

import stat

import pytest

from utils.runtime_secrets import (
    get_data_dir,
    get_or_create_secret,
    get_secrets_path,
)


@pytest.fixture(autouse=True)
def _data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("ROLEMULE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("JWT_SECRET", raising=False)
    monkeypatch.delenv("ENCRYPTION_KEY", raising=False)
    return tmp_path


def test_data_dir_env_override(tmp_path) -> None:
    assert get_data_dir() == tmp_path
    assert get_secrets_path() == tmp_path / "secrets.json"


def test_env_secret_wins_over_file(monkeypatch, tmp_path) -> None:
    (tmp_path / "secrets.json").write_text('{"JWT_SECRET": "from-file-secret-value"}')
    monkeypatch.setenv("JWT_SECRET", "from-env-secret-value")
    value = get_or_create_secret("JWT_SECRET", lambda: "generated")
    assert value == "from-env-secret-value"


def test_placeholder_env_is_treated_as_unset(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("JWT_SECRET", "REPLACE_WITH_STRONG_SECRET_AT_LEAST_32_CHARS")
    value = get_or_create_secret("JWT_SECRET", lambda: "generated-secret")
    assert value == "generated-secret"
    assert get_secrets_path().exists()


def test_empty_env_is_treated_as_unset(monkeypatch) -> None:
    monkeypatch.setenv("JWT_SECRET", "  ")
    assert get_or_create_secret("JWT_SECRET", lambda: "generated-secret") == "generated-secret"


def test_generated_secret_persists_across_calls() -> None:
    calls = []

    def factory() -> str:
        calls.append(1)
        return "generated-secret"

    first = get_or_create_secret("JWT_SECRET", factory)
    second = get_or_create_secret("JWT_SECRET", factory)
    assert first == second == "generated-secret"
    assert len(calls) == 1


def test_secrets_file_is_owner_only(tmp_path) -> None:
    get_or_create_secret("JWT_SECRET", lambda: "generated-secret")
    mode = stat.S_IMODE(get_secrets_path().stat().st_mode)
    assert mode == 0o600


def test_existing_loose_secrets_file_is_tightened_on_load(tmp_path) -> None:
    # A pre-existing secrets.json with loose permissions is chmod'ed 0600 on read.
    path = tmp_path / "secrets.json"
    path.write_text('{"JWT_SECRET": "existing-secret-value"}')
    path.chmod(0o644)
    assert get_or_create_secret("JWT_SECRET", lambda: "unused") == "existing-secret-value"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_loose_secrets_file_chmod_failure_is_best_effort(tmp_path, monkeypatch) -> None:
    # A chmod failure (e.g. read-only mount) must not block reading the file.
    path = tmp_path / "secrets.json"
    path.write_text('{"JWT_SECRET": "existing-secret-value"}')

    def _fail_chmod(*args, **kwargs):
        raise OSError("read-only filesystem")

    monkeypatch.setattr("utils.runtime_secrets.os.chmod", _fail_chmod)
    assert get_or_create_secret("JWT_SECRET", lambda: "unused") == "existing-secret-value"


def test_distinct_secrets_share_one_file() -> None:
    get_or_create_secret("JWT_SECRET", lambda: "jwt-value")
    get_or_create_secret("ENCRYPTION_KEY", lambda: "fernet-value")
    assert get_or_create_secret("JWT_SECRET", lambda: "unused") == "jwt-value"
    assert get_or_create_secret("ENCRYPTION_KEY", lambda: "unused") == "fernet-value"


def test_corrupt_secrets_file_fails_loudly_and_is_quarantined(tmp_path) -> None:
    get_secrets_path().write_text("not json {")
    with pytest.raises(RuntimeError, match="unreadable or corrupt"):
        get_or_create_secret("JWT_SECRET", lambda: "fresh-secret")
    # Original content is preserved in the quarantine file, not overwritten.
    quarantined = list(tmp_path.glob("secrets.json.corrupt-*"))
    assert len(quarantined) == 1
    assert quarantined[0].read_text() == "not json {"
    assert not get_secrets_path().exists()
    # After a human removes the corrupt file, generation works again.
    assert get_or_create_secret("JWT_SECRET", lambda: "fresh-secret") == "fresh-secret"


def test_non_dict_secrets_file_fails_loudly(tmp_path) -> None:
    get_secrets_path().write_text('["a", "list"]')
    with pytest.raises(RuntimeError, match="not an object"):
        get_or_create_secret("JWT_SECRET", lambda: "fresh-secret")
    assert list(tmp_path.glob("secrets.json.corrupt-*"))


def test_write_failure_cleans_up_temp_file_and_reraises(monkeypatch, tmp_path) -> None:
    def _boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("utils.runtime_secrets.os.replace", _boom)
    with pytest.raises(RuntimeError, match="writable volume"):
        get_or_create_secret("JWT_SECRET", lambda: "generated-secret")
    assert list(tmp_path.glob(".secrets-*")) == []


def test_corrupt_secrets_quarantine_failure_still_raises(monkeypatch, tmp_path) -> None:
    from pathlib import Path as _Path

    get_secrets_path().write_text("not json {")

    def _boom(self, target):
        raise OSError("rename blocked")

    monkeypatch.setattr(_Path, "replace", _boom)
    with pytest.raises(RuntimeError, match="unreadable or corrupt"):
        get_or_create_secret("JWT_SECRET", lambda: "fresh-secret")
    # Original file left in place when quarantine rename fails.
    assert get_secrets_path().exists()


def test_write_failure_unlink_failure_still_wraps(monkeypatch, tmp_path) -> None:
    from pathlib import Path as _Path

    def _boom_replace(*args, **kwargs):
        raise OSError("disk full")

    def _boom_unlink(self, **kwargs):
        raise OSError("cannot unlink")

    monkeypatch.setattr("utils.runtime_secrets.os.replace", _boom_replace)
    monkeypatch.setattr(_Path, "unlink", _boom_unlink)
    with pytest.raises(RuntimeError, match="writable volume"):
        get_or_create_secret("JWT_SECRET", lambda: "generated-secret")


def test_write_non_os_error_reraises_unwrapped(monkeypatch, tmp_path) -> None:
    def _boom_replace(*args, **kwargs):
        raise TypeError("unexpected type")

    monkeypatch.setattr("utils.runtime_secrets.os.replace", _boom_replace)
    with pytest.raises(TypeError, match="unexpected type"):
        get_or_create_secret("JWT_SECRET", lambda: "generated-secret")
    assert list(tmp_path.glob(".secrets-*")) == []
