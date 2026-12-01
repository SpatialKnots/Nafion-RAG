"""Freeze or replay a matched local GraphRAG comparison without expert labels or model calls."""

from __future__ import annotations

import argparse
import os
import re
import socket
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from typing import Any
from unittest.mock import patch

from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import Article, Collection
from app.db.session import SessionLocal
from app.documents.service import resolve_article_pdf
from app.generation.optimized_preparation import UnsentProvider
from app.retrieval.conductivity_graph import PDF_SHA, build_candidate
from app.retrieval.document_graph import Scope, build
from app.retrieval.document_graph import canonical as canonical_graph
from app.retrieval.search import SearchFilters, SearchResult, search_chunks
from scripts.freeze_baseline import dependency_snapshot, selected_paths
from scripts.graphrag_baseline_20261126 import CONFIG_KEYS, canonical, corpus, deny_network, digest, read, write
from scripts.graphrag_battery_question_replay_20261128 import pack
from scripts.graphrag_closed_pilot_intake_20261128 import PublicQuestion, PublicQuestions, question_hash
from scripts.graphrag_document_graph_20261126 import load_documents
from scripts.graphrag_local_profiles_20261126 import METHOD, capture_trace
from scripts.graphrag_matched_replay_20261126 import CANDIDATE_LIMIT, REQUEST_BYTES_LIMIT, WIDE_DEPTH
from scripts.graphrag_open_replay_20261126 import additions
from scripts.graphrag_scientific_replay_20261126 import ALIAS, TOP_K, scientific_pool

VERSION = "graphrag_local_pilot_v1"
CONDUCTIVITY = re.compile(r"\b(?:conductivity|проводимост\w*)\b", re.I)


def source_hashes() -> dict[str, str]:
    root = Path(__file__).resolve().parents[1]
    return {name: digest(root / name) for name in selected_paths(root)
            if name == "pyproject.toml" or name.startswith(("app/", "scripts/"))}


def replay_question(
    session: Session, cfg: Settings, scope: Scope, snapshot: dict[str, Any],
    science: dict[str, tuple[Article, dict[str, Any]]], item: PublicQuestion,
    provider: UnsentProvider, output: Path,
) -> dict[str, Any]:
    allowed = tuple(item.scope_article_ids)
    allowed_ids = set(map(str, allowed))
    query = search_chunks(session, item.question, cfg.default_collection, WIDE_DEPTH, method=METHOD,
                          filters=SearchFilters(article_ids=allowed or None), settings=cfg)
    seeds = query.results[:TOP_K]
    retrieval = replace(query, results=seeds)
    paths: dict[str, Any] = {}
    neighbors = additions(session, scope, snapshot, seeds, paths)[len(seeds):]
    science_paths: dict[str, Any] = {}
    scientific: dict[str, SearchResult] = {}
    status = "conductivity_or_sample_alias_not_present"
    if ALIAS.search(item.question) and CONDUCTIVITY.search(item.question):
        status = "supported_pdf_not_in_common_seeds"
        for article_id in dict.fromkeys(row.article_id for row in seeds):
            if article_id not in science:
                continue
            article, candidate = science[article_id]
            _, rows, edges = scientific_pool(session, article, candidate, item.question, seeds)
            scientific.update((row.chunk_id, row) for row in rows)
            science_paths.update(edges)
            status = "traversed_supported_pdf"

    seed_ids = {row.chunk_id for row in seeds}
    if scientific.keys() & seed_ids:
        raise ValueError("Scientific additions contain a common seed")
    graph = dict(scientific)
    for row in neighbors:
        graph.setdefault(row.chunk_id, row)
    wide = query.results[len(seeds):]
    slots = min(CANDIDATE_LIMIT - len(seeds), len(wide), len(graph))
    # LW and LG differ only in the origin of the same number of additions. L is the seed-only control.
    arms: dict[str, Any] = {}
    for name, extra in (("L", []), ("LW", wide[:slots]), ("LG", list(graph.values())[:slots])):
        rows = [*seeds, *extra]
        ids = [row.chunk_id for row in rows]
        if len(ids) > CANDIDATE_LIMIT or len(set(ids)) != len(ids):
            raise ValueError(f"{item.case_id}/{name}: invalid candidate count or duplicate chunks")
        if allowed_ids and any(row.article_id not in allowed_ids for row in rows):
            raise ValueError(f"{item.case_id}/{name}: candidate outside the registered scope")
        trace = capture_trace(session, cfg, item.question, retrieval, rows)
        body, decision = pack(trace, provider)
        stem = output / f"{item.case_id}_{name}"
        write(stem.with_suffix(".trace.json"), trace)
        if body is not None:
            stem.with_suffix(".unsent.json").write_bytes(body)
        arms[name] = {"candidate_ids": ids, "packet": decision}
    return {"scope_article_ids": list(map(str, allowed)), "common_seeds": [row.chunk_id for row in seeds],
            "extra_slots": slots, "document_paths": paths, "scientific_status": status,
            "scientific_paths": science_paths, "scientific_candidates_in_lg": [
                key for key in arms["LG"]["candidate_ids"] if key in scientific], "arms": arms}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, type=Path, help="Manifest with the approved local embedding cache hashes")
    parser.add_argument("--output", required=True, type=Path, help="New output directory")
    parser.add_argument("--questions", type=Path, help="PublicQuestions JSON. Omit to freeze the inputs without questions.")
    parser.add_argument("--lock", type=Path, help="Previously frozen lock.json required for a replay")
    args = parser.parse_args()
    if bool(args.questions) != bool(args.lock):
        parser.error("Supply --questions and --lock together, or omit both to freeze the inputs")

    cfg = get_settings().model_copy(update={"vector_index_cache_enabled": False})
    if make_url(cfg.database_url).host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Expected loopback PostgreSQL")
    cache = (cfg.data_root / "processed/model_cache").resolve()
    archive = read(args.baseline)
    embedding_cache = archive["embedding_cache"]
    if not embedding_cache or any(digest(cache / key) != value for key, value in embedding_cache.items()):
        raise ValueError("Embedding cache differs from the registered baseline")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", FASTEMBED_CACHE_PATH=str(cache))
    provider = UnsentProvider(credentials="offline-only", scope=cfg.gigachat_scope, model=cfg.rag_model,
                              max_tokens=cfg.rag_gigachat_max_tokens, timeout_seconds=1)
    sources = source_hashes()
    with (patch.object(socket.socket, "connect", deny_network), patch.object(socket.socket, "connect_ex", deny_network),
          SessionLocal() as session):
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        if session.scalar(text("SHOW transaction_read_only")) != "on":
            raise RuntimeError("Expected a read-only transaction")
        collection = session.scalars(select(Collection).where(Collection.name == cfg.default_collection)).one()
        scope = Scope(collection.id)
        articles = {row.id: row for row in session.scalars(select(Article).where(Article.collection_id == collection.id))}
        documents, pdfs = load_documents(session, cfg, scope)
        snapshot = build(scope, documents)
        science = {}
        for document in documents:
            if document.original_pdf_sha256 == PDF_SHA:
                article = articles[document.id]
                science[str(article.id)] = (article, build_candidate(document, resolve_article_pdf(article, cfg).path, snapshot))
        initial = corpus(session, cfg, collection)
        root = Path(__file__).resolve().parents[1]
        lock = {"version": VERSION, "corpus": initial, "document_generation": sha256(canonical_graph(snapshot)).hexdigest(),
                "scientific_candidates": {key: value[1]["candidate_id"] for key, value in science.items()},
                "embedding_cache": embedding_cache, "source_sha256": sources, "dependencies": dependency_snapshot(root),
                "settings": cfg.model_dump(mode="json", include={*CONFIG_KEYS, "vector_index_cache_enabled"}), "search_method": METHOD,
                "candidate_limit": CANDIDATE_LIMIT, "seed_limit": TOP_K, "wide_depth": WIDE_DEPTH,
                "request_limit_bytes": REQUEST_BYTES_LIMIT, "answer_profile": "claims_ru"}
        outcomes: dict[str, Any] = {}
        if args.questions:
            frozen = read(args.lock)
            changed = sorted(key for key in frozen.keys() | lock.keys() if canonical(frozen.get(key)) != canonical(lock.get(key)))
            if changed:
                raise ValueError(f"Run inputs differ from the frozen lock: {', '.join(changed)}")
            raw = args.questions.read_bytes()
            questions = PublicQuestions.model_validate_json(raw)
            ids = {item.case_id for item in questions.questions}
            hashes = {question_hash(item.question) for item in questions.questions}
            if (questions.collection != collection.name or not ids or len(ids) != len(questions.questions)
                    or len(hashes) != len(ids)):
                raise ValueError("Question collection differs or question IDs/text are empty or repeated")
            for item in questions.questions:
                allowed = set(item.scope_article_ids)
                if len(allowed) != len(item.scope_article_ids) or not allowed <= articles.keys():
                    raise ValueError(f"{item.case_id}: invalid article scope")
        args.output.mkdir(parents=True, exist_ok=False)
        if args.questions:
            for item in questions.questions:
                outcomes[item.case_id] = replay_question(session, cfg, scope, snapshot, science, item, provider, args.output)
        if (corpus(session, cfg, collection) != initial or source_hashes() != sources
                or any(digest(pdf) != checksum for pdf, checksum in pdfs.items())):
            raise ValueError("Source inputs changed during the run")
    write(args.output / "lock.json", lock)
    if args.questions:
        write(args.output / "summary.json", {"version": VERSION, "questions_sha256": sha256(raw).hexdigest(),
              "lock_sha256": digest(args.output / "lock.json"), "request_limit_bytes": REQUEST_BYTES_LIMIT,
              "outcomes": outcomes, "external_model_calls": 0, "external_oauth_calls": 0})


if __name__ == "__main__":
    main()
