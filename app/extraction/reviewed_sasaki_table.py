"""Visually reviewed OCR cells for one identified original PDF revision."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal
from functools import cache
from pathlib import Path

_CATALOGUE = Path(__file__).resolve().parents[1] / "resources/reviewed_sasaki_table6_viscosity_v01.json"
_SAMPLE = r"[A-Z][A-Z0-9-]*"
_REQUEST = re.compile(
    r"По статье Sasaki(?: \[(?:DOI|Название|Title): [^\]]+\])? \(200[78]\): "
    rf"ка(?:кая вязкость|кие вязкости) (?P<samples>{_SAMPLE}(?: и {_SAMPLE})*) "
    r"при (?P<temperature>[+-]?\d+(?:[.,]\d+)?)\s*(?:°\s*[CС]|℃) (?:указана|указаны) в таблице 6"
    r"(?P<explanation> и как авторы объясняют меньшую вязкость TFDMC)?\?", re.I,
)
EXPLANATION = re.compile(
    r"In\s+addition, the viscosities of TFDMC and ETFEC with\s+higher molecular weights compared to DFDMC and\s+"
    r"EDFEC are also lower than those of DFDMC and\s+EDFEC\. This fact seems to be the decrease of polarity\s+"
    r"and molecular interaction in TFDMC and ETFEC due to\s+the steric hindrance by introduction of two fluorine\s+"
    r"atoms into the same groups\.",
)


@dataclass(frozen=True)
class ViscosityRequest:
    samples: tuple[str, ...]
    temperature_c: Decimal
    explanation: bool


@dataclass(frozen=True)
class ReviewedViscosity:
    value: str
    temperature_c: int


@dataclass(frozen=True)
class ReviewedViscosityTable:
    pdf_sha256: str
    page: int
    version: str
    caption: re.Pattern[str]
    rows: dict[str, ReviewedViscosity]


def parse_viscosity_request(question: str) -> ViscosityRequest | None:
    match = _REQUEST.fullmatch(" ".join(question.split()))
    if match is None:
        return None
    samples = tuple(dict.fromkeys(re.split(" и ", match["samples"].upper(), flags=re.I)))
    return ViscosityRequest(samples, Decimal(match["temperature"].replace(",", ".")), bool(match["explanation"]))


@cache
def reviewed_viscosity_table() -> ReviewedViscosityTable:
    data = json.loads(_CATALOGUE.read_text(encoding="utf-8"))
    if data["unit"] != "cP" or data["method"] != "tesseract_region_ocr_then_visual_check":
        raise ValueError("Invalid unit or verification method in Sasaki Table 6 catalogue")
    caption = re.compile(r"\s+".join(re.escape(word) for word in data["table_caption_excerpt"].split()))
    rows = {}
    for sample, row in data["rows"].items():
        override = row["temperature_override_c"]
        temperature = data["default_temperature_c"] if override is None else override
        rows[sample] = ReviewedViscosity(row["viscosity"], temperature)
    return ReviewedViscosityTable(data["pdf_sha256"], data["page"], data["version"], caption, rows)
