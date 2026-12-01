"""Technical controls for the paired expansion rule and blinded rating inputs."""

from __future__ import annotations

import json
from typing import Any

import pytest

from scripts.graphrag_blind_packets_20261129 import VERSION as REVIEW_VERSION
from scripts.graphrag_closed_pilot_intake_20261128 import VERSION as PILOT_VERSION
from scripts.graphrag_closed_pilot_intake_20261128 import digest
from scripts.graphrag_score_blind_packets_20261129 import VERSION, score

Inputs = tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]


def raw(value: dict[str, Any]) -> bytes:
    return json.dumps(value, sort_keys=True).encode()


@pytest.fixture
def pilot() -> Inputs:
    reviewer: dict[str, Any] = {"version": REVIEW_VERSION, "pairs": []}
    key: dict[str, Any] = {"version": REVIEW_VERSION, "questions_sha256": digest(b"questions"), "pairs": {}}
    ratings: dict[str, Any] = {"version": VERSION, "pairs": {}}
    cards: dict[str, Any] = {"version": PILOT_VERSION, "revision": "technical_fixture",
                             "annotated_on": "2026-11-29", "questions": []}
    for index in range(12):
        case = f"control_{index}"
        answerable = index < 10
        question = f"Technical fixture {index}"
        cards["questions"].append({
            "case_id": case, "question": question, "language": "en", "work_group": case,
            "expected": "answerable" if answerable else "refusal", "scope_article_ids": [],
            "requirements": [{"requirement_id": "required", "required_fact_and_binding": "fixture fact",
                              "units_and_rounding": "", "supporting_groups": [["fixture_span"]],
                              "incompatible_bindings": []}] if answerable else [],
            "spans": [], "allowed_partial": "", "refusal": None,
        })
        statuses = ("delivered", "delivered") if answerable else ("refused", "budget_exceeded")
        variants = {label: {"status": status, "citations": [{"number": 1}] if status == "delivered" else []}
                    for label, status in zip(("1", "2"), statuses, strict=True)}
        if index == 8:
            variants["2"] = {"status": "technical_error", "citations": []}
        reviewer["pairs"].append({"case_id": case, "question": question, "scope_article_ids": [], "variants": variants})
        arms = ("A", "G") if index % 2 == 0 else ("G", "A")
        key["pairs"][case] = {label: {"arm": arm} for label, arm in zip(("1", "2"), arms, strict=True)}
        ratings["pairs"][case] = {
            label: {"covered_requirements": {"required": [1]} if index < 6 or (index == 6 and arm == "G") else {},
                    "critical_errors": []}
            for label, arm in zip(("1", "2"), arms, strict=True)
        }
    return reviewer, key, ratings, cards


def assess(pilot: Inputs) -> dict[str, Any]:
    reviewer, key, ratings, cards = pilot
    reviewer_raw, cards_raw = raw(reviewer), raw(cards)
    review_sha256 = digest(reviewer_raw)
    receipt = {"version": PILOT_VERSION, "revision": cards["revision"], "cards_sha256": digest(cards_raw),
               "questions_sha256": key["questions_sha256"], "question_count": 12, "known_work_overlap_count": 0,
               "corpus_sha256": digest(b"fixture corpus"), "development_register_sha256": digest(b"fixture register")}
    return score(reviewer_raw, raw({**key, "reviewer_sha256": review_sha256}),
                 raw({"reviewer_sha256": review_sha256, **ratings}), cards_raw, raw(receipt))


def critical(error_id: str = "wrong_material") -> dict[str, Any]:
    return {"error_id": error_id, "requirement_id": "required", "explanation": "fixture mismatch",
            "citation_numbers": [1]}


def test_retains_denominator_and_refusal_statuses(pilot: Inputs) -> None:
    result = assess(pilot)
    assert result["answerable_denominator"] == 10
    assert result["expected_refusal_count"] == 2
    assert result["paired_full_counts"] == {"both": 6, "A_only": 0, "G_only": 1, "neither": 3}
    assert result["cases"]["control_8"]["arms"]["G"]["packet_status"] == "technical_error"
    assert result["cases"]["control_10"]["arms"]["A"]["packet_status"] == "refused"
    assert result["cases"]["control_10"]["arms"]["G"]["packet_status"] == "budget_exceeded"
    assert result["passes_expansion_threshold"] is True


@pytest.mark.parametrize("change", ["lose_full", "no_gain", "new_critical"])
def test_any_failed_expansion_condition_blocks_the_threshold(pilot: Inputs, change: str) -> None:
    ratings = pilot[2]["pairs"]
    if change == "lose_full":
        ratings["control_0"]["2"]["covered_requirements"] = {}
    elif change == "no_gain":
        ratings["control_6"]["2"]["covered_requirements"] = {}
    else:
        ratings["control_1"]["1"]["critical_errors"] = [critical()]
    result = assess(pilot)
    assert result["passes_expansion_threshold"] is False
    if change == "new_critical":
        assert result["cases_with_new_critical_errors_in_G"] == 1


def test_shared_error_is_not_new(pilot: Inputs) -> None:
    variants = pilot[2]["pairs"]["control_0"]
    for label in ("1", "2"):
        variants[label]["critical_errors"] = [critical()]
    result = assess(pilot)
    assert result["cases_with_new_critical_errors_in_G"] == 0
    assert result["passes_expansion_threshold"] is True


@pytest.mark.parametrize(("change", "diagnostic"), [
    ("bad_rating_hash", "sealed ratings"),
    ("missing_variant", "complete A/G pair"),
    ("missing_citation", "covered requirement has invalid citations"),
    ("coverage_for_undelivered", "rated requirements or errors"),
    ("unknown_requirement", "rated requirements or errors"),
    ("bad_critical_citation", "critical error has invalid citations"),
])
def test_rejects_inconsistent_inputs(pilot: Inputs, change: str, diagnostic: str) -> None:
    ratings = pilot[2]
    first = ratings["pairs"]["control_0"]
    if change == "bad_rating_hash":
        ratings["reviewer_sha256"] = digest(b"wrong reviewer")
    elif change == "missing_variant":
        del first["2"]
    elif change == "missing_citation":
        first["1"]["covered_requirements"] = {"required": [2]}
    elif change == "coverage_for_undelivered":
        ratings["pairs"]["control_8"]["2"]["covered_requirements"] = {"required": [1]}
    elif change == "unknown_requirement":
        first["1"]["covered_requirements"] = {"unknown": [1]}
    else:
        first["1"]["critical_errors"] = [{**critical(), "citation_numbers": [2]}]
    with pytest.raises(ValueError, match=diagnostic):
        assess(pilot)
