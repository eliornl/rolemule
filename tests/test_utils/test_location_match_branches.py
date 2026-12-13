"""Branch coverage for utils/location_match.py parsing + verdicts."""

from __future__ import annotations

from utils.location_match import compute_location_fit, parse_location_string


class TestParseLocationString:
    def test_empty_and_non_string(self) -> None:
        empty = {"city": "", "state": "", "country": "", "remote": False}
        assert parse_location_string("") == empty
        assert parse_location_string(None) == empty
        assert parse_location_string(123) == empty

    def test_single_city(self) -> None:
        result = parse_location_string("Austin")
        assert result["city"] == "austin"

    def test_single_remote_with_country_tail(self) -> None:
        result = parse_location_string("Remote - United States")
        assert result["remote"] is True
        assert result["country"] == "us"

    def test_trailing_country_with_state_middle(self) -> None:
        result = parse_location_string("Austin, TX, United States")
        assert result["city"] == "austin"
        assert result["state"] == "TX"
        assert result["country"] == "us"

    def test_city_state_only(self) -> None:
        result = parse_location_string("Austin, Texas")
        assert result["city"] == "austin"
        assert result["state"] == "TX"


class TestComputeLocationFitBranches:
    def test_additional_locations_string_appended(self) -> None:
        fit = compute_location_fit(
            {"city": "Austin", "state": "TX", "country": "US"},
            {
                "job_city": "Denver",
                "job_state": "CO",
                "job_country": "US",
                "additional_locations": "Austin, TX",
            },
        )
        assert fit["viable"] is True

    def test_metro_ambiguous_city_falls_through(self) -> None:
        # Both cities exist in metro groups but with missing states the
        # owner check sees 2 groups -> metro match is not trusted.
        fit = compute_location_fit(
            {"city": "Astoria", "state": ""},
            {"job_city": "Chicago", "job_state": ""},
        )
        assert fit["level"] == "unknown"

    def test_same_country_willing_via_country_branch(self) -> None:
        fit = compute_location_fit(
            {"city": "Austin", "state": "TX", "country": "US", "willing_to_relocate": True},
            {"job_city": "Denver", "job_state": "CO", "job_country": "US"},
        )
        assert fit["level"] == "same_country"
        assert fit["score"] == 0.55
        assert fit["viable"] is True

    def test_same_country_willing_via_state_branch(self) -> None:
        fit = compute_location_fit(
            {"city": "Austin", "state": "TX", "willing_to_relocate": True},
            {"job_city": "Denver", "job_state": "CO"},
        )
        assert fit["level"] == "same_country"
        assert fit["score"] == 0.55
        assert fit["viable"] is True

    def test_same_city_exact_match(self) -> None:
        fit = compute_location_fit(
            {"city": "Austin", "state": "TX"},
            {"job_city": "Austin", "job_state": "TX"},
        )
        assert fit["viable"] is True


class TestParseLocationStringEdges:
    def test_commas_only_returns_defaults(self) -> None:
        result = parse_location_string(",,,")
        assert result == {"city": "", "state": "", "country": "", "remote": False}

    def test_trailing_state_words_branch(self) -> None:
        result = parse_location_string("Austin, Travis County, Earth")
        assert result["state"] == "earth"
        assert result["country"] == "earth"


class TestSameMetroAmbiguous:
    def test_ambiguous_metro_not_trusted(self) -> None:
        from utils.location_match import _same_metro

        # Aurora is in two metro groups (and Chicago's), so the stateless
        # owner check cannot trust the match and falls through.
        assert _same_metro("aurora", "", "chicago", "") is False
        assert _same_metro("new york", "", "new york", "") is True
