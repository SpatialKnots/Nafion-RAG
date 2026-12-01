"""Compare selection with and without uptake completion in one indexed library, without generation."""

from __future__ import annotations

import argparse
import os
import shutil
import socket
from collections.abc import Mapping
from dataclasses import replace
from inspect import getfile
from itertools import chain, combinations
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url

from app.core.config import get_settings
from app.db.models import Article, Chunk, Collection, LibrarySource, LibrarySourceFile
from app.db.session import SessionLocal
from app.generation.optimized_preparation import UnsentProvider, capture
from app.generation.providers import Evidence
from app.generation.service import _evidence_from_response
from app.retrieval.document_graph import Scope, build
from app.retrieval.search import SearchFilters, SearchResponse, SearchResult, _result_from_chunk_article, search_chunks
from app.retrieval.temperature_roles import TemperatureRequest
from app.retrieval.uptake_bindings import UptakeCondition, _source_conditions, assess_uptake_binding, plan_uptake_binding
from app.retrieval.uptake_graph import UptakeEdge, build_uptake_edges, complete_uptake_edges
from scripts.graphrag_baseline_20261126 import canonical, corpus, deny_network, digest, read, write
from scripts.graphrag_document_graph_20261126 import load_documents
from scripts.graphrag_local_profiles_20261126 import METHOD, capture_trace
from scripts.graphrag_matched_replay_20261126 import CANDIDATE_LIMIT, REQUEST_BYTES_LIMIT
from scripts.graphrag_open_replay_20261126 import additions
from scripts.graphrag_scientific_replay_20261126 import TOP_K
from scripts.graphrag_uptake_competing_20261129 import reserve_competing_uptake
from scripts.graphrag_uptake_full_pdf_20261127 import find_binding_candidate

LOOKUP_LIMIT = 30
ARTICLE_LIMIT = 3
UptakeProfiles = dict[str, dict[UptakeCondition, set[tuple[str, str]]]]


def article_profiles(chunks: list[Evidence]) -> UptakeProfiles:
    by_article: dict[str, list[Evidence]] = {}
    for row in chunks:
        by_article.setdefault(row.article_id, []).append(row)
    profiles: UptakeProfiles = {}
    for article, rows in by_article.items():
        facts: dict[UptakeCondition, set[tuple[str, str]]] = {}
        for result in rows:
            for method in rows:
                for fact in _source_conditions(result, method):
                    facts.setdefault(replace(fact, value=None), set()).add((result.chunk_id, method.chunk_id))
        profiles[article] = facts
    return profiles


def shortlist_uptake_articles(question: str, profiles: UptakeProfiles) -> list[dict[str, Any]]:
    request = plan_uptake_binding(question)
    if not isinstance(request, UptakeCondition):
        return []
    water_media = {"water", "pure_water", "distilled_water", "deionized_water"}
    compatible_media = water_media if request.medium == "water" else {request.medium}
    scores = {}
    for article, facts in profiles.items():
        matches = [(request.reference is None or row.reference == request.reference,
                    row.medium in compatible_media, row.temperature == request.temperature,
                    request.hours is None or row.hours == request.hours)
                   for row in facts if row.sample == request.sample]
        if matches:
            scores[article] = max(matches)
    ordered = sorted(sorted(scores), key=scores.__getitem__, reverse=True)
    return [{"article_id": key, "reference_match": scores[key][0], "medium_match": scores[key][1],
             "temperature_match": scores[key][2], "duration_match": scores[key][3]} for key in ordered[:ARTICLE_LIMIT]]


def reserve_uptake_pair(
    question: str, ranked: list[SearchResult], candidates: list[SearchResult], profiles: UptakeProfiles,
    source_rows: dict[str, SearchResult],
) -> tuple[list[SearchResult], dict[str, Any]]:
    request = plan_uptake_binding(question)
    if not isinstance(request, UptakeCondition) or len(candidates) <= TOP_K:
        return candidates, {"status": "not_applicable"}
    evidence = _evidence_from_response(SearchResponse(question, candidates), use_full_text=True)
    if assess_uptake_binding(request, evidence)["reason"] != "uptake_source_binding_missing":
        return candidates, {"status": "retain_existing_binding"}

    media = {"water", "pure_water", "distilled_water", "deionized_water"} if request.medium == "water" else {request.medium}
    options: dict[str, list[tuple[bool, tuple[str, str]]]] = {}
    for article in dict.fromkeys(row.article_id for row in ranked[:TOP_K]):
        pairs = [(fact.medium == request.medium, pair) for fact, witnesses in profiles.get(article, {}).items()
                 if fact.sample == request.sample and fact.medium in media and fact.temperature == request.temperature
                 and request.reference in {None, fact.reference} and request.hours in {None, fact.hours}
                 for pair in witnesses]
        if pairs:
            options[article] = pairs
    if not options:
        return candidates, {"status": "no_matching_pair"}
    exact = {article for article, pairs in options.items() if any(match for match, _ in pairs)}
    preferred = exact or options.keys()
    if len(preferred) != 1:
        return candidates, {"status": "ambiguous_article"}

    article = next(iter(preferred))
    kept_ids = {row.chunk_id for row in candidates}
    ranks = {row.chunk_id: rank for rank, row in enumerate(ranked)}
    eligible_pairs = [pair for match, pair in options[article] if match or not exact]
    result_id, method_id = min(eligible_pairs, key=lambda pair: (len(set(pair) - kept_ids),
        sum(ranks.get(key, len(ranked)) for key in set(pair)), tuple(source_rows[key].page_start for key in pair), pair))
    pair_ids = set((result_id, method_id))
    missing = [key for key in dict.fromkeys((result_id, method_id)) if key not in kept_ids]
    removable = [row.chunk_id for row in candidates[TOP_K:] if row.chunk_id not in pair_ids]
    if not missing or len(missing) > len(removable):
        return candidates, {"status": "no_available_slot"}
    replaced = removable[-len(missing):]
    updated = [row for row in candidates if row.chunk_id not in replaced] + [source_rows[key] for key in missing]
    return updated, {"status": "reserved_pair", "article_id": article, "result_chunk_id": result_id,
                     "method_chunk_id": method_id, "added_chunk_ids": missing, "replaced_chunk_ids": replaced}


def complete_uptake(question: str, ranked: list[SearchResult]) -> tuple[list[SearchResult], dict[str, str]]:
    candidates = ranked[:CANDIDATE_LIMIT]
    request = plan_uptake_binding(question)
    if not isinstance(request, UptakeCondition) or len(candidates) <= TOP_K:
        return candidates, {"status": "not_applicable"}
    evidence = _evidence_from_response(SearchResponse(question, candidates), use_full_text=True)
    if assess_uptake_binding(request, evidence)["reason"] != "uptake_source_binding_missing":
        return candidates, {"status": "retain_existing_binding"}
    matches = []
    for article in dict.fromkeys(row.article_id for row in candidates[:TOP_K]):
        kept = [row for row in candidates[:-1] if row.article_id == article]
        outside = [row for row in ranked[CANDIDATE_LIMIT:] if row.article_id == article]
        if (added := find_binding_candidate(question, kept, outside)) is not None:
            matches.append(added)
    if len(matches) != 1:
        return candidates, {"status": "ambiguous_article" if matches else "no_same_article_binding"}
    added = matches[0]
    updated = [*candidates[:-1], added]
    evidence = _evidence_from_response(SearchResponse(question, updated), use_full_text=True)
    result = assess_uptake_binding(request, evidence)
    references = result.get("citation_ids")
    if not isinstance(references, list) or evidence[-1].citation_id not in references:
        return candidates, {"status": "replacement_did_not_preserve_unique_binding"}
    return updated, {"status": "replaced", "article_id": added.article_id,
                     "added_chunk_id": added.chunk_id, "replaced_chunk_id": candidates[-1].chunk_id}


def complete_indexed_uptake_graph(
    question: str, seeds: list[SearchResult], candidates: list[SearchResult],
    graph: Mapping[str, tuple[UptakeEdge, ...]], source_rows: Mapping[str, SearchResult],
) -> tuple[list[SearchResult], dict[str, Any]]:
    request = plan_uptake_binding(question)
    if not isinstance(request, UptakeCondition):
        return candidates, {"status": "unsupported_question"}
    seed_ids = [row.chunk_id for row in seeds]
    before = [row.chunk_id for row in candidates]
    probes = {}
    for article in dict.fromkeys(row.article_id for row in seeds):
        after, selection = complete_uptake_edges(request, graph.get(article, ()), article, seed_ids, before)
        if selection["status"] != "no_binding":
            probes[article] = (after, selection)
    if len(probes) != 1:
        return candidates, {"status": "ambiguous_article" if probes else "no_seed_article_binding",
                            "eligible_articles": list(probes)}
    article, (after, selection) = next(iter(probes.items()))
    if after[:len(seed_ids)] != seed_ids or len(after) != len(before) or len(set(after)) != len(after):
        raise ValueError("Scientific completion changed the common seeds or candidate budget")
    original = {row.chunk_id: row for row in candidates}
    updated = [original[key] if key in original else
               replace(source_rows[key], retrieval_method="experimental_uptake_graph") for key in after]
    if any(row.article_id != article for row in updated if row.chunk_id not in original):
        raise ValueError("Scientific completion crossed article scope")
    return updated, {**selection, "article_id": article}


def protect_text_binding(
    question: str, text_candidates: list[SearchResult], graph_candidates: list[SearchResult],
) -> tuple[list[SearchResult], dict[str, Any]]:
    """Keep the text candidates when graph expansion removes their unique source binding."""
    if (len(text_candidates) != len(graph_candidates)
            or text_candidates[:TOP_K] != graph_candidates[:TOP_K]):
        raise ValueError("Binding protection requires the same seeds and candidate count")
    request = plan_uptake_binding(question)
    if not isinstance(request, UptakeCondition) or text_candidates == graph_candidates:
        return graph_candidates, {"source": "G", "status": "not_applicable"}
    source_request = replace(request, value=None, hours=None)
    text_evidence = _evidence_from_response(SearchResponse(question, text_candidates), use_full_text=True)
    baseline = assess_uptake_binding(source_request, text_evidence)
    if not baseline["adequate"]:
        return graph_candidates, {"source": "G", "status": "no_unique_text_binding"}
    graph_evidence = _evidence_from_response(SearchResponse(question, graph_candidates), use_full_text=True)
    graph = assess_uptake_binding(source_request, graph_evidence)
    if graph["reason"] != "uptake_source_binding_missing":
        return graph_candidates, {"source": "G", "status": "keep_graph_decision", "graph_reason": graph["reason"]}
    ids = baseline["citation_ids"]
    if not isinstance(ids, list):
        raise ValueError("Unique text binding has no registered citation IDs")
    return text_candidates, {"source": "base", "status": "preserved_text_binding",
                             "text_witness_chunks": [row.chunk_id for row in text_evidence if row.citation_id in ids]}


def input_cases(manifests: list[Path], controls_path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    expected = [digest(Path(getfile(cls))) for cls in (TemperatureRequest, UptakeCondition)]
    publications: dict[str, Any] = {}
    cases: dict[str, Any] = {}
    for path in manifests:
        manifest = read(path)
        if expected != [manifest["temperature_roles_sha256"], manifest["uptake_binding_sha256"]]:
            raise ValueError(f"Rule digest differs from manifest: {path.name}")
        for key, paper in manifest["publications"].items():
            if key in publications:
                raise ValueError(f"Repeated study: {key}")
            publications[key] = {"doi": paper["doi"], "sha256": paper["sha256"]}
            for name, (ru, en, _) in paper["questions"].items():
                for language, question in (("ru", ru), ("en", en)):
                    cases[f"{key}_{name}_{language}"] = {"question": question, "target": key,
                                                          "target_sha256": paper["sha256"], "expectation": name}
    controls = read(controls_path)["cases"]
    for key in ("cho_water_uptake_question_paraphrase", "cho_water_uptake_vacuum_transfer",
                "mohammadi_swelling_question_paraphrase"):
        control = controls[key]
        for language, field in (("ru", "question"), ("en", "english")):
            cases[f"{key}_{language}"] = {"question": control[field], "target": key,
                                          "target_sha256": control["pdf_sha256"], "expectation": control["expectation"]}
    return publications, cases


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, action="append", required=True)
    parser.add_argument("--controls", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--library-id", type=UUID, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--isolated-root", type=Path)
    parser.add_argument("--pack-binding", action="store_true", help="Recheck oversized requests with up to two binding citations")
    parser.add_argument("--article-first", action="store_true", help="Shortlist articles using indexed uptake evidence")
    parser.add_argument("--reserve-pair", action="store_true", help="Reserve slots for a source-bound table and method")
    parser.add_argument("--scientific-graph", action="store_true", help="Compare document and exact scientific links")
    parser.add_argument("--preserve-text-binding", action="store_true", help="Add a graph arm protecting existing uptake evidence")
    parser.add_argument("--competing-uptake", action="store_true", help="Produce separate diagnostic evidence for competing articles")
    parser.add_argument("--case", action="append", help="Run only this registered case ID; may be repeated")
    parser.add_argument("--source-data-root", type=Path, help="Original PDF storage for copied isolated-index background rows")
    args = parser.parse_args()
    if args.reserve_pair and not args.article_first:
        parser.error("--reserve-pair requires --article-first")
    if args.scientific_graph and args.isolated_root is None:
        parser.error("--scientific-graph requires the registered isolated index")
    if args.source_data_root is not None and not args.scientific_graph:
        parser.error("--source-data-root requires --scientific-graph")
    if args.preserve_text_binding and not args.scientific_graph:
        parser.error("--preserve-text-binding requires --scientific-graph")
    if args.competing_uptake and not args.scientific_graph:
        parser.error("--competing-uptake requires --scientific-graph")
    inputs = [*args.manifest, args.controls, args.baseline]
    if args.scientific_graph:
        inputs.append(args.isolated_root / "build.json")
    input_hashes = {str(path): digest(path) for path in inputs}
    publications, cases = input_cases(args.manifest, args.controls)
    if args.case is not None:
        if len(set(args.case)) != len(args.case) or not set(args.case) <= cases.keys():
            parser.error("--case requires distinct registered case IDs")
        cases = {key: cases[key] for key in args.case}
    cfg = get_settings().model_copy(update={"vector_index_cache_enabled": False})
    if make_url(cfg.database_url).host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Expected local PostgreSQL")
    cache = (cfg.data_root / "processed/model_cache").resolve()
    hashes = read(args.baseline)["embedding_cache"]
    if not hashes or any(digest(cache / name) != value for name, value in hashes.items()):
        raise ValueError("Embedding cache differs from baseline")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", FASTEMBED_CACHE_PATH=str(cache))
    provider = UnsentProvider(credentials="offline-only", scope=cfg.gigachat_scope, model=cfg.rag_model,
                              max_tokens=cfg.rag_gigachat_max_tokens, timeout_seconds=1)
    args.output.mkdir(parents=True, exist_ok=False)
    with (patch.object(socket.socket, "connect", deny_network), patch.object(socket.socket, "connect_ex", deny_network),
          SessionLocal() as session):
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        if session.scalar(text("SHOW transaction_read_only")) != "on":
            raise ValueError("Expected read-only transaction")
        if args.isolated_root is not None:
            pg_directory = session.scalar(text("SHOW data_directory"))
            if not isinstance(pg_directory, str) or Path(pg_directory).resolve() != args.isolated_root.resolve() / "pgdata":
                raise ValueError("Connected to a different cluster than the isolated audit")
            if cfg.data_root.resolve() != args.isolated_root.resolve() / "data":
                raise ValueError("Expected the isolated index directory")
        library = session.get(LibrarySource, args.library_id)
        collection = session.scalars(select(Collection).where(Collection.name == cfg.default_collection)).one()
        if library is None or library.collection_id != collection.id or not library.enabled or library.status != "active":
            raise ValueError("Expected an active library in the current collection")
        fingerprint = corpus(session, cfg, collection)
        db_articles = list(session.execute(select(Article.id, Article.checksum_sha256, func.lower(Article.doi))
                                           .where(Article.collection_id == collection.id)))
        library_ids = {str(key) for key in session.scalars(select(LibrarySourceFile.article_id).where(
            LibrarySourceFile.library_source_id == library.id, LibrarySourceFile.article_id.is_not(None)))}
        by_sha = {checksum: str(key) for key, checksum, _ in db_articles if str(key) in library_ids}
        registry = {name: [str(key) for key, checksum, doi in db_articles
                           if paper["sha256"] == checksum or paper["doi"].lower() == doi] for name, paper in publications.items()}
        profiles: UptakeProfiles = {}
        source_rows: dict[str, SearchResult] = {}
        titles: dict[str, str] = {}
        if args.article_first or args.scientific_graph:
            rows = session.execute(select(Chunk, Article).join(Article)
                                   .where(Chunk.article_id.in_([UUID(key) for key in library_ids]))
                                   .order_by(Chunk.article_id, Chunk.chunk_index, Chunk.id))
            for chunk, article in rows:
                source_rows[str(chunk.id)] = _result_from_chunk_article(
                    chunk, article, query="", score=0.0, retrieval_method="indexed_uptake_pair",
                )
                titles[str(article.id)] = article.title or ""
        if args.article_first:
            scope_chunks = _evidence_from_response(SearchResponse("", list(source_rows.values())), use_full_text=True)
            profiles = article_profiles(scope_chunks)
        scope = Scope(collection.id, library.id)
        snapshot = None
        uptake_graph: dict[str, tuple[UptakeEdge, ...]] = {}
        if args.scientific_graph:
            frozen = read(args.isolated_root / "build.json")
            if canonical(frozen["audit"]) != canonical(fingerprint) or frozen["library_id"] != str(library.id):
                raise ValueError("Isolated index differs from its registered build")
            ingested = {row["article_id"] for row in frozen["targets"].values()}
            if not ingested <= library_ids:
                raise ValueError("Registered audit inputs are outside the isolated library")
            background_roots = None if args.source_data_root is None else {
                UUID(key): args.source_data_root.resolve(strict=True) for key in library_ids - ingested}
            documents, _ = load_documents(session, cfg, scope, data_roots=background_roots)
            if {str(doc.id) for doc in documents} != library_ids:
                raise ValueError("Document graph and indexed library membership differ")
            snapshot = build(scope, documents)
            uptake_graph = {str(doc.id): build_uptake_edges(doc, titles[str(doc.id)], snapshot) for doc in documents}
        for key, case in cases.items():
            question = case["question"]
            shortlisted = shortlist_uptake_articles(question, profiles)
            article_ids = tuple(UUID(row["article_id"]) for row in shortlisted) if shortlisted else None
            pool = search_chunks(session, question, collection.name, LOOKUP_LIMIT, method=METHOD, settings=cfg,
                                 filters=SearchFilters(library_source_id=library.id, article_ids=article_ids))
            if len({row.chunk_id for row in pool.results}) != len(pool.results) or any(
                row.article_id not in library_ids for row in pool.results
            ):
                raise ValueError("Ranked results contain a duplicate or foreign chunk")
            retrieval = replace(pool, results=pool.results[:TOP_K])
            adjusted, completion = complete_uptake(question, pool.results)
            outcomes: dict[str, Any] = {}
            arms = {"base": pool.results[:CANDIDATE_LIMIT], "completion": adjusted}
            pair_status = None
            if args.reserve_pair:
                arms["paired"], pair_status = reserve_uptake_pair(question, pool.results, adjusted, profiles, source_rows)
            if snapshot is not None:
                walk: dict[str, Any] = {}
                with_neighbors = additions(session, scope, snapshot, retrieval.results, walk)
                expanded = {row.chunk_id: row for row in with_neighbors}
                for row in pool.results:
                    expanded.setdefault(row.chunk_id, row)
                arms["D"] = list(expanded.values())[:len(arms["base"])]
                arms["G"], science = complete_indexed_uptake_graph(
                    question, retrieval.results, arms["D"], uptake_graph, source_rows,
                )
                case.update(document_walk=walk, scientific_completion=science)
                if args.preserve_text_binding:
                    arms["G_protected"], protection = protect_text_binding(question, arms["base"], arms["G"])
                    case["text_binding_protection"] = protection
                if args.competing_uptake and science["status"] == "ambiguous_article":
                    competing, diagnostic, reservation = reserve_competing_uptake(
                        question, retrieval.results, arms.get("G_protected", arms["G"]), science["eligible_articles"],
                        uptake_graph, source_rows, REQUEST_BYTES_LIMIT,
                    )
                    case["competing_uptake"] = reservation
                    if diagnostic is not None:
                        path = args.output / f"{key}.competing.json"
                        path.write_bytes(diagnostic)
                        reservation.update(packet=path.name, sha256=digest(path))
                        arms["G_competing"] = competing
            for arm, candidates in arms.items():
                unchanged = next((name for name in outcomes if arms[name] == candidates), None) if arm != "G_competing" else None
                if unchanged is not None:
                    outcomes[arm] = dict(outcomes[unchanged])
                    for suffix in ("trace.json", "packed.trace.json", "unsent.json"):
                        original = args.output / f"{key}_{unchanged}.{suffix}"
                        if original.exists():
                            shutil.copyfile(original, args.output / f"{key}_{arm}.{suffix}")
                    continue
                trace = capture_trace(session, cfg, question, retrieval, candidates, temperature_role_check=True,
                                      library_source_id=library.id)
                prepared = trace["prepared"]
                evidence = [Evidence(**row) for row in prepared["evidence"]]
                if any(row.article_id not in library_ids for row in evidence):
                    raise ValueError("Prepared evidence includes an article outside the library")
                if article_ids is not None and any(UUID(row.article_id) not in article_ids for row in evidence):
                    raise ValueError("Prepared evidence includes an article outside the shortlist")
                adequacy = prepared["metadata"]["evidence_adequacy"]
                role = adequacy.get("temperature_role")
                if isinstance(plan_uptake_binding(question), UptakeCondition) and role is not None:
                    cited = set(role.get("citation_ids", []))
                    if len({row.article_id for row in evidence if row.citation_id in cited}) > 1:
                        raise ValueError("An uptake binding combined articles")
                body = capture(provider, question, evidence) if adequacy["adequate"] and arm != "G_competing" else None
                full_bytes = len(body) if body is not None else None
                packed_ids = None
                if args.pack_binding and full_bytes is not None and full_bytes > REQUEST_BYTES_LIMIT and role is not None:
                    supporting = set(role.get("citation_ids", [])) | set(role.get("hold_citations", []))
                    supporting.update(key for group in role.get("material_citations", {}).values() for key in group)
                    ids = [row.citation_id for row in evidence if row.citation_id in supporting]
                    for subset in chain(combinations(ids, 1), combinations(ids, 2)):
                        packed = capture_trace(session, cfg, question, retrieval, candidates, temperature_role_check=True,
                                               library_source_id=library.id, retained_ids=frozenset(subset))
                        prepared_pack = packed["prepared"]
                        if not prepared_pack["metadata"]["evidence_adequacy"]["adequate"]:
                            continue
                        candidate_body = capture(provider, question, [Evidence(**row) for row in prepared_pack["evidence"]])
                        if len(candidate_body) <= REQUEST_BYTES_LIMIT:
                            body, packed_ids = candidate_body, list(subset)
                            write(args.output / f"{key}_{arm}.packed.trace.json", packed)
                            break
                outcomes[arm] = {"candidate_ids": [row.chunk_id for row in candidates],
                                 "evidence_articles": sorted({row.article_id for row in evidence}),
                                 "service_reason": adequacy["reason"], "temperature_role": role,
                                 "request_bytes": len(body) if body is not None else None,
                                 "packet_inside_limit": body is not None and len(body) <= REQUEST_BYTES_LIMIT}
                if arm == "G_competing":
                    outcomes[arm]["diagnostic_only"] = True
                    outcomes[arm]["source_chunks_preserved"] = {
                        article: sorted(set(ids) & {row.chunk_id for row in evidence if row.article_id == article})
                        for article, ids in case["competing_uptake"]["source_chunks_by_article"].items()
                    }
                if packed_ids is not None:
                    outcomes[arm].update(full_request_bytes=full_bytes, retained_citation_ids=packed_ids)
                write(args.output / f"{key}_{arm}.trace.json", trace)
                if outcomes[arm]["packet_inside_limit"] and body is not None:
                    (args.output / f"{key}_{arm}.unsent.json").write_bytes(body)
            case.update(target_article_id=by_sha.get(case["target_sha256"]), completion=completion, arms=outcomes,
                        article_shortlist=shortlisted, pair_selection=pair_status,
                        ranking=[{"article_id": row.article_id, "chunk_id": row.chunk_id} for row in pool.results])
            print(key, {name: arm["service_reason"] for name, arm in outcomes.items()}, flush=True)
        if fingerprint != corpus(session, cfg, collection):
            raise ValueError("Working corpus or index differs from start of run")
        session.rollback()
    if input_hashes != {str(path): digest(path) for path in inputs}:
        raise ValueError("Audit inputs changed")
    mode = "isolated_index_library_read_only" if args.isolated_root is not None else "working_index_library_read_only"
    graph_details = ({"uptake_graph_sha256": digest(Path(getfile(UptakeEdge))),
                      "uptake_graph_edges": {article: len(edges) for article, edges in uptake_graph.items()}}
                     if args.scientific_graph else {})
    if args.competing_uptake:
        graph_details["competing_uptake_sha256"] = digest(Path(getfile(reserve_competing_uptake)))
    write(args.output / "summary.json", {"mode": mode, "library_id": str(args.library_id),
          "indexed_collection": fingerprint, "registered_target_matches": registry, "library_article_count": len(library_ids),
          "candidate_limit": CANDIDATE_LIMIT, "lookup_limit": LOOKUP_LIMIT, "request_limit_bytes": REQUEST_BYTES_LIMIT,
          "article_shortlist_limit": ARTICLE_LIMIT if args.article_first else None,
          "articles_with_uptake_profiles": sum(bool(rows) for rows in profiles.values()),
          "input_sha256": input_hashes, "script_sha256": digest(Path(__file__)), "cases": cases,
          "external_model_calls": 0, "external_oauth_calls": 0, **graph_details})


if __name__ == "__main__":
    main()
