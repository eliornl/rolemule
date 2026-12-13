"""Unit tests for utils.location_match (deterministic location fit)."""

from utils.location_match import (
    compute_location_fit,
    normalize_city,
    normalize_country,
    normalize_state,
    parse_location_string,
)


def _cand(city=None, state=None, country=None, willing=False):
    return {
        "city": city,
        "state": state,
        "country": country,
        "willing_to_relocate": willing,
    }


def _job(city=None, state=None, country=None, additional=None, arrangement=None):
    return {
        "job_city": city,
        "job_state": state,
        "job_country": country,
        "additional_locations": additional or [],
        "work_arrangement": arrangement,
    }


class TestNormalization:
    def test_city_aliases(self):
        assert normalize_city("NYC") == "new york"
        assert normalize_city("New York City") == "new york"
        assert normalize_city("New York") == "new york"
        assert normalize_city("LA") == "los angeles"
        assert normalize_city("Washington, D.C.") == "washington"
        assert normalize_city(None) == ""
        assert normalize_city(42) == ""

    def test_state_name_and_abbrev_agree(self):
        assert normalize_state("NY") == normalize_state("New York") == "NY"
        assert normalize_state("texas") == "TX"
        assert normalize_state("District of Columbia") == "DC"

    def test_country_aliases(self):
        assert normalize_country("USA") == normalize_country("United States") == "us"
        assert normalize_country("United Kingdom") == "uk"
        assert normalize_country("Canada") == "ca"


class TestParseLocationString:
    def test_city_state(self):
        parsed = parse_location_string("Austin, TX")
        assert parsed["city"] == "austin"
        assert parsed["state"] == "TX"

    def test_city_state_country(self):
        parsed = parse_location_string("Toronto, ON, Canada")
        assert parsed["city"] == "toronto"
        assert parsed["state"] == "ON"
        assert parsed["country"] == "ca"

    def test_remote(self):
        parsed = parse_location_string("Remote - US")
        assert parsed["remote"] is True
        assert parsed["country"] == "us"

    def test_non_string(self):
        assert parse_location_string(None)["city"] == ""
        assert parse_location_string(5)["city"] == ""


class TestExactAndMetro:
    def test_ny_user_ny_job_exact_via_aliases(self):
        """The headline case: user address NY, job in NY -> exact match."""
        fit = compute_location_fit(
            _cand("New York", "NY", "USA"),
            _job("NYC", "New York", "United States"),
        )
        assert fit["level"] == "exact"
        assert fit["score"] == 1.0
        assert fit["viable"] is True

    def test_hoboken_to_nyc_is_metro_not_relocation(self):
        fit = compute_location_fit(
            _cand("Hoboken", "NJ", "USA"),
            _job("New York", "NY", "USA"),
        )
        assert fit["level"] == "metro"
        assert fit["score"] == 0.9
        assert fit["viable"] is True

    def test_oakland_to_san_francisco_is_metro(self):
        fit = compute_location_fit(
            _cand("Oakland", "CA", "USA"),
            _job("San Francisco", "CA", "USA"),
        )
        assert fit["level"] == "metro"

    def test_arlington_tx_vs_arlington_va_is_not_metro(self):
        """Same city name, different states/metros: must NOT claim metro."""
        fit = compute_location_fit(
            _cand("Arlington", "TX", "USA"),
            _job("Arlington", "VA", "USA"),
        )
        assert fit["level"] == "same_country"
        assert fit["score"] == 0.3

    def test_same_city_name_different_state_is_not_exact(self):
        fit = compute_location_fit(
            _cand("Springfield", "IL", "USA"),
            _job("Springfield", "MO", "USA"),
        )
        assert fit["level"] != "exact"


class TestRemoteAndRelocation:
    def test_fully_remote_any_distance(self):
        fit = compute_location_fit(
            _cand("Austin", "TX", "USA"),
            _job("Seattle", "WA", "USA", arrangement="Remote"),
        )
        assert fit["level"] == "remote"
        assert fit["score"] == 0.9
        assert fit["viable"] is True

    def test_hybrid_is_not_fully_remote(self):
        fit = compute_location_fit(
            _cand("Austin", "TX", "USA"),
            _job("Seattle", "WA", "USA", arrangement="Hybrid"),
        )
        assert fit["level"] == "same_country"

    def test_remote_different_country_scores_lower(self):
        fit = compute_location_fit(
            _cand("London", None, "UK"),
            _job("Berlin", None, "Germany", arrangement="Remote"),
        )
        assert fit["level"] == "remote"
        assert fit["score"] == 0.7
        assert fit["viable"] is True

    def test_onsite_different_country_not_willing_is_blocker(self):
        fit = compute_location_fit(
            _cand("Austin", "TX", "USA", willing=False),
            _job("London", None, "UK", arrangement="Onsite"),
        )
        assert fit["level"] == "different_country"
        assert fit["score"] == 0.0
        assert fit["viable"] is False

    def test_onsite_different_country_willing(self):
        fit = compute_location_fit(
            _cand("Austin", "TX", "USA", willing=True),
            _job("London", None, "UK", arrangement="Onsite"),
        )
        assert fit["score"] == 0.4
        assert fit["viable"] is True

    def test_same_state_different_city(self):
        fit = compute_location_fit(
            _cand("Buffalo", "NY", "USA"),
            _job("New York", "NY", "USA"),
        )
        assert fit["level"] == "same_state"
        assert fit["score"] == 0.7

    def test_additional_location_can_match(self):
        fit = compute_location_fit(
            _cand("Denver", "CO", "USA"),
            _job("Chicago", "IL", "USA", additional=["Austin, TX", "Denver, CO"]),
        )
        assert fit["level"] == "exact"
        assert fit["matched_job_location"] == "Denver, CO"

    def test_remote_additional_location(self):
        fit = compute_location_fit(
            _cand("Austin", "TX", "USA"),
            _job("Seattle", "WA", "USA", additional=["Remote - US"]),
        )
        assert fit["level"] == "remote"


class TestUnknown:
    def test_no_candidate_location(self):
        fit = compute_location_fit(_cand(), _job("New York", "NY", "USA"))
        assert fit["level"] == "unknown"
        assert fit["score"] is None
        assert fit["viable"] is None

    def test_no_job_location(self):
        fit = compute_location_fit(_cand("New York", "NY", "USA"), _job())
        assert fit["level"] == "unknown"

    def test_non_dict_inputs(self):
        fit = compute_location_fit(None, None)
        assert fit["level"] == "unknown"
