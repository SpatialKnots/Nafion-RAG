"""Compare L/LG from original questions against the local corpus, without provider transport."""

from __future__ import annotations

import argparse
import os
import socket
from dataclasses import asdict, replace
from inspect import getfile
from itertools import combinations
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import Article, Collection
from app.db.session import SessionLocal
from app.documents.service import resolve_article_pdf
from app.generation import service
from app.generation.optimized_preparation import UnsentProvider, _ObserveAdmission, _ReachedGeneration, inspect_package
from app.generation.providers import Evidence
from app.generation.providers import _clean_generation_evidence_text as clean
from app.generation.reviewed_table import ReviewedTable
from app.retrieval.conductivity_context import ConductivityContext, plan_conductivity_context
from app.retrieval.conductivity_graph import PDF_SHA, build_candidate
from app.retrieval.cross_lingual import build_query_bundle, query_bundle_metadata
from app.retrieval.document_graph import Scope, build, load
from app.retrieval.search import SearchFilters, SearchResponse, SearchResult, search_chunks
from app.retrieval.tac import merge, shortlist
from scripts.graphrag_baseline_20261126 import CONFIG_KEYS, canonical, corpus, deny_network, digest, read, tac_inputs, write
from scripts.graphrag_document_graph_20261126 import load_documents
from scripts.graphrag_matched_replay_20261126 import CANDIDATE_LIMIT, REQUEST_BYTES_LIMIT
from scripts.graphrag_open_replay_20261126 import additions
from scripts.graphrag_s2_budget_20261126 import stored_citation, verify_pages
from scripts.graphrag_scientific_replay_20261126 import CASES, DOI, TOP_K, scientific_pool, source_anchors

METHOD = "hybrid_cross_lingual"
NEW_WORDINGS = {
    "V2_endpoints": (
        "Для Li-Nafion-115 в EC/SL (40 мас.% сульфолана) укажи температуры, при которых у Sanginov получены "
        "нижняя и верхняя границы проводимости.", CASES["S2_endpoints"][2],
    ),
    "V3_pure_ec": (
        "Можно ли отнести диапазон проводимости Li-Nafion-115 у Sanginov к EC без сульфолана, "
        "если образец измеряли в EC/SL с 40 мас.% сульфолана?", CASES["S3_pure_ec"][2],
    ),
    "V4_hold_temperature": (
        "Можно ли по данным Sanginov о проводимости Nafion-115 назвать −40 °C и +80 °C "
        "температурами изотермической выдержки?", CASES["S4_hold_temperature"][2],
    ),
}


def local_search(
    session: Session, cfg: Settings, question: str, filters: SearchFilters,
) -> tuple[SearchResponse, dict[str, Any]]:
    bundle = build_query_bundle(question)
    english_terms = next((row.text for row in bundle.variants if row.source == "glossary" and row.language == "en"), None)
    tac_query = english_terms or question
    plan = {"version": "local_glossary_v1", **query_bundle_metadata(bundle), "tac_query": tac_query}
    retrieval = search_chunks(session, question, cfg.default_collection, TOP_K, method=METHOD, filters=filters, settings=cfg)
    article_ids, tac = shortlist(session, cfg.data_root, cfg.default_collection, filters, tac_query)
    if not article_ids:
        return replace(retrieval, metadata={**retrieval.metadata, "tac": tac}), plan
    scoped = search_chunks(session, tac_query, cfg.default_collection, TOP_K, method=METHOD,
                           filters=replace(filters, article_ids=article_ids), settings=cfg)
    return merge(retrieval, scoped, TOP_K, tac), plan


def capture_trace(
    session: Session, cfg: Settings, question: str, retrieval: SearchResponse, candidates: list[SearchResult],
    *, temperature_role_check: bool = False, reviewed_table: ReviewedTable | None = None,
    library_source_id: UUID | None = None, retained_ids: frozenset[str] | None = None,
) -> dict[str, Any]:
    options: dict[str, Any] = {"question": question, "collection": cfg.default_collection, "method": METHOD,
                              "answer_style": "claims", "answer_language": "ru", "library_source_id": library_source_id,
                              "top_k": TOP_K}
    if temperature_role_check:
        options["temperature_role_check"] = True
    if reviewed_table is not None:
        options["reviewed_table"] = reviewed_table
    prepared: dict[str, Any] = {}

    def observe(response: SearchResponse, evidence: list[Evidence], metadata: dict[str, object]) -> None:
        prepared.update(retrieval=asdict(response), evidence=[asdict(row) for row in evidence], metadata=metadata)

    def project(evidence: list[Evidence], display: list[Evidence]) -> tuple[list[Evidence], list[Evidence]]:
        if retained_ids is None:
            return evidence, display
        if not retained_ids or not retained_ids.issubset(row.citation_id for row in evidence):
            raise ValueError("Cannot replay the requested citation subset")
        return ([row for row in evidence if row.citation_id in retained_ids],
                [row for row in display if row.citation_id in retained_ids])

    reached_generation = False
    try:
        result = service.answer_question(
            session, cfg, **options, provider=_ObserveAdmission(), trace_observer=observe,
            evidence_replay=service.AnswerEvidenceReplay(retrieval, candidates, project),
        )
    except _ReachedGeneration:
        reached_generation = True
    else:
        if result.status != "insufficient_evidence":
            raise ValueError(f"Unexpected offline service result: {result.status}")
    if prepared["metadata"]["evidence_adequacy"]["adequate"] is not reached_generation:
        raise ValueError("Service diagnostics disagree with the local generation boundary")
    return {"options": options, "plan": None, "prepared": prepared,
            "candidates": {"seeds": [asdict(row) for row in retrieval.results],
                           "selection_input": [asdict(row) for row in candidates]}}


def reference_subset_probe(
    trace: dict[str, Any], evidence: list[Evidence], provider: UnsentProvider, required: dict[str, Any],
    by_anchor: dict[str, set[str]],
) -> dict[str, Any]:
    """Test feasibility with exposed source spans after blind packing lost coverage."""
    trials = 0
    for count in range(len(evidence), 0, -1):
        for subset in combinations(evidence, count):
            if any(not any(row.chunk_id in by_anchor[name] for row in subset) for name in required):
                continue
            trials += 1
            body, diagnostic = inspect_package(trace, [row.citation_id for row in subset], provider,
                                               REQUEST_BYTES_LIMIT, required, by_anchor)
            if body is not None:
                return {"status": "feasible", "trials": trials, "packet": diagnostic}
    return {"status": "no_admitted_whole_citation_subset", "trials": trials}


def assess_arm(
    trace: dict[str, Any], provider: UnsentProvider, required: dict[str, Any], by_anchor: dict[str, set[str]],
    nodes: dict[str, Any], article_id: str, output: Path, *, context: ConductivityContext | None = None,
) -> dict[str, Any]:
    evidence = [Evidence(**row) for row in trace["prepared"]["evidence"]]
    ids = [row.citation_id for row in evidence]
    if len(ids) > CANDIDATE_LIMIT or len(set(ids)) != len(ids):
        raise ValueError("Unexpected local citation count or duplicate IDs")
    for item in evidence:
        stored_citation(item, nodes[f"chunk:{item.chunk_id}"], article_id)

    def coverage(chunk_ids: list[str]) -> dict[str, list[str]]:
        return {name: [key for key in chunk_ids if key in by_anchor[name]] for name in required}

    stages = {stage: coverage([row["chunk_id"] for row in rows]) for stage, rows in trace["candidates"].items()}
    stages["final_evidence"] = coverage([row.chunk_id for row in evidence])
    for name, matches in stages["final_evidence"].items():
        quote = clean(required[name]["quote"])
        if any(item.chunk_id in matches and quote not in clean(item.text) for item in evidence):
            raise ValueError(f"Source-bound fragment missing from its registered citation: {name}")

    # Only source text and the question determine context retention. The reference spans score the result afterwards.
    matches = [row.citation_id for row in evidence if context is not None and context.matches(row.text)]
    needs_context = context is not None and context.role != "hold_temperature"
    _, full = inspect_package(trace, ids, provider, REQUEST_BYTES_LIMIT, {}, {})
    gate = trace["prepared"]["metadata"]["evidence_adequacy"]
    if (full["service_admitted"], full["service_reason"]) != (gate["adequate"], gate["reason"]):
        raise ValueError("The unprojected gate did not reproduce the observed service decision")
    trials = [full]
    context_resolved = bool(matches) or not needs_context
    selected = ids if full["decision"] == "packet_admitted" and context_resolved else None
    if full["decision"] == "request_exceeds_limit" and context_resolved:
        for count in range(len(ids) - 1, 0, -1):
            for subset in combinations(ids, count):
                if needs_context and not any(key in matches for key in subset):
                    continue
                body, diagnostics = inspect_package(trace, list(subset), provider, REQUEST_BYTES_LIMIT, {}, {})
                trials.append(diagnostics)
                if body is not None:
                    selected = list(subset)
                    break
            if selected is not None:
                break

    controls: dict[str, Any] = {}
    source_check = None
    feasibility = None
    if selected is not None:
        stages["selected_for_packing"] = coverage([row.chunk_id for row in evidence if row.citation_id in selected])
        body, source_check = inspect_package(trace, selected, provider, REQUEST_BYTES_LIMIT, required, by_anchor)
        if body is not None:
            exact, inclusive = inspect_package(trace, selected, provider, len(body), required, by_anchor)
            over, exclusive = inspect_package(trace, selected, provider, len(body) - 1, required, by_anchor)
            if exact != body or over is not None or exclusive["decision"] != "request_exceeds_limit":
                raise ValueError("Local packet failed the inclusive byte boundary check")
            controls.update(at_limit=inclusive["decision"], one_byte_over=exclusive["decision"])
            name = next(iter(required))
            without_span = [key for key in selected if key not in source_check["required_citations"][name]]
            lost_body, lost = inspect_package(trace, without_span, provider, REQUEST_BYTES_LIMIT, required, by_anchor)
            if lost_body is not None or not (lost["decision"] == "service_refused" or name in lost.get("missing", [])):
                raise ValueError(f"Local packet passed after removing all citations for {name}")
            controls["removed_source"] = {"anchor": name, "decision": lost["decision"]}
            output.with_suffix(".unsent.json").write_bytes(body)
        elif source_check["decision"] == "required_spans_missing" and all(stages["final_evidence"].values()):
            feasibility = reference_subset_probe(trace, evidence, provider, required, by_anchor)
    empty_body, empty = inspect_package(trace, [], provider, REQUEST_BYTES_LIMIT, required, by_anchor)
    if empty_body is not None or empty["decision"] != "service_refused":
        raise ValueError("Local service accepted an empty package")
    controls["empty"] = empty["decision"]
    if context is not None:
        trace["context_retention"] = {
            "question_context": asdict(context), "eligible_citations": matches,
            "retained_citations": [key for key in (selected or []) if key in matches],
            "policy": "hold_role_diagnostic_only" if context.role == "hold_temperature" else "retain_one_context_citation",
            "context_resolved": None if context.role == "hold_temperature" else context_resolved,
        }
    write(output.with_suffix(".trace.json"), trace)
    return {"candidates": len(trace["candidates"]["selection_input"]), "coverage": stages, "unpacked": full,
            "packing_trials": trials, "reference_check": source_check, "reference_subset_probe": feasibility,
            "controls": controls, **({"context_retention": trace["context_retention"]} if context is not None else {})}


def run(args: argparse.Namespace) -> None:
    source_files = {"script_sha256": Path(__file__)}
    if args.context_experiment:
        source_files["context_sha256"] = Path(getfile(ConductivityContext))
    source_hashes = {key: digest(path) for key, path in source_files.items()}
    cfg = get_settings().model_copy(update={"vector_index_cache_enabled": False})
    if make_url(cfg.database_url).host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Expected local PostgreSQL")
    baseline_path = args.baseline / "manifest.json"
    baseline = read(baseline_path)
    settings = cfg.model_dump(include=set(CONFIG_KEYS))
    differing_settings = [key for key, value in settings.items() if canonical(value) != canonical(baseline["settings"][key])]
    if differing_settings:
        raise ValueError(f"Retrieval or generation settings differ from the registered baseline: {differing_settings}")
    cache = (cfg.data_root / "processed" / "model_cache").resolve()
    hashes = baseline["embedding_cache"]
    if not hashes or any(digest(cache / name) != checksum for name, checksum in hashes.items()):
        raise ValueError("Embedding cache differs from the archived baseline")
    if tac_inputs(cfg.data_root) != baseline["tac"]:
        raise ValueError("TAC inputs differ from the archived baseline")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", FASTEMBED_CACHE_PATH=str(cache))
    manifest, science = read(args.document_build), read(args.scientific_record)
    if manifest["library_id"] is not None:
        raise ValueError("Expected a collection-wide document generation")
    scope = Scope(UUID(manifest["collection_id"]))
    generation, snapshot = load(args.store, scope, manifest["generation"])
    provider = UnsentProvider(credentials="offline-only", scope=cfg.gigachat_scope, model=cfg.rag_model,
                              max_tokens=cfg.rag_gigachat_max_tokens, timeout_seconds=1)
    args.output.mkdir(parents=True, exist_ok=False)
    reports = []
    with (patch.object(socket.socket, "connect", deny_network), patch.object(socket.socket, "connect_ex", deny_network),
          SessionLocal() as session):
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        if session.scalar(text("SHOW transaction_read_only")) != "on":
            raise ValueError("Expected a read-only transaction")
        collection = session.scalars(select(Collection).where(Collection.name == cfg.default_collection)).one()
        observed_corpus = corpus(session, cfg, collection)
        differing = [key for key, value in observed_corpus.items() if canonical(value) != canonical(baseline["corpus"][key])]
        if collection.id != scope.collection_id or differing:
            raise ValueError(f"Local corpus differs from the registered baseline: {differing}")
        documents, _ = load_documents(session, cfg, scope)
        if build(scope, documents) != snapshot:
            raise ValueError("Document graph differs from the current registry")
        article = session.scalars(select(Article).where(
            Article.collection_id == collection.id, Article.doi == DOI, Article.checksum_sha256 == PDF_SHA,
        )).one()
        document, = [doc for doc in documents if doc.id == article.id]
        pdf = resolve_article_pdf(article, cfg).path
        if canonical(build_candidate(document, pdf, snapshot)) != canonical(science):
            raise ValueError("Scientific graph differs from its registered record")
        anchors, _ = source_anchors(document, pdf, science)
        write(args.output / "anchors.json", {"pdf_sha256": PDF_SHA, "anchors": anchors})
        science_sha = digest(args.scientific_record)
        article_id = str(article.id)
        cases = {key: (row[0], row[2]) for key, row in CASES.items()}
        if args.context_experiment:
            cases.update(NEW_WORDINGS)
        names = tuple(dict.fromkeys(name for _, case_names in cases.values() for name in case_names))
        anchors, nodes, by_anchor = verify_pages(args.output, args.document_build, args.scientific_record, {
            "document_generation": generation, "scientific_record_sha256": science_sha,
            "article_id": article_id, "original_pdf_sha256": PDF_SHA,
        }, names)
        filters = SearchFilters(article_id=article.id)
        for case_id, (question, required_names) in cases.items():
            retrieval, plan = local_search(session, cfg, question, filters)
            seeds = retrieval.results
            document_paths: dict[str, Any] = {}
            graph_rows = additions(session, scope, snapshot, seeds, document_paths)[len(seeds):]
            alias, science_rows, science_paths = scientific_pool(session, article, science, question, seeds)
            pool = {row.chunk_id: row for row in science_rows}
            for row in graph_rows:
                pool.setdefault(row.chunk_id, row)
            added = list(pool.values())[:CANDIDATE_LIMIT - len(seeds)]
            required = {name: anchors[name] for name in required_names}
            arms = {}
            arm_inputs: dict[str, tuple[list[SearchResult], ConductivityContext | None]] = {
                "L": (seeds, None), "LG": ([*seeds, *added], None),
            }
            ranked_context_ids: list[str] = []
            if args.context_experiment:
                context = plan_conductivity_context(question)
                ranked = list(pool.values())
                if context is not None and context.role == "range_endpoints":
                    ranked_context_ids = [row.chunk_id for row in ranked if context.matches(row.full_text or row.snippet)]
                    ranked.sort(key=lambda row: row.chunk_id not in ranked_context_ids)
                contextual = [*seeds, *ranked[:len(added)]]
                arm_inputs["L_context"] = (seeds, context)
                arm_inputs["LG_context"] = (contextual, context)
            for arm, (rows, context) in arm_inputs.items():
                if (len(rows) > CANDIDATE_LIMIT or len({row.chunk_id for row in rows}) != len(rows)
                        or any(row.article_id != article_id for row in rows)):
                    raise ValueError("Candidate list exceeds its budget or article scope")
                trace = capture_trace(session, cfg, question, retrieval, rows)
                trace["local_plan"] = plan
                arms[arm] = assess_arm(trace, provider, required, by_anchor, nodes, article_id,
                                       args.output / f"{case_id}_{arm}", context=context)
            reports.append({"case": case_id, "required": required_names, "local_plan": plan, "shared_alias": alias,
                            "document_paths": document_paths, "scientific_paths": science_paths,
                            "document_pool_coverage": {name: [row.chunk_id for row in graph_rows
                                                              if row.chunk_id in by_anchor[name]] for name in required},
                            "graph_added": [row.chunk_id for row in added], "arms": arms,
                            **({"ranked_context_ids": ranked_context_ids} if args.context_experiment else {})})
            print(case_id, {arm: row["unpacked"]["decision"] for arm, row in arms.items()}, flush=True)
        session.rollback()
    if any(digest(path) != source_hashes[key] for key, path in source_files.items()):
        raise ValueError("Experiment source changed during the run")
    write(args.output / "summary.json", {"cases": reports, "article_id": article_id, "document_generation": generation,
          "baseline_manifest_sha256": digest(baseline_path), "scientific_record_sha256": science_sha,
          **source_hashes, "request_model": provider.model, "max_tokens": provider.max_tokens,
          "shared_seed_limit": TOP_K, "candidate_limit": CANDIDATE_LIMIT, "request_limit_bytes": REQUEST_BYTES_LIMIT,
          "external_model_calls": 0, "external_oauth_calls": 0, "development_only": True})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("store", "document-build", "scientific-record", "baseline", "output"):
        parser.add_argument(f"--{flag}", type=Path, required=True)
    parser.add_argument("--context-experiment", action="store_true", help="Compare context retention on old and new wording")
    run(parser.parse_args())
