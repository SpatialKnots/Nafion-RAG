"""Run a matched text-versus-document-graph search on the supplied battery questions."""

from __future__ import annotations

import argparse
import os
import socket
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.engine import make_url

from app.core.config import get_settings
from app.db.models import Article, Collection
from app.db.session import SessionLocal
from app.generation.optimized_preparation import UnsentProvider, inspect_package
from app.retrieval.document_graph import Scope, build, load
from app.retrieval.search import SearchFilters, search_chunks
from scripts.graphrag_baseline_20261126 import corpus, deny_network, digest, read, write
from scripts.graphrag_closed_pilot_intake_20261128 import PublicQuestions
from scripts.graphrag_document_graph_20261126 import load_documents
from scripts.graphrag_local_profiles_20261126 import capture_trace
from scripts.graphrag_matched_replay_20261126 import CANDIDATE_LIMIT, REQUEST_BYTES_LIMIT, WIDE_DEPTH
from scripts.graphrag_open_replay_20261126 import additions
from scripts.graphrag_scientific_replay_20261126 import TOP_K


def pack(trace: dict[str, Any], provider: UnsentProvider) -> tuple[bytes | None, dict[str, Any]]:
    ids = [row["citation_id"] for row in trace["prepared"]["evidence"]]
    body, decision = inspect_package(trace, ids, provider, REQUEST_BYTES_LIMIT, {}, {})
    if decision["decision"] != "request_exceeds_limit":
        return body, decision
    full = decision
    for count in range(len(ids) - 1, 0, -1):
        body, decision = inspect_package(trace, ids[:count], provider, REQUEST_BYTES_LIMIT, {}, {})
        if body is not None:
            return body, {**decision, "full_request_bytes": full["serialized_bytes"], "removed_tail_citations": ids[count:]}
    return None, full


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("questions", "intake", "document-build", "store", "baseline", "output"):
        parser.add_argument(f"--{key}", type=Path, required=True)
    parser.add_argument("--case-article-scope", nargs="+", action="append", default=[],
                        metavar="CASE_OR_ARTICLE_ID", help="Run only the listed cases with explicit article UUIDs")
    args = parser.parse_args()
    questions = PublicQuestions.model_validate_json(args.questions.read_bytes())
    case_scopes: dict[str, tuple[UUID, ...]] = {}
    known_cases = {item.case_id for item in questions.questions}
    for case_id, *article_ids in args.case_article_scope:
        if case_id not in known_cases or case_id in case_scopes or not article_ids:
            parser.error("Provide one case ID and at least one article UUID per scope")
        try:
            article_scope = tuple(UUID(article_id) for article_id in article_ids)
        except ValueError as error:
            parser.error(str(error))
        if len(set(article_scope)) != len(article_scope):
            parser.error("Article UUIDs must be unique within a case scope")
        case_scopes[case_id] = article_scope
    intake = read(args.intake)
    if intake["questions_sha256"] != digest(args.questions) or len(questions.questions) != intake["question_count"]:
        raise ValueError("Question list differs from the received Markdown")
    cfg = get_settings()
    if make_url(cfg.database_url).host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Expected loopback PostgreSQL")
    archive = read(args.baseline)
    cache = (cfg.data_root / "processed/model_cache").resolve()
    if not archive["embedding_cache"] or any(digest(cache / key) != value for key, value in archive["embedding_cache"].items()):
        raise ValueError("Embedding cache differs from the registered baseline")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", FASTEMBED_CACHE_PATH=str(cache))
    graph_manifest = read(args.document_build)
    scope = Scope(UUID(graph_manifest["collection_id"]))
    generation, snapshot = load(args.store, scope, graph_manifest["generation"])
    provider = UnsentProvider(credentials="offline-only", scope=cfg.gigachat_scope, model=cfg.rag_model,
                              max_tokens=cfg.rag_gigachat_max_tokens, timeout_seconds=1)
    args.output.mkdir(parents=True, exist_ok=False)
    outcomes = {}
    with (patch.object(socket.socket, "connect", deny_network), patch.object(socket.socket, "connect_ex", deny_network),
          SessionLocal() as session):
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        if session.scalar(text("SHOW transaction_read_only")) != "on":
            raise ValueError("Expected a read-only transaction")
        collection = session.get(Collection, scope.collection_id)
        if collection is None or collection.name != questions.collection or collection.name != cfg.default_collection:
            raise ValueError("Question list and graph use different collections")
        documents, _ = load_documents(session, cfg, scope)
        if build(scope, documents) != snapshot:
            raise ValueError("Document generation differs from the current registered sources")
        initial = corpus(session, cfg, collection)
        reference_ids = {row["article_id"] for row in intake["reference_set_for_Q12"]}
        known_ids = {str(a) for a in session.scalars(select(Article.id).where(Article.collection_id == collection.id))}
        if not reference_ids <= known_ids:
            raise ValueError("A named source is missing from the current corpus")
        if any(str(article_id) not in known_ids for ids in case_scopes.values() for article_id in ids):
            raise ValueError("An explicit scope article is missing from the current corpus")
        for item in questions.questions:
            if case_scopes and item.case_id not in case_scopes:
                continue
            if item.language != "ru":
                raise ValueError("This open run uses the Russian answer profile")
            allowed = case_scopes.get(item.case_id, tuple(item.scope_article_ids))
            if item.scope_article_ids and not set(allowed) <= set(item.scope_article_ids):
                raise ValueError("Explicit scope exceeds the question's original scope")
            # The supplied Q12 says 'all three works'. Resolve that explicit context from the intake.
            if item.case_id == "Q12" and not allowed:
                allowed = tuple(UUID(value) for value in sorted(reference_ids))
            query = search_chunks(session, item.question, collection.name, WIDE_DEPTH, method=cfg.rag_retrieval_method,
                                  filters=SearchFilters(article_ids=allowed or None), settings=cfg)
            seeds = query.results[:TOP_K]
            seed_response = replace(query, results=seeds)
            walk: dict[str, Any] = {}
            graph_extra = additions(session, scope, snapshot, seeds, walk)[len(seeds):]
            if allowed and any(UUID(row.article_id) not in allowed for row in [*query.results, *graph_extra]):
                raise ValueError("Explicit article scope was exceeded")
            wide_extra = query.results[len(seeds):]
            slots = min(CANDIDATE_LIMIT - len(seeds), len(wide_extra), len(graph_extra))
            arms: dict[str, dict[str, Any]] = {}
            for name, extra in (("W", wide_extra), ("D", graph_extra)):
                rows = [*seeds, *extra[:slots]]
                ids = [row.chunk_id for row in rows]
                if len(ids) != len(set(ids)) or len(ids) > CANDIDATE_LIMIT:
                    raise ValueError("Matched candidate budget was exceeded")
                trace = capture_trace(session, cfg, item.question, seed_response, rows)
                body, decision = pack(trace, provider)
                filename = f"{item.case_id}_{name}"
                write(args.output / f"{filename}.trace.json", trace)
                if body is not None:
                    (args.output / f"{filename}.unsent.json").write_bytes(body)
                packed_ids = set(decision["citation_ids"]) if body is not None else set()
                cited = [{"article_id": row["article_id"], "title": row["title"], "chunk_id": row["chunk_id"],
                          "pages": [row["page_start"], row["page_end"]]}
                         for row in trace["prepared"]["evidence"] if row["citation_id"] in packed_ids]
                arms[name] = {"candidate_ids": ids, "candidate_articles": sorted({row.article_id for row in rows}),
                              "packed_citations": cited, "reference_works_in_packet": sorted(
                                  {row["article_id"] for row in cited} & reference_ids),
                              "packet": decision}
            outcomes[item.case_id] = {"common_seeds": [row.chunk_id for row in seeds], "extra_slots": slots,
                "scope_article_ids": [str(value) for value in allowed], "arms": arms,
                "graph_paths": walk, "graph_only_candidates": sorted(
                    set(arms["D"]["candidate_ids"]) - set(arms["W"]["candidate_ids"]))}
            print(item.case_id, slots, arms["W"]["packet"]["decision"], arms["D"]["packet"]["decision"], flush=True)
        if corpus(session, cfg, collection) != initial:
            raise ValueError("Corpus changed during the read-only replay")
    write(args.output / "summary.json", {"questions_sha256": intake["questions_sha256"], "document_generation": generation,
        "script_sha256": digest(Path(__file__)), "corpus": initial, "candidate_limit": CANDIDATE_LIMIT,
        "request_limit_bytes": REQUEST_BYTES_LIMIT, "outcomes": outcomes,
        "original_questions_without_model_rewrite": True, "gold_evidence_available": False,
        "external_model_calls": 0, "external_oauth_calls": 0})


if __name__ == "__main__":
    main()
