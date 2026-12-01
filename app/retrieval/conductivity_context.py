"""Source-text retention cues for the experimental local conductivity profile."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

Role = Literal["range_endpoints", "mixture_range", "hold_temperature"]
_GRADE = r"(?<!\w)nafion\s*-?\s*(\d+)(?!\w)"
_FRACTION = r"(\d+(?:[.,]\d+)?)\s*(?:мас\.|wt\.)\s*%\s*(?:of\s+)?(?:sulfolane|сульфолан\w*)"
_MIXTURE = r"\bec\s*/\s*sl\b"
_UNIT = r"\bs\s*(?:/\s*cm|cm\s*[-−]\s*1)\b"
_SIGNED_NUMBER = r"[+−-]?\s*\d+(?:[.,]\d+)?"
_SCIENTIFIC_VALUE = r"\d+(?:[.,]\d+)?\s*×\s*10\s*" + _SIGNED_NUMBER
_TABLE = re.compile(r"(?m)^\s*table\s+\d+\s*$")
_TABLE_END = re.compile(r"(?m)^\s*(?:fig(?:ure)?\.?\s+\d+|\d+\.\s+(?:conclusion|discussion))\b")


def _normalize(value: str) -> str:
    folded = unicodedata.normalize("NFKC", value).casefold().translate(str.maketrans("‑‐–", "---"))
    # Keep hyphens before grades and signs. Join words broken across PDF lines.
    return re.sub(r"(?<=[^\W\d_])-\s*\n\s*(?=[^\W\d_])", "", folded)


def _flat(value: str) -> str:
    return " ".join(value.split())


def _fraction(value: str) -> Decimal:
    return Decimal(value.replace(",", "."))


@dataclass(frozen=True)
class ConductivityContext:
    role: Role
    grade: str
    sulfolane_wt_percent: Decimal | None

    def matches(self, raw: str) -> bool:
        """Identify an eligible text window for retention, never a supported answer."""
        source = _normalize(raw)
        grade = re.escape(self.grade)
        if self.role == "range_endpoints":
            return self._match_table(source, grade)
        if self.role == "mixture_range":
            return self._match_mixture_range(source, grade)
        # A measurement range and equilibration protocol do not bind a hold temperature.
        return False

    def _match_table(self, source: str, grade: str) -> bool:
        heads = list(_TABLE.finditer(source))
        for idx, head in enumerate(heads):
            end = heads[idx + 1].start() if idx + 1 < len(heads) else len(source)
            block = _flat(_TABLE_END.split(source[head.end():end], maxsplit=1)[0])
            header = re.search(
                rf"\bconductivity\s*\({_UNIT}\s*\).{{0,220}}?"
                r"at lower limit of the temperature range\s+at upper limit of the temperature range",
                block,
            )
            if header is None:
                continue
            rows = block[header.end():]
            label = re.search(
                rf"(?<!\w)li\s*-\s*nafion\s*-\s*{grade}(?!\w)\s+{_MIXTURE}\s+([a-z])\s+"
                rf"{_SIGNED_NUMBER}\s*\.{{3}}\s*{_SIGNED_NUMBER}\s+{_SCIENTIFIC_VALUE}\s+{_SCIENTIFIC_VALUE}\b",
                rows,
            )
            if label is None:
                continue
            note = re.search(rf"(?<!\w){label[1]}\s+ω\s*\(\s*sl\s*\)\s*=\s*(\d+(?:[.,]\d+)?)", rows)
            if note and 100 * _fraction(note[1]) == self.sulfolane_wt_percent:
                return True
        return False

    def _match_mixture_range(self, source: str, grade: str) -> bool:
        # Keep identity, composition and the following conductivity statement local.
        # This finite grammar handles an explicit sample plus an immediate "its" reference.
        for paragraph in re.split(r"\n[ \t]*\n", source):
            text = _flat(paragraph)
            for match in re.finditer(
                rf"\blithiated\s+(?:commercial\s+)?nafion\s*-?\s*{grade}(?!\w).{{0,670}}?"
                rf"\ba sample saturated with (?:the\s+)?{_MIXTURE}\s+mixture containing\s+{_FRACTION}\s*\.\s*"
                rf"its conductivity within the temperature range\s+from\s+{_SIGNED_NUMBER}\s+to\s+{_SIGNED_NUMBER}\s+°c"
                rf"\s+varied from\s+{_SCIENTIFIC_VALUE}\s+to\s+{_SCIENTIFIC_VALUE}\s+{_UNIT}",
                text,
            ):
                if (_fraction(match[1]) == self.sulfolane_wt_percent
                        and set(re.findall(_GRADE, match[0])) == {self.grade}):
                    return True
        return False


def plan_conductivity_context(question: str) -> ConductivityContext | None:
    """Preserve explicit sample, solvent and temperature roles found in the original question."""
    text = _flat(_normalize(question))
    grades = set(re.findall(_GRADE, text))
    if len(grades) != 1 or not re.search(r"\b(?:проводимост\w*|conductivity)\b", text):
        return None
    if re.search(r"(?<!\w)h\s*-\s*nafion\b|\b(?:protonated|протонирован\w*)\b", text):
        return None
    grade, = grades
    if re.search(r"\b(?:температур\w*\s+(?:изотермическ\w*\s+)?выдерж\w*|hold(?:ing)? temperatures?)\b", text):
        return ConductivityContext("hold_temperature", grade, None)
    fractions = {_fraction(value) for value in re.findall(_FRACTION, text)}
    if len(fractions) != 1 or not re.search(_MIXTURE, text):
        return None
    fraction, = fractions
    if re.search(r"\b(?:чист\w*|pure)\s+ec\b(?!\s*/)|\bec\s+без\s+сульфолан\w*\b", text):
        return ConductivityContext("mixture_range", grade, fraction)
    if re.search(r"\b(?:температур\w*|temperatures?)\b", text) and re.search(
        r"\b(?:предел\w*|границ\w*|нижн\w*|верхн\w*|endpoints?|lower|upper)\b", text,
    ):
        return ConductivityContext("range_endpoints", grade, fraction)
    return None
