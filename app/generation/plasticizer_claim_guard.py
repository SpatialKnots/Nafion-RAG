"""Verify claims about a ternary Nafion-Li+ plasticizer against its cited row."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from app.generation.providers import Evidence, GeneratedClaim
from app.retrieval.plasticizer_context import ternary_composition, ternary_source_text
from app.retrieval.requested_context import normalize

KEY = "ternary_plasticizer_measurement"
_NUM = r"\d+(?:[.,]\d+)?"
_COMPOSITION = rf"{_NUM}\s*/\s*{_NUM}\s*/\s*{_NUM}"
_VALUE = rf"(?:{_NUM}\s*[×x*]\s*)?10\s*\^?\s*-\d+|{_NUM}e-\d+|{_NUM}"
_UNIT = r"(?:см\s*[·⋅]?\s*см\s*\^?-1|s\s*[·⋅]?\s*cm\s*\^?-1|см\s*/\s*см|s\s*/\s*cm)\b"
_CONDUCTIVITY = re.compile(rf"({_VALUE})\s*{_UNIT}")
_TEMPERATURE = r"([+-]?\d+)\s*°\s*[cс]\b"
_AT = re.compile(rf"(?:при|\bat)\s+{_TEMPERATURE}")
_MEASUREMENT = re.compile(
    rf"(?:при|\bat)\s+{_TEMPERATURE}\s*(?:[-=:]\s*|(?:ионн\w*\s+)?проводимост\w*\s+|состав\w*\s+|was\s+)*"
    rf"({_VALUE})\s*{_UNIT}"
)
_INTERVAL = re.compile(r"(?<![\d.])([+-]?\d+)\s*(?:\.{2,3}|до|\bto\b|\s-\s)\s*([+-]?\d+)\s*°\s*[cс]\b")
_ACTIVATION = re.compile(r"энерги\w*\s+активаци\w*|activation energy")
_ACTIVATION_VALUE = re.compile(rf"(?<![\d.,])({_NUM})\s*(?:-\s*({_NUM})\s*)?(?:кдж|kj)\b")
_WORKABLE = re.compile(r"работоспособ|\boperab")
_THRESHOLD_VALUE = re.compile(rf"порог\w*\s+(?:значени\w*\s+)?(?:не ниже\s+|≥\s*)?({_VALUE})\s*{_UNIT}")
_NAMED_CONDUCTIVITY = re.compile(rf"\bпроводимост\w*\s+(?:состав\w*\s+|равн\w*\s+)?({_VALUE})\s*{_UNIT}")
_SAMPLE = re.compile(r"\bобраз(?:ец|ца|цу|це|цом)\s*(?:no|№)?\s*(\d+)\b")
_TABLE_ROW = re.compile(
    rf"(?<![\d./])(?P<sample>\d+)\s+(?P<ratio>{_COMPOSITION})\s+{_NUM}\s+{_NUM}\s+"
    rf"(?P<plus>{_VALUE})\s+(?P<minus>{_VALUE})\s+(?P<low>[+-]?\d+)\.{{3}}(?P<high>[+-]?\d+)(?!\d)"
)
_THRESHOLD = re.compile(rf"отвечает проводимости\s*≥\s*({_VALUE})\s*{_UNIT}")


def _normal(text: str) -> str:
    return normalize(text).translate(str.maketrans("−–—‐‑", "-----"))


def _number(text: str) -> Decimal:
    compact = re.sub(r"\s+", "", text).replace(",", ".").replace("^", "")
    power = re.fullmatch(rf"(?:({_NUM})[×x*])?10(-\d+)", compact)
    if power:
        return Decimal(power[1] or "1") * Decimal(10) ** int(power[2])
    return Decimal(compact)


def composition_values(text: str) -> tuple[Decimal, ...]:
    return tuple(_number(part) for part in text.split("/"))


@dataclass(frozen=True)
class Row:
    sample: int
    plus_30: Decimal
    minus_40: Decimal
    low: int
    high: int
    threshold: Decimal


def read_ternary_rows(source: str) -> dict[tuple[Decimal, ...], Row]:
    raw = _normal(source)
    _, marker, ternary = raw.partition("смеси sl/ec/g2 ")
    if not marker or (threshold := _THRESHOLD.search(raw)) is None:
        return {}
    matches = list(_TABLE_ROW.finditer(ternary))
    rows = {composition_values(row["ratio"]): Row(int(row["sample"]), _number(row["plus"]), _number(row["minus"]),
            int(row["low"]), int(row["high"]), _number(threshold[1])) for row in matches}
    return rows if len(rows) == len(matches) else {}


def activation_limits(source: str) -> tuple[str, str] | None:
    values = _ACTIVATION_VALUE.findall(_normal(source))
    return values[0] if len(values) == 1 and values[0][1] else None


def _conclusion(text: str, measurements: dict[int, Decimal], row: Row) -> bool:
    temperatures = {int(value) for value in _AT.findall(text)}
    if len(temperatures) != 1 or (temperature := next(iter(temperatures))) not in measurements:
        return False
    value = measurements[temperature]
    negative = bool(re.search(r"\bне\s+(?:счита\w*\s+|явля\w*\s+)?работоспособ|\bnot\s+operab", text))
    if negative == (value >= row.threshold):
        return False
    if re.search(r"\b(?:ниже|меньше|не достига\w*)\b", text) and value >= row.threshold:
        return False
    if re.search(r"(?<!не )\b(?:выше|превыша\w*)\b", text) and value <= row.threshold:
        return False
    thresholds = {_number(number) for number in _THRESHOLD_VALUE.findall(text)}
    stated = {_number(number) for number in _NAMED_CONDUCTIVITY.findall(text)}
    return (not thresholds or thresholds == {row.threshold}) and (not stated or stated == {value}) and all(
        _number(number) in {value, row.threshold} for number in _CONDUCTIVITY.findall(text)
    )


def _activation(text: str, summary: str | None, compositions: set[tuple[Decimal, ...]]) -> bool:
    if summary is None or compositions or re.search(r"данн\w*\s+образц|образц\w*\s*№?\s*\d+", text):
        return False
    if not re.search(r"тройн|трехкомпонент|трёхкомпонент|\bternary\b|\bsl/ec/g2\b", text):
        return False
    values = _ACTIVATION_VALUE.findall(text)
    return (not values or values == _ACTIVATION_VALUE.findall(_normal(summary))) and bool(
        re.search(r"сниж|пониж|\blower|\breduc", text) or values
    ) and not re.search(r"повыш|увелич|\bincreas", text)


def failures(question: str, claims: list[GeneratedClaim], evidence: list[Evidence]) -> list[dict[str, object]]:
    requested = ternary_composition(question)
    if requested is None:
        return []
    composition = composition_values(requested)
    visible = {source.citation_id: source for source in evidence if not source.source_type.endswith("_derived")}
    failed = []
    for index, claim in enumerate(claims):
        text = _normal(claim.text)
        compositions = {composition_values(value) for value in re.findall(_COMPOSITION, text)}
        cited = [visible[key] for key in claim.citation_ids if key in visible]
        contexts = {source.page_start: source.text for source in cited
                    if ternary_source_text(source.text, source.doi, source.page_start, source.page_end)}
        checks = []
        if _ACTIVATION.search(text):
            checks.append(_activation(text, contexts.get(1), compositions))
        interval = re.search(r"рабоч\w*\s+(?:температурн\w*\s+)?(?:диапазон|интервал)|operating\s+(?:temperature\s+)?range", text)
        workable = _WORKABLE.search(text)
        numbers = _CONDUCTIVITY.findall(text)
        if interval or workable or numbers:
            row = read_ternary_rows(contexts[6]).get(composition) if 6 in contexts else None
            if row is None:
                checks.append(False)
            else:
                measurements = {30: row.plus_30, -40: row.minus_40}
                samples = {int(sample) for sample in _SAMPLE.findall(text)}
                if samples:
                    checks.append(samples == {row.sample})
                if interval:
                    checks.append([(int(a), int(b)) for a, b in _INTERVAL.findall(text)] == [(row.low, row.high)])
                if workable:
                    checks.append(_conclusion(text, measurements, row))
                elif numbers:
                    observed = [(int(t), _number(value)) for t, value in _MEASUREMENT.findall(text)]
                    checks.append(len(observed) == len(numbers) and all(measurements.get(t) == v for t, v in observed))
        if checks and (not all(checks) or (compositions and compositions != {composition})):
            failed.append({"id": KEY, "state": "cited_measurement_not_confirmed", "claim_index": index,
                           "citation_ids": claim.citation_ids, "scientific_error_established": False})
    return failed
