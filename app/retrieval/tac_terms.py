"""Read the active Terms Atlas and match source-bound phrases for TAC ranking."""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.terms.classification import normalize
from app.terms.review_store import DB_NAME, load_snapshot

_WORDS = re.compile(r"[^\W_]+")
_DASHES = str.maketrans({dash: "-" for dash in "‐‑–−"})


@dataclass(frozen=True)
class AtlasTerm:
    term_id: str
    term: str
    parts: int
    pattern: re.Pattern[str]
    locations: tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class AtlasArticle:
    checksum: str
    title: str
    terms: tuple[AtlasTerm, ...]


def _normalized(text: str) -> str:
    return normalize(unicodedata.normalize("NFKC", text).translate(_DASHES))


@lru_cache(maxsize=2)
def _index(root: Path, sid: str) -> tuple[str, dict[str, AtlasArticle]]:
    _, snapshot = load_snapshot(root, sid)
    articles = {}
    for article in snapshot["graph"]["articles"]:
        sections = {row["context_id"]: row["kind"] for row in article.get("contexts", [])}
        pages = {row["mention_id"]: row["source"]["page_number"] for row in article.get("mentions", [])}
        locations: dict[str, set[tuple[str, int]]] = {}
        for use in article.get("uses", []):
            section = sections.get(use["context_id"])
            page = pages.get(use["mention_id"])
            if section in ("T", "A", "C") and isinstance(page, int) and page > 0:
                locations.setdefault(use["term_id"], set()).add((section, page))
        terms = []
        for row in article["terms"]:
            phrase = _normalized(row["term"])
            parts = len(_WORDS.findall(phrase))
            if parts and any(char.isalpha() for char in phrase):
                pattern = re.compile(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)")
                terms.append(AtlasTerm(row["term_id"], row["term"], parts, pattern,
                                       tuple(sorted(locations.get(row["term_id"], ())))))
        articles[article["article_id"]] = AtlasArticle(article["original_pdf_sha256"], article.get("title") or "",
                                                         tuple(terms))
    return snapshot["input_sha256"]["profiles"], articles


def _active_index(root: Path) -> tuple[str, dict[str, AtlasArticle], dict[str, Any]]:
    db_path = (root / DB_NAME).resolve()
    try:
        if not db_path.is_file():
            return "", {}, {"status": "unavailable", "reason": "review_database_missing"}
        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as connection:
            current = connection.execute("SELECT value FROM meta WHERE key='current_snapshot'").fetchone()
        if not current:
            return "", {}, {"status": "unavailable", "reason": "no_current_snapshot"}
        sid = current[0]
        source_hash, articles = _index(root.resolve(), sid)
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError) as exc:
        return "", {}, {"status": "unavailable", "reason": "snapshot_read_failed", "detail": str(exc)}
    return source_hash, articles, {"snapshot_id": sid}


def matches(
    root: Path, profiles_sha256: str, ranked: list[tuple[float, dict[str, Any]]], query: str,
) -> tuple[dict[str, list[AtlasTerm]], dict[str, object]]:
    source_hash, articles, diagnostic = _active_index(root)
    if diagnostic.get("status") == "unavailable":
        return {}, diagnostic
    if source_hash != profiles_sha256:
        return {}, {**diagnostic, "status": "unavailable", "reason": "profiles_hash_mismatch"}

    normalized_query = _normalized(query)
    result = {}
    for _, profile in ranked:
        article_id = profile["article_id"]
        article = articles.get(article_id)
        if article is None or article.checksum != profile["original_pdf_sha256"]:
            continue
        found = [term for term in article.terms if term.parts >= 2 and term.pattern.search(normalized_query)]
        if found:
            result[article_id] = sorted(found, key=lambda term: (-term.parts, term.term_id))
    return result, {
        "status": "matched" if result else "no_exact_phrase",
        **diagnostic,
        "matched_articles": len(result),
    }


def query_overlap(root: Path, registered: Iterable[tuple[str, str]], question: str,
                  variants: Iterable[str]) -> dict[str, Any]:
    """Display exact matches with page witnesses; keep ranking eligibility separate."""
    _, articles, diagnostic = _active_index(root)
    if diagnostic.get("status") == "unavailable":
        return diagnostic
    original = _normalized(question)
    expanded = {_normalized(text) for text in variants} - {original, ""}
    checksums = dict(registered)
    groups: dict[str, dict[str, Any]] = {}
    covered = 0
    for article_id, article in sorted(articles.items()):
        if checksums.get(article_id) != article.checksum:
            continue
        covered += 1
        for term in article.terms:
            if not term.locations:
                continue
            in_question = bool(term.pattern.search(original))
            if not in_question and not any(term.pattern.search(text) for text in expanded):
                continue
            group = groups.setdefault(_normalized(term.term), {
                "term": term.term, "match": "question" if in_question else "search_variant", "sources": [],
            })
            group["sources"].append({"article_id": article_id, "title": article.title, "term_id": term.term_id,
                                     "locations": term.locations})
    return {**diagnostic, "status": "matched" if groups else "no_match", "registered_articles": len(checksums),
            "profiled_articles": covered, "terms": sorted(groups.values(), key=lambda group: (
                group["match"] != "question", -len(group["sources"]), _normalized(group["term"]),
            ))}
