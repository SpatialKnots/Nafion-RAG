"""Compare lossless packaging on every saved W/D request without provider calls."""

from __future__ import annotations

import argparse
import json
import re
from hashlib import sha256
from itertools import pairwise
from pathlib import Path
from typing import Any

import fitz  # type: ignore[import-untyped]

from app.generation.providers import _clean_generation_evidence_text as clean
from app.records.schema import text_hash
from scripts.graphrag_baseline_20261126 import digest, read, write
from scripts.graphrag_matched_replay_20261126 import verify_anchors
from scripts.graphrag_packaging_20261126 import EVIDENCE_MARKER, compact, native

HEADER = re.compile(r"(?m)^\[E\d+\] title=.*\n")


def verify_round_trip(original: bytes, packed: bytes, shared: dict[str, Any]) -> None:
    old = json.loads(original)
    new = json.loads(packed)
    before, separator, body = new["messages"][1]["content"].partition(EVIDENCE_MARKER)
    evidence, boundary, detached = body.rpartition("\n\n[S1] Shared passage for ")
    _, line, quote = detached.partition("\n")
    if not separator or not boundary or not line or text_hash(quote) != shared["text_sha256"]:
        raise ValueError("Packed shared passage does not match its hash")
    first_header = HEADER.search(evidence)
    if first_header is None:
        raise ValueError("Packed request has no evidence headers")
    restored = evidence[first_header.start():].replace("\nShared passage S1 follows this text.", " " + quote)
    restored = restored.replace("Shared passage S1 precedes this text.\n", quote + " ")
    new["messages"][1]["content"] = before + separator + restored
    if new != old or native(new) != original:
        raise ValueError("Cannot restore the entire original request from its compact serialization")


def pack_case(
    matched: Path, case: dict[str, Any], pages_by_key: dict[tuple[str, int], dict[str, Any]], limit: int, output: Path,
) -> dict[str, Any]:
    case_id = case["id"]
    row: dict[str, Any] = {"id": case_id, "group": case["group"]}
    for arm in ("W", "D"):
        label = f"{case_id}_{arm}"
        folder = matched / label
        raw = (folder / "answer_request.json").read_bytes()
        trace_path = folder / "trace.json"
        trace = read(trace_path)
        preparation = trace["route"]["preparation"]
        anchors = trace["anchors"]
        verify_anchors(anchors)
        checksum = sha256(raw).hexdigest()
        metrics = case[arm]
        if checksum != metrics["request_sha256"] or len(raw) != metrics["request_bytes"]:
            raise ValueError(f"{label}: native request differs from the matched run")
        request = json.loads(raw)
        if native(request) != raw:
            raise ValueError(f"{label}: native serialization differs")
        pdfs = {anchor["article_id"]: (Path(anchor["original_pdf_path"]), anchor["original_pdf_sha256"]) for anchor in anchors}
        source_pages = {}
        for left, right in pairwise(preparation["evidence"]):
            work, number = left["article_id"], left["page_end"]
            key = (work, number)
            if work != right["article_id"] or number != right["page_start"] or work not in pdfs:
                continue
            pdf_path, pdf_sha = pdfs[work]
            page = pages_by_key[key]
            if page["layer"] != "original" or page["layer_pdf_sha256"] != pdf_sha:
                raise ValueError("The shared page is outside the registered original PDF layer")
            with fitz.open(pdf_path) as pdf:
                raw_page = pdf[number - 1].get_text("text")
            if text_hash(raw_page) != page["page_text_sha256"]:
                raise ValueError("Extracted shared page differs from the registered page")
            source_pages[key] = clean(raw_page)
        packed, passages = compact(request, preparation, source_pages)
        wire = native(packed)
        if passages:
            shared, = passages
            verify_round_trip(raw, wire, shared)
        elif wire != raw:
            raise ValueError(f"{label}: request changed without a shared passage")
        before = request["messages"][1]["content"].partition(EVIDENCE_MARKER)[2]
        after = packed["messages"][1]["content"].partition(EVIDENCE_MARKER)[2]
        coverage = []
        for anchor in anchors:
            quote = clean(anchor["raw_quote"])
            present_before = quote in before
            present_after = quote in after
            if not quote or present_before != anchor["whole_quote_in_current_prompt"] or present_before != present_after:
                raise ValueError(f"{label}: exact anchor coverage changed on PDF page {anchor['pdf_page']}")
            coverage.append({"page": anchor["pdf_page"], "complete_quote_before": present_before,
                             "complete_quote_after": present_after, "quote_sha256": text_hash(anchor["raw_quote"])})
        all_quotes = bool(coverage) and all(anchor["complete_quote_after"] for anchor in coverage)
        covered_before = len(raw) <= limit and all_quotes
        if covered_before != metrics["all_reference_quotes_within_budget"]:
            raise ValueError(f"{label}: baseline budget or coverage differs from the matched run")
        path = output / f"{label}_packed_unsent.json"
        path.write_bytes(wire)
        row[arm] = {"original_bytes": len(raw), "original_sha256": checksum, "packed_bytes": len(wire),
                    "packed_sha256": digest(path), "bytes_saved": len(raw) - len(wire),
                    "original_within_budget": len(raw) <= limit, "packed_within_budget": len(wire) <= limit,
                    "covered_before": covered_before, "covered_after": len(wire) <= limit and all_quotes,
                    "candidate_count": metrics["candidate_count"], "anchors": coverage, "shared_passages": passages,
                    "matched_trace_sha256": digest(trace_path), "original_wire_reconstructed": True,
                    "answer_measurement": "not_measured", "file": path.name}
    return row


def run(matched: Path, document_build: Path, output: Path) -> None:
    protocol_path, summary_path = matched / "protocol.json", matched / "summary.json"
    protocol, matched_summary = read(protocol_path), read(summary_path)
    cases = matched_summary["cases"]
    limit = protocol["request_limit_bytes"]
    if (len(cases) != len(protocol["cases"]) or {case["id"]: case["group"] for case in cases} != protocol["cases"]
            or limit != matched_summary["request_limit_bytes"]):
        raise ValueError("Matched summary differs from the recorded cohort or request limit")
    manifest = read(document_build)
    graph_path = Path(manifest["generation_path"])
    if manifest["generation"] != protocol["generation"] or digest(graph_path) != protocol["generation"]:
        raise ValueError("Published document generation differs from the matched run")
    graph = read(graph_path)
    pages_by_key = {(node["article_id"], node["physical_page"]): node for node in graph["nodes"] if node["kind"] == "page"}
    output.mkdir(parents=True, exist_ok=False)
    rows = [pack_case(matched, case, pages_by_key, limit, output) for case in cases]
    counts = {arm: {phase: sum(row[arm][f"covered_{phase}"] for row in rows) for phase in ("before", "after")} for arm in ("W", "D")}
    write(output / "summary.json", {"request_limit_bytes": limit, "case_count": len(rows), "coverage_counts": counts,
          "document_generation": protocol["generation"], "matched_summary_sha256": digest(summary_path),
          "matched_protocol_sha256": digest(protocol_path), "script_sha256": digest(Path(__file__)),
          "cases": rows, "external_model_calls": 0, "external_oauth_calls": 0})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matched", type=Path, required=True)
    parser.add_argument("--document-build", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.matched, args.document_build, args.output)
