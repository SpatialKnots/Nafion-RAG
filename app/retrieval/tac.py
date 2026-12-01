"""Use the configured, source-bound TAC profiles to suggest articles for deep search."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import replace
from hashlib import sha256
from itertools import zip_longest
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Article, Collection
from app.retrieval.search import SearchFilters, SearchResponse, SearchResult, apply_search_filters
from app.retrieval.tac_terms import matches as atlas_matches
from app.retrieval.tac_terms import query_overlap
from scripts.tac_experiment import RULE_VERSION, rank_tac, validate_profiles


def _registered_articles(session: Session, collection: str, filters: SearchFilters) -> Iterator[tuple[str, str]]:
    statement = select(Article.id, Article.checksum_sha256).join(Collection).where(Collection.name == collection)
    for article_id, checksum in session.execute(apply_search_filters(statement, filters)):
        yield str(article_id), checksum


def search_overlap(session: Session, data_root: Path, collection: str, filters: SearchFilters,
                   retrieval: SearchResponse, question: str, ranking_question: str = "") -> dict[str, Any]:
    config_path = data_root / "terms_pipeline_config.json"
    default_review_root = data_root / "reviews" / "terms"
    try:
        config = json.loads(config_path.read_bytes())
        review_root = Path(config["review_root"]) if config.get("review_root") else default_review_root
    except FileNotFoundError:
        review_root = default_review_root
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        return {"status": "unavailable", "reason": "invalid_terms_config", "detail": str(exc)}
    cross_lingual = retrieval.metadata.get("cross_lingual")
    variants = cross_lingual.get("variants", []) if isinstance(cross_lingual, dict) else []
    overlap = query_overlap(review_root, _registered_articles(session, collection, filters), question,
                            [*(variant["text"] for variant in variants), ranking_question])
    if overlap.get("snapshot_id") and review_root.resolve() == default_review_root.resolve():
        overlap["atlas_url"] = f'/ui/terms-review?snapshot={overlap["snapshot_id"]}'
    return overlap


def shortlist(
    session: Session, data_root: Path, collection: str, filters: SearchFilters, query: str,
    *, article_k: int = 5,
) -> tuple[tuple[UUID, ...], dict[str, Any]]:
    config_path = data_root / "terms_pipeline_config.json"
    try:
        config = json.loads(config_path.read_bytes())
        if not config.get("profiles"):
            return (), {"status": "unavailable", "reason": "profiles_not_configured"}
        snapshot = Path(config["snapshot"]).read_bytes()
        profiles_bytes = Path(config["profiles"]).read_bytes()
        profiles = json.loads(profiles_bytes)
        if profiles["schema"] != RULE_VERSION:
            raise ValueError("Unsupported TAC profile version")
        validate_profiles(json.loads(snapshot), profiles, sha256(snapshot).hexdigest())
    except FileNotFoundError as exc:
        return (), {"status": "unavailable", "reason": "missing_file", "detail": str(exc)}
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        return (), {"status": "unavailable", "reason": "invalid_profiles", "detail": str(exc)}

    registered = dict(_registered_articles(session, collection, filters))
    eligible = [
        profile for profile in profiles["profiles"]
        if registered.get(profile["article_id"]) == profile["original_pdf_sha256"]
    ]
    ranked = rank_tac(query, eligible, article_k=len(eligible))
    profiles_sha256 = sha256(profiles_bytes).hexdigest()
    review_root = Path(config["review_root"]) if config.get("review_root") else data_root / "reviews" / "terms"
    term_matches, atlas = atlas_matches(review_root, profiles_sha256, ranked, query)
    baseline_ids = [row["article_id"] for _, row in ranked[:article_k]]

    def rank_key(item: tuple[float, dict[str, Any]]) -> tuple[float, int, str]:
        score, row = item
        article_id = row["article_id"]
        terms = term_matches.get(article_id, [])
        return -score, -terms[0].parts if terms else 0, article_id

    ranked = sorted(ranked, key=rank_key)[:article_k]
    selected_ids = [row["article_id"] for _, row in ranked]
    diagnostic = {
        "status": "ranked" if ranked else "no_match",
        "schema": profiles["schema"],
        "profiles_sha256": profiles_sha256,
        "registered_articles": len(registered),
        "profiled_articles": len(eligible),
        "terms_atlas": {**atlas, "rank_changed": selected_ids != baseline_ids},
        "candidates": [
            {"article_id": row["article_id"], "score": score, "atlas_terms": [
                {"term": term.term, "term_id": term.term_id} for term in term_matches.get(row["article_id"], [])
            ]}
            for score, row in ranked
        ],
    }
    return tuple(UUID(row["article_id"]) for _, row in ranked), diagnostic


def merge(
    baseline: SearchResponse, scoped: SearchResponse, limit: int, diagnostic: dict[str, Any],
) -> SearchResponse:
    # Keep the leading global hit when there is room for both search paths.
    first, second = (scoped, baseline) if limit == 1 else (baseline, scoped)
    unique: dict[str, SearchResult] = {}
    for pair in zip_longest(first.results, second.results):
        for result in pair:
            if result is not None:
                unique.setdefault(result.chunk_id, result)
    results = list(unique.values())[:limit]
    baseline_ids = {hit.chunk_id for hit in baseline.results}
    return replace(baseline, results=results, metadata={**baseline.metadata, "tac": {
        **diagnostic,
        "status": "applied" if scoped.results else "no_scoped_hits",
        "scoped_hits": len(scoped.results),
        "added_chunk_ids": [hit.chunk_id for hit in results if hit.chunk_id not in baseline_ids],
    }})
