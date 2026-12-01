"""Catalog exact, page-local spans for publication checks."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Literal

_MAX_TEXT = 1500
_OVERLAP = 240
_MAX_STRUCTURED = 4500
_MARKER = re.compile(
    r"^[ \t]*(?:(?P<table>(?:tab(?:le|\.)|таблица)\s+\d+(?:\.\d+)*\b)|"
    r"(?P<abstract>abstract\b\s*[:.]?|аннотация\b\s*[:.]?)|"
    r"(?:fig(?:ure|\.)|рис\.)\s+\d+|(?:key\s*words|ключевые слова)\s*:|"
    r"(?:\d+(?:\.\d+)*\.?\s+)?(?:introduction|references|введение|литература)\b)",
    re.IGNORECASE | re.MULTILINE,
)
_BREAK = re.compile(r"\s+")


@dataclass(frozen=True)
class PublicationFragment:
    id: str
    pdf_page: int
    layer: str
    kind: Literal["text", "table_context", "abstract"]
    start: int
    end: int
    text: str


def _text_windows(raw: str, start: int, end: int) -> Iterator[tuple[int, int]]:
    while end - start > _MAX_TEXT:
        stop = start + _MAX_TEXT
        breaks = list(_BREAK.finditer(raw, stop - _OVERLAP, stop))
        if breaks:
            stop = breaks[-1].start()
        yield start, stop
        overlap = _BREAK.search(raw, stop - _OVERLAP, stop)
        start = overlap.end() if overlap else stop
    if start < end:
        yield start, end


def catalog_pages(pages: Iterable[tuple[int, str, str]]) -> dict[str, PublicationFragment]:
    result: dict[str, PublicationFragment] = {}
    for number, layer, raw in pages:
        markers = list(_MARKER.finditer(raw))
        # Structure is proposed from the linear page text. A table spanning
        # pages is never silently joined, and an oversized region stays text.
        boundaries = [0, *(match.start() for match in markers), len(raw)]
        kinds = ["text", *("table_context" if match.lastgroup == "table" else
                            "abstract" if match.lastgroup == "abstract" else "text" for match in markers)]
        for start, end, kind in zip(boundaries, boundaries[1:], kinds, strict=False):
            spans = ([(start, end)] if kind != "text" and end - start <= _MAX_STRUCTURED
                     else _text_windows(raw, start, end))
            stored_kind: Literal["text", "table_context", "abstract"] = (
                "table_context" if kind == "table_context" and end - start <= _MAX_STRUCTURED else
                "abstract" if kind == "abstract" and end - start <= _MAX_STRUCTURED else "text"
            )
            for left, right in spans:
                text = raw[left:right].strip()
                if not text:
                    continue
                left += len(raw[left:right]) - len(raw[left:right].lstrip())
                ident = f"F{len(result) + 1}"
                result[ident] = PublicationFragment(ident, number, layer, stored_kind, left, left + len(text), text)
    return result
