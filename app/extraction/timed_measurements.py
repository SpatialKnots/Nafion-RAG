"""Read transposed measurement tables with explicit day columns and labelled rows."""

from __future__ import annotations

import re
from dataclasses import dataclass

_CAPTION = re.compile(r"Table (\d+)\. (\S.*)", re.I)
_DAY = re.compile(r"([1-9]\d{0,3}) Days?", re.I)
_CONDUCTIVITY = re.compile(
    r"(?:σ|Ionic conductivity),\s*((?:m?S)\s+cm[-−]1)\s*\((\d+(?:\.\d+)?)\s*[°◦]\s*C\)"
)
_SIMPLE_ROWS = {"m0, mg": ("m0", "mg"), "m₀, mg": ("m0", "mg"),
                "m, mg": ("m", "mg"), "Solvation degree": ("solvation_degree", "1")}
_DECIMAL = r"\d+(?:\.\d+)?"
_VALUE = re.compile(rf"(?:{_DECIMAL}|\({_DECIMAL}\s*±\s*{_DECIMAL}\))(?:\s*×\s*10[-−]?\d+)?")


@dataclass(frozen=True)
class TimedRow:
    quantity: str
    unit: str
    temperature_c: str | None
    values: tuple[str, ...]


@dataclass(frozen=True)
class TimedTable:
    number: str
    caption: str
    source_excerpt: str
    days: tuple[int, ...]
    rows: tuple[TimedRow, ...]


def _row_label(line: str) -> tuple[str, str, str | None] | None:
    conductivity = _CONDUCTIVITY.fullmatch(line)
    if conductivity is not None:
        return "ionic_conductivity", conductivity[1], conductivity[2]
    simple = _SIMPLE_ROWS.get(line)
    return (*simple, None) if simple is not None else None


def read_timed_tables(text: str, *, location: str) -> list[TimedTable]:
    """Keep printed values, uncertainty, time labels and units in source order."""
    raw_lines = text.splitlines(keepends=True)
    lines = [line.strip() for line in raw_lines]
    tables = []
    for start, line in enumerate(lines):
        caption = _CAPTION.fullmatch(line)
        if caption is None:
            continue
        header = next((i for i in range(start + 1, min(start + 5, len(lines)))
                       if _DAY.fullmatch(lines[i])), None)
        if header is None or any(not part or _CAPTION.fullmatch(part) for part in lines[start + 1:header]):
            continue
        cursor = header
        days = []
        while cursor < len(lines) and (day := _DAY.fullmatch(lines[cursor])):
            days.append(int(day[1]))
            cursor += 1
        where = f"{location}, table {caption[1]}"
        if not 2 <= len(days) <= 16 or len(set(days)) != len(days):
            raise ValueError(f"{where}: invalid day columns")
        rows = []
        seen: set[tuple[str, str | None]] = set()
        while cursor < len(lines) and (label := _row_label(lines[cursor])) is not None:
            quantity, unit, temperature = label
            end = cursor + 1 + len(days)
            values = tuple(lines[cursor + 1:end])
            value_pattern = _VALUE if quantity == "ionic_conductivity" else re.compile(_DECIMAL)
            key = (quantity, temperature)
            if key in seen or len(values) != len(days) or not all(value_pattern.fullmatch(value) for value in values):
                raise ValueError(f"{where}: invalid {quantity} row")
            rows.append(TimedRow(quantity, unit, temperature, values))
            seen.add(key)
            cursor = end
        if not rows:
            continue
        if cursor < len(lines) and (_VALUE.fullmatch(lines[cursor]) or
                (cursor + 1 < len(lines) and _VALUE.fullmatch(lines[cursor + 1]))):
            raise ValueError(f"{where}: unexpected data after last recognized row")
        tables.append(TimedTable(caption[1], " ".join((caption[2], *lines[start + 1:header])),
                                 "".join(raw_lines[start:cursor]), tuple(days), tuple(rows)))
    return tables
