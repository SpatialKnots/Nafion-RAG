"""Per-publication evidence selection for questions asking where data are reported."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import replace
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Article, Chunk, Collection
from app.generation.evidence_adequacy import distinctive_query_terms
from app.retrieval.search import SearchFilters, SearchResponse, SearchResult, _result_from_chunk_article, apply_search_filters

_REQUEST = re.compile(
    r"^\s*(?:в каких\s+(?:статьях|публикациях|работах)|"
    r"(?:какие|найди|перечисли|назови)\s+(?:статьи|публикации|работы)|"
    r"(?:in\s+)?which\s+(?:articles|papers|publications|studies|works)|"
    r"(?:list|find|identify)\s+(?:the\s+)?(?:articles|papers|publications|studies|works))\b",
    re.IGNORECASE,
)
_EXISTENTIAL = re.compile(r"^(?:\w+\s+there|there\s+\w+|(?:have|has|contain)\b)\s+", re.IGNORECASE)
_SUBJECT_BOUNDARY = re.compile(r"\b(?:about|on|of|for|to|regarding|concerning)\s+", re.IGNORECASE)
_TOPIC_BOUNDARY = re.compile(r"\b(?:about|on|regarding|concerning)\s+", re.IGNORECASE)
_ALIASES: dict[str, tuple[str, ...]] = {
    "swelling": ("набухан",),
    "li-nafion": ("нафион-li", "nafion-li", "lithiated nafion", "lithium form of nafion", "литиевой формы nafion"),
}
_MASS_PERCENT = re.compile(r"\d\s*(?:мас|wt)\.?\s*%")
_PERCENT = re.compile(r"\d\s*%")
_DATA_REFERENCE = re.compile(r"\b(?:table|табл\.?|fig\.?|рис\.?)\s*\d")
_DASHES = str.maketrans({dash: "-" for dash in "‐‑–−"})


def requested(question: str) -> bool:
    return _REQUEST.search(question) is not None


def topic(english_question: str, publication_subject: str | None = None) -> str:
    subject = publication_subject
    if subject is None:
        # Old saved rewrites lack a subject. Split common question frames by
        # syntax so the reporting verb or noun need not be in a vocabulary.
        frame = _REQUEST.match(english_question)
        if frame is None:
            return ""
        clause = english_question[frame.end():].strip()
        existential = _EXISTENTIAL.match(clause)
        if existential:
            payload = clause[existential.end():]
            boundary = _SUBJECT_BOUNDARY.search(payload)
        else:
            predicate = re.match(r"(?:(?:that|which)\s+)?\w+\s+", clause, re.IGNORECASE)
            if predicate is None:
                return ""
            payload = clause[predicate.end():]
            boundary = _TOPIC_BOUNDARY.search(payload)
        subject = payload[boundary.end():] if boundary else ("" if existential else payload)
    subject = re.sub(r"\bdegree of swelling\b", "swelling", subject, flags=re.IGNORECASE)
    terms = distinctive_query_terms(subject.translate(_DASHES))
    return " ".join(dict.fromkeys(terms))


def _score(text: str, patterns: list[re.Pattern[str]]) -> int | None:
    text = unicodedata.normalize("NFKC", text).casefold().translate(_DASHES)
    text = re.sub(r"(?<=[а-яё])-\s*\n\s*(?=[а-яё])", "", text)
    text = re.sub(r"(?<=-)\s*\n\s*", "", text)
    # A topic match only nominates a source. The answer provider checks whether it reports data.
    best = None
    for anchor in patterns[0].finditer(text):
        window = text[max(0, anchor.start() - 360):anchor.end() + 360]
        if all(pattern.search(window) for pattern in patterns[1:]):
            if _MASS_PERCENT.search(window):
                return 3
            score = 2 if _PERCENT.search(window) else int(bool(_DATA_REFERENCE.search(window)))
            best = score if best is None else max(best, score)
    return best


def select_publications(
    session: Session, retrieval: SearchResponse, collection: str, filters: SearchFilters,
    search_topic: str, tac_ids: Iterable[UUID], limit: int,
) -> SearchResponse:
    candidates = tuple(dict.fromkeys([*(UUID(hit.article_id) for hit in retrieval.results), *tac_ids]))
    best: dict[UUID, tuple[int, SearchResult]] = {}
    if candidates:
        statement = (select(Chunk, Article).join(Article).join(Collection)
                     .where(Collection.name == collection).order_by(Chunk.page_start, Chunk.chunk_index, Chunk.id))
        patterns = [
            re.compile("|".join(r"(?<!\w)" + re.escape(alias) for alias in (term, *_ALIASES.get(term, ()))))
            for term in search_topic.split()
        ]
        for chunk, article in session.execute(apply_search_filters(statement, replace(filters, article_ids=candidates))):
            score = _score(chunk.text, patterns)
            if score is not None and (article.id not in best or score > best[article.id][0]):
                result = _result_from_chunk_article(
                    chunk, article, query=search_topic, score=float(score), retrieval_method="article_discovery",
                )
                best[article.id] = (score, result)
    matched = [best[article_id] for article_id in candidates if article_id in best]
    matched.sort(key=lambda pair: pair[0], reverse=True)
    results = [hit for _, hit in matched[:limit]]
    return replace(retrieval, results=results, metadata={**retrieval.metadata, "article_discovery": {
        "topic": search_topic,
        "candidate_article_count": len(candidates),
        "matched_article_count": len(matched),
        "article_limit": limit,
        "selected_article_ids": [hit.article_id for hit in results],
    }})
