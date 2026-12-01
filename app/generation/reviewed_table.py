"""Admission for a conductivity/water-content row in a reviewed original PDF table."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from typing import TypedDict

from app.generation.providers import Evidence
from app.records.schema import text_hash


class ReviewedTable(TypedDict):
    article_id: str
    page: int
    table_number: str
    author: str
    membrane_grade: str
    printed_label: str
    indexed_label: str
    printed_conductivity_unit: str
    indexed_conductivity_unit: str
    table_text_sha256: str


_LABEL = r"[a-zα-ω]\d+"
_RU_FIELDS = r"(?:проводимость и содержание воды|содержание воды и проводимость)"
_RU = re.compile(
    rf"(?:какие|каковы) (?:значения )?{_RU_FIELDS} (?:указаны|приведены|приводятся) "
    rf"для (?:мембраны|образца) (?P<label>{_LABEL}) (?:в таблице|по таблице) (?P<table>\d+) "
    r"(?P<author>[\w-]+) о nafion-?(?P<grade>\d+)\? "
    rf"что означает (?:сноска к строке (?P<note_label>{_LABEL})|сноска к этому образцу|его сноска)\?",
)
_EN = re.compile(
    rf"what (?:conductivity and water content|water content and conductivity) does (?P<author>[\w-]+)'s "
    rf"nafion-?(?P<grade>\d+) paper (?:give|report) in table (?P<table>\d+) for (?:membrane|sample) (?P<label>{_LABEL})\? "
    r"what does its footnote mean\?",
)
_TABLE = re.compile(r"(?im)^[ \t]*(?:tab\.|table)[ \t]+(\d+)\.?[ \t]*$")
_BOUNDARY = re.compile(r"(?im)^[ \t]*(?:fig\.|figure|tab\.|table)[ \t]+\d+\b")
_HEADER = re.compile(
    r"\n(?:[^\n]{1,100}\n)?sample\nconductivity\n[-—–]+\n(?P<unit>[^\n]+)\nwater content\n[-—–]+\nwt\.-%\n",
)
_NUMBER = r"\d+(?:[.,]\d+)?"


def _normalized(raw: str) -> str:
    return unicodedata.normalize("NFKC", raw).casefold().translate(str.maketrans("’‑‐−", "'---"))


def assess_reviewed_table(question: str, evidence: Sequence[Evidence], review: ReviewedTable) -> dict[str, object] | None:
    query = " ".join(_normalized(question).split())
    asked = _RU.fullmatch(query) or _EN.fullmatch(query)
    if asked is None:
        return None
    allowed_labels = {_normalized(review["printed_label"]), _normalized(review["indexed_label"])}
    answer: dict[str, object] = {"adequate": False, "reason": "reviewed_table_scope_unresolved", "citation_ids": [],
                                "table_number": review["table_number"], "page": review["page"],
                                "printed_label": review["printed_label"], "indexed_label": review["indexed_label"],
                                "printed_conductivity_unit": review["printed_conductivity_unit"]}
    note_label = asked.groupdict().get("note_label")
    if (asked["table"] != review["table_number"] or asked["author"] != _normalized(review["author"])
            or asked["grade"] != review["membrane_grade"] or asked["label"] not in allowed_labels
            or (note_label is not None and note_label not in allowed_labels)
            or any(item.article_id != review["article_id"] for item in evidence)):
        return answer
    row = re.compile(rf"(?m)^sample[ \t]+{re.escape(_normalized(review['indexed_label']))}[ \t]*(?P<note>[a-z])\)\n"
                     rf"{_NUMBER}\n{_NUMBER}[ \t]*$")
    citations = []
    for item in evidence:
        if not item.page_start <= review["page"] <= item.page_end:
            continue
        for table in _TABLE.finditer(item.text):
            if table[1] != review["table_number"]:
                continue
            boundary = _BOUNDARY.search(item.text, table.end())
            block = item.text[table.start():boundary.start() if boundary else len(item.text)].rstrip()
            if text_hash(block) != review["table_text_sha256"]:
                continue
            normalized = _normalized(block)
            header = _HEADER.search(normalized)
            if header is None or header["unit"] != _normalized(review["indexed_conductivity_unit"]):
                continue
            matches = list(row.finditer(normalized, header.end()))
            if len(matches) != 1:
                continue
            match, = matches
            notes = re.findall(rf"(?m)^{match['note']}\)[ \t]+\S[^\n]*$", normalized[match.end():])
            if len(notes) == 1:
                citations.append(item.citation_id)
    return {**answer, "adequate": bool(citations), "citation_ids": citations,
            "reason": "source_bound_reviewed_table_row" if citations else "reviewed_table_fragments_missing"}
