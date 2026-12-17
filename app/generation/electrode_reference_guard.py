"""Verify numeric potentials and the reference footnote of a metal comparison table."""

from __future__ import annotations

import re
from collections import Counter
from decimal import Decimal

from app.generation.providers import Evidence, GeneratedClaim
from app.retrieval.requested_context import normalize

KEY = "electrode_reference_potential"
_VOLT = r"[vв]\b"
_NUMBER = r"[-+]?\d+(?:[.,]\d+)?"
_POTENTIAL = r"потенциал\w*|potentials?"
_SCALES = {
    "nhe": r"normal hydrogen electrode|нормальн\w*\s+водородн\w*\s+электрод\w*|\b(?:nhe|нвэ)\b",
    "she": r"standard hydrogen electrode|стандартн\w*\s+водородн\w*\s+электрод\w*|\b(?:she|свэ)\b",
    "li": r"\bli\s*/\s*li\s*\+",
}
_TABLE = re.compile(
    r"table\s+\d+\.\s+comparison of battery metals\.\s+metal atomic weight valency change specific charge "
    r"electrode potential\[a\] terrestrial abundance(?P<body>.{1,1100}?)\[a\]\s+"
    r"(?:versus|vs\.?)\s+(?P<scale>[^.]+)\."
)
_ROW = re.compile(r"\b(?P<metal>li|mg)\s+\d+(?:\.\d+)?\s+\d+\s+\d+\s+"
                  r"(?P<sign>[-+\x03])\s*(?P<value>\d+(?:\.\d+)?)\s+\d+(?:\.\d+)?\b")
_VALUE = re.compile(rf"(?<![\w.+-])({_NUMBER})\s*{_VOLT}")
_NAMED = re.compile(rf"\b(li|mg)\s*(?:[:=]\s*|потенциал\w*\s+|potential\s+of\s+)?({_NUMBER})\s*{_VOLT}")
_ORDERED = re.compile(
    rf"\b(li|mg)\s+(?:и|and)\s+(li|mg)\b[^.!?;]{{0,100}}?"
    rf"(?<![\w.+-])({_NUMBER})\s*(?:{_VOLT}\s*)?(?:и|and)\s+({_NUMBER})\s*{_VOLT}\s+(?:соответственно|respectively)"
)
_BARE_POTENTIAL = re.compile(rf"(?:{_POTENTIAL})\s*(?:состав\w*|равн\w*|is|was|=|:)?\s*{_NUMBER}(?!\w|[.,]\d)")


def _normal(value: str) -> str:
    return normalize(value).translate(str.maketrans("−–‐‑", "----"))


def _scale(value: str) -> set[str]:
    return {name for name, pattern in _SCALES.items() if re.search(pattern, value)}


def _values(claim: str) -> dict[str, Decimal]:
    pairs = _NAMED.findall(claim)
    span = claim
    if not pairs:
        ordered = _ORDERED.search(claim)
        if ordered:
            pairs = [(ordered[1], ordered[3]), (ordered[2], ordered[4])]
            span = ordered[0]
    # Reject repeated or unbound metals and numbers rather than choosing an order.
    def numeric(text: str) -> Counter[Decimal]:
        return Counter(Decimal(value.replace(",", ".")) for value in _VALUE.findall(text))
    by_metal = {metal: Decimal(value.replace(",", ".")) for metal, value in pairs}
    return by_metal if len(pairs) == len(by_metal) and numeric(claim) == numeric(span) <= Counter(by_metal.values()) else {}


def _supports(row: Evidence, scale: set[str], values: dict[str, Decimal]) -> bool:
    if row.source_type.endswith("_derived"):
        return False
    for source in _TABLE.finditer(_normal(row.text)):
        if _scale(source["scale"]) != scale:
            continue
        candidates: dict[str, set[Decimal]] = {}
        for match in _ROW.finditer(source["body"]):
            sign = match["sign"]
            if sign == "\x03":
                # This sign encoding was visually checked in the registered comparison.
                if (row.title or "").casefold() != "besenhard 2002":
                    continue
                sign = "-"
            candidates.setdefault(match["metal"], set()).add(Decimal(sign + match["value"]))
        if all(candidates.get(metal) == {value} for metal, value in values.items()):
            return True
    return False


def failures(question: str, claims: list[GeneratedClaim], evidence: list[Evidence]) -> list[dict[str, object]]:
    query = _normal(question)
    if not all(re.search(pattern, query) for pattern in (_POTENTIAL, r"таблиц|\btable\b", r"\bli\b", r"\bmg\b")):
        return []
    requested = _scale(query)
    by_id = {row.citation_id: row for row in evidence}
    failed = []
    for index, claim in enumerate(claims):
        body = _normal(claim.text)
        if not (_VALUE.search(body) or _BARE_POTENTIAL.search(body)):
            continue
        scale, values = _scale(body), _values(body)
        if values and len(scale) == 1 and (not requested or requested == scale) and any(
                _supports(by_id[key], scale, values) for key in claim.citation_ids if key in by_id):
            continue
        failed.append({"id": KEY, "state": "cited_measurement_not_confirmed", "claim_index": index,
                       "citation_ids": claim.citation_ids, "scientific_error_established": False})
    return failed
