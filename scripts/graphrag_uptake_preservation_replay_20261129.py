"""Audit uptake binding protection against archived mixed-index candidates and packets."""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
from typing import Any

from app.retrieval.search import SearchResult
from scripts.graphrag_baseline_20261126 import digest, read, write
from scripts.graphrag_uptake_working_index_20261127 import protect_text_binding


def score_run(root: Path) -> dict[str, Any]:
    summary_path = root / "summary.json"
    coverage_path = root / "source_coverage.json"
    archive = read(summary_path)
    coverage = read(coverage_path)["cases"]
    if (archive["cases"].keys() != coverage.keys() or archive["library_article_count"] != 22
            or archive["external_model_calls"] != 0 or archive["external_oauth_calls"] != 0):
        raise ValueError("Expected a complete offline mixed-index replay")
    counts: Counter[tuple[str, ...]] = Counter()
    results = {}
    for key, case in archive["cases"].items():
        candidates = {}
        packets = {}
        for mode in ("base", "G"):
            stem = f"{key}_{mode}"
            trace_path = root / f"{stem}.trace.json"
            trace = read(trace_path)
            candidates[mode] = [SearchResult(**row) for row in trace["candidates"]["selection_input"]]
            arm = case["arms"][mode]
            if (trace["options"]["question"] != case["question"]
                    or [row.chunk_id for row in candidates[mode]] != arm["candidate_ids"]
                    or trace["candidates"]["selection_input"][:len(trace["candidates"]["seeds"])]
                    != trace["candidates"]["seeds"]):
                raise ValueError(f"{stem}: trace does not match its archived question and candidates")
            packet = root / f"{stem}.unsent.json"
            present = packet.exists()
            if present != arm["packet_inside_limit"] or (present and not (
                packet.stat().st_size == arm["request_bytes"] <= archive["request_limit_bytes"]
            )):
                raise ValueError(f"{stem}: packet differs from archived delivery")
            spans = coverage[key]["arms"][mode]["packet_spans"]
            if present != bool(spans):
                raise ValueError(f"{stem}: source coverage is inconsistent with delivery")
            packets[mode] = {"packet": packet.name if present else None, "sha256": digest(packet) if present else None,
                             "trace_sha256": digest(trace_path), "complete": present and all(spans.values()),
                             "source_spans": spans, "reason": arm["service_reason"]}
        chosen, selection = protect_text_binding(case["question"], candidates["base"], candidates["G"])
        source = selection["source"]
        if chosen != candidates[source]:
            raise ValueError(f"{key}: replay selected an unknown list")
        selected = packets[source]
        group, kind = (coverage[key][name] for name in ("group", "kind"))
        counts[group, kind, "questions"] += 1
        counts[group, kind, "fallbacks"] += source == "base"
        for mode, packet_data in {**packets, "G_protected": selected}.items():
            counts[group, kind, mode, "delivered"] += packet_data["packet"] is not None
            counts[group, kind, mode, "complete"] += packet_data["complete"]
        results[key] = {"selection": selection, "reported_graph_completion": case["scientific_completion"],
                        "base": packets["base"], "G": packets["G"], "G_protected": selected}
    return {"archived_summary_sha256": digest(summary_path), "archived_coverage_sha256": digest(coverage_path),
            "counts": [{"labels": labels, "count": count} for labels, count in sorted(counts.items())],
            "cases": results, "retrieval_reexecuted": False, "external_model_calls": 0, "external_oauth_calls": 0}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = {"runs": {path.name: score_run(path) for path in args.run},
              "script_sha256": digest(Path(__file__)),
              "protection_code_sha256": digest(Path(protect_text_binding.__code__.co_filename))}
    if len(output["runs"]) != len(args.run):
        raise ValueError("Archive directory names must be unique")
    if args.output.exists():
        raise FileExistsError(args.output)
    write(args.output, output)


if __name__ == "__main__":
    main()
