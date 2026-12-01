"""Build byte-bounded, unsent requests from the registered open Sanginov D/G replay."""

from __future__ import annotations

import argparse
import json
import socket
from itertools import combinations
from pathlib import Path
from typing import Any
from unittest.mock import patch

import fitz  # type: ignore[import-untyped]

from app.generation.optimized_preparation import UnsentProvider, capture
from app.generation.providers import Evidence
from app.generation.providers import _clean_generation_evidence_text as clean
from app.records.schema import text_hash
from scripts.graphrag_baseline_20261126 import deny_network, digest, read, write
from scripts.graphrag_matched_replay_20261126 import CANDIDATE_LIMIT, REQUEST_BYTES_LIMIT
from scripts.graphrag_packaging_20261126 import EVIDENCE_MARKER, native
from scripts.graphrag_scientific_replay_20261126 import CASES

CASE = "S2_endpoints"


def verify_pages(
    replay: Path, build_path: Path, science_path: Path, summary: dict[str, Any], names: tuple[str, ...],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, set[str]]]:
    manifest, science = read(build_path), read(science_path)
    generation_path = Path(manifest["generation_path"])
    generation = summary["document_generation"]
    if (generation != manifest["generation"] or digest(generation_path) != generation
            or science["document_generation"] != generation or digest(science_path) != summary["scientific_record_sha256"]):
        raise ValueError("Graph or scientific record differs from the replay")
    graph = read(generation_path)
    nodes = {row["id"]: row for row in graph["nodes"]}
    anchor_index = read(replay / "anchors.json")
    anchors = {name: anchor_index["anchors"][name] for name in names}
    page_numbers = sorted({anchor["page"] for anchor in anchors.values()})
    article_id, pdf_sha = summary["article_id"], summary["original_pdf_sha256"]
    page_nodes = {row["physical_page"]: row for row in nodes.values()
                  if row["kind"] == "page" and row["article_id"] == article_id}
    pdf = Path(science["evidence"]["result"]["original_pdf_path"])
    if science["article_id"] != article_id or anchor_index["pdf_sha256"] != pdf_sha or digest(pdf) != pdf_sha:
        raise ValueError("Source PDF identity differs from the registered original")
    with fitz.open(pdf) as handle:
        pages = {number: handle[number - 1].get_text("text") for number in page_numbers}
    for number, page in pages.items():
        page_node = page_nodes[number]
        if (page_node["layer"] != "original" or page_node["layer_pdf_sha256"] != pdf_sha
                or text_hash(page) != page_node["page_text_sha256"]):
            raise ValueError(f"Physical page {number} differs from the registered original layer")
    if digest(pdf) != pdf_sha:
        raise ValueError("Original PDF changed during extraction")

    by_anchor: dict[str, set[str]] = {}
    for name, anchor in anchors.items():
        page, page_node = pages[anchor["page"]], page_nodes[anchor["page"]]
        quote = page[anchor["start"]:anchor["end"]]
        if (anchor["article_id"] != article_id or not 0 <= anchor["start"] < anchor["end"] <= len(page) or not quote.strip()
                or anchor["page_sha256"] != page_node["page_text_sha256"] or anchor["quote"] != quote
                or anchor["quote_sha256"] != text_hash(quote)):
            raise ValueError(f"Source span differs: {name}")
        record = science["evidence"].get(name)
        if record is not None and (anchor["page"], anchor["start"], anchor["end"], anchor["quote_sha256"]) != (
            record["page_number"], record["start"], record["end"], record["quote_sha256"],
        ):
            raise ValueError(f"Source span differs from the archived scientific record: {name}")
        by_anchor[name] = {nodes[edge["from"]]["chunk_id"] for edge in graph["edges"] if edge["kind"] == "chunk_page"
            and edge["to"] == page_node["id"]
            and any(span["start"] <= anchor["start"] < anchor["end"] <= span["end"] for span in edge["spans"])}
    return anchors, nodes, by_anchor


def stored_citation(item: Evidence, node: dict[str, Any], article_id: str) -> None:
    if (item.article_id != article_id or node["article_id"] != article_id
            or node["reported_pages"] != [item.page_start, item.page_end] or node["source_type"] != item.source_type
            or node["layer"] != "original" or node["source_binding"] != "exact"
            or node["text_sha256"] != text_hash(item.text)):
        raise ValueError(f"Citation {item.citation_id} differs from its registered original chunk")


def pack_arm(
    folder: Path, metrics: dict[str, Any], article_id: str, output: Path, limit: int,
    anchors: dict[str, dict[str, Any]], nodes: dict[str, dict[str, Any]], by_anchor: dict[str, set[str]],
) -> dict[str, Any]:
    trace_path, raw_path = folder / "trace.json", folder / "answer_request_unsent.json"
    trace, raw = read(trace_path), raw_path.read_bytes()
    request = json.loads(raw)
    opts = trace["options"]
    if ((opts["answer_style"], opts["answer_language"]) != ("claims", "ru") or native(request) != raw
            or len(raw) != metrics["native_bytes"] or not metrics["all_required_in_final_evidence"]):
        raise ValueError(f"{folder.name}: source request differs from the replay")
    evidence = [Evidence(**row) for row in trace["prepared"]["evidence"]]
    if not 1 <= len(evidence) <= CANDIDATE_LIMIT or len({row.citation_id for row in evidence}) != len(evidence):
        raise ValueError("Expected a bounded list of unique citations")
    for item in evidence:
        stored_citation(item, nodes[f"chunk:{item.chunk_id}"], article_id)

    required_ids: dict[str, set[str]] = {}
    for name, anchor in anchors.items():
        for coverage in (trace["coverage"][name], metrics["coverage"][name]):
            if (coverage["page"], coverage["quote_sha256"], coverage["native_request"]) != (
                anchor["page"], anchor["quote_sha256"], True,
            ):
                raise ValueError(f"Source requirement differs from the archived request coverage: {name}")
        quote = clean(anchor["quote"])
        matching_ids = {item.citation_id for item in evidence if item.chunk_id in by_anchor[name] and quote in clean(item.text)}
        if not matching_ids:
            raise ValueError(f"No verified source citation for required span: {name}")
        required_ids[name] = matching_ids

    provider = UnsentProvider(credentials="local-placeholder", scope="GIGACHAT_API_PERS",
                              model=request["model"], max_tokens=request["max_tokens"], timeout_seconds=1)
    if capture(provider, opts["question"], evidence) != raw:
        raise ValueError(f"{folder.name}: full input fails native byte-for-byte replay")

    trials = []
    winner: tuple[list[str], bytes] | None = None
    minimum_covered_bytes = len(raw)
    for count in range(len(evidence), 0, -1):
        for subset in combinations(evidence, count):
            ids = [item.citation_id for item in subset]
            if not all(choices.intersection(ids) for choices in required_ids.values()):
                continue
            wire = capture(provider, opts["question"], list(subset))
            packed = json.loads(wire)
            allowed_citations = packed["response_format"]["schema"]["$defs"]["_Claim"]["properties"]["citation_ids"]["items"]["enum"]
            prefix, marker, body = packed["messages"][1]["content"].partition(EVIDENCE_MARKER)
            if (allowed_citations != ids or f"Allowed citation_ids values (exact strings): {json.dumps(ids)}." not in prefix
                    or not marker or any(clean(anchor["quote"]) not in body for anchor in anchors.values())):
                raise ValueError("Serialized request loses the citation contract or a required quote")
            trials.append({"citation_ids": ids, "bytes": len(wire), "within_limit": len(wire) <= limit})
            minimum_covered_bytes = min(minimum_covered_bytes, len(wire))
            if winner is None and len(wire) <= limit:
                winner = (ids, wire)
    report = {"original_bytes": len(raw), "original_sha256": digest(raw_path), "source_trace_sha256": digest(trace_path),
              "full_request_reproduced": True, "trials": trials, "required_source_spans_verified": True,
              "minimum_covered_subset_bytes": minimum_covered_bytes}
    if winner is None:
        return {**report, "status": "no_feasible_whole_citation_subset"}
    ids, wire = winner
    path = output / f"{folder.name}_packed_unsent.json"
    path.write_bytes(wire)
    return {**report, "status": "within_limit", "packed_bytes": len(wire), "packed_sha256": digest(path),
            "bytes_saved": len(raw) - len(wire), "bytes_below_limit": limit - len(wire), "retained_ids": ids,
            "required_citations": {name: [key for key in ids if key in choices]
                                   for name, choices in required_ids.items()},
            "omitted": [{"citation_id": item.citation_id, "chunk_id": item.chunk_id,
                         "pages": [item.page_start, item.page_end], "text_sha256": text_hash(item.text)}
                        for item in evidence if item.citation_id not in ids], "file": path.name}


def pack_case(
    replay: Path, case: dict[str, Any], article_id: str, output: Path, limit: int, anchors: dict[str, dict[str, Any]],
    nodes: dict[str, dict[str, Any]], by_anchor: dict[str, set[str]],
) -> dict[str, Any]:
    case_id = case["id"]
    required = {name: anchors[name] for name in case["required_anchors"]}
    arms = {arm: pack_arm(replay / f"{case_id}_{arm}", case[arm], article_id, output, limit,
                         required, nodes, by_anchor) for arm in ("D", "G")}
    same_result = all(row["status"] == "within_limit" for row in arms.values()) and (
        (output / arms["D"]["file"]).read_bytes() == (output / arms["G"]["file"]).read_bytes())
    return {"case": case_id, "arms": arms, "packed_requests_equal": same_result}


def run(replay: Path, document_build: Path, scientific_record: Path, output: Path, *, all_open: bool = False) -> None:
    summary = read(replay / "summary.json")
    expected = {case_id: values[2] for case_id, values in CASES.items() if all_open or case_id == CASE}
    cases = [row for row in summary["cases"] if all_open or row["id"] == CASE]
    limit = summary["request_limit_bytes"]
    if (limit != REQUEST_BYTES_LIMIT or len(cases) != len(expected)
            or {row["id"]: tuple(row["required_anchors"]) for row in cases} != expected):
        raise ValueError("Unexpected source requirements, case cohort or byte limit")
    names = tuple(dict.fromkeys(name for required in expected.values() for name in required))
    anchors, nodes, by_anchor = verify_pages(replay, document_build, scientific_record, summary, names)
    output.mkdir(parents=True, exist_ok=False)
    with (patch.object(socket.socket, "connect", deny_network), patch.object(socket.socket, "connect_ex", deny_network)):
        results = [pack_case(replay, case, summary["article_id"], output, limit, anchors, nodes, by_anchor) for case in cases]
    payload = {"cases": results} if all_open else results[0]
    write(output / "summary.json", {**payload, "limit_bytes": limit, "article_id": summary["article_id"],
          "document_generation": summary["document_generation"], "source_summary_sha256": digest(replay / "summary.json"),
          "script_sha256": digest(Path(__file__)), "required_anchors": anchors,
          "policy": "maximize number of full original citations including every required span, then preserve earlier ranks",
          "answer_measurement": "not_measured", "external_oauth_calls": 0, "external_model_calls": 0})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("replay", "document-build", "scientific-record", "output"):
        parser.add_argument(f"--{flag}", type=Path, required=True)
    parser.add_argument("--all-open", action="store_true", help="Run all four open cases instead of S2 alone")
    args = parser.parse_args()
    run(args.replay, args.document_build, args.scientific_record, args.output, all_open=args.all_open)
