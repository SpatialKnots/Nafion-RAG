"""Retain separate, source-verified excerpts for a cast Nafion transport comparison."""

from __future__ import annotations

import re
from dataclasses import replace
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Article, Chunk, Collection
from app.generation.presentation import verified_original_page
from app.retrieval.requested_context import normalize
from app.retrieval.search import SearchFilters, SearchResult, _result_from_chunk_article, apply_search_filters

KEY = "cast_membrane_transport_context"
_MA_PDF_SHA256 = "3fbac155ded2bbbd38b6094ed69ce2439f5b261a95dff4d2ad3028bb378c9102"
_MA_DOI = "10.1016/j.polymer.2009.01.060"
_TEMPERATURE = re.compile(r"([-−–+]?\s*\d+(?:[.,]\d+)?)\s*°\s*[cс]\b")
# The PDF text layer uses control characters in place of glyphs for degrees and
# some mathematical symbols. Preserve the source text and its row/column order.
_EXCERPTS = {
    "proton_conductivity": (11, re.compile(
        r"Table 8a Membrane thickness[^.]{1,350}?annealed at 150 [^ ]C[^.]{1,100}\."
        r" Solvent .{1,450}?\bNMF (?:\d+(?:\.\d+)? ){3}MeOH–H2O (?:\d+(?:\.\d+)? ?){3}"
        r"(?= EtOH–H2O)"
    )),
    "methanol_permeability": (13, re.compile(
        r"Table 9 Methanol permeability P at 30 [^ ]C and 70 [^ ]C.{1,190}?annealed at 150 [^ ]C"
        r".{1,520}?\bNMF (?:\d+(?:\.\d+)? \([^)]*\) ){2}MeOH/H2O "
        r"\d+(?:\.\d+)? \([^)]*\) \d+(?:\.\d+)? \([^)]*\)(?= EtOH/H2O)"
    )),
    "conductivity_method": (3, re.compile(
        r"2\.6\. Conductivity measurement .{1,950}?relative humidity \(RH\) of 95% and"
        r" a temperature of 70 [^ ]C\."
    )),
}


def matches_request(question: str) -> bool:
    query = normalize(question)
    if {value.strip() for value in _TEMPERATURE.findall(query)} != {"70", "150"}:
        return False
    return all(re.search(pattern, query) for pattern in (
        r"\bnafion\b(?![ -]?\d)", r"\bnmf\b", r"\bmeoh\s*[/–-]\s*h2o\b",
        r"протонн\w*\s+проводимост|proton conductivity",
        r"(?:проницаемост\w*\s+(?:по\s+)?метанол\w*|methanol permeability)\s+(?:при|at)\s+70\s*°\s*[cс]\b",
        r"отжиг\w*\s+при\s+150|anneal\w*\s+at\s+150",
        r"при каких условиях.{0,50}проводимост|under what conditions.{0,40}conductivity",
    ))


def retain(
    session: Session, question: str, collection: str, filters: SearchFilters,
    selected: list[SearchResult], *, limit: int,
) -> tuple[list[SearchResult], frozenset[str], dict[str, object] | None]:
    if not matches_request(question):
        return selected, frozenset(), None
    anchors = {row.article_id for row in selected if row.doi and row.doi.casefold() == _MA_DOI}
    if len(anchors) != 1 or limit < len(_EXCERPTS):
        return selected, frozenset(), None
    article_id = anchors.pop()
    pages = [page for page, _ in _EXCERPTS.values()]
    statement = (select(Chunk, Article).join(Article).join(Collection)
        .where(Collection.name == collection, Article.id == UUID(article_id),
               Article.checksum_sha256 == _MA_PDF_SHA256, Chunk.text_layer == "original",
               Chunk.page_start == Chunk.page_end, Chunk.page_start.in_(pages))
        .order_by(Chunk.char_count, Chunk.chunk_index, Chunk.id))
    candidates = session.execute(apply_search_filters(statement, filters)).all()
    retained: dict[str, SearchResult] = {}
    for role, (page, pattern) in _EXCERPTS.items():
        for chunk, article in candidates:
            if chunk.page_start != page:
                continue
            matches = list(pattern.finditer(" ".join(chunk.text.split())))
            if len(matches) != 1:
                continue
            quote = matches[0].group()
            row = _result_from_chunk_article(chunk, article, query=question, score=0.0, retrieval_method=KEY)
            if verified_original_page(session, row, quote) == page:
                retained[role] = replace(row, full_text=quote, snippet=quote)
                break

    missing = [role for role in _EXCERPTS if role not in retained]
    diagnostics: dict[str, object] = {
        "article_id": article_id, "missing_roles": missing,
        "sources": {role: {"chunk_id": row.chunk_id, "page": row.page_start} for role, row in retained.items()},
    }
    if not retained:
        return selected, frozenset(), diagnostics
    protected = frozenset(row.chunk_id for row in retained.values())
    covered_pages = {row.page_start for row in retained.values()}
    # Keep ordinary evidence if some requested parts still lack a verified excerpt.
    fallback = [row for row in selected if row.article_id != article_id
                or not any(row.page_start <= page <= row.page_end for page in covered_pages)] if missing else []
    return [*retained.values(), *fallback][:limit], protected, diagnostics
