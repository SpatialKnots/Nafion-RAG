"""Join locked, blinded packet assessments with the operator key."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field

from scripts.graphrag_blind_packets_20261129 import VERSION as REVIEW_VERSION
from scripts.graphrag_closed_pilot_intake_20261128 import (
    EXPECTED,
    Bundle,
    Hash,
    Identifier,
    Nonblank,
    Receipt,
    Record,
    digest,
)

VERSION = "graphrag_blind_packet_ratings_v1"
LABELS: tuple[Literal["1"], Literal["2"]] = ("1", "2")
CitationNumber = Annotated[int, Field(strict=True, ge=1)]
CitationNumbers = Annotated[list[CitationNumber], Field(min_length=1)]


class CriticalError(Record):
    # The expert assigns the same ID on both sides for the same substantive error.
    error_id: Identifier
    requirement_id: Identifier | None
    explanation: Nonblank
    citation_numbers: CitationNumbers


class VariantRating(Record):
    covered_requirements: dict[Identifier, CitationNumbers]
    critical_errors: list[CriticalError]


class Ratings(Record):
    version: Literal["graphrag_blind_packet_ratings_v1"]
    reviewer_sha256: Hash
    pairs: dict[Identifier, dict[Literal["1", "2"], VariantRating]]


def score(
    reviewer_raw: bytes, key_raw: bytes, ratings_raw: bytes, cards_raw: bytes, receipt_raw: bytes,
) -> dict[str, Any]:
    reviewer = json.loads(reviewer_raw)
    key = json.loads(key_raw)
    ratings = Ratings.model_validate_json(ratings_raw)
    cards = Bundle.model_validate_json(cards_raw)
    receipt = Receipt.model_validate_json(receipt_raw)
    reviewer_sha256 = digest(reviewer_raw)
    if (reviewer.get("version") != REVIEW_VERSION or key.get("version") != REVIEW_VERSION
            or key["reviewer_sha256"] != reviewer_sha256 or ratings.reviewer_sha256 != reviewer_sha256):
        raise ValueError("Reviewer file differs from the key or sealed ratings")
    if (receipt.cards_sha256 != digest(cards_raw) or receipt.questions_sha256 != key["questions_sha256"]
            or receipt.revision != cards.revision or receipt.question_count != len(cards.questions)
            or Counter(card.expected for card in cards.questions) != EXPECTED):
        raise ValueError("Cards and operator key do not match the closed-pilot receipt")

    pairs = {row["case_id"]: row for row in reviewer["pairs"]}
    card_ids = {card.case_id for card in cards.questions}
    if (len(card_ids) != len(cards.questions) or len(pairs) != len(reviewer["pairs"])
            or not (card_ids == pairs.keys() == key["pairs"].keys() == ratings.pairs.keys())):
        raise ValueError("Case IDs differ between cards, reviewer file, key and ratings")

    cases: dict[str, Any] = {}
    table: Counter[str] = Counter({"both": 0, "A_only": 0, "G_only": 0, "neither": 0})
    critical_case_count = 0
    for card in cards.questions:
        case = card.case_id
        pair = pairs[case]
        variants = pair["variants"]
        mapping = key["pairs"][case]
        assessed = ratings.pairs[case]
        if (pair["question"] != card.question
                or set(pair["scope_article_ids"]) != {str(value) for value in card.scope_article_ids}):
            raise ValueError(f"{case}: question or scope differs from the sealed card")
        if (not (variants.keys() == mapping.keys() == assessed.keys() == set(LABELS))
                or {row["arm"] for row in mapping.values()} != {"A", "G"}):
            raise ValueError(f"{case}: expected one complete A/G pair")
        requirements = {row.requirement_id for row in card.requirements}
        if (len(requirements) != len(card.requirements)
                or bool(requirements) != (card.expected == "answerable")):
            raise ValueError(f"{case}: invalid sealed requirements")
        arms: dict[str, dict[str, Any]] = {}
        for label in LABELS:
            variant = variants[label]
            status = variant["status"]
            citations = variant["citations"]
            citation_numbers = {row["number"] for row in citations}
            if (status not in {"delivered", "refused", "budget_exceeded", "technical_error"}
                    or bool(citations) != (status == "delivered")
                    or citation_numbers != set(range(1, len(citations) + 1))):
                raise ValueError(f"{case}/{label}: invalid reviewer packet")
            rating = assessed[label]
            covered = set(rating.covered_requirements)
            errors = {item.error_id: item for item in rating.critical_errors}
            if (not covered <= requirements or len(errors) != len(rating.critical_errors)
                    or (status != "delivered" and (covered or errors))):
                raise ValueError(f"{case}/{label}: rated requirements or errors do not match the packet")
            for numbers in rating.covered_requirements.values():
                if not set(numbers) <= citation_numbers or len(set(numbers)) != len(numbers):
                    raise ValueError(f"{case}/{label}: a covered requirement has invalid citations")
            for item in errors.values():
                if (not set(item.citation_numbers) <= citation_numbers
                        or len(set(item.citation_numbers)) != len(item.citation_numbers)
                        or (requirements and item.requirement_id not in requirements)
                        or (not requirements and item.requirement_id is not None)):
                    raise ValueError(f"{case}/{label}: a critical error has invalid citations or requirement")
            arms[mapping[label]["arm"]] = {
                "packet_status": status, "covered_requirements": rating.covered_requirements,
                "missing_requirements": sorted(requirements - covered),
                "full": bool(requirements) and covered == requirements,
                "critical_errors": [item.model_dump() for item in errors.values()],
            }
        errors_a = {item["error_id"]: item["requirement_id"] for item in arms["A"]["critical_errors"]}
        errors_g = {item["error_id"]: item["requirement_id"] for item in arms["G"]["critical_errors"]}
        if any(errors_a[error_id] != errors_g[error_id] for error_id in errors_a.keys() & errors_g.keys()):
            raise ValueError(f"{case}: a shared critical error refers to different requirements")
        new_errors = sorted(errors_g.keys() - errors_a.keys())
        critical_case_count += bool(new_errors)
        if card.expected == "answerable":
            a_full, g_full = arms["A"]["full"], arms["G"]["full"]
            cell = "both" if a_full and g_full else "A_only" if a_full else "G_only" if g_full else "neither"
            table[cell] += 1
        cases[case] = {"expected": card.expected, "arms": arms, "new_critical_error_ids_in_G": new_errors}

    return {
        "stage": "evidence_packets", "inputs_sha256": {
            "reviewer": reviewer_sha256, "operator_key": digest(key_raw), "ratings": digest(ratings_raw),
            "cards": digest(cards_raw), "receipt": digest(receipt_raw),
        },
        "answerable_denominator": EXPECTED["answerable"], "expected_refusal_count": EXPECTED["refusal"],
        "paired_full_counts": dict(table), "cases_with_new_critical_errors_in_G": critical_case_count,
        "passes_expansion_threshold": table["G_only"] > 0 and table["A_only"] == 0 and critical_case_count == 0,
        "cases": cases,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("reviewer", "operator-key", "ratings", "cards", "receipt", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    result = score(*(path.read_bytes() for path in
                     (args.reviewer, args.operator_key, args.ratings, args.cards, args.receipt)))
    with args.output.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")


if __name__ == "__main__":
    main()
