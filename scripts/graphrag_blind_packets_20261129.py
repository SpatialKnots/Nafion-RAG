"""Export source packets for pairwise review with a separate operator key."""

from __future__ import annotations

import argparse
import hmac
import json
import re
from pathlib import Path
from secrets import token_hex
from typing import Any

from app.generation.optimized_preparation import EVIDENCE_MARKER
from app.generation.providers import Evidence, _clean_generation_evidence_text
from scripts.graphrag_closed_pilot_intake_20261128 import PublicQuestion, PublicQuestions, digest, write

VERSION = "graphrag_blind_packets_v1"
NO_PACKET = {
    "service_refused": "refused",
    "request_exceeds_limit": "budget_exceeded",
    "technical_error": "technical_error",
}


def packet_view(
    question: PublicQuestion, packet: dict[str, Any], directory: Path, arm: str, limit: int, scope: set[str],
) -> tuple[dict[str, Any], dict[str, Any]]:
    stem = f"{question.case_id}_{arm}"
    request_path = directory / f"{stem}.unsent.json"
    decision = packet["decision"]
    if packet["limit_bytes"] != limit:
        raise ValueError(f"{stem}: packet limit differs from the run")
    provenance: dict[str, Any] = {"decision": decision, "citation_ids": packet.get("citation_ids")}
    if decision in NO_PACKET:
        if request_path.exists() or packet.get("request_sha256") is not None:
            raise ValueError(f"{stem}: a non-delivered outcome carries a request")
        return {"status": NO_PACKET[decision], "citations": []}, provenance
    if decision != "packet_admitted" or packet.get("service_admitted") is not True:
        raise ValueError(f"{stem}: unsupported or inconsistent packet decision")

    raw = request_path.read_bytes()
    request_sha256 = digest(raw)
    if len(raw) != packet["serialized_bytes"] or len(raw) > limit or request_sha256 != packet["request_sha256"]:
        raise ValueError(f"{stem}: request size or checksum differs")
    trace_raw = (directory / f"{stem}.trace.json").read_bytes()
    trace = json.loads(trace_raw)
    request = json.loads(raw)
    ids = packet["citation_ids"]
    prepared = trace["prepared"]["evidence"]
    evidence = {row["citation_id"]: Evidence(**row) for row in prepared}
    schema_ids = request["response_format"]["schema"]["$defs"]["_Claim"]["properties"]["citation_ids"]["items"]["enum"]
    if (not ids or len(set(ids)) != len(ids) or len(evidence) != len(prepared)
            or schema_ids != ids or not set(ids) <= evidence.keys()
            or trace["options"]["question"] != question.question):
        raise ValueError(f"{stem}: selected source IDs or question differ")
    prompt = request["messages"][1]["content"]
    _, marker, rendered = prompt.partition(f"\n\nQuestion:\n{question.question}{EVIDENCE_MARKER}")
    blocks = rendered.split("\n\n")
    if not marker or len(blocks) != len(ids):
        raise ValueError(f"{stem}: question or evidence blocks differ")

    citations = []
    for index, (citation_id, block) in enumerate(zip(ids, blocks, strict=True), start=1):
        row = evidence[citation_id]
        header = (f"[{citation_id}] title={row.title!r}; doi={row.doi!r}; "
                  f"pages={row.page_start}-{row.page_end}; source_type={row.source_type}\n")
        text = _clean_generation_evidence_text(row.text)
        if not text or block != header + text or (scope and row.article_id not in scope):
            raise ValueError(f"{stem}: serialized source differs or is out of scope")
        citations.append({"number": index, "article_id": row.article_id, "title": row.title, "doi": row.doi,
                          "page_start": row.page_start, "page_end": row.page_end, "text": text})
    provenance.update(request_sha256=request_sha256, trace_sha256=digest(trace_raw))
    return {"status": "delivered", "citations": citations}, provenance


def blind_packets(
    questions_raw: bytes, summary_path: Path, arms: tuple[str, str], seed: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if arms[0] == arms[1] or any(not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,11}", arm) for arm in arms):
        raise ValueError("Expected two distinct safe arm identifiers")
    questions = PublicQuestions.model_validate_json(questions_raw)
    summary_raw = summary_path.read_bytes()
    summary = json.loads(summary_raw)
    questions_sha256 = digest(questions_raw)
    cases = [row.case_id for row in questions.questions]
    if (summary["questions_sha256"] != questions_sha256 or not cases or len(set(cases)) != len(cases)
            or set(summary["outcomes"]) != set(cases)):
        raise ValueError("Questions differ from the registered run")
    limit = summary["request_limit_bytes"]
    if type(limit) is not int or limit <= 0:
        raise ValueError("Invalid context byte limit")

    ordering = sorted(cases, key=lambda case: hmac.digest(seed.encode(), case.encode(), "sha256"))
    first_arm_on_left = set(ordering[::2])
    reviewer: dict[str, Any] = {"version": VERSION, "collection": questions.collection, "pairs": []}
    key: dict[str, Any] = {"version": VERSION, "seed": seed, "questions_sha256": questions_sha256,
                          "run_summary_sha256": digest(summary_raw), "pairs": {}}
    for question in questions.questions:
        case = question.case_id
        row = summary["outcomes"][case]
        scope = set(row["scope_article_ids"])
        expected_scope = {str(article) for article in question.scope_article_ids}
        if expected_scope and scope != expected_scope:
            raise ValueError(f"{case}: source scope differs from the question")
        pair_arms = arms if case in first_arm_on_left else arms[::-1]
        variants: dict[str, dict[str, Any]] = {}
        key["pairs"][case] = {}
        for label, arm in zip(("1", "2"), pair_arms, strict=True):
            view, provenance = packet_view(question, row["arms"][arm]["packet"], summary_path.parent, arm, limit, scope)
            variants[label] = view
            key["pairs"][case][label] = {"arm": arm, **provenance}
        reviewer["pairs"].append({"case_id": case, "question": question.question,
                                  "scope_article_ids": sorted(scope), "variants": variants})
    return reviewer, key


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--questions", type=Path, required=True)
    parser.add_argument("--summary", type=Path, required=True)
    parser.add_argument("--arms", nargs=2, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed", help="Reuse the operator key seed to reproduce the assignment.")
    args = parser.parse_args()
    reviewer, key = blind_packets(args.questions.read_bytes(), args.summary, tuple(args.arms), args.seed or token_hex(32))
    args.output.mkdir(parents=True, exist_ok=False)
    review_path = args.output / "reviewer.json"
    write(review_path, reviewer)
    write(args.output / "operator_key.json", {**key, "reviewer_sha256": digest(review_path.read_bytes())})


if __name__ == "__main__":
    main()
