"""Rank text pages within one publication as candidates for result verification."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from hashlib import sha256

from app.generation.article_discovery import _ALIASES, _DASHES

_RESULT_ALIASES = {
    "swelling": ("weight uptake", "solvent uptake"),
    "cycling": ("cycles", "cycle life"),
    "enthalpy": ("энтальпи",),
}
_CAPTION = re.compile(r"(?m)^[ \t]*(?:table|tab\.|figure|fig\.|рис\.|таблица)\s+\d+(?:\.\d+)?[^\n]*")
_REFERENCE = re.compile(r"\b(?:table|tab\.|figure|fig\.|рис\.|табл\.|таблиц\w*)\s+\d+")
_VALUE = re.compile(r"\d(?:[,.]\d+)?\s*(?:(?:(?:wt|мас)\.?\s*)?%|s\s*(?:/\s*cm|cm\s*-\s*1)|cycles\b)")
_LINE_BREAK = re.compile(r"(?<=\w)[-\u00ad][ \t]*\r?\n[ \t]*(?=\w)")
_OBSERVATION = re.compile(
    r"\b(?:as can be seen|data (?:show|in)|values? (?:were|was|varied|decreas\w*|increas\w*)|"
    r"dependen\w*|correlat\w*|observed|retain\w*|maintain\w*|results? (?:show|indicat\w*)|как видно|представлен\w* значен\w*|"
    r"зависимост\w*|составля\w*|варьир\w*|увеличива\w*|уменьша\w*)\b",
)


@dataclass(frozen=True)
class ResultPage:
    number: int
    layer: str
    text_sha256: str
    signals: tuple[str, ...]


def rank_result_pages(pages: Iterable[tuple[int, str, str]], topic: str, *, limit: int = 3) -> list[ResultPage]:
    """Return reproducible page candidates and their ranking signals, without judging claims."""
    patterns = [
        re.compile("|".join(r"(?<!\w)" + r"[-\s]*".join(re.escape(part) for part in form.split("-")) for form in
                            (term, *_ALIASES.get(term, ()), *_RESULT_ALIASES.get(term, ()))))
        for term in unicodedata.normalize("NFKC", topic).casefold().translate(_DASHES).split()
    ]
    if not patterns or limit <= 0:
        return []
    ranked = []
    for number, layer, raw in pages:
        text = unicodedata.normalize("NFKC", raw).casefold().translate(_DASHES)
        text = _LINE_BREAK.sub("", text)
        flattened = " ".join(text.split())
        if not all(pattern.search(flattened) for pattern in patterns):
            continue
        captions = []
        for match in _CAPTION.finditer(text):
            caption_text = " ".join(text[match.start():match.start() + 280].split())
            if any(pattern.search(caption_text) for pattern in patterns):
                captions.append(match.start())
        best = None
        anchors = (anchor for pattern in patterns for anchor in pattern.finditer(text))
        for anchor in anchors:
            start, end = max(0, anchor.start() - 360), anchor.end() + 360
            window = " ".join(text[start:end].split())
            local_coverage = sum(pattern.search(window) is not None for pattern in patterns)
            caption = any(start <= position < end for position in captions)
            reference = _REFERENCE.search(window) is not None
            value = _VALUE.search(window) is not None
            observation = _OBSERVATION.search(window) is not None
            complete = local_coverage == len(patterns)
            score = (complete, caption and value, value and observation, caption, reference and observation, value, reference,
                     local_coverage)
            signals = tuple(name for name, found in (
                ("topic_on_page", True), ("topic_in_window", complete),
                ("topical_caption", caption), ("nearby_value", value),
                ("table_or_figure_reference", reference), ("result_wording", observation),
            ) if found)
            if best is None or score > best[0]:
                best = score, signals
        if best is not None:
            ranked.append((best[0], ResultPage(number, layer, sha256(raw.encode()).hexdigest(), best[1])))
    ranked.sort(key=lambda row: (row[0], -row[1].number), reverse=True)
    return [page for _, page in ranked[:limit]]
