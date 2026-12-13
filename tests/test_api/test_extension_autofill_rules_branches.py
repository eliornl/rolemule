"""Branch coverage for api/extension_autofill_rules.py deterministic helpers."""

from __future__ import annotations

from types import SimpleNamespace

from api.extension_autofill_models import AutofillFieldIn, AutofillSelectOption
from api.extension_autofill_rules import (
    _central_office_relocation_answer,
    _country_display_name,
    _education_field_value,
    _in_office_answer,
    _is_consent_ack_label,
    _is_yes_no_option_set,
    _years_experience_answer,
    build_deterministic_raw_assignments,
    deterministic_value_for_field,
)


def _field(label, options=None, **kw):
    return AutofillFieldIn(
        field_uid="0",
        tag="select" if options else "input",
        input_type=None if options else "text",
        label_text=label,
        options=[AutofillSelectOption(text=o, value=o) for o in options] if options else None,
        **kw,
    )


class TestCountryDisplayName:
    def test_code_mapping_and_passthrough(self) -> None:
        assert _country_display_name("US") == "United States"
        assert _country_display_name("usa") == "United States"
        assert _country_display_name("United States") == "United States"
        assert _country_display_name("France") == "France"
        assert _country_display_name(None) is None
        assert _country_display_name("  ") is None


class TestYesNoOptionSet:
    def test_variants(self) -> None:
        assert _is_yes_no_option_set([]) is False
        assert _is_yes_no_option_set(["Yes", "No"]) is True
        assert _is_yes_no_option_set(["Yes.", "No!"]) is True
        assert _is_yes_no_option_set(["Yes, and I currently live in NYC", "No"]) is False
        assert _is_yes_no_option_set(["Maybe"]) is False


class TestEducationFieldValue:
    PROF = {
        "education": [
            {"degree_type": "BS", "major": "CS", "school": "MIT"},
            {"degree": "MS", "field_of_study": "Math", "institution": "State U"},
        ]
    }

    def test_kind_fallback_keys(self) -> None:
        f = _field("Degree")
        assert _education_field_value(f, self.PROF, kind="degree", index=0) == "BS"
        assert _education_field_value(f, self.PROF, kind="degree", index=1) == "MS"
        assert _education_field_value(f, self.PROF, kind="discipline", index=0) == "CS"
        assert _education_field_value(f, self.PROF, kind="discipline", index=1) == "Math"
        assert _education_field_value(f, self.PROF, kind="school", index=0) == "MIT"
        assert _education_field_value(f, self.PROF, kind="school", index=1) == "State U"

    def test_out_of_range_bad_kind_and_non_string(self) -> None:
        f = _field("Degree")
        assert _education_field_value(f, self.PROF, kind="degree", index=9) is None
        assert _education_field_value(f, self.PROF, kind="bogus", index=0) is None
        assert (
            _education_field_value(f, {"education": [{"degree": 123}]}, kind="degree", index=0)
            is None
        )
        assert _education_field_value(f, {}, kind="degree", index=0) is None


class TestConsentAckLabel:
    def test_all_branches(self) -> None:
        assert _is_consent_ack_label("") is False
        assert _is_consent_ack_label("EEO statement about race") is False
        assert _is_consent_ack_label("Subscribe to our newsletter") is False
        assert _is_consent_ack_label("I acknowledge the work location expectations") is True
        assert _is_consent_ack_label("By checking this box I agree to allow processing") is True
        assert _is_consent_ack_label("How did you hear about us?") is False


CENTRAL = "If not local to a central office, are you willing to relocate?"


class TestCentralOfficeRelocation:
    def test_in_metro_commuting_pick(self) -> None:
        out = _central_office_relocation_answer(
            _field(CENTRAL, ["I am currently commuting distance", "No, not willing to relocate"]),
            {"city": "Brooklyn", "state": "NY", "willing_to_relocate": False},
        )
        assert out == "I am currently commuting distance"

    def test_in_metro_local_pick(self) -> None:
        out = _central_office_relocation_answer(
            _field(CENTRAL, ["I am currently local to a central office", "No"]),
            {"city": "Brooklyn", "state": "NY", "willing_to_relocate": False},
        )
        assert out == "I am currently local to a central office"

    def test_willing_picks_yes_then_relocate_wording(self) -> None:
        prof = {"city": "Austin", "state": "TX", "willing_to_relocate": True}
        assert (
            _central_office_relocation_answer(
                _field(CENTRAL, ["Yes, willing to relocate", "No"]), prof
            )
            == "Yes, willing to relocate"
        )
        assert (
            _central_office_relocation_answer(
                _field(CENTRAL, ["Relocation assistance needed", "No"]), prof
            )
            == "Relocation assistance needed"
        )

    def test_not_willing_picks_no_option(self) -> None:
        out = _central_office_relocation_answer(
            _field(CENTRAL, ["I am not willing to relocate", "Yes"]),
            {"city": "Austin", "state": "TX", "willing_to_relocate": False},
        )
        assert out == "I am not willing to relocate"

    def test_non_matching_label_returns_none(self) -> None:
        assert (
            _central_office_relocation_answer(
                _field("How did you hear about us?", ["Yes"]), {"city": "Austin"}
            )
            is None
        )


class TestYearsExperienceAnswer:
    def test_threshold_yes_no(self) -> None:
        f = _field("5+ years of experience required", ["Yes", "No"])
        assert _years_experience_answer(f, {"years_experience": 3}) == "No"
        assert _years_experience_answer(f, {"years_experience": 5}) == "Yes"

    def test_range_exact_and_nearest(self) -> None:
        f = _field("Years of experience", ["1-2", "3-4", "5-7"])
        assert _years_experience_answer(f, {"years_experience": 6}) == "5-7"
        f2 = _field("Years of experience", ["1-2", "8-10"])
        assert _years_experience_answer(f2, {"years_experience": 5}) == "1-2"

    def test_missing_and_junk_years(self) -> None:
        f = _field("Years of experience")
        assert _years_experience_answer(f, {}) is None
        assert _years_experience_answer(f, {"years_experience": "abc"}) is None


class TestInOfficeAnswer:
    def test_nyc_commute_answer(self) -> None:
        out = _in_office_answer(
            _field("Are you able to commute to our NYC office?", ["Yes", "No"]),
            {"city": "Queens", "state": "NY"},
        )
        assert out == "Yes"

    def test_metro_without_options_returns_nyc(self) -> None:
        out = _in_office_answer(
            _field("Will you work in person in our central office?"),
            {"city": "Brooklyn", "state": "NY"},
        )
        assert out == "NYC"

    def test_unrelated_label_returns_none(self) -> None:
        assert _in_office_answer(_field("Favorite color?"), {"city": "Austin"}) is None


class TestDeterministicLoopFallbacks:
    def _ns_field(self, uid, label):
        return SimpleNamespace(
            field_uid=uid,
            tag="input",
            input_type="text",
            label_text=label,
            placeholder=None,
            aria_label=None,
            name_attr=None,
            id_attr=None,
            required=False,
            max_length=None,
            options=None,
        )

    def test_education_index_fallback_increments(self) -> None:
        # Fields without duplicate_label_index fall back to per-kind counters
        # in build_deterministic_raw_assignments (degree values are aligned
        # to ATS dropdown labels, e.g. BS -> Bachelor's Degree).
        bundle = {
            "profile": {
                "education": [
                    {"degree": "BS", "field_of_study": "CS", "institution": "MIT"},
                    {"degree": "MS", "field_of_study": "Math", "institution": "State U"},
                ]
            }
        }
        fields = [
            self._ns_field("1", "Degree"),
            self._ns_field("2", "Degree"),
            self._ns_field("3", "Major"),
            self._ns_field("4", "Field of study"),
            self._ns_field("5", "School"),
            self._ns_field("6", "University"),
        ]
        out = build_deterministic_raw_assignments(fields, bundle)  # type: ignore[arg-type]
        by_uid = {row["field_uid"]: row["value"] for row in out}
        assert by_uid.get("1") == "Bachelor's Degree"
        assert by_uid.get("2") == "Master of Science (MS)"
        assert by_uid.get("3") == "CS"
        assert by_uid.get("4") == "Math"
        assert by_uid.get("5") == "MIT"
        assert by_uid.get("6") == "State U"

    def test_deterministic_website_value(self) -> None:
        bundle = {
            "profile": {
                "portfolio_url": "https://jane.example.com",
                "github_url": "https://github.com/jane",
            }
        }
        val = deterministic_value_for_field(
            _field("Personal website"), bundle  # type: ignore[arg-type]
        )
        assert val == "https://jane.example.com"


class TestRemainingRulesBranches:
    def test_country_code_unknown_passthrough_upper(self):
        from api.extension_autofill_rules import _country_display_name

        assert _country_display_name("XX") == "XX"

    def test_country_is_us_unknown_returns_none(self):
        from api.extension_autofill_rules import _country_is_us

        assert _country_is_us(None) is None
        assert _country_is_us("") is None
        assert _country_is_us("US") is True

    def test_salary_expectations_answer_variants(self):
        from api.extension_autofill_rules import _salary_expectations_answer

        f = _field("Salary expectations")
        assert (
            _salary_expectations_answer({"desired_salary_range": {"min": "abc"}}, f)
            is None
        )
        assert (
            _salary_expectations_answer({"desired_salary_range": {"min": 100000}}, f)
            == "100000"
        )
        assert (
            _salary_expectations_answer({"desired_salary_range": {"max": 150000}}, f)
            == "150000"
        )
        assert (
            _salary_expectations_answer(
                {"desired_salary_range": {"min": 100000, "max": 150000}}, f
            )
            == "100000-150000"
        )
        assert (
            _salary_expectations_answer(
                {"desired_salary_range": {"min": 100000, "max": 100000}}, f
            )
            == "100000"
        )

    def test_form_has_middle_name_field_false(self):
        from api.extension_autofill_rules import _form_has_middle_name_field

        assert _form_has_middle_name_field([_field("First name")]) is False
        assert _form_has_middle_name_field([]) is False
        assert _form_has_middle_name_field([_field("Middle name")]) is True

    def test_central_second_pick_no_option(self):
        out = _central_office_relocation_answer(
            _field(CENTRAL, ["No, I am not local", "Yes"]),
            {"city": "Brooklyn", "state": "NY", "willing_to_relocate": False},
        )
        assert out == "No, I am not local"

    def test_years_yes_no_without_threshold(self):
        f = _field("Years of experience", ["Yes", "No"])
        assert _years_experience_answer(f, {"years_experience": 3}) == "Yes"
        assert _years_experience_answer(f, {"years_experience": 0}) == "No"

    def test_in_office_central_metro_fallback_nyc(self):
        out = _in_office_answer(
            _field(
                "Will you work in-person from our central office?",
                ["SF", "LA"],
            ),
            {"city": "Brooklyn", "state": "NY", "willing_to_relocate": False},
        )
        assert out == "NYC"

    def test_in_office_central_willing_returns_yes(self):
        out = _in_office_answer(
            _field(
                "Will you work in-person from our central office?",
                ["Maybe"],
            ),
            {"city": "Austin", "state": "TX", "willing_to_relocate": True},
        )
        assert out == "Yes"

    def test_in_office_no_options_willing_and_not(self):
        f = _field("Will you work in-person?")
        assert (
            _in_office_answer(f, {"willing_to_relocate": True}) == "Yes"
        )
        assert (
            _in_office_answer(f, {"willing_to_relocate": False}) == "No"
        )

    def test_in_office_final_yes_no_picks(self):
        f_yes = _field(
            "Will you work in-person?",
            ["Yes, I can start immediately", "No"],
        )
        assert (
            _in_office_answer(f_yes, {"willing_to_relocate": True})
            == "Yes, I can start immediately"
        )
        f_no = _field("Will you work in-person?", ["No way", "Yes"])
        assert (
            _in_office_answer(f_no, {"willing_to_relocate": False}) == "No way"
        )

    def test_loop_website_fallback_for_tel_input(self):
        bundle = {"profile": {"portfolio_url": "https://jane.example.com"}}
        field = SimpleNamespace(
            field_uid="w1",
            tag="input",
            input_type="tel",
            label_text="Website",
            placeholder=None,
            aria_label=None,
            name_attr=None,
            id_attr=None,
            required=False,
            max_length=None,
            options=None,
        )
        out = build_deterministic_raw_assignments([field], bundle)  # type: ignore[arg-type]
        by_uid = {row["field_uid"]: row["value"] for row in out}
        assert by_uid.get("w1") == "https://jane.example.com"


class TestCountryHelpersBranches:
    def test_country_display_name_space_passthrough(self):
        from api.extension_autofill_rules import _country_display_name, _country_is_us

        assert _country_display_name("South Korea") == "South Korea"
        assert _country_display_name("XX") == "XX"
        assert _country_is_us("123") is None
        assert _country_is_us("France") is False
