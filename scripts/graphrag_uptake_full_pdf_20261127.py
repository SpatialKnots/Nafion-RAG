"""Replay offline uptake preparation from locally chunked full PDFs."""

from __future__ import annotations

import argparse
import socket
from dataclasses import asdict, replace
from inspect import getfile
from itertools import chain, combinations
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy.orm import Session

from app.chunking.simple import PageText, chunk_pages
from app.core.config import Settings
from app.generation.optimized_preparation import UnsentProvider, inspect_package
from app.generation.providers import _clean_generation_evidence_text as clean
from app.generation.service import _evidence_from_response
from app.ingestion.pdf_extract import extract_pages
from app.retrieval.cross_lingual import build_query_bundle
from app.retrieval.document_graph import Document, Scope, SelectedPage, StoredChunk, build, chunk_neighbors
from app.retrieval.search import SearchResponse, SearchResult, _rerank_cross_lingual_results
from app.retrieval.temperature_roles import TemperatureRequest
from app.retrieval.uptake_bindings import UptakeCondition, assess_uptake_binding, plan_uptake_binding
from app.retrieval.uptake_graph import UptakeEdge, build_uptake_edges, complete_uptake_edges
from scripts.graphrag_baseline_20261126 import digest, read, write
from scripts.graphrag_local_profiles_20261126 import capture_trace
from scripts.graphrag_matched_replay_20261126 import CANDIDATE_LIMIT, REQUEST_BYTES_LIMIT
from scripts.graphrag_scientific_replay_20261126 import TOP_K


def load_pdf(pdf: Path, spec: dict[str, Any], cfg: Settings) -> tuple[Document, list[SearchResult], dict[str, Any]]:
    pdf_hash = digest(pdf)
    if pdf_hash != spec["sha256"]:
        raise ValueError(f"PDF differs from manifest: {pdf.name}")
    article = uuid5(NAMESPACE_URL, f"https://doi.org/{spec['doi']}")
    layer = uuid5(article, pdf_hash)
    pages = extract_pages(pdf)
    selected = tuple(SelectedPage(uuid5(layer, str(page.page_number)), layer, page.page_number,
                                  "original", page.text, pdf_hash) for page in pages)
    chunks = chunk_pages([PageText(page.page_number, page.text) for page in pages],
                         cfg.chunk_target_chars, cfg.chunk_overlap_chars)
    stored = tuple(StoredChunk(uuid5(layer, f"chunk:{row.chunk_index}"), row.chunk_index, row.page_start,
                                row.page_end, "original", row.source_type, row.text) for row in chunks)
    rows = [SearchResult(str(article), str(row.id), spec["title"], spec["doi"], row.page_start, row.page_end,
                         row.source_type, row.text, 0.0, "offline_full_pdf_rerank", full_text=row.text) for row in stored]
    anchors = {}
    for name, (number, start, end) in spec["spans"].items():
        raw = pages[number - 1].text
        if raw.count(start) != 1:
            raise ValueError(f"Ambiguous PDF anchor: {pdf.name}/{name}")
        left = raw.index(start)
        right = raw.index(end, left + len(start)) + len(end)
        anchors[name] = {"page": number, "start": left, "end": right, "quote": raw[left:right]}
    if digest(pdf) != pdf_hash:
        raise ValueError(f"PDF changed during extraction: {pdf.name}")
    return Document(article, pdf_hash, selected, stored), rows, anchors


def find_binding_candidate(question: str, seeds: list[SearchResult], outside: list[SearchResult]) -> SearchResult | None:
    request = plan_uptake_binding(question)
    if not isinstance(request, UptakeCondition):
        return None
    for row in outside:
        evidence = _evidence_from_response(SearchResponse(question, [*seeds, row]), use_full_text=True)
        result = assess_uptake_binding(request, evidence)
        ids = result.get("citation_ids")
        if isinstance(ids, list) and evidence[-1].citation_id in ids:
            return row
    return None


def select_uptake_candidates(question: str, seeds: list[SearchResult], candidates: list[SearchResult],
                             ranked: list[SearchResult]) -> tuple[list[SearchResult], dict[str, Any] | None]:
    request = plan_uptake_binding(question)
    if not isinstance(request, UptakeCondition) or not seeds or len(candidates) <= len(seeds):
        return candidates, None
    article_id = seeds[0].article_id
    if candidates[:len(seeds)] != seeds or any(row.article_id != article_id for row in candidates):
        raise ValueError("Uptake candidate selection expects preserved seeds in a single article")
    evidence = _evidence_from_response(SearchResponse(question, candidates), use_full_text=True)
    if assess_uptake_binding(request, evidence)["reason"] != "uptake_source_binding_missing":
        return candidates, None
    # The lookup can replace one non-seed candidate. Reference spans are used later to score the packet.
    kept = candidates[:-1]
    seen = {row.chunk_id for row in candidates}
    outside = [row for row in ranked if row.article_id == article_id and row.chunk_id not in seen]
    promoted = find_binding_candidate(question, kept, outside)
    if promoted is None:
        return candidates, None
    return [*kept, promoted], {"added_chunk_id": promoted.chunk_id, "replaced_chunk_id": candidates[-1].chunk_id}


def check_case(session: Session, cfg: Settings, provider: UnsentProvider, question: str,
               rows: list[SearchResult], graph: dict[str, Any], anchors: dict[str, Any], path: Path,
               *, recover: bool, select_uptake: bool = False, uptake_edges: tuple[UptakeEdge, ...] | None = None
               ) -> dict[str, Any]:
    bundle = build_query_bundle(question)
    ranked = _rerank_cross_lingual_results(rows, bundle, window_size=len(rows)).results
    seeds = ranked[:TOP_K]
    pool = {row.chunk_id: row for row in ranked}
    graph_candidates = {row.chunk_id: row for row in seeds}
    paths = {}
    for seed in seeds:
        for link in chunk_neighbors(graph, f"chunk:{seed.chunk_id}", limit=CANDIDATE_LIMIT - TOP_K):
            key = link["chunk_node"].removeprefix("chunk:")
            if key not in graph_candidates and len(graph_candidates) < CANDIDATE_LIMIT:
                graph_candidates[key] = replace(pool[key], retrieval_method="experimental_document_graph")
                paths[key] = {"seed": seed.chunk_id, "edges": link["edges"]}
    for row in ranked[:CANDIDATE_LIMIT]:
        if len(graph_candidates) < CANDIDATE_LIMIT:
            graph_candidates.setdefault(row.chunk_id, row)

    by_anchor = {name: {row.chunk_id for row in rows if row.page_start <= anchor["page"] <= row.page_end
                        and clean(anchor["quote"]) in clean(row.full_text or "")} for name, anchor in anchors.items()}
    arms: dict[str, Any] = {}
    comparisons = [("ranked", ranked[:CANDIDATE_LIMIT]), ("graph", list(graph_candidates.values()))]
    graph_selection = None
    if uptake_edges is not None:
        request = plan_uptake_binding(question)
        current = list(graph_candidates.values())
        graph_selection = {"status": "unsupported_question"}
        if isinstance(request, UptakeCondition) and seeds:
            seed_ids = [row.chunk_id for row in seeds]
            before = [row.chunk_id for row in current]
            after, graph_selection = complete_uptake_edges(request, uptake_edges, seeds[0].article_id, seed_ids, before)
            if after[:len(seed_ids)] != seed_ids or len(after) != len(before) or len(set(after)) != len(after):
                raise ValueError("Scientific graph changed the shared seeds or candidate budget")
            current = [graph_candidates[key] if key in graph_candidates else
                       replace(pool[key], retrieval_method="experimental_uptake_graph") for key in after]
        comparisons.append(("scientific_graph", current))
    for arm, candidates in comparisons:
        selection = graph_selection if arm == "scientific_graph" else None
        if select_uptake:
            candidates, selection = select_uptake_candidates(question, seeds, candidates, ranked)
        trace = capture_trace(session, cfg, question, SearchResponse(question, seeds), candidates, temperature_role_check=True)
        evidence = trace["prepared"]["evidence"]
        ids = [row["citation_id"] for row in evidence]
        body, decision = inspect_package(trace, ids, provider, REQUEST_BYTES_LIMIT, anchors, by_anchor)
        packed = None
        if recover and decision["decision"] == "request_exceeds_limit":
            gate = trace["prepared"]["metadata"]["evidence_adequacy"]["temperature_role"]
            supporting = [key for key in ids if key in gate["citation_ids"]]
            # One citation can contain both witnesses. Otherwise try one result plus one method.
            for subset in chain(combinations(supporting, 1), combinations(supporting, 2)):
                probe, _ = inspect_package(trace, list(subset), provider, REQUEST_BYTES_LIMIT, {}, {})
                if probe is not None:
                    body, packed = inspect_package(trace, list(subset), provider, REQUEST_BYTES_LIMIT, anchors, by_anchor)
                    break
        arms[arm] = {
            "selection_input": [row.chunk_id for row in candidates],
            "candidate_coverage": {name: [row.chunk_id for row in candidates if row.chunk_id in keys]
                                   for name, keys in by_anchor.items()},
            "evidence_coverage": {name: [row["citation_id"] for row in evidence if row["chunk_id"] in keys
                                         and clean(anchors[name]["quote"]) in clean(row["text"])]
                                  for name, keys in by_anchor.items()},
            "packet": decision,
        }
        if packed is not None:
            arms[arm]["repacked"] = packed
        if selection is not None:
            arms[arm]["uptake_selection"] = selection
        if (recover and not select_uptake and uptake_edges is None and arm == "graph"
                and decision["service_reason"] == "uptake_source_binding_missing"):
            promoted = find_binding_candidate(question, seeds, [row for row in ranked if row.chunk_id not in graph_candidates])
            if promoted is not None:
                comparisons.append(("graph_binding_probe", [*candidates[:-1], promoted]))
        write(path.with_name(f"{path.name}_{arm}.trace.json"), trace)
        if body is not None:
            path.with_name(f"{path.name}_{arm}.unsent.json").write_bytes(body)
    return {"arms": arms, "neighbor_paths": paths, "anchor_ranks": {
        name: [i for i, row in enumerate(ranked, 1) if row.chunk_id in keys] for name, keys in by_anchor.items()}}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("manifest", "pdf-dir", "baseline", "output"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    parser.add_argument("--recover", action="store_true", help="Probe one candidate replacement and bounded repacking")
    parser.add_argument("--select-uptake", action="store_true", help="Select a missing uptake witness before evidence preparation")
    parser.add_argument("--scientific-graph", action="store_true", help="Compare query-independent uptake links with document links")
    args = parser.parse_args()
    if args.select_uptake and args.scientific_graph:
        parser.error("Choose one experimental uptake selection")
    manifest = read(args.manifest)
    inputs = [args.manifest, args.baseline, Path(getfile(TemperatureRequest)), Path(getfile(UptakeCondition))]
    hashes = [digest(path) for path in inputs]
    if (manifest["schema_version"] != "external_water_hold_v1"
            or hashes[2:] != [manifest["temperature_roles_sha256"], manifest["uptake_binding_sha256"]]):
        raise ValueError("Manifest and current rules differ")
    cfg = Settings.model_construct(**read(args.baseline)["settings"])
    provider = UnsentProvider(credentials="offline-only", scope=cfg.gigachat_scope, model=cfg.rag_model,
                              max_tokens=cfg.rag_gigachat_max_tokens, timeout_seconds=1)
    args.output.mkdir(parents=True, exist_ok=False)
    cases = {}
    with (Session() as session, patch.object(socket.socket, "connect", side_effect=AssertionError("Outbound connection")),
          patch.object(socket.socket, "connect_ex", side_effect=AssertionError("Outbound connection"))):
        for name, spec in manifest["publications"].items():
            document, rows, anchors = load_pdf(args.pdf_dir / spec["file"], spec, cfg)
            graph = build(Scope(uuid5(NAMESPACE_URL, "ariadne:offline-uptake-audit")), [document])
            uptake_edges = build_uptake_edges(document, spec["title"], graph) if args.scientific_graph else None
            if uptake_edges is not None:
                write(args.output / f"{name}.uptake_graph.json", {
                    "pdf_sha256": document.original_pdf_sha256, "document_graph": graph,
                    "edges": [asdict(edge) for edge in uptake_edges],
                })
            outcomes = {}
            for kind, (russian, english, reference) in spec["questions"].items():
                for language, question in (("ru", russian), ("en", english)):
                    key = f"{kind}_{language}"
                    outcomes[key] = {"question": question, "reference": reference, **check_case(
                        session, cfg, provider, question, rows, graph, anchors, args.output / f"{name}_{key}",
                        recover=args.recover, select_uptake=args.select_uptake, uptake_edges=uptake_edges)}
            cases[name] = {"pdf_sha256": document.original_pdf_sha256, "pages": len(document.pages),
                           "chunks": len(rows), "anchors": anchors, "outcomes": outcomes}
    if hashes != [digest(path) for path in inputs]:
        raise ValueError("Replay inputs changed")
    science = ({"uptake_graph_sha256": digest(Path(getfile(UptakeEdge)))} if args.scientific_graph else {})
    write(args.output / "summary.json", {"mode": "fixed_article_scope_full_pdf_offline_rerank", "cases": cases,
          "input_sha256": dict(zip(("manifest", "baseline", "temperature_roles", "uptake_binding"), hashes, strict=True)),
          "script_sha256": digest(Path(__file__)), "chunk_target_chars": cfg.chunk_target_chars,
          "chunk_overlap_chars": cfg.chunk_overlap_chars, "seed_limit": TOP_K, "candidate_limit": CANDIDATE_LIMIT,
          "request_limit_bytes": REQUEST_BYTES_LIMIT, "recovery_probe": args.recover, "uptake_selection": args.select_uptake,
          "external_model_calls": 0, "external_oauth_calls": 0, **science})


if __name__ == "__main__":
    main()
