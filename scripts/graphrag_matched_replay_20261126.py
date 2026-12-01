"""Compare document traversal with wider text retrieval at a shared offline budget."""

from __future__ import annotations

import argparse
import os
import socket
from functools import partial
from pathlib import Path
from time import perf_counter
from typing import Any
from unittest.mock import patch
from uuid import UUID

import fitz  # type: ignore[import-untyped]
from sqlalchemy import text
from sqlalchemy.engine import make_url

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.generation.query_rewriting import topical
from app.records.schema import text_hash
from app.retrieval.document_graph import Scope, build, load
from app.retrieval.search import SearchFilters, SearchResult, search_chunks
from app.retrieval.source_reference import reference
from scripts.graphrag_baseline_20261126 import deny_network, digest, read, replay, write
from scripts.graphrag_document_graph_20261126 import load_documents
from scripts.graphrag_open_replay_20261126 import NEIGHBORS_PER_SEED, additions

OPEN_CASES = {"F1": "archived_miss", "F7": "archived_miss", "D4": "archived_miss",
              "D5": "archived_retention", "D7": "archived_retention", "B9": "archived_retention"}
CANDIDATE_LIMIT = 10
WIDE_DEPTH = 15
REQUEST_BYTES_LIMIT = 64 * 1024


def verify_anchors(anchors: list[dict[str, Any]]) -> None:
    for anchor in anchors:
        path = Path(anchor["original_pdf_path"])
        if digest(path) != anchor["original_pdf_sha256"]:
            raise ValueError(f"Open reference changed: {path.name}")
        with fitz.open(path) as handle:
            raw = handle[anchor["pdf_page"] - 1].get_text("text")
        if (text_hash(raw) != anchor["page_text_sha256"]
                or raw[anchor["raw_start"]:anchor["raw_end"]] != anchor["raw_quote"]):
            raise ValueError(f"Open reference span changed: {path.name}, page {anchor['pdf_page']}")


def candidate_transform(expected: list[SearchResult], selected: list[SearchResult], actual: list[SearchResult]
                        ) -> list[SearchResult]:
    if actual != expected:
        raise ValueError("The post-TAC seeds changed between arms")
    return selected


def metrics(result: dict[str, Any], trace: dict[str, Any], selected_count: int) -> dict[str, Any]:
    request = result["requests"].get("answer")
    status = ("no_request" if not request else
              "within_budget" if request["bytes"] <= REQUEST_BYTES_LIMIT else "over_budget")
    membership = [{"page": row["pdf_page"], "candidate_locator": bool(
        row["locator_chunk_ids_by_stage"].get("actual_selection_input", row["locator_chunk_ids_by_stage"]["post_tac_candidates"])),
        "complete_quote_in_request": row["whole_quote_in_current_prompt"]} for row in trace["anchors"]]
    return {"candidate_count": selected_count, "request_status": status, "request_bytes": request["bytes"] if request else None,
            "all_reference_quotes_within_budget": status == "within_budget"
            and bool(membership) and all(row["complete_quote_in_request"] for row in membership),
            "anchors": membership, "answer_measurement": result["answer_measurement"],
            "admitted_before_transport": result["admitted"], "request_sha256": request["sha256"] if request else None}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, required=True)
    parser.add_argument("--document-build", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    cfg = get_settings().model_copy(update={"vector_index_cache_enabled": False})
    if make_url(cfg.database_url).host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Expected local PostgreSQL")
    manifest = read(args.document_build)
    scope = Scope(UUID(manifest["collection_id"]))
    generation, snapshot = load(args.store, scope, manifest["generation"])
    cache = (cfg.data_root / "processed" / "model_cache").resolve()
    model_hashes = read(args.baseline / "manifest.json")["embedding_cache"]
    if not model_hashes or any(digest(cache / name) != checksum for name, checksum in model_hashes.items()):
        raise ValueError("Embedding cache differs from the archived baseline")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", FASTEMBED_CACHE_PATH=str(cache))
    args.output.mkdir(parents=True, exist_ok=False)
    write(args.output / "protocol.json", {"cases": OPEN_CASES, "candidate_limit": CANDIDATE_LIMIT,
          "wide_depth": WIDE_DEPTH, "neighbors_per_seed": NEIGHBORS_PER_SEED,
          "request_limit_bytes": REQUEST_BYTES_LIMIT, "generation": generation,
          "admission": "reject oversize, no clipping or retries; allocate equal available candidate slots",
          "metric": "all archived exact source quotes in the serialized request within the shared byte ceiling",
          "held_out": False})
    summaries = []
    with (patch.object(socket.socket, "connect", deny_network), patch.object(socket.socket, "connect_ex", deny_network),
          SessionLocal() as session):
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        if session.scalar(text("SHOW transaction_read_only")) != "on":
            raise ValueError("Expected a read-only transaction")
        documents, _ = load_documents(session, cfg, scope)
        if build(scope, documents) != snapshot:
            raise ValueError("Document generation is stale")
        for case, group in OPEN_CASES.items():
            baseline_dir = args.output / f"{case}_A"
            a = replay(session, cfg, case, baseline_dir, max_answer_bytes=REQUEST_BYTES_LIMIT)
            baseline = read(baseline_dir / "trace.json")
            verify_anchors(baseline["anchors"])
            options = baseline["options"]
            if options["collection"] != cfg.default_collection or options.get("library_source_id") is not None:
                raise ValueError("Archived case lies outside the experiment collection")
            if reference(options["question"]) is None:
                raise ValueError("W in this pilot is limited to explicit publication requests")
            seeds = [SearchResult(**row) for row in baseline["observed"]["post_tac_candidates"]]
            plan = baseline["route"]["rewriting"]["plan"]
            start = perf_counter()
            wide = search_chunks(session, options["question"], options["collection"], WIDE_DEPTH, method=options["method"],
                                 filters=SearchFilters(), settings=cfg, ranking_question=topical(plan)).results
            wide_seconds = perf_counter() - start
            allowed_works = {str(row.article_id) for row in seeds}
            if any(str(row.article_id) not in allowed_works for row in wide):
                raise ValueError("Expanded text retrieval returned a work outside the resolved scope")
            seed_ids = {str(row.chunk_id) for row in seeds}
            extra_text = [row for row in wide if str(row.chunk_id) not in seed_ids]
            graph_stats: dict[str, Any] = {}
            start = perf_counter()
            extra_graph = additions(session, scope, snapshot, seeds, graph_stats)[len(seeds):]
            graph_seconds = perf_counter() - start
            if len(seeds) > CANDIDATE_LIMIT or len(seed_ids) != len(seeds):
                raise ValueError("Baseline candidate pool exceeds the limit or contains duplicates")
            count = min(CANDIDATE_LIMIT - len(seeds), len(extra_text), len(extra_graph))
            row: dict[str, Any] = {"id": case, "group": group, "common_extra_slots": count,
                                  "A": metrics(a, baseline, len(seeds)),
                                  "W_added_pool": len(extra_text), "W_search_results": len(wide), "W_seconds": wide_seconds,
                                  "D_added_pool": len(extra_graph), "D_seconds": graph_seconds, "D_walk": graph_stats}
            for arm, pool in (("W", extra_text), ("D", extra_graph)):
                arm_dir = args.output / f"{case}_{arm}"
                selected = [*seeds, *pool[:count]]
                if len({str(item.chunk_id) for item in selected}) != len(selected):
                    raise ValueError("Expanded pool contains repeated candidate IDs")
                result = replay(session, cfg, case, arm_dir, max_answer_bytes=REQUEST_BYTES_LIMIT,
                                transform_candidates=partial(candidate_transform, seeds, selected))
                trace = read(arm_dir / "trace.json")
                if (result["requests"]["rewrite"]["sha256"] != a["requests"]["rewrite"]["sha256"]
                        or trace["route"]["rewriting"]["plan"] != plan):
                    raise ValueError("Rewriting differs between arms")
                row[arm] = metrics(result, trace, len(selected))
            summaries.append(row)
            print(case, count, row["W"]["all_reference_quotes_within_budget"],
                  row["D"]["all_reference_quotes_within_budget"], flush=True)
        session.rollback()
    write(args.output / "summary.json", {"cases": summaries, "external_model_calls": 0, "external_oauth_calls": 0,
          "request_limit_bytes": REQUEST_BYTES_LIMIT, "candidate_limit": CANDIDATE_LIMIT,
          "counts": {arm: sum(row[arm]["all_reference_quotes_within_budget"] for row in summaries) for arm in ("A", "W", "D")},
          "document_only": True, "development_only": True})


if __name__ == "__main__":
    main()
