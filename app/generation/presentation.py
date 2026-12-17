"""Request-local source context for presentation; never a new evidence selector."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol
from uuid import UUID

from sqlalchemy import select

from app.db.models import Page
from app.generation.providers import Evidence

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.retrieval.search import SearchResponse

VERSION = "answer_presentation_v0.1"
PRESENTATION_INSTRUCTION = (
    "Present a substantive, source-checkable answer. Start with the direct conclusion and its scope. "
    "Then explain the relevant quantity definition, material/form, solvent or mixture composition, temperature, "
    "units, method and experimental conditions only where the cited evidence supplies them. "
    "Keep each value and its conditions with the same work, sample and operation. "
    "Distinguish experimentally observed values, regression/model-derived parameters and system arithmetic. "
    "After the supported result, state relevant limitations or missing conditions without inventing them. "
    "For a maximum, state the actual comparison set; a selected solvent set is not the complete literature. "
    "Use readable explanatory prose in claim text, with detail proportional to the evidence; no padding or fixed word count. "
    "If quoting, copy an exact short fragment of the supplied evidence and do not paraphrase inside quotation marks. "
    "The application renders source titles, pages and links from citation_ids: do not invent URLs, authors or references. "
    "These presentation instructions do not make insufficient evidence answerable or relax the empty-claims abstention rule."
)


@dataclass(frozen=True)
class AnswerTable:
    caption: str
    row_header: str
    columns: tuple[tuple[str, str], ...]
    rows: tuple[tuple[str, ...], ...]
    citation_id: str
    page: int
    claim_indices: range


@dataclass(frozen=True)
class PresentationSource:
    citation_id: str
    article_id: str
    chunk_id: str
    page_start: int
    page_end: int
    generation_text: str
    source_text: str | None
    text_layer: str | None
    source_type: str
    generation_is_derived: bool

    def matches(self, citation: dict[str, object]) -> bool:
        return all(citation.get(key) == getattr(self, key) for key in
                   ("citation_id", "article_id", "chunk_id", "page_start", "page_end"))


class PageSource(Protocol):
    @property
    def article_id(self) -> str: ...

    @property
    def page_start(self) -> int: ...

    @property
    def page_end(self) -> int: ...


def verified_original_page(session: Session, source: PageSource, quote: str) -> int | None:
    """Resolve a unique literal excerpt within its short registered original-page range."""
    normalized = " ".join(quote.split())
    if not normalized or source.page_end - source.page_start > 2:
        return None
    pages = session.execute(select(Page.page_number, Page.text).where(
        Page.article_id == UUID(source.article_id),
        Page.page_number.between(source.page_start, source.page_end),
        Page.selected_text_layer == "original",
    ))
    counts = [(number, " ".join(text.split()).count(normalized)) for number, text in pages if text]
    return next(number for number, count in counts if count) if sum(count for _, count in counts) == 1 else None


@dataclass(frozen=True)
class VerifiedExcerpt:
    source: PresentationSource
    quote: str
    page: int


def unique_verified_excerpt(
    session: Session, candidates: Iterable[tuple[PresentationSource, str]],
) -> VerifiedExcerpt | None:
    verified: dict[tuple[str, int, str], VerifiedExcerpt] = {}
    for source, quote in candidates:
        page = verified_original_page(session, source, quote)
        if page is not None:
            verified.setdefault((source.article_id, page, " ".join(quote.split())), VerifiedExcerpt(source, quote, page))
    return next(iter(verified.values())) if len(verified) == 1 else None


def capture_sources(retrieval: SearchResponse, evidence: list[Evidence]) -> dict[str, PresentationSource]:
    """Bind exact strings from this request's trace, without I/O or text transformations."""
    if len({e.citation_id for e in evidence}) != len(evidence):
        raise ValueError("Presentation evidence citation IDs must be unique")
    raw = {r.chunk_id: r for r in retrieval.results}
    output = {}
    for item in evidence:
        result = raw.get(item.chunk_id)
        bound = (result is not None and result.article_id == item.article_id
                 and result.page_start == item.page_start and result.page_end == item.page_end)
        output[item.citation_id] = PresentationSource(
            item.citation_id, item.article_id, item.chunk_id, item.page_start, item.page_end, item.text,
            result.full_text if bound and result is not None else None,
            result.text_layer if bound and result is not None else None, item.source_type,
            item.source_type in {"table_derived", "procedure_derived", "comparison_derived", "reference_quote_derived",
                                 "source_fact_derived"},
        )
    return output
