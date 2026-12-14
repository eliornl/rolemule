"""Golden LLM eval harness for the job-analyzer -> profile-matching pipeline.

Runs JobAnalyzerAgent + ProfileMatchingAgent over JSON fixtures in
``tests/eval/fixtures/`` and scores the outputs against each fixture's
``expected`` block with :func:`score_case` (pure, no LLM calls).

Tier forcing: ``WorkflowContext`` carries ONLY the BYOK key
(``user_api_key``). Provider/model travel in workflow *state*:
``llm_provider`` plus ``workflow_preferences["preferred_model"]``.
``utils.llm_preferences.resolve_llm_context`` reads the model from state
and honors it only when credentials are ready (a BYOK key is present, or
the provider is ``ollama``) AND the model is in the provider allowlist
(``utils.llm.models.is_valid_model_for_provider``). A requested model
outside the allowlist silently falls back to the provider default, so
both tiers can end up identical — the runner warns when that happens.

Usage:
    EVAL_LLM_API_KEY=... venv/bin/python scripts/llm_eval.py --provider gemini
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

CHECK_NAMES = (
    "job_title_contains",
    "company_contains",
    "required_skills_any",
    "recommendation_in",
    "score_in_band",
)


def _contains(haystack: Any, needle: Any) -> bool:
    """Case-insensitive substring check; non-strings/missing never match."""
    if not isinstance(haystack, str) or not isinstance(needle, str):
        return False
    needle = needle.strip()
    if not needle:
        return False
    return needle.lower() in haystack.lower()


def _skill_present(expected_skill: str, actual_lower: List[str]) -> bool:
    """True when a required skill appears (exact or substring either way)."""
    wanted = expected_skill.strip().lower()
    if not wanted:
        return False
    return any(wanted == a or wanted in a or a in wanted for a in actual_lower)


def _overall_score(profile_matching: Any) -> Optional[float]:
    """Extract the overall fit score, tolerating key variants.

    The live agent writes ``final_scores.overall_match_score`` (plus a
    top-level ``overall_score`` mirror); ``overall_fit`` is accepted too
    so fixtures written against either name score correctly.
    """
    if not isinstance(profile_matching, dict):
        return None
    candidates: List[Any] = []
    final_scores = profile_matching.get("final_scores")
    if isinstance(final_scores, dict):
        candidates.extend(
            [
                final_scores.get("overall_fit"),
                final_scores.get("overall_match_score"),
                final_scores.get("overall_score"),
            ]
        )
    candidates.extend(
        [profile_matching.get("overall_score"), profile_matching.get("overall_fit")]
    )
    for candidate in candidates:
        if candidate is None or isinstance(candidate, bool):
            continue
        try:
            return float(candidate)
        except (TypeError, ValueError):
            continue
    return None


def score_case(
    expected: Any, job_analysis: Any, profile_matching: Any
) -> Dict[str, Any]:
    """Score one eval case. Pure function — no I/O, no LLM calls.

    Checks fail closed: a missing expectation, missing output, or
    unparseable value fails that check. Missing/``None`` outputs make
    every check False (accuracy 0.0).

    Returns:
        ``{"checks": {name: bool}, "accuracy": float 0..1, "passed": bool}``
        where ``passed`` means every check passed.
    """
    exp: Dict[str, Any] = expected if isinstance(expected, dict) else {}
    analysis: Dict[str, Any] = job_analysis if isinstance(job_analysis, dict) else {}
    matching: Dict[str, Any] = (
        profile_matching if isinstance(profile_matching, dict) else {}
    )

    # Title / company substrings (case-insensitive).
    check_title = _contains(analysis.get("job_title"), exp.get("job_title_contains"))
    check_company = _contains(
        analysis.get("company_name"), exp.get("company_contains")
    )

    # Skills: at least half of the expected skills present in the
    # extracted required_skills (case-insensitive; boundary: exactly
    # half counts as a pass).
    expected_skills = exp.get("required_skills_any")
    actual_skills = analysis.get("required_skills")
    check_skills = False
    if (
        isinstance(expected_skills, list)
        and expected_skills
        and isinstance(actual_skills, list)
    ):
        actual_lower = [
            str(s).strip().lower() for s in actual_skills if s is not None
        ]
        wanted = [str(s) for s in expected_skills if str(s).strip()]
        if wanted:
            present = sum(
                1 for skill in wanted if _skill_present(skill, actual_lower)
            )
            check_skills = present * 2 >= len(wanted)

    # Recommendation membership (case-insensitive).
    executive_summary = matching.get("executive_summary")
    recommendation = (
        executive_summary.get("recommendation")
        if isinstance(executive_summary, dict)
        else None
    )
    allowed = exp.get("recommendation_in")
    check_recommendation = False
    if isinstance(recommendation, str) and isinstance(allowed, list) and allowed:
        check_recommendation = recommendation.strip().upper() in {
            str(a).strip().upper() for a in allowed
        }

    # Overall fit within [score_min, score_max]; missing score fails.
    score = _overall_score(matching)
    check_score = False
    score_min = exp.get("score_min")
    score_max = exp.get("score_max")
    if score is not None and score_min is not None and score_max is not None:
        try:
            check_score = float(score_min) <= score <= float(score_max)
        except (TypeError, ValueError):
            check_score = False

    checks = {
        "job_title_contains": bool(check_title),
        "company_contains": bool(check_company),
        "required_skills_any": bool(check_skills),
        "recommendation_in": bool(check_recommendation),
        "score_in_band": bool(check_score),
    }
    accuracy = sum(checks.values()) / len(checks) if checks else 0.0
    return {
        "checks": checks,
        "accuracy": accuracy,
        "passed": bool(checks) and all(checks.values()),
    }


def _actual_models(before: Dict[str, Any], after: Dict[str, Any]) -> List[str]:
    """Model keys whose call count increased between two usage snapshots."""
    used: List[str] = []
    before_models = before.get("by_model") if isinstance(before, dict) else None
    after_models = after.get("by_model") if isinstance(after, dict) else None
    if not isinstance(after_models, dict):
        return used
    for key, entry in after_models.items():
        prior = 0
        if isinstance(before_models, dict):
            prior_entry = before_models.get(key) or {}
            if isinstance(prior_entry, dict):
                prior = int(prior_entry.get("calls") or 0)
        now = int(entry.get("calls") or 0) if isinstance(entry, dict) else 0
        if now > prior:
            used.append(key)
    return used


def _load_fixtures(fixtures_dir: Path) -> List[Dict[str, Any]]:
    fixtures: List[Dict[str, Any]] = []
    for path in sorted(fixtures_dir.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("name", path.stem)
            fixtures.append(data)
    return fixtures


async def _run_case(
    *,
    client: Any,
    fixture: Dict[str, Any],
    tier: str,
    model: str,
    provider: str,
    api_key: Optional[str],
) -> Dict[str, Any]:
    """Run analyzer -> matching for one fixture x tier; never raises."""
    from agents.job_analyzer import JobAnalyzerAgent
    from agents.profile_matching import ProfileMatchingAgent
    from workflows.state_schema import WorkflowContext, create_initial_state

    name = str(fixture.get("name") or "case")
    expected = fixture.get("expected") if isinstance(fixture.get("expected"), dict) else {}
    result: Dict[str, Any] = {
        "case": name,
        "tier": tier,
        "model": model,
        "models_used": [],
        "accuracy": 0.0,
        "passed": False,
        "checks": {check: False for check in CHECK_NAMES},
        "error": None,
    }
    try:
        env_key = api_key if provider != "ollama" else None
        ctx = WorkflowContext(user_api_key=env_key)
        session_id = "eval-" + re.sub(r"[^A-Za-z0-9_-]+", "-", f"{name}-{tier}")
        state = create_initial_state(
            user_id="eval",
            session_id=session_id,
            user_profile=fixture.get("user_profile") or {},
            job_input_data={
                "input_method": "manual",
                "job_content": fixture.get("job_content") or "",
            },
            workflow_preferences={"preferred_model": model},
            llm_provider=provider,
        )

        before: Dict[str, Any] = {}
        get_stats = getattr(client, "get_usage_stats", None)
        if callable(get_stats):
            try:
                before = get_stats() or {}
            except Exception:
                before = {}

        analyzer = JobAnalyzerAgent(gemini_client=client)
        partial = await analyzer.process(state, ctx)
        if isinstance(partial, dict):
            state.update(partial)

        matching_agent = ProfileMatchingAgent()
        partial = await matching_agent.process(state, ctx)
        if isinstance(partial, dict):
            state.update(partial)

        if callable(get_stats):
            try:
                result["models_used"] = _actual_models(before, get_stats() or {})
            except Exception:
                result["models_used"] = []

        scored = score_case(
            expected, state.get("job_analysis"), state.get("profile_matching")
        )
        result.update(scored)
    except Exception as exc:  # per-case isolation: record and continue
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


async def _run(args: argparse.Namespace) -> int:
    from utils.llm.client import get_llm_client
    from utils.llm.models import (
        default_model_for_provider,
        is_valid_model_for_provider,
        lite_model_for_provider,
    )

    provider = str(args.provider).strip().lower()
    quality_model = args.quality_model or default_model_for_provider(provider)
    lite_model = (
        args.lite_model or lite_model_for_provider(provider) or quality_model
    )
    tier_models: Dict[str, str] = {"lite": lite_model, "quality": quality_model}
    tiers = list(tier_models) if args.tier == "both" else [args.tier]

    api_key = os.environ.get(args.api_key_env) or None
    if provider != "ollama" and not api_key:
        print(
            f"warning: env var {args.api_key_env} is not set; state-based "
            "preferred_model will be ignored by resolve_llm_context "
            "(credentials not ready) and calls rely on server-configured keys."
        )
    for tier in tiers:
        if not is_valid_model_for_provider(provider, tier_models[tier]):
            print(
                f"warning: {tier} model {tier_models[tier]!r} is not in the "
                f"{provider} allowlist; resolve_llm_context will drop it and "
                "use the provider default instead."
            )

    fixtures_dir = Path(args.fixtures_dir)
    if not fixtures_dir.exists():
        fallback = (
            Path(__file__).resolve().parent.parent / "tests" / "eval" / "fixtures"
        )
        if fallback.exists():
            fixtures_dir = fallback
    if not fixtures_dir.is_dir():
        print(f"error: fixtures dir not found: {fixtures_dir}")
        return 2
    fixtures = _load_fixtures(fixtures_dir)
    if not fixtures:
        print(f"error: no fixture JSON files in {fixtures_dir}")
        return 2

    client = await get_llm_client()
    results: List[Dict[str, Any]] = []
    for fixture in fixtures:
        for tier in tiers:
            row = await _run_case(
                client=client,
                fixture=fixture,
                tier=tier,
                model=tier_models[tier],
                provider=provider,
                api_key=api_key,
            )
            results.append(row)
            failed = [k for k, v in row["checks"].items() if not v]
            models_used = ", ".join(row["models_used"]) or "(cache/none)"
            print(
                f"{row['case']:<24} {tier:<8} model={row['model']} "
                f"used={models_used} accuracy={row['accuracy']:.2f} "
                f"passed={row['passed']} failed={','.join(failed) or '-'}"
            )
            if row["error"]:
                print(f"  error: {row['error']}")

    means: Dict[str, float] = {}
    for tier in tiers:
        tier_rows = [r for r in results if r["tier"] == tier]
        means[tier] = (
            sum(r["accuracy"] for r in tier_rows) / len(tier_rows) if tier_rows else 0.0
        )
        print(f"tier={tier} model={tier_models[tier]} mean_accuracy={means[tier]:.3f}")

    if args.json_out:
        payload = {
            "provider": provider,
            "tiers": {
                tier: {"model": tier_models[tier], "mean_accuracy": means[tier]}
                for tier in tiers
            },
            "results": results,
        }
        out_path = Path(args.json_out)
        if out_path.parent and not out_path.parent.exists():
            out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"wrote {out_path}")

    return 1 if any(mean < args.fail_under for mean in means.values()) else 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Golden LLM eval: job analyzer + profile matching over fixtures.",
        epilog=(
            "Tier forcing: WorkflowContext carries only the BYOK key; the "
            "model is forced via state workflow_preferences['preferred_model'] "
            "with state llm_provider=<provider>. resolve_llm_context honors "
            "it only with credentials ready (env key set, or provider=ollama) "
            "and only for allowlisted models; otherwise the provider default "
            "runs. Note both agents call generate(tier='lite'), which only "
            "downgrades further when llm_efficiency_mode='cheap' is set."
        ),
    )
    parser.add_argument("--provider", required=True, help="LLM provider (e.g. gemini, ollama)")
    parser.add_argument(
        "--api-key-env",
        default="EVAL_LLM_API_KEY",
        help="Env var holding the API key (default: EVAL_LLM_API_KEY; unused for ollama)",
    )
    parser.add_argument(
        "--quality-model",
        default=None,
        help="Quality-tier model (default: provider default via default_model_for_provider)",
    )
    parser.add_argument(
        "--lite-model",
        default=None,
        help="Lite-tier model (default: lite_model_for_provider(provider))",
    )
    parser.add_argument(
        "--tier",
        choices=["lite", "quality", "both"],
        default="both",
        help="Which tier(s) to run (default: both)",
    )
    parser.add_argument(
        "--fixtures-dir",
        default="tests/eval/fixtures",
        help="Directory of fixture JSON files (default: tests/eval/fixtures)",
    )
    parser.add_argument(
        "--fail-under",
        type=float,
        default=0.0,
        help="Exit 1 if any tier mean accuracy is below this threshold (default: 0.0)",
    )
    parser.add_argument(
        "--json-out",
        default=None,
        help="Optional path to write results JSON",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = _build_parser().parse_args(argv)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())
