"""Read the transposed separator-conductivity table format seen in Huang (2022)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.ingestion.pdf_extract import ExtractedPage

_CAPTION = re.compile(r"Table (\d+)\. Properties for conductivity of (.+)")
_NUMBER = re.compile(r"\d+(?:\.\d+)?(?:×10[−-]?\d+)?")
_ROWS = (
    (("Impedance", "(Ω)"), "Impedance", "Ω"),
    (("Ionic", "conductivity", "(S cm-1)"), "Ionic conductivity", "S cm-1"),
    (("tLi", "+"), "tLi+", "1"),
    (("Li+ ionic", "conductivity", "(S cm-1)"), "Li+ ionic conductivity", "S cm-1"),
)


@dataclass(frozen=True)
class SeparatorMeasurement:
    sample: str
    quantity: str
    value: str
    unit: str


@dataclass(frozen=True)
class SeparatorConductivityTable:
    page: int
    number: str
    source_excerpt: str
    measurements: tuple[SeparatorMeasurement, ...]


def read_separator_conductivity_table(page: ExtractedPage) -> SeparatorConductivityTable | None:
    """Keep printed values and units, assigning unit '1' to the dimensionless tLi+."""
    fragment = read_separator_conductivity_fragment(page.text, location=f"Page {page.page_number}")
    return SeparatorConductivityTable(page.page_number, *fragment) if fragment is not None else None


def read_separator_conductivity_fragment(
    text: str, *, location: str,
) -> tuple[str, str, tuple[SeparatorMeasurement, ...]] | None:
    """Read the table number, exact excerpt and measurements from a complete text fragment."""
    raw_lines = text.splitlines(keepends=True)
    lines = [line.strip() for line in raw_lines]
    captions = [(i, match) for i, line in enumerate(lines) if (match := _CAPTION.fullmatch(line))]
    if not captions:
        return None
    if len(captions) != 1:
        raise ValueError(f"{location}: multiple separator conductivity captions")
    (start, caption), = captions
    samples = [part.strip() for part in caption[2].split(",")]
    end = next((i for i in range(start + 1, len(lines)) if not lines[i]), len(lines))
    body = lines[start + 1:end]
    if (len(samples) < 2 or not all(samples) or len(set(samples)) != len(samples)
            or body[:len(samples) + 1] != ["Separator", *samples]):
        raise ValueError(f"{location}, table {caption[1]}: sample headers differ from the caption")

    cursor = len(samples) + 1
    measurements: list[SeparatorMeasurement] = []
    for header, quantity, unit in _ROWS:
        stop = cursor + len(header)
        values = body[stop:stop + len(samples)]
        if (tuple(body[cursor:stop]) != header or len(values) != len(samples)
                or not all(_NUMBER.fullmatch(value) for value in values)):
            raise ValueError(f"{location}, table {caption[1]}: invalid {quantity} row")
        measurements.extend(
            SeparatorMeasurement(sample, quantity, value, unit)
            for sample, value in zip(samples, values, strict=True)
        )
        cursor = stop + len(samples)
    if cursor != len(body):
        raise ValueError(f"{location}, table {caption[1]}: unexpected content after the last row")
    return caption[1], "".join(raw_lines[start:end]), tuple(measurements)
