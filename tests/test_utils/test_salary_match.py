"""Unit tests for utils.salary_match (deterministic salary fit)."""

from utils.salary_match import parse_salary_range, parse_salary_value, salary_fit


class TestParseSalaryValue:
    def test_plain_and_formatted(self):
        assert parse_salary_value(120000) == 120000
        assert parse_salary_value("$120,000") == 120000
        assert parse_salary_value("120k") == 120000
        assert parse_salary_value("$1.5M") == 1500000

    def test_hourly_monthly_annualized(self):
        assert parse_salary_value("$60/hr") == 60 * 2080
        assert parse_salary_value("10k/mo") == 120000

    def test_invalid(self):
        assert parse_salary_value(None) is None
        assert parse_salary_value("competitive") is None
        assert parse_salary_value(True) is None
        assert parse_salary_value({"min": 1}) is None


class TestParseSalaryRange:
    def test_dict_range(self):
        assert parse_salary_range({"min": 100000, "max": 140000}) == (100000, 140000)
        assert parse_salary_range({"min": "100k", "max": "140k"}) == (100000, 140000)
        assert parse_salary_range({"min": 100000}) == (100000, 100000)
        assert parse_salary_range({}) is None
        assert parse_salary_range({"min": "N/A", "max": None}) is None

    def test_string_range(self):
        assert parse_salary_range("$120k-$150k") == (120000, 150000)
        assert parse_salary_range("$120,000 - $150,000") == (120000, 150000)
        assert parse_salary_range("$135,000") == (135000, 135000)

    def test_reversed_bounds_normalized(self):
        assert parse_salary_range({"min": 150000, "max": 120000}) == (120000, 150000)


class TestSalaryFit:
    def test_midpoint_within(self):
        fit = salary_fit({"min": 100000, "max": 140000}, {"min": 110000, "max": 130000})
        assert fit["assessment"] == "WITHIN_RANGE"
        assert fit["score"] == 0.9

    def test_partial_overlap(self):
        fit = salary_fit({"min": 100000, "max": 120000}, {"min": 118000, "max": 128000})
        assert fit["assessment"] == "WITHIN_RANGE"
        assert fit["score"] == 0.7

    def test_offer_above_desired(self):
        fit = salary_fit({"min": 90000, "max": 100000}, {"min": 110000, "max": 120000})
        assert fit["assessment"] == "ABOVE_RANGE"
        assert fit["score"] == 0.9

    def test_offer_just_below(self):
        fit = salary_fit({"min": 100000, "max": 120000}, {"min": 80000, "max": 95000})
        assert fit["assessment"] == "BELOW_RANGE"
        assert fit["score"] == 0.5

    def test_offer_far_below(self):
        fit = salary_fit({"min": 100000, "max": 120000}, {"min": 60000, "max": 70000})
        assert fit["assessment"] == "BELOW_RANGE"
        assert fit["score"] == 0.35

    def test_unparseable_either_side(self):
        assert salary_fit(None, {"min": 1, "max": 2}) is None
        assert salary_fit({"min": 1, "max": 2}, "competitive pay") is None
        assert salary_fit({}, {}) is None

    def test_string_inputs(self):
        fit = salary_fit("$100k-$140k", "$120k-$150k")
        assert fit["assessment"] == "WITHIN_RANGE"
        assert fit["desired_range"] == (100000, 140000)
