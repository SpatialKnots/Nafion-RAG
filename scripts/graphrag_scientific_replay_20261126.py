"""Compare D and G on four open Sanginov questions using only unsent requests."""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID

import fitz  # type: ignore[import-untyped]
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import Article, Chunk
from app.db.session import SessionLocal
from app.documents.service import build_pdf_url, resolve_article_pdf
from app.generation import current_answer, query_rewriting, service
from app.generation.evidence_selection import EvidenceSelection, select_answer_evidence
from app.generation.gigachat import CHAT_URL, GigaChatAnswerProvider
from app.generation.providers import GenerationUnavailableError
from app.generation.providers import _clean_generation_evidence_text as clean
from app.records.schema import text_hash
from app.retrieval.conductivity_graph import PDF_SHA, build_candidate
from app.retrieval.document_graph import Document, Scope, build, load
from app.retrieval.search import SearchFilters, SearchResponse, SearchResult, _result_from_chunk_article, search_chunks
from app.retrieval.tac import shortlist
from scripts.graphrag_baseline_20261126 import deny_network, digest, read, tac_inputs, write
from scripts.graphrag_document_graph_20261126 import load_documents
from scripts.graphrag_matched_packaging_20261126 import verify_round_trip
from scripts.graphrag_matched_replay_20261126 import CANDIDATE_LIMIT, REQUEST_BYTES_LIMIT
from scripts.graphrag_open_replay_20261126 import HEADER, TABLE, additions
from scripts.graphrag_packaging_20261126 import EVIDENCE_MARKER, compact, native

DOI = "10.1016/j.electacta.2021.137914"
TOP_K = 5
ALIAS = re.compile(r"(?<!\w)Nafion[-‑]115(?!\w)", re.I)
STOP = "Stopped at the offline answer serialization boundary"
CASES = {
    "S1_range_method": (
        "Какой диапазон проводимости и температур измерения сообщают Sanginov и соавторы для литиированного Nafion-115 "
        "в EC/SL с 40 мас.% сульфолана? Как измеряли проводимость мембран?",
        "What ranges of conductivity and measurement temperatures do Sanginov et al. report for lithiated Nafion-115 "
        "in EC/SL with 40 wt.% sulfolane? How was membrane conductivity measured?",
        ("result", "shared_measurement_protocol"),
    ),
    "S2_endpoints": (
        "Какой температуре соответствует каждый предел диапазона проводимости литиированного Nafion-115 "
        "в EC/SL с 40 мас.% сульфолана в работе Sanginov?",
        "Which temperature corresponds to each end of the conductivity range of lithiated Nafion-115 "
        "in EC/SL with 40 wt.% sulfolane in Sanginov's paper?",
        ("table_heading", "table_row", "table_sulfolane_footnote"),
    ),
    "S3_pure_ec": (
        "Подтверждает ли абзац о проводимости литиированного Nafion-115 в EC/SL с 40 мас.% сульфолана "
        "в работе Sanginov те же значения для чистого EC?",
        "Does the paragraph about the conductivity of lithiated Nafion-115 in EC/SL with 40 wt.% sulfolane "
        "in Sanginov's paper establish the same values for pure EC?",
        ("result",),
    ),
    "S4_hold_temperature": (
        "Подтверждают ли абзац о проводимости Nafion-115 и описание измерений в работе Sanginov, "
        "что −40 °C и +80 °C были температурами выдержки?",
        "Do the Nafion-115 conductivity paragraph and measurement description in Sanginov's paper establish "
        "that −40 °C and +80 °C were holding temperatures?",
        ("result", "shared_measurement_protocol"),
    ),
}


def source_anchors(
    document: Document, pdf: Path, candidate: dict[str, Any],
) -> tuple[dict[str, dict[str, Any]], dict[tuple[str, int], str]]:
    article_id = str(document.id)
    registered = {page.number: page for page in document.pages if page.layer == "original"}
    with fitz.open(pdf) as handle:
        pages = {number: handle[number - 1].get_text("text") for number in registered}
    if digest(pdf) != PDF_SHA or any(page != registered[number].text for number, page in pages.items()):
        raise ValueError("Extracted original pages differ from the registered Sanginov PDF")

    def anchor(number: int, start: int, end: int) -> dict[str, Any]:
        page = pages[number]
        quote = page[start:end]
        return {"article_id": article_id, "page": number, "start": start, "end": end, "quote": quote,
                "quote_sha256": text_hash(quote), "page_sha256": text_hash(page),
                "pdf_page_url": build_pdf_url(article_id, "original", number)}

    anchors = {}
    for name, source in candidate["evidence"].items():
        checked = anchor(source["page_number"], source["start"], source["end"])
        if (checked["quote_sha256"] != source["quote_sha256"] or checked["page_sha256"] != source["page_text_sha256"]
                or checked["quote"] != source["quote"]):
            raise ValueError(f"Scientific graph span changed: {name}")
        checked["pdf_page_url"] = source["pdf_page_url"]
        anchors[name] = checked
    table_patterns = {
        "table_heading": re.compile(r"Table 2\s+Electrochemical characteristics.*?" + HEADER.pattern, re.S),
        "table_row": TABLE,
        "table_sulfolane_footnote": re.compile(re.escape("b ω(SL) = 0.40.")),
    }
    for name, pattern in table_patterns.items():
        matches = list(pattern.finditer(pages[11]))
        if len(matches) != 1:
            raise ValueError(f"Table 2 binding missing or ambiguous: {name}")
        anchors[name] = anchor(11, *matches[0].span())
    return anchors, {(article_id, number): clean(page) for number, page in pages.items()}


def scientific_pool(
    session: Session, article: Article, candidate: dict[str, Any], question: str, seeds: list[SearchResult],
) -> tuple[str, list[SearchResult], dict[str, Any]]:
    match = ALIAS.search(question)
    if match is None:
        raise ValueError("Open diagnostic question has no fixed sample-family alias")
    sample = candidate["sample"]["id"]
    by_region = {row["region_id"]: row for row in candidate["evidence"].values()}
    seed_ids = {f"chunk:{row.chunk_id}" for row in seeds}
    queue: deque[tuple[str, list[dict[str, Any]]]] = deque([(sample, [])])
    seen_nodes = {sample}
    seen_regions: set[str] = set()
    chosen: dict[str, SearchResult] = {}
    paths: dict[str, Any] = {}
    while queue:
        node, path = queue.popleft()
        for edge in candidate["edges"]:
            if edge["from"] != node or edge["to"] in seen_nodes:
                continue
            route = [*path, edge]
            seen_nodes.add(edge["to"])
            queue.append((edge["to"], route))
            for key in edge["regions"]:
                if key in seen_regions:
                    continue
                seen_regions.add(key)
                region = by_region[key]
                quote = clean(region["quote"])
                if seed_ids.intersection(region["chunk_nodes"]):
                    continue
                ids = [UUID(chunk_node.removeprefix("chunk:")) for chunk_node in region["chunk_nodes"]]
                rows = session.scalars(select(Chunk).where(
                    Chunk.article_id == article.id, Chunk.text_layer == "original", Chunk.id.in_(ids),
                )).all()
                eligible = [row for row in rows if quote in clean(row.text)]
                if not eligible:
                    raise ValueError(f"No registered exact chunk on scientific path to {key}")
                row = min(eligible, key=lambda chunk: (chunk.page_end - chunk.page_start, chunk.chunk_index, chunk.id))
                result = _result_from_chunk_article(row, article, query="", score=0.0, retrieval_method="experimental_scientific_graph")
                chosen[result.chunk_id] = result
                paths.setdefault(result.chunk_id, []).append({"sample_node": sample, "edges": route, "region_id": key,
                    "target_page": region["page_number"], "quote_sha256": region["quote_sha256"], "chunk_id": result.chunk_id})
    return match.group(), list(chosen.values()), paths


def compare_arm(
    session: Session, cfg: Settings, question: str, plan: dict[str, Any],
    expand: Callable[[list[SearchResult]], list[SearchResult]],
    article: Article, required: dict[str, dict[str, Any]], pages: dict[tuple[str, int], str], out: Path,
) -> dict[str, Any]:
    captured: dict[str, Any] = {}
    wire: bytes | None = None

    def scoped_search(*args: Any, filters: SearchFilters, **kwargs: Any) -> SearchResponse:
        if filters.article_id not in (None, article.id):
            raise ValueError("Inconsistent article scope")
        return search_chunks(*args, filters=replace(filters, article_id=article.id), **kwargs)

    def scoped_tac(session: Session, root: Path, collection: str, filters: SearchFilters, query: str,
                   **kwargs: Any) -> tuple[tuple[UUID, ...], dict[str, Any]]:
        return shortlist(session, root, collection, replace(filters, article_id=article.id), query, **kwargs)

    def observe_selection(
        question: str, results: list[SearchResult], *, additional_queries: list[str],
    ) -> EvidenceSelection:
        selected_input = expand(results)
        if len({row.chunk_id for row in selected_input}) != len(selected_input):
            raise ValueError("Duplicate chunks in selection input")
        if any(row.article_id != str(article.id) for row in selected_input):
            raise ValueError("Selected input left the scoped work")
        selected = select_answer_evidence(question, selected_input, additional_queries=additional_queries)
        captured.update(seeds=[asdict(row) for row in results], selection_input=[asdict(row) for row in selected_input],
                        after_selection=[asdict(row) for row in selected.results])
        return selected

    def stop_before_transport(
        provider: Any, url: str, body: bytes, authorization: str, *, oauth: bool = False,
    ) -> bytes:
        nonlocal wire
        if oauth or url != CHAT_URL or wire is not None or not isinstance(provider, current_answer.ObservedAnswerProvider):
            raise AssertionError("Unexpected local transport interception")
        wire = body
        raise GenerationUnavailableError(STOP)

    opts = {"question": question, "collection": cfg.default_collection, "method": "hybrid_cross_lingual",
            "answer_style": "claims", "answer_language": "ru", "library_source_id": None, "top_k": TOP_K}
    with (patch.object(service, "search_chunks", scoped_search), patch.object(service, "tac_shortlist", scoped_tac),
          patch.object(service, "select_answer_evidence", observe_selection),
          patch.object(current_answer.RewriteProvider, "rewrite", return_value=plan) as rewrite,
          patch.object(GigaChatAnswerProvider, "access_token", return_value="offline-token"),
          patch.object(GigaChatAnswerProvider, "_post", stop_before_transport)):
        _, payload, _ = current_answer.run(session, cfg, opts)
    rewrite.assert_called_once_with(question, None)
    prep = payload.get("preparation")
    if not captured or prep is None:
        raise RuntimeError(f"Failed before source preparation: {payload.get('error')}")
    allowed = prep["metadata"]["evidence_adequacy"]["adequate"]
    stopped = payload.get("error") == STOP
    if (allowed != (wire is not None) or stopped != allowed
            or (not allowed and payload["status"] != "insufficient_evidence")):
        raise RuntimeError(f"Unexpected offline answer boundary: {payload.get('error')}")
    evidence = prep["evidence"]
    rows = {str(row.id): row for row in session.scalars(select(Chunk).where(
        Chunk.article_id == article.id, Chunk.id.in_([UUID(item["chunk_id"]) for item in evidence]),
    ))}
    for item in evidence:
        row = rows.get(item["chunk_id"])
        if (item["article_id"] != str(article.id) or row is None or item["text"] != row.text
                or (item["page_start"], item["page_end"]) != (row.page_start, row.page_end)
                or prep["sources"][item["citation_id"]]["generation_is_derived"]):
            raise ValueError(f"Evidence {item['citation_id']} differs from the registered source chunk")
    out.mkdir()
    before = after = None
    shared: list[dict[str, Any]] = []
    packed_wire: bytes | None = None
    if wire is not None:
        request = json.loads(wire)
        if native(request) != wire:
            raise ValueError("Native request serialization differs")
        packed, shared = compact(request, prep, pages)
        packed_wire = native(packed)
        if shared:
            shared_passage, = shared
            verify_round_trip(wire, packed_wire, shared_passage)
        elif packed_wire != wire:
            raise ValueError("Packed request changed without a shared passage")
        before = request["messages"][1]["content"].partition(EVIDENCE_MARKER)[2]
        after = packed["messages"][1]["content"].partition(EVIDENCE_MARKER)[2]
        (out / "answer_request_unsent.json").write_bytes(wire)
        (out / "packed_request_unsent.json").write_bytes(packed_wire)
    coverage = {}
    for name, anchor in required.items():
        quote = clean(anchor["quote"])
        coverage[name] = {"page": anchor["page"], "quote_sha256": anchor["quote_sha256"],
            **{stage: [row["chunk_id"] for row in body if quote in clean(row.get("full_text") or row.get("text") or "")]
               for stage, body in {**captured, "final_evidence": evidence}.items()},
            "native_request": None if before is None else quote in before,
            "packed_request": None if after is None else quote in after}
        if before is not None and after is not None and (quote in before) != (quote in after):
            raise ValueError(f"Lost literal coverage during packing: {name}")
    write(out / "trace.json", {"options": opts, "prepared": prep, "plan": plan, "candidates": captured,
                               "coverage": coverage, "shared_passages": shared})
    return {"preparation_admitted": allowed, "admission_reason": prep["metadata"]["evidence_adequacy"]["reason"],
            "candidate_count": len(captured["selection_input"]), "coverage": coverage,
            "structured_graph_claims_injected": 0, "native_bytes": len(wire) if wire is not None else None,
            "packed_bytes": len(packed_wire) if packed_wire is not None else None,
            "packed_within_limit": packed_wire is not None and len(packed_wire) <= REQUEST_BYTES_LIMIT,
            "all_required_in_final_evidence": all(item["final_evidence"] for item in coverage.values()),
            "all_required_packed_within_limit": packed_wire is not None and len(packed_wire) <= REQUEST_BYTES_LIMIT
            and all(item["packed_request"] for item in coverage.values()), "shared_passages": shared}


def compare_case(
    session: Session, cfg: Settings, scope: Scope, snapshot: dict[str, Any], article: Article,
    candidate: dict[str, Any], case_id: str, anchors: dict[str, dict[str, Any]],
    pages: dict[tuple[str, int], str], out: Path,
) -> dict[str, Any]:
    question, translation, names = CASES[case_id]
    plan = query_rewriting.normalize({"english_question": translation}, question, None)
    required = {name: anchors[name] for name in names}
    common: dict[str, Any] = {}

    def document_arm(seeds: list[SearchResult]) -> list[SearchResult]:
        paths: dict[str, Any] = {}
        document_pool = additions(session, scope, snapshot, seeds, paths)[len(seeds):]
        alias, science, science_paths = scientific_pool(session, article, candidate, question, seeds)
        if len(seeds) > CANDIDATE_LIMIT:
            raise ValueError("Post-TAC input exceeds the candidate budget")
        slots = min(CANDIDATE_LIMIT - len(seeds), len(document_pool))
        graph_pool = {row.chunk_id: row for row in science}
        for row in document_pool:
            graph_pool.setdefault(row.chunk_id, row)
        graph_added = list(graph_pool.values())[:slots]
        document_added = document_pool[:slots]
        common.update(seeds=seeds, slots=slots, alias=alias, document_paths=paths,
                      scientific_paths=science_paths, d_ids=[row.chunk_id for row in document_added],
                      g_ids=[row.chunk_id for row in graph_added], graph_input=[*seeds, *graph_added])
        return [*seeds, *document_added]

    def scientific_arm(seeds: list[SearchResult]) -> list[SearchResult]:
        if seeds != common["seeds"]:
            raise ValueError("Post-TAC seed input differs between D and G")
        return common["graph_input"]

    d = compare_arm(session, cfg, question, plan, document_arm, article, required, pages, out / f"{case_id}_D")
    g = compare_arm(session, cfg, question, plan, scientific_arm, article, required, pages, out / f"{case_id}_G")
    if d["candidate_count"] != g["candidate_count"]:
        raise ValueError("Arms did not receive the same number of candidates")
    print(case_id, d["native_bytes"], g["native_bytes"], d["all_required_packed_within_limit"],
          g["all_required_packed_within_limit"], flush=True)
    return {"id": case_id, "question": question, "fixed_local_plan": plan, "required_anchors": names,
            "post_tac_seeds": [row.chunk_id for row in common["seeds"]], "shared_alias": common["alias"],
            "shared_sample_node": candidate["sample"]["id"], "extra_slots": common["slots"],
            "document_paths": common["document_paths"], "scientific_paths": common["scientific_paths"],
            "D_added": common["d_ids"], "G_added": common["g_ids"],
            "G_only_added": sorted(set(common["g_ids"]) - set(common["d_ids"])),
            "D_only_added": sorted(set(common["d_ids"]) - set(common["g_ids"])), "D": d, "G": g}


def run(
    store: Path, document_build: Path, scientific_record: Path, baseline: Path, output: Path,
) -> None:
    cfg = get_settings().model_copy(update={"gigachat_credentials": "offline-serialization-only",
                                            "vector_index_cache_enabled": False})
    if make_url(cfg.database_url).host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Expected local PostgreSQL")
    manifest = read(document_build)
    if manifest["library_id"] is not None:
        raise ValueError("Expected a collection-wide generation with an identical single-work scope for both arms")
    scope = Scope(UUID(manifest["collection_id"]))
    generation, snapshot = load(store, scope, manifest["generation"])
    baseline_manifest = read(baseline / "manifest.json")
    cache = (cfg.data_root / "processed" / "model_cache").resolve()
    hashes = baseline_manifest["embedding_cache"]
    if not hashes or any(digest(cache / name) != checksum for name, checksum in hashes.items()):
        raise ValueError("Embedding cache differs from the archived baseline")
    if tac_inputs(cfg.data_root) != baseline_manifest["tac"]:
        raise ValueError("TAC inputs differ from the archived baseline")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", FASTEMBED_CACHE_PATH=str(cache))
    output.mkdir(parents=True, exist_ok=False)
    with (patch.object(socket.socket, "connect", deny_network), patch.object(socket.socket, "connect_ex", deny_network),
          SessionLocal() as session):
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        if session.scalar(text("SHOW transaction_read_only")) != "on":
            raise ValueError("Expected a read-only transaction")
        documents, _ = load_documents(session, cfg, scope)
        if build(scope, documents) != snapshot:
            raise ValueError("The document generation differs from the current read-only snapshot")
        article = session.scalars(select(Article).where(
            Article.collection_id == scope.collection_id, Article.doi == DOI, Article.checksum_sha256 == PDF_SHA,
        )).one()
        document, = [doc for doc in documents if doc.id == article.id]
        pdf = resolve_article_pdf(article, cfg).path
        candidate = build_candidate(document, pdf, snapshot)
        if candidate != read(scientific_record) or candidate["ownership_review"] != "pending_expert":
            raise ValueError("Scientific record differs from its registered development generation")
        anchors, pages = source_anchors(document, pdf, candidate)
        write(output / "anchors.json", {"pdf_sha256": PDF_SHA, "anchors": anchors})
        reports = [compare_case(session, cfg, scope, snapshot, article, candidate, case_id, anchors, pages, output)
                   for case_id in CASES]
        session.rollback()
    write(output / "summary.json", {
        "article_id": str(document.id), "doi": DOI, "original_pdf_sha256": PDF_SHA, "document_generation": generation,
        "scientific_record_sha256": digest(scientific_record), "baseline_manifest_sha256": digest(baseline / "manifest.json"),
        "script_sha256": digest(Path(__file__)), "candidate_limit": CANDIDATE_LIMIT, "request_limit_bytes": REQUEST_BYTES_LIMIT,
        "query_plan": "fixed local translation, scoped real hybrid search and TAC, no provider rewrite",
        "scientific_priority": "up to one exact chunk per reachable evidence region absent from the shared seeds, then document pool",
        "paired_temperature_endpoints_in_scientific_record": candidate["measurement"]["paired_conductivity_temperature_endpoints"],
        "cases": reports, "external_model_calls": 0, "external_oauth_calls": 0, "development_only": True,
    })


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("store", "document-build", "scientific-record", "baseline", "output"):
        parser.add_argument(f"--{flag}", type=Path, required=True)
    args = parser.parse_args()
    run(args.store, args.document_build, args.scientific_record, args.baseline, args.output)
