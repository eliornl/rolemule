"""Tests for utils.llm_context.get_user_uuid (canonical user-id extractor)."""

from __future__ import annotations

import uuid

import pytest

from utils.error_responses import APIError
from utils.llm_context import get_user_uuid


def test_get_user_uuid_from_string_id() -> None:
    uid = uuid.uuid4()
    assert get_user_uuid({"id": str(uid)}) == uid


def test_get_user_uuid_from_uuid_object() -> None:
    uid = uuid.uuid4()
    assert get_user_uuid({"id": uid}) == uid
    assert get_user_uuid({"_id": uid}) == uid


def test_get_user_uuid_missing_raises_validation_error() -> None:
    with pytest.raises(APIError):
        get_user_uuid({})
    with pytest.raises(APIError):
        get_user_uuid({"id": ""})


def test_get_user_uuid_malformed_raises_validation_error() -> None:
    with pytest.raises(APIError):
        get_user_uuid({"id": "not-a-uuid"})
