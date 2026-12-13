"""Tests for utils/json_utils.py."""

import json
import uuid
from datetime import datetime, timezone

from utils.json_utils import CustomJSONEncoder, isoformat_utc, serialize_object_for_json


def test_custom_json_encoder_uuid_and_datetime() -> None:
    uid = uuid.uuid4()
    dt = datetime(2024, 1, 15, 12, 0, tzinfo=timezone.utc)
    out = json.dumps({"id": uid, "at": dt}, cls=CustomJSONEncoder)
    parsed = json.loads(out)
    assert parsed["id"] == str(uid)
    assert parsed["at"] == dt.isoformat()


def test_custom_json_encoder_unsupported_type() -> None:
    with __import__("pytest").raises(TypeError):
        json.dumps({"x": object()}, cls=CustomJSONEncoder)


def test_serialize_object_for_json_primitives() -> None:
    uid = uuid.uuid4()
    dt = datetime(2024, 6, 1, tzinfo=timezone.utc)
    assert serialize_object_for_json(uid) == str(uid)
    assert serialize_object_for_json(dt) == dt.isoformat()
    assert serialize_object_for_json(b"hello") == "hello"
    assert serialize_object_for_json(42) == 42


def test_serialize_object_for_json_nested() -> None:
    data = {"items": [{"id": uuid.uuid4()}], "tags": ("a", "b")}
    result = serialize_object_for_json(data)
    assert isinstance(result["items"][0]["id"], str)
    assert isinstance(result["tags"], tuple)


def test_serialize_object_for_json_circular_reference() -> None:
    d: dict = {}
    d["self"] = d
    result = serialize_object_for_json(d)
    assert result["self"] == "<circular reference>"


def test_serialize_object_for_json_circular_list() -> None:
    items: list = []
    items.append(items)
    result = serialize_object_for_json(items)
    assert result[0] == "<circular reference>"


def test_serialize_object_for_json_max_depth() -> None:
    nested = {"a": {"b": {"c": {"d": {"e": {"f": "deep"}}}}}}
    # Force depth limit by patching is not needed — 50 levels
    deep = nested
    for i in range(55):
        deep = {"n": deep}
    result = serialize_object_for_json(deep)
    # Walk until max depth marker appears
    cur = result
    found = False
    for _ in range(60):
        if cur == "<max depth exceeded>":
            found = True
            break
        if isinstance(cur, dict) and "n" in cur:
            cur = cur["n"]
        else:
            break
    assert found


def test_naive_datetime_treated_as_utc() -> None:
    # SQLite loads DateTime(timezone=True) values naive; the wire format must
    # still carry +00:00 so JS parses them as UTC, not local time.
    naive = datetime(2024, 1, 15, 12, 0)
    assert isoformat_utc(naive) == "2024-01-15T12:00:00+00:00"
    assert isoformat_utc(None) is None
    assert serialize_object_for_json({"at": naive}) == {"at": "2024-01-15T12:00:00+00:00"}
    parsed = json.loads(json.dumps({"at": naive}, cls=CustomJSONEncoder))
    assert parsed["at"] == "2024-01-15T12:00:00+00:00"


def test_aware_datetime_keeps_offset() -> None:
    aware = datetime(2024, 1, 15, 12, 0, tzinfo=timezone.utc)
    assert isoformat_utc(aware) == "2024-01-15T12:00:00+00:00"
