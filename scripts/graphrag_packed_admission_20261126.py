"""Replay current answer admission on packed Sanginov citations without dispatch."""

from __future__ import annotations

import argparse
import json
import socket
from pathlib import Path
from typing import Any
from unittest.mock import patch

from app.generation.optimized_preparation import SNAPSHOT_VERSION, UnsentProvider, inspect_package, replay_service
from app.generation.providers import Evidence
from app.generation.providers import _clean_generation_evidence_text as clean
from scripts.graphrag_baseline_20261126 import canonical, deny_network, digest, read, write
from scripts.graphrag_matched_replay_20261126 import REQUEST_BYTES_LIMIT
from scripts.graphrag_packaging_20261126 import EVIDENCE_MARKER, native
from scripts.graphrag_s2_budget_20261126 import stored_citation, verify_pages
from scripts.graphrag_scientific_replay_20261126 import CASES


def review_arm(
    replay: Path, packed: Path, case_id: str, arm: str, info: dict[str, Any],
    required: dict[str, dict[str, Any]], by_anchor: dict[str, set[str]], nodes: dict[str, dict[str, Any]], article_id: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    folder = replay / f"{case_id}_{arm}"
    trace_path, raw_path = folder / "trace.json", folder / "answer_request_unsent.json"
    if digest(trace_path) != info["source_trace_sha256"] or digest(raw_path) != info["original_sha256"]:
        raise ValueError("Archived source trace or original request changed")
    trace, original = read(trace_path), raw_path.read_bytes()
    saved_path = packed / info["file"]
    if digest(saved_path) != info["packed_sha256"]:
        raise ValueError("Archived packed request changed")
    raw_request = json.loads(original)
    provider = UnsentProvider(credentials="offline-only", scope="GIGACHAT_API_PERS",
                              model=raw_request["model"], max_tokens=raw_request["max_tokens"], timeout_seconds=1)
    for row in trace["prepared"]["evidence"]:
        stored_citation(Evidence(**row), nodes[f"chunk:{row['chunk_id']}"], article_id)
    full_ids = [row["citation_id"] for row in trace["prepared"]["evidence"]]
    _, baseline = replay_service(trace, full_ids)
    previous = trace["prepared"]["metadata"]["evidence_adequacy"]
    if canonical(baseline) != canonical(previous) or not baseline["adequate"]:
        raise ValueError("Original service admission diagnostic was not reproduced")
    selected = info["retained_ids"]
    body, report = inspect_package(trace, selected, provider, REQUEST_BYTES_LIMIT, required, by_anchor)
    if (body != saved_path.read_bytes() or report["decision"] != "packet_admitted"
            or report["service_reason"] != baseline["reason"] or report["required_citations"] != info["required_citations"]):
        raise ValueError("Packed request or admission differs from the archived pair")
    controls = {"trace": trace, "full_ids": full_ids, "selected": selected, "provider": provider,
                "required": required, "by_anchor": by_anchor, "original": original, "packed": body, "report": report}
    return {"case": case_id, "arm": arm, "archived_service_admitted": baseline["adequate"],
            "archived_service_reason": baseline["reason"], "full_service_diagnostics_reproduced": True,
            "packed_request_reproduced": True, **report}, controls


def run_controls(s1: dict[str, Any], s2: dict[str, Any]) -> dict[str, Any]:
    def check(state: dict[str, Any], ids: list[str], limit: int) -> tuple[bytes | None, dict[str, Any]]:
        return inspect_package(state["trace"], ids, state["provider"], limit, state["required"], state["by_anchor"])

    protocol_ids = s1["report"]["required_citations"]["shared_measurement_protocol"]
    without_protocol = [key for key in s1["selected"] if key not in protocol_ids]
    body, lost = check(s1, without_protocol, REQUEST_BYTES_LIMIT)
    if (body is not None or lost["decision"] != "required_spans_missing" or lost["serialized_bytes"] is not None
            or lost["missing"] != ["shared_measurement_protocol"] or not lost["required_citations"]["result"]):
        raise ValueError("A candidate missing only the protocol reached serialization")

    corrupted = json.loads(s1["packed"])
    prefix, marker, evidence = corrupted["messages"][1]["content"].partition(EVIDENCE_MARKER)
    quote = clean(s1["required"]["shared_measurement_protocol"]["quote"])
    corrupted["messages"][1]["content"] = prefix + marker + evidence.replace(quote, "")
    with patch("app.generation.optimized_preparation.capture", return_value=native(corrupted)):
        body, serialization_loss = check(s1, s1["selected"], REQUEST_BYTES_LIMIT)
    if (body is not None or serialization_loss["decision"] != "required_spans_missing_in_request"
            or serialization_loss["missing"] != ["shared_measurement_protocol"]):
        raise ValueError("Final serialization lost a required span without blocking")

    body, oversized = check(s2, s2["full_ids"], REQUEST_BYTES_LIMIT)
    if (body is not None or oversized["decision"] != "request_exceeds_limit"
            or oversized["serialized_bytes"] != len(s2["original"])):
        raise ValueError("Oversized original escaped the final byte check")
    body, refused = check(s1, [], REQUEST_BYTES_LIMIT)
    if body is not None or refused["decision"] != "service_refused" or refused["serialized_bytes"] is not None:
        raise ValueError("Service refusal allowed a request")

    exact = len(s2["packed"])
    body, inclusive = check(s2, s2["selected"], exact)
    if body != s2["packed"] or inclusive["decision"] != "packet_admitted":
        raise ValueError("A request equal to the ceiling was refused")
    body, below = check(s2, s2["selected"], exact - 1)
    if body is not None or below["decision"] != "request_exceeds_limit":
        raise ValueError("A request one byte over the ceiling was admitted")
    return {"missing_protocol_S1_D": lost, "protocol_lost_in_serialization_S1_D": serialization_loss,
            "oversized_original_S2_D": oversized, "empty_evidence_S1_D": refused,
            "exact_ceiling_S2_D": inclusive, "one_byte_over_S2_D": below}


def snapshot_entry(state: dict[str, Any], *, include_protocol_control: bool) -> dict[str, Any]:
    variants = {"packed": state["selected"], "unpacked": state["full_ids"]}
    if include_protocol_control:
        protocol_ids = state["report"]["required_citations"]["shared_measurement_protocol"]
        variants["missing_protocol"] = [key for key in state["selected"] if key not in protocol_ids]
        variants["empty"] = []
    saved = state["trace"]
    trace = {"options": saved["options"], "plan": saved["plan"],
             "prepared": {key: saved["prepared"][key] for key in ("retrieval", "evidence")},
             "candidates": {key: saved["candidates"][key] for key in ("seeds", "selection_input")}}
    return {"trace": trace, "model": state["provider"].model, "max_tokens": state["provider"].max_tokens,
            "required": state["required"], "covering_chunks": {name: sorted(state["by_anchor"][name]) for name in state["required"]},
            "variants": variants, "packed_sha256": state["report"]["request_sha256"]}


def run(replay: Path, packed: Path, document_build: Path, scientific_record: Path, output: Path, *,
        export_snapshot: bool = False) -> None:
    replay_summary = read(replay / "summary.json")
    packed_summary = read(packed / "summary.json")
    if (packed_summary["source_summary_sha256"] != digest(replay / "summary.json")
            or packed_summary["limit_bytes"] != REQUEST_BYTES_LIMIT
            or packed_summary["document_generation"] != replay_summary["document_generation"]):
        raise ValueError("Packed summary does not bind to the original replay or byte ceiling")
    cases = packed_summary["cases"]
    if [case["case"] for case in cases] != list(CASES):
        raise ValueError("Packed case cohort differs from the open protocol")
    names = tuple(dict.fromkeys(name for _, _, required in CASES.values() for name in required))
    anchors, nodes, by_anchor = verify_pages(replay, document_build, scientific_record, replay_summary, names)
    if anchors != packed_summary["required_anchors"]:
        raise ValueError("Packed required spans differ from the registered PDF")
    rows = []
    controls = {}
    snapshot: dict[str, dict[str, Any]] = {}
    with (patch.object(socket.socket, "connect", deny_network), patch.object(socket.socket, "connect_ex", deny_network)):
        for case in cases:
            case_id = case["case"]
            required = {name: anchors[name] for name in CASES[case_id][2]}
            for arm in ("D", "G"):
                record, state = review_arm(replay, packed, case_id, arm, case["arms"][arm], required, by_anchor, nodes,
                                           replay_summary["article_id"])
                rows.append(record)
                if export_snapshot:
                    snapshot.setdefault(case_id, {})[arm] = snapshot_entry(state, include_protocol_control=case_id == "S1_range_method")
                if arm == "D" and case_id in ("S1_range_method", "S2_endpoints"):
                    controls[case_id] = state
        checks = run_controls(controls["S1_range_method"], controls["S2_endpoints"])
    output.mkdir(parents=True, exist_ok=False)
    write(output / "summary.json", {"document_generation": replay_summary["document_generation"],
          "packed_summary_sha256": digest(packed / "summary.json"), "replay_summary_sha256": digest(replay / "summary.json"),
          "script_sha256": digest(Path(__file__)), "cases": rows, "controls": checks,
          "external_oauth_calls": 0, "external_model_calls": 0, "answers_measured": False})
    if export_snapshot:
        write(output / "prepare_snapshot.json", {"version": SNAPSHOT_VERSION, "cases": snapshot,
              "document_generation": replay_summary["document_generation"],
              "admission_summary_sha256": digest(output / "summary.json")})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("replay", "packed", "document-build", "scientific-record", "output"):
        parser.add_argument(f"--{flag}", type=Path, required=True)
    parser.add_argument("--export-snapshot", action="store_true", help="Export the verified server-owned HTTP replay snapshot")
    args = parser.parse_args()
    run(args.replay, args.packed, args.document_build, args.scientific_record, args.output, export_snapshot=args.export_snapshot)
