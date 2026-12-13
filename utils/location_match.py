"""
Deterministic candidate-vs-job location fit.

LLM-judged location fit is unreliable on exactly the cases that are pure
string/geography facts: "NY" vs "New York City", Hoboken vs NYC, a plain
string "Remote". This module decides those cases with normalization rules
(city aliases, state name<->abbreviation, curated same-metro groups) so the
score is 100% reproducible for a given input. Genuinely ambiguous matches
(same state, distant cities) return level ``same_state`` and are left for
the caller to refine (e.g. with the advisory decision model) — this module
never guesses beyond its facts.

Levels, best first: ``exact`` > ``metro`` > ``remote`` > ``same_state`` >
``same_country`` > ``different_country`` > ``unknown``. Remote roles are
ranked by the caller-visible score (0.9 same-country), not by level order.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set, Tuple

# =============================================================================
# NORMALIZATION TABLES
# =============================================================================

_STATE_NAME_TO_ABBREV: Dict[str, str] = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR",
    "california": "CA", "colorado": "CO", "connecticut": "CT", "delaware": "DE",
    "district of columbia": "DC", "florida": "FL", "georgia": "GA",
    "hawaii": "HI", "idaho": "ID", "illinois": "IL", "indiana": "IN",
    "iowa": "IA", "kansas": "KS", "kentucky": "KY", "louisiana": "LA",
    "maine": "ME", "maryland": "MD", "massachusetts": "MA", "michigan": "MI",
    "minnesota": "MN", "mississippi": "MS", "missouri": "MO", "montana": "MT",
    "nebraska": "NE", "nevada": "NV", "new hampshire": "NH",
    "new jersey": "NJ", "new mexico": "NM", "new york": "NY",
    "north carolina": "NC", "north dakota": "ND", "ohio": "OH",
    "oklahoma": "OK", "oregon": "OR", "pennsylvania": "PA",
    "rhode island": "RI", "south carolina": "SC", "south dakota": "SD",
    "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT",
    "virginia": "VA", "washington": "WA", "west virginia": "WV",
    "wisconsin": "WI", "wyoming": "WY",
    # Territories + Canadian provinces (full names seen in free-text fields)
    "puerto rico": "PR", "guam": "GU", "virgin islands": "VI",
    "ontario": "ON", "quebec": "QC", "british columbia": "BC",
    "alberta": "AB", "manitoba": "MB", "saskatchewan": "SK",
    "nova scotia": "NS", "new brunswick": "NB", "newfoundland": "NL",
    "prince edward island": "PE",
}
_ABBREVS: Set[str] = set(_STATE_NAME_TO_ABBREV.values()) | {
    "AS", "MP", "UM", "NT", "YT", "NU",
}

_COUNTRY_ALIASES: Dict[str, str] = {
    "usa": "us", "u s": "us", "u s a": "us", "united states": "us",
    "united states of america": "us", "america": "us",
    "uk": "uk", "united kingdom": "uk", "great britain": "uk",
    "england": "uk", "scotland": "uk", "wales": "uk",
    "canada": "ca", "india": "in", "australia": "au", "germany": "de",
    "france": "fr", "netherlands": "nl", "ireland": "ie", "israel": "il",
}

_CITY_ALIASES: Dict[str, str] = {
    "nyc": "new york",
    "new york city": "new york",
    "ny": "new york",
    "la": "los angeles",
    "sf": "san francisco",
    "washington dc": "washington",
    "district of columbia": "washington",
    "st louis": "saint louis",
    "st paul": "saint paul",
}

# Same-metro city groups as (normalized_city, state_abbrev) pairs. Pairs (not
# bare city names) keep same-name cities in different states unambiguous:
# Arlington TX (Dallas metro) never matches Arlington VA (DC metro).
_METRO_GROUPS: List[Set[Tuple[str, str]]] = [
    # New York metro (crosses NY/NJ)
    {("new york", "NY"), ("brooklyn", "NY"), ("queens", "NY"), ("bronx", "NY"),
     ("staten island", "NY"), ("flushing", "NY"), ("astoria", "NY"),
     ("long island city", "NY"), ("yonkers", "NY"), ("white plains", "NY"),
     ("hoboken", "NJ"), ("jersey city", "NJ"), ("newark", "NJ"),
     ("bayonne", "NJ"), ("secaucus", "NJ"), ("weehawken", "NJ")},
    # San Francisco Bay Area
    {("san francisco", "CA"), ("oakland", "CA"), ("berkeley", "CA"),
     ("daly city", "CA"), ("san jose", "CA"), ("santa clara", "CA"),
     ("sunnyvale", "CA"), ("mountain view", "CA"), ("palo alto", "CA"),
     ("fremont", "CA"), ("hayward", "CA"), ("richmond", "CA"),
     ("walnut creek", "CA"), ("concord", "CA"), ("south san francisco", "CA")},
    # Los Angeles metro (core)
    {("los angeles", "CA"), ("pasadena", "CA"), ("burbank", "CA"),
     ("glendale", "CA"), ("long beach", "CA"), ("santa monica", "CA"),
     ("beverly hills", "CA"), ("culver city", "CA"), ("west hollywood", "CA"),
     ("torrance", "CA"), ("inglewood", "CA"), ("compton", "CA")},
    # Chicago metro
    {("chicago", "IL"), ("evanston", "IL"), ("oak park", "IL"),
     ("cicero", "IL"), ("skokie", "IL"), ("naperville", "IL"),
     ("aurora", "IL"), ("schaumburg", "IL")},
    # Boston metro
    {("boston", "MA"), ("cambridge", "MA"), ("somerville", "MA"),
     ("brookline", "MA"), ("quincy", "MA"), ("newton", "MA"),
     ("medford", "MA"), ("malden", "MA"), ("everett", "MA"), ("chelsea", "MA")},
    # Washington DC metro
    {("washington", "DC"), ("arlington", "VA"), ("alexandria", "VA"),
     ("fairfax", "VA"), ("bethesda", "MD"), ("silver spring", "MD"),
     ("takoma park", "MD"), ("hyattsville", "MD"), ("reston", "VA")},
    # Seattle metro
    {("seattle", "WA"), ("bellevue", "WA"), ("redmond", "WA"),
     ("kirkland", "WA"), ("renton", "WA"), ("tukwila", "WA"),
     ("everett", "WA"), ("tacoma", "WA")},
    # Denver metro
    {("denver", "CO"), ("aurora", "CO"), ("lakewood", "CO"),
     ("arvada", "CO"), ("westminster", "CO"), ("thornton", "CO"),
     ("centennial", "CO")},
    # Dallas-Fort Worth metroplex
    {("dallas", "TX"), ("fort worth", "TX"), ("plano", "TX"),
     ("irving", "TX"), ("garland", "TX"), ("arlington", "TX")},
]

_LEVEL_RANK: Dict[str, int] = {
    "unknown": 0,
    "different_country": 1,
    "same_country": 2,
    "same_state": 3,
    "metro": 4,
    "exact": 5,
}


def _clean(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.lower().replace(".", "").replace(",", " ").split())


def normalize_city(value: Any) -> str:
    """Canonical city key (``"NYC"``/``"New York City"`` -> ``"new york"``)."""
    cleaned = _clean(value)
    return _CITY_ALIASES.get(cleaned, cleaned)


def normalize_state(value: Any) -> str:
    """Canonical state/province key: USPS abbreviation when known."""
    cleaned = _clean(value)
    if not cleaned:
        return ""
    upper = cleaned.upper()
    if upper in _ABBREVS:
        return upper
    return _STATE_NAME_TO_ABBREV.get(cleaned, cleaned)


def normalize_country(value: Any) -> str:
    """Canonical country key (``"USA"`` -> ``"us"``, ``"United Kingdom"`` -> ``"uk"``)."""
    cleaned = _clean(value)
    if not cleaned:
        return ""
    if cleaned in _COUNTRY_ALIASES:
        return _COUNTRY_ALIASES[cleaned]
    return cleaned


def parse_location_string(value: Any) -> Dict[str, Any]:
    """
    Parse a free-text location (``"Austin, TX"``, ``"Remote - US"``).

    Returns:
        Dict with city/state/country keys and a ``remote`` flag
    """
    result: Dict[str, Any] = {"city": "", "state": "", "country": "", "remote": False}
    if not isinstance(value, str) or not value.strip():
        return result
    text = value.strip()
    if "remote" in text.lower():
        result["remote"] = True
    parts = [p.strip() for p in text.split(",") if p.strip()]
    if not parts:
        return result
    if len(parts) == 1:
        single = parts[0]
        if "remote" in single.lower():
            tail = single.lower().split("remote", 1)[-1].strip(" -–:")
            result["country"] = normalize_country(tail)
        else:
            result["city"] = normalize_city(single)
        return result
    result["city"] = normalize_city(parts[0])
    last = normalize_country(parts[-1])
    state = normalize_state(parts[-1])
    # Trailing part is a country when it normalizes as one and is not a state.
    if last and last != state and state.upper() not in _ABBREVS:
        result["country"] = last
        result["state"] = normalize_state(parts[-2]) if len(parts) > 2 else ""
    else:
        result["state"] = state
        if len(parts) > 2:
            result["country"] = last
    return result


def _is_remote_role(job: Dict[str, Any], locations: List[Dict[str, Any]]) -> bool:
    """True when the role itself is fully remote (hybrid still needs proximity)."""
    arrangement = " ".join(
        str(job.get(key) or "")
        for key in ("work_arrangement", "employment_type")
    ).lower()
    if "remote" in arrangement and "hybrid" not in arrangement:
        return True
    return any(loc.get("remote") for loc in locations)


def _same_metro(
    cand_city: str, cand_state: str, job_city: str, job_state: str
) -> bool:
    """True when both (city, state) pairs share a curated metro group."""
    cand_key = (cand_city, cand_state)
    job_key = (job_city, job_state)
    for group in _METRO_GROUPS:
        cand_in = cand_key in group or (
            not cand_state and sum(1 for c, _s in group if c == cand_city) == 1
            and any(c == cand_city for c, _s in group)
        )
        job_in = job_key in group or (
            not job_state and sum(1 for c, _s in group if c == job_city) == 1
            and any(c == job_city for c, _s in group)
        )
        if cand_in and job_in:
            # Missing-state short-circuit: only trust it when the city is
            # unambiguous across all metro groups.
            if not cand_state or not job_state:
                owners = [
                    g for g in _METRO_GROUPS
                    if any(c == cand_city for c, _ in g) or any(c == job_city for c, _ in g)
                ]
                if len(owners) != 1:
                    continue
            return True
    return False


def _display(city: str, state: str, country: str) -> str:
    parts = [p for p in (city.title(), state, country.upper() if len(country) == 2 else country) if p]
    return ", ".join(parts)


def compute_location_fit(candidate: Dict[str, Any], job: Dict[str, Any]) -> Dict[str, Any]:
    """
    Compute deterministic location fit between candidate and job dicts.

    Args:
        candidate: Profile-shaped dict (city/state/country/willing_to_relocate)
        job: Job-analysis-shaped dict (job_city/job_state/job_country,
            additional_locations, work_arrangement/employment_type)

    Returns:
        Dict with ``level``, ``score`` (float or None when unknown),
        ``viable`` (bool or None when no fact decides it), ``reason``,
        ``candidate_location``, ``matched_job_location``, ``source``.
        Scores follow the profile-matching rubric bands.
    """
    candidate = candidate if isinstance(candidate, dict) else {}
    job = job if isinstance(job, dict) else {}

    cand_city = normalize_city(candidate.get("city"))
    cand_state = normalize_state(candidate.get("state"))
    cand_country = normalize_country(candidate.get("country"))
    willing = bool(candidate.get("willing_to_relocate"))

    locations: List[Dict[str, Any]] = [
        {
            "city": normalize_city(job.get("job_city")),
            "state": normalize_state(job.get("job_state")),
            "country": normalize_country(job.get("job_country")),
            "remote": False,
        }
    ]
    additional = job.get("additional_locations")
    if isinstance(additional, list):
        locations.extend(parse_location_string(item) for item in additional)
    elif isinstance(additional, str) and additional.strip():
        locations.append(parse_location_string(additional))

    remote_role = _is_remote_role(job, locations)
    unknown: Dict[str, Any] = {
        "level": "unknown",
        "score": None,
        "viable": None,
        "reason": "Insufficient location information to decide deterministically.",
        "candidate_location": _display(cand_city, cand_state, cand_country),
        "matched_job_location": "",
        "source": "deterministic",
    }
    if remote_role:
        job_country = next((loc["country"] for loc in locations if loc["country"]), "")
        if cand_country and job_country and cand_country != job_country:
            return {
                **unknown,
                "level": "remote",
                "score": 0.7,
                "viable": True,
                "reason": "Fully remote role in a different country (timezone/work-auth may still apply).",
                "matched_job_location": "Remote",
            }
        return {
            **unknown,
            "level": "remote",
            "score": 0.9,
            "viable": True,
            "reason": "Fully remote role - no relocation or commute required.",
            "matched_job_location": "Remote",
        }

    if not (cand_city or cand_state or cand_country):
        return unknown

    best: Optional[Dict[str, Any]] = None
    for loc in locations:
        job_city, job_state, job_country = loc["city"], loc["state"], loc["country"]
        if cand_city and job_city and cand_city == job_city and (
            not cand_state or not job_state or cand_state == job_state
        ):
            verdict = ("exact", 1.0, True, "Exact city match - no relocation needed.")
        elif (
            cand_city and job_city and cand_city != job_city
            and _same_metro(cand_city, cand_state, job_city, job_state)
        ):
            verdict = ("metro", 0.9, True, "Same metro area - easy commute, no relocation needed.")
        elif cand_state and job_state and cand_state == job_state:
            verdict = ("same_state", 0.7, True, "Same state - commuting or in-state move may be feasible.")
        elif cand_country and job_country and cand_country != job_country:
            if willing:
                verdict = ("different_country", 0.4, True, "Different country - relocation required and candidate is willing.")
            else:
                verdict = ("different_country", 0.0, False, "Different country - international relocation required.")
        elif cand_country and job_country and cand_country == job_country:
            if willing:
                verdict = ("same_country", 0.55, True, "Different state, same country - relocation required, candidate willing.")
            else:
                verdict = ("same_country", 0.3, False, "Different state - relocation required, candidate not marked willing.")
        elif cand_state and job_state:
            # States known and different, countries missing on one side.
            if willing:
                verdict = ("same_country", 0.55, True, "Different state, same country - relocation required, candidate willing.")
            else:
                verdict = ("same_country", 0.3, False, "Different state - relocation required, candidate not marked willing.")
        else:
            continue
        level, score, viable, reason = verdict
        entry = {
            **unknown,
            "level": level,
            "score": score,
            "viable": viable,
            "reason": reason,
            "matched_job_location": _display(job_city, job_state, job_country),
        }
        if best is None or _LEVEL_RANK[level] > _LEVEL_RANK[best["level"]]:
            best = entry
        if level == "exact":
            break
    return best or unknown
