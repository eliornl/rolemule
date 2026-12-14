"""Tests for GET /api/v1/profile/llm-usage (legacy alias removed)."""

from unittest.mock import patch

import pytest


class TestLlmUsageEndpoint:
    """LLM usage counters — any authenticated user; empty shape on failure."""

    @pytest.mark.asyncio
    async def test_llm_usage_requires_auth(self, api_client):
        resp = await api_client.get("/api/v1/profile/llm-usage")
        assert resp.status_code == 401

    @pytest.mark.asyncio
    async def test_llm_usage_authenticated_returns_totals(self, authed_client):
        resp = await authed_client.get("/api/v1/profile/llm-usage")
        assert resp.status_code == 200
        body = resp.json()
        assert isinstance(body["by_model"], dict)
        assert isinstance(body["total_calls"], int)
        assert isinstance(body["total_input_tokens"], int)
        assert isinstance(body["total_output_tokens"], int)

    @pytest.mark.asyncio
    async def test_llm_usage_legacy_alias(self, authed_client):
        resp = await authed_client.get("/api/profile/llm-usage")
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_llm_usage_stats_failure_returns_empty_shape(self, authed_client):
        with patch(
            "utils.llm.client.get_llm_usage_stats",
            side_effect=RuntimeError("boom"),
        ):
            resp = await authed_client.get("/api/v1/profile/llm-usage")
        assert resp.status_code == 200
        assert resp.json() == {
            "by_model": {},
            "total_calls": 0,
            "total_input_tokens": 0,
            "total_output_tokens": 0,
            "total_tokens": 0,
            "total_cached_tokens": 0,
        }
