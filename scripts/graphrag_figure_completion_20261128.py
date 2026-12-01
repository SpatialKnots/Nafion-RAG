"""Compare ranked figure witnesses with bounded completion inside a selected article."""

from __future__ import annotations

import argparse
import os
import re
import socket
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import Article, Chunk, Collection, LibrarySource, LibrarySourceFile
from app.db.session import SessionLocal
from app.generation.providers import _clean_generation_evidence_text as clean
from app.retrieval.search import (
    SearchFilters,
    SearchResponse,
    SearchResult,
    _result_from_chunk_article,
    _source_reference_chunks,
    apply_search_filters,
    search_chunks,
)
from app.retrieval.source_reference import tokens
from scripts.graphrag_baseline_20261126 import deny_network, digest, read, write
from scripts.graphrag_figure_new_publications_20261128 import (
    CYRILLIC_REFERENCE,
    exact_pdf_spans,
    inspect_prefix,
    resolve_cyrillic_reference,
)
from scripts.graphrag_figure_ranked_binding_20261128 import resolve_named_article

SEED_LIMIT = 5
TOP_K = 10
FIGURE = re.compile(r"(?<!\w)(?:fig(?:ure)?\.?|рис(?:ун(?:ок|ка|ке)|\.)?)\s*(\d+[a-zа-я]?)(?!\w)", re.I)
DECIMAL_OR_UNIT = re.compile(r"(?<!\w)\d+[.,]\d+|\d\s*(?:°|%|nm\b|нм\b|×\s*10)", re.I)


def figure_roles(row: SearchResult, number: str) -> dict[str, str]:
    raw = row.full_text or row.snippet
    roles: dict[str, str] = {}
    matches = list(FIGURE.finditer(raw))
    for i, match in enumerate(matches):
        if match[1].casefold() != number:
            continue
        line_start = raw.rfind("\n", 0, match.start()) + 1
        line_prefix = raw[line_start:match.start()]
        suffix = raw[match.end():]
        next_figure = matches[i + 1].start() if i + 1 < len(matches) else len(raw)
        if not line_prefix.strip() and re.match(r"\.[ \t\n]+\S", suffix):
            block = clean(raw[match.end() + 1:next_figure])[:280]
            if len(block) >= 15:
                roles.setdefault("caption", block)
        else:
            block = clean(raw[match.end():min(next_figure, match.end() + 420)])
            if DECIMAL_OR_UNIT.search(block) and len(block) >= 30:
                roles.setdefault("discussion", block)
    return roles


def choose_article(question: str, ranked: list[SearchResult], matches: list[Article]) -> tuple[str | None, str]:
    figures = {n.casefold() for n in FIGURE.findall(question)}
    if len(figures) != 1:
        return None, "figure_reference_unresolved"
    if len(matches) > 1:
        return None, "author_reference_ambiguous"
    ranked_ids = {row.article_id for row in ranked}
    if len(matches) == 1:
        article = str(matches[0].id)
        return (article, "unique_author") if article in ranked_ids else (None, "author_article_absent")
    number, = figures
    local = {row.article_id for row in ranked[:SEED_LIMIT] if figure_roles(row, number)}
    if len(local) != 1:
        return None, "ranked_figure_source_unresolved"
    article, = local
    return article, "unique_ranked_figure_source"


def complete(
    question: str, ranked: list[SearchResult], article_id: str, article_rows: list[SearchResult],
) -> tuple[list[SearchResult], dict[str, str], list[str]]:
    numbers = {n.casefold() for n in FIGURE.findall(question)}
    if len(numbers) != 1 or not any(row.article_id == article_id for row in ranked):
        return ranked, {}, []
    number, = numbers
    terms = {word for word in tokens(question) if word.isalpha() and len(word) > 2}
    indexed = {row.chunk_id: i for i, row in enumerate(ranked)}
    best: dict[str, tuple[tuple[int, ...], SearchResult]] = {}
    for position, row in enumerate(article_rows):
        if row.article_id != article_id:
            raise ValueError("Figure completion received a foreign article fragment")
        roles = figure_roles(row, number)
        repetitions = sum(n.casefold() == number for n in FIGURE.findall(row.full_text or row.snippet))
        for role, context in roles.items():
            rank = (-len(terms & tokens(context)), -len(roles), -repetitions,
                    indexed.get(row.chunk_id, len(ranked)), position)
            if role not in best or rank < best[role][0]:
                best[role] = (rank, row)
    selected = {role: item[1].chunk_id for role, item in best.items()}
    protected = set(selected.values())
    slots = [i for i in range(len(ranked) - 1, SEED_LIMIT - 1, -1) if ranked[i].chunk_id not in protected]
    result = ranked.copy()
    added = []
    for _, row in best.values():
        if row.chunk_id not in indexed and row.chunk_id not in added and slots:
            result[slots.pop(0)] = replace(row, retrieval_method="figure_witness_completion")
            added.append(row.chunk_id)
    return result, selected, added


def replay_ranking(session: Session, question: str, ids: list[str], scope: SearchFilters) -> SearchResponse:
    keys = [UUID(key) for key in ids]
    if len(keys) > TOP_K or len(set(keys)) != len(keys):
        raise ValueError("Invalid recorded rank list")
    rows = session.execute(apply_search_filters(
        select(Chunk, Article).join(Article).where(Chunk.id.in_(keys)), scope,
    ))
    by_id = {chunk.id: _result_from_chunk_article(
        chunk, article, query=question, score=0.0, retrieval_method="recorded_rank_replay",
    ) for chunk, article in rows}
    if set(by_id) != set(keys):
        raise ValueError("Recorded ranked fragments are missing from the current library")
    return SearchResponse(question, [by_id[key] for key in keys])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", action="append", type=Path, required=True)
    for name in ("pdf-dir", "baseline", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--ranked-replay", type=Path, help="Reuse the exact rank order from the first read-only run")
    args = parser.parse_args()
    inputs = [*args.manifest, args.baseline, Path(__file__)]
    if args.ranked_replay is not None:
        inputs.append(args.ranked_replay)
    hashes = {str(path): digest(path) for path in inputs}
    cfg = get_settings().model_copy(update={"vector_index_cache_enabled": False})
    replay = read(args.ranked_replay) if args.ranked_replay is not None else None
    if replay is not None and (replay["search_method"] != cfg.rag_retrieval_method or replay["top_k"] != TOP_K
                               or any(replay["input_sha256"].get(str(path)) != hashes[str(path)]
                                      for path in [*args.manifest, args.baseline])):
        raise ValueError("Recorded ranking uses a different audit manifest, baseline or method")
    if make_url(cfg.database_url).host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Expected loopback PostgreSQL")
    cache = (cfg.data_root / "processed/model_cache").resolve()
    embedding = read(args.baseline)["embedding_cache"]
    if not embedding or any(digest(cache / name) != expected for name, expected in embedding.items()):
        raise ValueError("Embedding cache differs from baseline")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", FASTEMBED_CACHE_PATH=str(cache))
    cases: dict[str, dict[str, dict[str, Any]]] = {}
    with (patch.object(socket.socket, "connect", deny_network), patch.object(socket.socket, "connect_ex", deny_network),
          SessionLocal() as session):
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        if session.scalar(text("SHOW transaction_read_only")) != "on":
            raise ValueError("Expected a read-only transaction")
        collection = session.scalars(select(Collection).where(Collection.name == cfg.default_collection)).one()
        for manifest_path in args.manifest:
            manifest = read(manifest_path)
            criteria = manifest["criteria"]
            library_id = UUID(criteria["library_id"])
            library = session.get(LibrarySource, library_id)
            if library is None or library.collection_id != collection.id or not library.enabled or library.status != "active":
                raise ValueError("Expected the active library in the current collection")
            scope = SearchFilters(library_source_id=library_id)
            articles = list(session.scalars(select(Article).join(LibrarySourceFile).where(
                Article.collection_id == collection.id, LibrarySourceFile.library_source_id == library_id,
                LibrarySourceFile.status.in_(("ready", "duplicate")),
            ).order_by(Article.id)).unique())
            for publication, spec in manifest["publications"].items():
                if publication in cases:
                    raise ValueError(f"Repeated audit case: {publication}")
                outcomes = {}
                for name, (ru, en, _) in spec["questions"].items():
                    for language, question in (("ru", ru), ("en", en)):
                        case = f"{name}_{language}"
                        surname, matches = resolve_named_article(question, articles)
                        if criteria.get("evaluate_cyrillic_reference") and CYRILLIC_REFERENCE.search(question):
                            _, matches = resolve_cyrillic_reference(question, articles) if surname is None else (None, [])
                        if replay is None:
                            ranked = search_chunks(
                                session, question, collection.name, TOP_K, method=cfg.rag_retrieval_method,
                                settings=cfg, filters=scope,
                            )
                            if len(matches) == 1 and all(row.article_id != str(matches[0].id) for row in ranked.results):
                                ranked = search_chunks(
                                    session, question, collection.name, TOP_K, method=cfg.rag_retrieval_method,
                                    settings=cfg, filters=replace(scope, article_id=matches[0].id),
                                )
                        else:
                            ids = replay["cases"][publication][case]["initial_candidates"]
                            ranked = replay_ranking(session, question, ids, scope)
                        selected_id, selection = choose_article(question, ranked.results, matches)
                        result = ranked.results
                        roles: dict[str, str] = {}
                        added: list[str] = []
                        if selected_id is not None:
                            inventory = _source_reference_chunks(session, question, collection.name, scope, selected_id)
                            result, roles, added = complete(question, ranked.results, selected_id, inventory)
                        if (len(result) != len(ranked.results) or len(result) > TOP_K
                                or result[:SEED_LIMIT] != ranked.results[:SEED_LIMIT]
                                or len({row.chunk_id for row in result}) != len(result)):
                            raise ValueError("Figure completion changed the candidate budget or initial ranks")
                        outcomes[case] = (ranked, result, selected_id, selection, roles, added)
                # The evaluation article and PDF ranges are loaded only after all candidate decisions.
                target = next((row for row in articles if row.checksum_sha256 == spec["sha256"]), None)
                if target is None:
                    raise ValueError(f"Reviewed PDF is unavailable in the selected library: {publication}")
                anchors = exact_pdf_spans(args.pdf_dir / spec["file"], spec)
                cases[publication] = {}
                for name, (base, result, selected_id, selection, roles, added) in outcomes.items():
                    base_coverage = inspect_prefix(base, str(target.id), anchors, TOP_K)
                    if replay is not None and base_coverage != replay["cases"][publication][name]["base"]:
                        raise ValueError("Evidence in recorded ranked fragments changed")
                    cases[publication][name] = {
                        "selected_article_id": selected_id, "selection": selection, "roles": roles, "added": added,
                        "initial_candidates": [row.chunk_id for row in base.results],
                        "completed_candidates": [row.chunk_id for row in result],
                        "base": base_coverage,
                        "completed": inspect_prefix(replace(base, results=result), str(target.id), anchors, TOP_K),
                    }
                print(publication, {name: (row["selection"], len(row["added"])) for name, row in cases[publication].items()},
                      flush=True)
    if {str(path): digest(path) for path in inputs} != hashes:
        raise ValueError("Replay inputs changed during the run")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.output.exists():
        raise ValueError("Output already exists")
    write(args.output, {"input_sha256": hashes, "search_method": cfg.rag_retrieval_method, "top_k": TOP_K,
          "preserved_seed_count": SEED_LIMIT, "transaction_read_only": True,
          "external_model_calls": 0, "external_oauth_calls": 0, "cases": cases})


if __name__ == "__main__":
    main()
